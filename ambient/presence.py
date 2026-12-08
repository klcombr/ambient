"""Ambient Presence: discreet, replace-in-place notifications.

Suggestions appear as one low-urgency notification that replaces the previous
one, never a stack. Rate limited independently of the proactive engine, and off
by default so the user opts in.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from . import events as ev
from .config import PresenceConfig
from .events import Event, EventBus
from .integrations import desktop

log = logging.getLogger("ambient.presence")


class PresenceNotifier:
    def __init__(
        self,
        bus: EventBus,
        config: PresenceConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.bus = bus
        self.config = config
        self.clock = clock
        self.enabled = config.enabled
        self._last_sent = 0.0
        self._sent = 0
        self._last_error = ""
        bus.subscribe(ev.Names.SUGGESTION_CREATED, self._on_suggestion)

    def _on_suggestion(self, event: Event) -> None:
        if not self.enabled:
            return
        now = self.clock()
        if now - self._last_sent < self.config.min_interval_seconds:
            return
        suggestion = event.payload.get("suggestion") or {}
        title = str(suggestion.get("title") or "Ambient")[:80]
        body = str(suggestion.get("body") or "")[:200]
        result = desktop.run(
            [
                "notify-send",
                "-a", "Ambient",
                "-u", self.config.urgency if self.config.urgency in {"low", "normal", "critical"} else "low",
                "-h", "string:x-canonical-private-synchronous:ambient",
                "-t", "6000",
                f"Ambient · {title}",
                body,
            ],
            timeout=4.0,
        )
        if result.ok:
            self._last_sent = now
            self._sent += 1
        else:
            self._last_error = result.stderr or "notify-send indisponível"
            log.debug("presence notification failed: %s", self._last_error)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.config.enabled = enabled

    def stats(self) -> dict:
        return {
            "enabled": self.enabled,
            "sent": self._sent,
            "last_sent_at": self._last_sent,
            "error": self._last_error,
        }
