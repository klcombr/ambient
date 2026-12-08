"""Proactive Engine: decides *when* Ambient may speak, and refuses to nag.

Pipeline:
    context_changed -> debounce -> gates -> intelligence.decide -> dedupe/cooldown
                    -> suggestion_created

The LLM/provider is never called from here: decisions are local and cheap, which
keeps idle CPU near zero on low-power machines.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from collections import deque
from typing import Any, Callable

from .. import events as ev
from ..config import ProactiveConfig
from ..context.engine import WindowState
from ..events import Event, EventBus
from ..models import ActivityContext, Decision, Suggestion
from ..intelligence.engine import IntelligenceEngine

log = logging.getLogger("ambient.proactive")


class ProactiveEngine:
    def __init__(
        self,
        bus: EventBus,
        config: ProactiveConfig,
        intelligence: IntelligenceEngine,
        context_provider: Callable[[], ActivityContext | None],
        state_provider: Callable[[], WindowState | None],
        action_for: Callable[[Suggestion], Any] | None = None,
        clock: Callable[[], float] = time.time,
        feedback_provider: Callable[[str], tuple[int, int]] | None = None,
        feedback_recorder: Callable[[str, bool], Any] | None = None,
        scorer: Any | None = None,
        min_priority: float = 0.35,
    ) -> None:
        self.bus = bus
        self.config = config
        self.intelligence = intelligence
        self.context_provider = context_provider
        self.state_provider = state_provider
        self.action_for = action_for
        self.clock = clock
        self.feedback_provider = feedback_provider
        self.feedback_recorder = feedback_recorder
        self.scorer = scorer
        self.min_priority = min_priority

        self.suggestions: deque[Suggestion] = deque(maxlen=100)
        self.decisions: deque[dict[str, Any]] = deque(maxlen=60)
        self.silent = config.silent
        self.enabled = config.enabled
        self._last_suggestion_at = 0.0
        self._timestamps: deque[float] = deque(maxlen=200)
        self._recent_keys: dict[str, float] = {}
        self._timer: threading.Timer | None = None
        self._lock = threading.RLock()
        self._paused = False
        self._suppressed = {
            "cooldown": 0, "budget": 0, "dedupe": 0, "gate": 0,
            "feedback": 0, "idle": 0, "priority": 0,
        }

        bus.subscribe(ev.Names.CONTEXT_CHANGED, self._on_context_changed)

    # -- react ------------------------------------------------------------
    def _on_context_changed(self, _event: Event) -> None:
        if not self.enabled or self.silent:
            return
        self._schedule()

    def _schedule(self) -> None:
        """Debounce: wait for the user to settle before evaluating."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.config.debounce_seconds, self._fire)
            self._timer.daemon = True
            self._timer.start()

    def _fire(self) -> None:
        try:
            self.evaluate_now()
        except Exception:  # noqa: BLE001 - proactive must never crash the daemon
            log.exception("proactive evaluation failed")

    # -- gates ------------------------------------------------------------
    def _in_quiet_hours(self, timestamp: float) -> bool:
        if not self.config.quiet_hours:
            return False
        hour = dt.datetime.fromtimestamp(timestamp).hour
        start, end = self.config.quiet_hours[0], self.config.quiet_hours[-1]
        return start <= hour < end if start <= end else (hour >= start or hour < end)

    def _hourly_count(self, timestamp: float) -> int:
        cutoff = timestamp - 3600
        return sum(1 for ts in self._timestamps if ts >= cutoff)

    def _pending_count(self) -> int:
        return sum(1 for s in self.suggestions if not s.dismissed and (s.expires_at or 0) > self.clock())

    def evaluate_now(
        self,
        context: ActivityContext | None = None,
        state: WindowState | None = None,
        force: bool = False,
    ) -> Suggestion | None:
        """Run one evaluation. `force` bypasses proactive gates (manual analyse)."""
        now = self.clock()
        context = context or self.context_provider()
        state = state or self.state_provider()

        if not force:
            if self._paused:
                self._suppressed["idle"] += 1
                return None
            if not self.enabled or self.silent:
                self._suppressed["gate"] += 1
                return None
            if self._in_quiet_hours(now):
                self._suppressed["gate"] += 1
                return None
            if self._hourly_count(now) >= self.config.max_suggestions_per_hour:
                self._suppressed["budget"] += 1
                return None
            if self._pending_count() >= self.config.max_pending:
                self._suppressed["gate"] += 1
                return None
            if self._last_suggestion_at and now - self._last_suggestion_at < self.config.cooldown_seconds:
                self._suppressed["cooldown"] += 1
                return None
            if context is None or context.confidence < self.config.min_confidence:
                self._suppressed["gate"] += 1
                return None

        decision: Decision = self.intelligence.decide(
            context,
            state,
            recent_events=self.bus.recent(40),
        )
        self.bus.publish(
            ev.Names.DECISION_MADE,
            {"decision": decision.to_dict(), "forced": force},
            source="proactive",
        )
        self.decisions.append(decision.to_dict())

        if decision.kind != "SUGGEST" or decision.suggestion is None:
            return None

        suggestion = decision.suggestion
        with self._lock:
            last_seen = self._recent_keys.get(suggestion.key)
            if last_seen is not None and now - last_seen < max(self.config.cooldown_seconds, 1800):
                self._suppressed["dedupe"] += 1
                return None
            if not force and self.feedback_provider is not None:
                accepted, rejected = self.feedback_provider(suggestion.key)
                if rejected >= 2 and rejected > accepted:
                    # The user already said no twice; stop proposing this.
                    self._suppressed["feedback"] += 1
                    return None
            if self.scorer is not None:
                detail = self.scorer.score(suggestion)
                suggestion.payload["priority"] = detail
                if not force and detail.get("score", 0.0) < self.min_priority:
                    self._suppressed["priority"] += 1
                    return None
            self._recent_keys[suggestion.key] = now

        actionable = suggestion.key.startswith(("docs_capture", "workspace:", "predict:", "semantic:"))
        if self.action_for is not None and actionable:
            action = self.action_for(suggestion)
            if action is not None:
                suggestion.action = action

        with self._lock:
            self.suggestions.append(suggestion)
            self._last_suggestion_at = now
            self._timestamps.append(now)
        self.bus.publish(ev.Names.SUGGESTION_CREATED, {"suggestion": suggestion.to_dict()}, source="proactive")
        log.info("suggestion: %s", suggestion.title)
        return suggestion

    # -- control ----------------------------------------------------------
    def dismiss(self, suggestion_id: str) -> bool:
        with self._lock:
            for suggestion in self.suggestions:
                if suggestion.id == suggestion_id:
                    suggestion.dismissed = True
                    if self.feedback_recorder is not None:
                        self.feedback_recorder(suggestion.key, False)
                    self.bus.publish(
                        ev.Names.SUGGESTION_DISMISSED,
                        {"suggestion": suggestion.to_dict()},
                        source="proactive",
                    )
                    return True
        return False

    def set_silent(self, silent: bool) -> None:
        self.silent = silent
        if silent:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
        self.bus.publish(ev.Names.MONITORING_STATE_CHANGED, {"silent": silent}, source="proactive")

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.bus.publish(ev.Names.MONITORING_STATE_CHANGED, {"proactive": enabled}, source="proactive")

    def shutdown(self) -> None:
        """Stop the debounce timer before the stores behind it are closed."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def set_paused(self, paused: bool, reason: str = "idle") -> None:
        """Do not speak to an empty chair."""
        self._paused = paused
        if paused:
            with self._lock:
                if self._timer is not None:
                    self._timer.cancel()
        log.info("proactive %s (%s)", "paused" if paused else "resumed", reason)

    def active_suggestions(self) -> list[dict[str, Any]]:
        now = self.clock()
        return [
            s.to_dict()
            for s in reversed(self.suggestions)
            if not s.dismissed and (s.expires_at is None or s.expires_at > now)
        ]

    def all_suggestions(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in reversed(self.suggestions)]

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "silent": self.silent,
            "created_total": len(self.suggestions),
            "suggestions_last_hour": self._hourly_count(self.clock()),
            "suppressed": dict(self._suppressed),
            "paused": self._paused,
            "last_suggestion_at": self._last_suggestion_at,
        }
