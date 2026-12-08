"""Context Engine: turns compositor state into structured activity facts."""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable

from .. import events as ev
from ..config import Config, MonitorConfig
from ..events import Event, EventBus
from ..integrations.hyprland import (
    HyprctlClient,
    HyprlandEventStream,
    HyprlandUnavailable,
    PollingSource,
    ScriptedSource,
    Snapshot,
    is_available,
)
from ..models import AppSession, WindowInfo

log = logging.getLogger("ambient.context")


@dataclass
class WindowState:
    """Everything the interpreter needs, without touching the compositor."""

    current: WindowInfo | None = None
    session: AppSession | None = None
    open_apps: list[str] = field(default_factory=list)
    workspace: str = ""
    history: list[dict] = field(default_factory=list)   # newest last: {app, title, ts}
    switch_count_10m: int = 0
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "current": self.current.to_dict() if self.current else None,
            "session": self.session.to_dict() if self.session else None,
            "open_apps": list(self.open_apps),
            "workspace": self.workspace,
            "history": list(self.history[-12:]),
            "switch_count_10m": self.switch_count_10m,
            "updated_at": self.updated_at,
        }


class ContextEngine:
    """Maintains focus state; emits facts only (no interpretation)."""

    def __init__(
        self,
        bus: EventBus,
        config: Config,
        clock: Callable[[], float] = time.time,
        client: HyprctlClient | None = None,
    ) -> None:
        self.bus = bus
        self.config = config
        self.monitor_config: MonitorConfig = config.monitor
        self.clock = clock
        self.client = client or HyprctlClient()

        self._lock = threading.RLock()
        self._current: WindowInfo | None = None
        self._session: AppSession | None = None
        self._session_start = 0.0
        self._open: dict[str, WindowInfo] = {}
        self._workspace = ""
        self._history: deque[tuple[float, str, str]] = deque(maxlen=60)
        self._switches: deque[float] = deque(maxlen=200)
        self._updated = 0.0

        self._running = False
        self._source: object | None = None
        self._poll_thread: threading.Thread | None = None
        self._last_refresh = 0.0
        self._backend_name = "none"

    # -- lifecycle --------------------------------------------------------
    def start(self) -> str:
        with self._lock:
            if self._running:
                return self._backend_name
            self._running = True

        backend = self.monitor_config.backend
        if backend == "auto":
            backend = "socket" if is_available() else "poll"

        try:
            if backend == "demo":
                source = ScriptedSource()
                source.start(self._handle_snapshot, self._handle_error)
            elif backend == "socket":
                stream = HyprlandEventStream(self._handle_raw_event, self._handle_error)
                stream.start()
                self._source = stream
                self._refresh_now()          # seed current state
            else:
                poller = PollingSource(self.client, self.monitor_config.poll_interval)
                poller.start(self._handle_snapshot, self._handle_error)
                self._source = poller
            self._backend_name = backend
        except HyprlandUnavailable as exc:
            log.warning("Hyprland unavailable (%s); falling back to polling", exc)
            poller = PollingSource(self.client, self.monitor_config.poll_interval)
            poller.start(self._handle_snapshot, self._handle_error)
            self._source = poller
            self._backend_name = "poll"

        # Independent low-frequency safety net: catches anything the event
        # stream misses (and keeps working if the compositor drops the socket).
        self._poll_thread = threading.Thread(target=self._watchdog_loop, name="ctx-watchdog", daemon=True)
        self._poll_thread.start()
        log.info("context engine started (backend=%s)", self._backend_name)
        return self._backend_name

    def stop(self) -> None:
        with self._lock:
            self._running = False
        source = self._source
        if source is not None and hasattr(source, "stop"):
            source.stop()
        self._source = None

    def enabled(self) -> bool:
        return self._running and self.monitor_config.enabled

    def set_enabled(self, enabled: bool) -> None:
        self.monitor_config.enabled = enabled
        self.bus.publish(
            ev.Names.MONITORING_STATE_CHANGED,
            {"enabled": enabled, "backend": self._backend_name},
            source="context",
        )

    # -- sources ----------------------------------------------------------
    def _watchdog_loop(self) -> None:
        interval = max(1.0, self.monitor_config.poll_interval)
        while self._running:
            time.sleep(interval)
            if not self._running or not self.monitor_config.enabled:
                continue
            if self._backend_name == "demo":
                continue
            # Only refresh if the event stream has been quiet; avoids duplicates.
            if self.clock() - self._last_refresh >= interval:
                self._refresh_now()

    def _handle_raw_event(self, line: str) -> None:
        log.debug("hypr event: %s", line)
        self._refresh_now()

    def _handle_error(self, message: str) -> None:
        self.bus.publish(ev.Names.SYSTEM_ERROR, {"source": "hyprland", "message": message}, source="context")

    def _refresh_now(self) -> None:
        try:
            snapshot = self.client.snapshot()
        except (HyprlandUnavailable, OSError, ValueError) as exc:
            self._handle_error(str(exc))
            return
        self._handle_snapshot(snapshot)

    # -- core state machine ----------------------------------------------
    def _ignored(self, window: WindowInfo) -> bool:
        app = window.app_class.lower()
        if any(token.lower() in app for token in self.monitor_config.ignore_classes):
            return True
        title = window.title.lower()
        return any(token.lower() in title for token in self.monitor_config.ignore_title_patterns)

    def _handle_snapshot(self, snapshot: Snapshot, force: bool = False) -> None:
        if not force and not self.enabled():
            return
        self._last_refresh = self.clock()
        window = snapshot.window
        if window is not None and self._ignored(window):
            return

        with self._lock:
            previous = self._current
            open_now = {w.app_class: w for w in snapshot.clients}
            self._workspace = snapshot.workspace or self._workspace
            self._updated = self.clock()

            opened = [app for app in open_now if app not in self._open]
            closed = [app for app in self._open if app not in open_now]
            self._open = open_now

            if window is not None:
                same_window = previous is not None and previous.address == window.address
                if not same_window:
                    if self._session is not None:
                        # close with the current time so duration includes the
                        # full span since the last observed focus change
                        self._session.last_seen = self.clock()
                    self._close_session()
                    self._switches.append(self.clock())
                    self._session_start = self.clock()
                    self._history.append((self.clock(), window.app_class, window.title))

            self._current = window
            if window is not None:
                if self._session is None:
                    self._session = AppSession(
                        app_class=window.app_class,
                        title=window.title,
                        address=window.address,
                        started_at=self._session_start or self.clock(),
                        last_seen=self.clock(),
                    )
                else:
                    self._session.title = window.title
                    self._session.last_seen = self.clock()
                    self._session.app_class = window.app_class

        for app in opened:
            info = open_now[app]
            self.bus.publish(
                ev.Names.APPLICATION_OPENED,
                {"app_class": info.app_class, "title": info.title, "workspace": info.workspace},
                source="context",
            )
        for app in closed:
            self.bus.publish(ev.Names.APPLICATION_CLOSED, {"app_class": app}, source="context")

        if previous is None and window is None:
            return
        if previous is None or window is None or previous.address != window.address:
            self.bus.publish(
                ev.Names.ACTIVE_WINDOW_CHANGED,
                {
                    "window": window.to_dict() if window else None,
                    "previous": previous.to_dict() if previous else None,
                    "workspace": self._workspace,
                },
                source="context",
            )
        elif previous.title != window.title:
            self.bus.publish(
                ev.Names.WINDOW_TITLE_CHANGED,
                {"address": window.address, "title": window.title, "app_class": window.app_class},
                source="context",
            )

    def _close_session(self) -> None:
        if self._session is not None and self._session.duration >= self.monitor_config.min_session_seconds:
            payload = self._session.to_dict()
            payload["app_class"] = self._session.app_class
            self.bus.publish(ev.Names.OBSERVATION_RECORDED, {"kind": "session", "session": payload}, source="context")
        self._session = None

    # -- read model -------------------------------------------------------
    def state(self) -> WindowState:
        with self._lock:
            cutoff = self.clock() - 600
            switches = sum(1 for ts in self._switches if ts >= cutoff)
            history = [{"app": app, "title": title, "ts": ts} for ts, app, title in self._history]
            return WindowState(
                current=self._current,
                session=self._session,
                open_apps=sorted(self._open),
                workspace=self._workspace,
                history=history,
                switch_count_10m=switches,
                updated_at=self._updated,
            )

    def recent_app_focus(self, window_seconds: float = 1200) -> Counter:
        """Seconds of focus per app within the window (session + history)."""
        cutoff = self.clock() - window_seconds
        focus: Counter = Counter()
        with self._lock:
            timeline = [(ts, app) for ts, app, _ in self._history if ts >= cutoff]
        if self._current is not None:
            timeline.append((self.clock(), self._current.app_class))
        for index, (ts, app) in enumerate(timeline):
            end = timeline[index + 1][0] if index + 1 < len(timeline) else self.clock()
            focus[app] += max(0.0, min(end, self.clock()) - ts)
        return focus

    def inject_snapshot(self, snapshot: Snapshot) -> None:
        """Public hook for tests and scripted demos (bypasses lifecycle checks)."""
        self._handle_snapshot(snapshot, force=True)


class ContextCoordinator:
    """Wires facts -> interpretation -> `context_changed` (single direction)."""

    def __init__(self, bus: EventBus, engine: ContextEngine, interpreter, clock: Callable[[], float] = time.time) -> None:
        self.bus = bus
        self.engine = engine
        self.interpreter = interpreter
        self.clock = clock
        self.current = None
        self._unsubscribers = [
            bus.subscribe(
                [
                    ev.Names.ACTIVE_WINDOW_CHANGED,
                    ev.Names.WINDOW_TITLE_CHANGED,
                    ev.Names.APPLICATION_OPENED,
                    ev.Names.APPLICATION_CLOSED,
                ],
                self._reinterpret,
            ),
            bus.subscribe(ev.Names.MONITORING_STATE_CHANGED, self._on_monitoring),
        ]

    def _on_monitoring(self, event: Event) -> None:
        if event.payload.get("enabled"):
            self._reinterpret(event)

    def _reinterpret(self, _event: Event | None = None) -> None:
        state = self.engine.state()
        context = self.interpreter.interpret(state)
        previous = self.current
        if previous is None or previous.key() != context.key():
            if previous is not None:
                context.since = self.clock()
            self.current = context
            self.bus.publish(ev.Names.CONTEXT_CHANGED, {"context": context.to_dict()}, source="interpreter")
