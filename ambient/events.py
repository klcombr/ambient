"""Internal event system.

Modules communicate only through events published on a single process-local
bus, plus explicit constructor-injected interfaces. This keeps the dependency
graph acyclic: core modules never import each other's concrete classes.
"""

from __future__ import annotations

import itertools
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

log = logging.getLogger("ambient.events")

Counter = itertools.count(1)


class Names:
    """Canonical event names (string constants avoid typo-driven coupling)."""

    APPLICATION_OPENED = "application_opened"
    APPLICATION_CLOSED = "application_closed"
    ACTIVE_WINDOW_CHANGED = "active_window_changed"
    WINDOW_TITLE_CHANGED = "window_title_changed"
    WORKSPACE_CHANGED = "workspace_changed"
    CONTEXT_CHANGED = "context_changed"
    IDLE_CHANGED = "idle_changed"
    OBSERVATION_RECORDED = "observation_recorded"
    MEMORY_CREATED = "memory_created"
    MEMORY_UPDATED = "memory_updated"
    MEMORY_DELETED = "memory_deleted"
    DECISION_MADE = "decision_made"
    SUGGESTION_CREATED = "suggestion_created"
    SUGGESTION_DISMISSED = "suggestion_dismissed"
    QUESTION_ASKED = "question_asked"
    QUESTION_ANSWERED = "question_answered"
    QUESTION_DISMISSED = "question_dismissed"
    PREFERENCE_LEARNED = "preference_learned"
    ACTION_REQUESTED = "action_requested"
    ACTION_APPROVED = "action_approved"
    ACTION_REJECTED = "action_rejected"
    ACTION_COMPLETED = "action_completed"
    ACTION_FAILED = "action_failed"
    MONITORING_STATE_CHANGED = "monitoring_state_changed"
    SYSTEM_ERROR = "system_error"


@dataclass(frozen=True)
class Event:
    name: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = "ambient"
    ts: float = field(default_factory=time.time)
    id: int = field(default_factory=lambda: next(Counter))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "payload": self.payload,
            "source": self.source,
            "ts": self.ts,
        }


Handler = Callable[[Event], None]


class EventBus:
    """Synchronous, deterministic dispatcher.

    Synchronous by design: event volume is tiny (a handful per minute), and it
    makes tests and ordering trivial. Long work (LLM calls) must be pushed to a
    worker thread by the subscriber, never done inline.
    """

    MAX_DEPTH = 12

    def __init__(self, history_size: int = 300) -> None:
        self._handlers: dict[str, list[Handler]] = {}
        self._wildcard: list[Handler] = []
        self._history: deque[dict[str, Any]] = deque(maxlen=history_size)
        self._stack: list[str] = []
        self._error_count = 0

    # -- subscription -----------------------------------------------------
    def subscribe(self, names: str | Iterable[str], handler: Handler) -> Callable[[], None]:
        if isinstance(names, str):
            names = [names]
        targets = []
        for name in names:
            if name == "*":
                self._wildcard.append(handler)
                targets.append(self._wildcard)
            else:
                self._handlers.setdefault(name, []).append(handler)
                targets.append(self._handlers[name])

        def unsubscribe() -> None:
            for bucket in targets:
                if handler in bucket:
                    bucket.remove(handler)

        return unsubscribe

    def unsubscribe(self, names: str | Iterable[str], handler: Handler) -> None:
        if isinstance(names, str):
            names = [names]
        for name in names:
            bucket = self._wildcard if name == "*" else self._handlers.get(name, [])
            if handler in bucket:
                bucket.remove(handler)

    # -- publishing -------------------------------------------------------
    def publish(self, name: str | Event, payload: dict[str, Any] | None = None, source: str = "ambient") -> Event:
        event = name if isinstance(name, Event) else Event(name=name, payload=payload or {}, source=source)
        # Event chains are legitimate (window -> context -> decision -> suggestion),
        # but a cycle or runaway cascade is not.
        if event.name in self._stack:
            log.warning("cyclic publish ignored: %s (chain: %s)", event.name, " -> ".join(self._stack))
            return event
        if len(self._stack) >= self.MAX_DEPTH:
            log.warning("event cascade too deep at %s", event.name)
            return event

        self._history.append(event.to_dict())
        self._stack.append(event.name)
        try:
            for handler in list(self._handlers.get(event.name, ())) + list(self._wildcard):
                try:
                    handler(event)
                except Exception:  # noqa: BLE001 - one bad subscriber must not kill the bus
                    self._error_count += 1
                    log.exception("handler failed for event %s", event.name)
        finally:
            self._stack.pop()
        return event

    # -- observability ----------------------------------------------------
    def recent(self, limit: int = 50, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
        wanted = set(names) if names else None
        out = [e for e in self._history if wanted is None or e["name"] in wanted]
        return out[-limit:]

    @property
    def error_count(self) -> int:
        return self._error_count
