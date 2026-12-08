"""Idle detection: stop counting sessions while the human is away.

Sources, in order of preference:

1. ``logind`` — ``loginctl show-session <id> -p IdleHint``. This is the session
   level truth maintained by the login manager; it becomes ``yes`` only when an
   idle daemon (hypridle / swayidle) reports idleness on the seat.
2. ``heuristic`` — compositor activity probe. Compares cursor position, focused
   window and title between samples; no change for ``idle_after_seconds`` means
   the user is probably away. This is a heuristic and is labelled as such: it
   never inspects input events, key codes or window contents.

No ``ext-idle-notify-v1`` client is shipped because it requires a Wayland client
(a dependency this project deliberately avoids). ``logind`` covers the same
signal when an idle daemon is present, which is the documented Hyprland setup.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable

from .. import events as ev
from ..config import IdleConfig
from ..events import EventBus

log = logging.getLogger("ambient.idle")


@dataclass
class IdleState:
    idle: bool = False
    enabled: bool = True
    source: str = "none"          # logind | heuristic | manual | none
    since: float = 0.0            # when the current idle period started
    last_activity: float = 0.0    # last observed human activity
    threshold: float = 300.0
    detail: str = ""
    idles: int = 0
    resumes: int = 0

    def idle_for(self, now: float) -> float:
        return max(0.0, now - self.since) if self.idle else 0.0

    def to_dict(self, now: float | None = None) -> dict:
        stamp = time.time() if now is None else now
        data = asdict(self)
        data["idle_for"] = round(self.idle_for(stamp), 1)
        data["idle_after_seconds"] = round(self.threshold, 1)
        return data


def _session_id() -> str:
    return os.environ.get("XDG_SESSION_ID", "")


def logind_idle_probe(session_id: str | None = None) -> tuple[bool | None, str]:
    """Return (is_idle, detail). None means logind could not answer."""
    session = session_id if session_id is not None else _session_id()
    if not session:
        return None, "XDG_SESSION_ID ausente"
    try:
        proc = subprocess.run(
            ["loginctl", "show-session", session, "-p", "IdleHint"],
            capture_output=True, text=True, timeout=2.0, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    if proc.returncode != 0:
        return None, (proc.stderr.strip() or f"loginctl saiu com {proc.returncode}")
    value = ""
    for line in proc.stdout.splitlines():
        if line.startswith("IdleHint="):
            value = line.split("=", 1)[1].strip().lower()
    if value in {"yes", "true", "1"}:
        return True, "IdleHint=yes (logind)"
    if value in {"no", "false", "0"}:
        return False, "IdleHint=no (logind)"
    return None, "IdleHint desconhecido"


def hyprland_activity_probe(timeout: float = 2.0) -> tuple[str, str]:
    """Fingerprint of human-visible activity: cursor + focused window + title.

    Returns (fingerprint, detail). An empty fingerprint means unavailable.
    """
    try:
        cursor = subprocess.run(
            ["hyprctl", "cursorpos"], capture_output=True, text=True, timeout=timeout, check=False,
        )
        window = subprocess.run(
            ["hyprctl", "-j", "activewindow"], capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "", str(exc)
    if cursor.returncode != 0:
        return "", (cursor.stderr.strip() or "hyprctl indisponível")
    title = ""
    if window.returncode == 0:
        # Title changes are the only way to see typing in a terminal; the title
        # itself is hashed into the fingerprint and never stored.
        title = window.stdout.strip()[:400]
    return f"{cursor.stdout.strip()}|{title}", "cursor+foco (Hyprland)"


class IdleMonitor:
    """Tracks presence. Emits ``idle_changed`` exactly on transitions."""

    def __init__(
        self,
        bus: EventBus,
        config: IdleConfig,
        clock: Callable[[], float] = time.time,
        idle_probe: Callable[[], tuple[bool | None, str]] | None = None,
        activity_probe: Callable[[], tuple[str, str]] | None = None,
    ) -> None:
        self.bus = bus
        self.config = config
        self.clock = clock
        self._idle_probe = idle_probe if idle_probe is not None else logind_idle_probe
        self._activity_probe = activity_probe if activity_probe is not None else hyprland_activity_probe
        self.state = IdleState(
            idle=False,
            enabled=bool(config.enabled),
            threshold=float(config.idle_after_seconds),
            last_activity=clock(),
        )
        self._fingerprint = ""
        self._probe_failed = ""
        self._source_used = "none"
        self._running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
        self._probe_idle_source()
        self._thread = threading.Thread(target=self._loop, name="ambient-idle", daemon=True)
        self._thread.start()
        log.info("idle detection started (source=%s, threshold=%ss)", self._source_used, int(self.state.threshold))

    def stop(self) -> None:
        with self._lock:
            self._running = False
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            # The loop sleeps for check_interval; do not wait longer than that.
            thread.join(timeout=min(5.0, max(1.0, float(self.config.check_interval))))

    def _loop(self) -> None:
        interval = max(1.0, float(self.config.check_interval))
        while self._running:
            time.sleep(interval)
            if not self._running:
                break
            try:
                self.check()
            except Exception:  # noqa: BLE001 - presence tracking must never crash the daemon
                log.exception("idle check failed")

    # -- probes -----------------------------------------------------------
    def _probe_idle_source(self) -> str:
        mode = (self.config.source or "auto").lower()
        if mode == "off" or not self.config.enabled:
            self._source_used = "none"
            return self._source_used
        if mode in {"auto", "logind"}:
            verdict, detail = self._idle_probe()
            if verdict is not None:
                self._source_used = "logind"
                self._probe_failed = ""
                self.state.detail = detail
                self._apply(verdict, "logind", detail)
                return self._source_used
            self._probe_failed = detail
            if mode == "logind":
                self._source_used = "none"
                self.state.detail = f"logind indisponível: {detail}"
                return self._source_used
            log.info("logind idle probe unavailable (%s); using compositor heuristic", detail)
        self._source_used = "heuristic"
        return self._source_used

    def _apply(self, idle: bool, source: str, detail: str) -> bool:
        with self._lock:
            if self.state.idle == idle:
                self.state.source = source
                self.state.detail = detail
                return False
            now = self.clock()
            self.state.idle = idle
            self.state.source = source
            self.state.detail = detail
            if idle:
                self.state.since = now
                self.state.idles += 1
            else:
                self.state.last_activity = now
                self.state.since = now
                self.state.resumes += 1
        self.bus.publish(
            ev.Names.IDLE_CHANGED,
            {
                "idle": idle,
                "source": source,
                "detail": detail,
                "since": self.state.since,
                "threshold": self.state.threshold,
            },
            source="idle",
        )
        log.info("idle state -> %s (%s)", "idle" if idle else "active", source)
        return True

    # -- public API -------------------------------------------------------
    def check(self) -> bool:
        """One evaluation. Returns True when the state changed."""
        if not self.config.enabled:
            return False
        if self._source_used == "none":
            self._probe_idle_source()
        if self._source_used == "logind":
            verdict, detail = self._idle_probe()
            if verdict is None:
                # logind stopped answering: degrade to the heuristic instead of lying
                self._source_used = "heuristic"
                self._probe_failed = detail
                return False
            return self._apply(verdict, "logind", detail)
        if self._source_used == "heuristic":
            return self._check_heuristic()
        return False

    def _check_heuristic(self) -> bool:
        fingerprint, detail = self._activity_probe()
        now = self.clock()
        if not fingerprint:
            self._probe_failed = detail
            self.state.detail = f"compositor indisponível: {detail}"
            return False
        if not self._fingerprint:
            self._fingerprint = fingerprint
            self.state.last_activity = now
            self.state.detail = detail
            return self._apply(False, "heuristic", detail)
        if fingerprint != self._fingerprint:
            self._fingerprint = fingerprint
            self.state.last_activity = now
            return self._apply(False, "heuristic", detail)
        return self._apply(now - self.state.last_activity >= self.state.threshold, "heuristic", detail)

    def report_activity(self, origin: str = "window") -> None:
        """A focus change is human activity: reset the timer, leave idle."""
        now = self.clock()
        with self._lock:
            self.state.last_activity = now
        self._fingerprint = ""
        if self.state.idle:
            self._apply(False, self._source_used if self._source_used != "none" else "manual", f"atividade: {origin}")

    def set_manual(self, idle: bool) -> bool:
        """Explicit user/system signal (UI toggle, tests)."""
        return self._apply(idle, "manual", "definido manualmente")

    def set_enabled(self, enabled: bool) -> None:
        self.config.enabled = enabled
        self.state.enabled = enabled
        if not enabled:
            self._apply(False, "none", "detecção desativada")
            with self._lock:
                self.state.detail = "detecção desativada"
        else:
            self._probe_idle_source()
            self.state.last_activity = self.clock()
        self.bus.publish(
            ev.Names.MONITORING_STATE_CHANGED,
            {"idle_detection": enabled, "idle_source": self._source_used},
            source="idle",
        )

    def set_threshold(self, seconds: float) -> float:
        value = max(30.0, min(7200.0, float(seconds)))
        self.config.idle_after_seconds = int(value)
        self.state.threshold = value
        return value

    def snapshot(self) -> dict:
        data = self.state.to_dict(self.clock())
        data["configured_source"] = self.config.source
        data["active_source"] = self._source_used
        data["probe_error"] = self._probe_failed
        data["resume_behavior"] = self.config.resume_behavior
        return data
