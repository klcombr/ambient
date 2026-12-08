"""Independent context providers.

Each source answers one question and can be disabled on its own. Sources never
talk to each other; the interpreter combines their facts. None of them reads
window contents, keystrokes, screenshots or private documents implicitly.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from ...models import ActivityContext
from ...context.engine import WindowState
from ..models import Fact


@dataclass
class SourceInput:
    """Everything a source may look at."""

    context: ActivityContext | None
    state: WindowState
    shared: list[dict[str, Any]] = field(default_factory=list)
    clock: Callable[[], float] = time.time


class ContextSource:
    name = "base"
    description = ""
    privacy = ""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled

    def available(self) -> tuple[bool, str]:
        return True, "disponível"

    def collect(self, data: SourceInput) -> list[Fact]:  # pragma: no cover - interface
        raise NotImplementedError

    def stats(self) -> dict[str, Any]:
        return {"name": self.name, "enabled": self.enabled, "description": self.description, "privacy": self.privacy}


class SourceRegistry:
    """Ordered, independently toggleable set of sources."""

    def __init__(self, sources: Iterable[ContextSource] = ()) -> None:
        self._sources: dict[str, ContextSource] = {source.name: source for source in sources}

    def add(self, source: ContextSource) -> None:
        self._sources[source.name] = source

    def get(self, name: str) -> ContextSource | None:
        return self._sources.get(name)

    def enabled_sources(self) -> list[ContextSource]:
        return [source for source in self._sources.values() if source.enabled]

    def set_enabled(self, name: str, enabled: bool) -> bool:
        source = self._sources.get(name)
        if source is None:
            return False
        if enabled:
            ok, detail = source.available()
            if not ok:
                source.enabled = False
                source.last_error = detail  # type: ignore[attr-defined]
                return False
        source.enabled = enabled
        return True

    def collect(self, data: SourceInput) -> list[Fact]:
        facts: list[Fact] = []
        for source in self.enabled_sources():
            try:
                facts.extend(source.collect(data))
            except Exception:  # noqa: BLE001 - one broken source must not blank the context
                import logging

                logging.getLogger("ambient.semantic").exception("source %s failed", source.name)
        return facts

    def describe(self) -> list[dict[str, Any]]:
        out = []
        for source in self._sources.values():
            stats = source.stats()
            ok, detail = source.available()
            stats["available"] = ok
            stats["availability"] = detail
            stats["active"] = bool(source.enabled and ok)
            out.append(stats)
        return out
