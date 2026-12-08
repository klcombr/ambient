"""Memory Engine: the policy layer over the SQLite store.

Rules enforced here (not by callers):
  * window *titles* are never persisted; only app class, category, durations
    and inferred context labels.
  * observations and inferences are stored separately.
  * ephemeral rows get a TTL and are purged.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Any, Callable

from .. import events as ev
from ..config import MemoryConfig
from ..events import Event, EventBus
from ..models import ActivityContext, MemoryRecord
from .store import MemoryStore

log = logging.getLogger("ambient.memory")


class MemoryEngine:
    def __init__(
        self,
        store: MemoryStore,
        bus: EventBus,
        config: MemoryConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.bus = bus
        self.config = config
        self.clock = clock
        self._last_purge = 0.0
        bus.subscribe(ev.Names.OBSERVATION_RECORDED, self._on_observation)

    # -- event ingestion --------------------------------------------------
    def _on_observation(self, event: Event) -> None:
        """A finished focus session becomes a short-lived, retrievable fact."""
        if event.payload.get("kind") != "session":
            return
        session = event.payload.get("session") or {}
        seconds = float(session.get("duration") or 0)
        app = str(session.get("app_class") or "")
        if not app or seconds <= 0:
            return
        minutes = max(1, int(round(seconds / 60)))
        self.remember(
            kind="observation",
            category="session",
            key=f"last_session:{app}",
            value=f"última sessão de foco em {app} durou {minutes} min",
            confidence=1.0,
            source="context",
            tags=[app],
            ttl_seconds=int(self.config.ephemeral_ttl_hours * 3600),
        )
        self.maybe_purge()

    # -- public API -------------------------------------------------------
    def record_app_usage(self, app_class: str, seconds: float) -> MemoryRecord:
        day = dt.date.fromtimestamp(self.clock()).isoformat()
        record = self.store.merge_aggregate(
            kind="observation",
            category="app_usage",
            key=f"usage:{day}:{app_class}",
            numeric_field="seconds",
            delta=round(seconds, 1),
            defaults={"app": app_class, "day": day, "sessions": 1},
            ttl_seconds=60 * 60 * 24 * 60,   # 60 days
            source="context",
            tags=[app_class, "usage"],
        )
        return record

    def record_context(self, context: ActivityContext, seconds: float | None = None) -> MemoryRecord:
        day = dt.date.fromtimestamp(self.clock()).isoformat()
        delta = max(0.0, context.updated_at - context.since) if seconds is None else max(0.0, seconds)
        record = self.store.merge_aggregate(
            kind="context",
            category="activity",
            key=f"context:{day}:{context.category}",
            numeric_field="seconds",
            delta=round(delta, 1),
            defaults={
                "category": context.category,
                "label": context.label,
                "apps": context.apps,
                "count": 1,
                "confidence": context.confidence,
            },
            ttl_seconds=60 * 60 * 24 * 30,
            source="interpreter",
            tags=[context.category, "context"],
        )
        self.bus.publish(ev.Names.MEMORY_UPDATED, {"memory": record.to_dict(), "reason": "context"}, source="memory")
        return record

    def record_inference(self, context: ActivityContext) -> MemoryRecord | None:
        if not self.config.enable_inference_memory or context.confidence < 0.5:
            return None
        value = (
            f"{context.label} ({', '.join(context.apps[:3])})"
            if context.apps
            else context.label
        )
        record = MemoryRecord(
            kind="inference",
            category=context.category,
            key=f"inference:{context.category}",
            value=value,
            confidence=context.confidence,
            source="interpreter",
            tags=context.apps[:4],
            ttl_seconds=int(self.config.ephemeral_ttl_hours * 3600),
        )
        stored, created = self.store.upsert(record)
        name = ev.Names.MEMORY_CREATED if created else ev.Names.MEMORY_UPDATED
        self.bus.publish(name, {"memory": stored.to_dict()}, source="memory")
        return stored

    def remember(
        self,
        kind: str,
        category: str,
        key: str,
        value: str,
        confidence: float = 1.0,
        source: str = "user",
        tags: list[str] | None = None,
        ttl_seconds: int | None = None,
    ) -> MemoryRecord:
        stored, created = self.store.upsert(
            MemoryRecord(
                kind=kind,  # type: ignore[arg-type]
                category=category,
                key=key,
                value=value,
                confidence=confidence,
                source=source,
                tags=tags or [],
                ttl_seconds=ttl_seconds,
            )
        )
        self.bus.publish(
            ev.Names.MEMORY_CREATED if created else ev.Names.MEMORY_UPDATED,
            {"memory": stored.to_dict()},
            source="memory",
        )
        return stored

    def recall(self, query: str = "", limit: int = 20, kind: str | None = None) -> list[MemoryRecord]:
        return self.store.search(query=query, kind=kind, limit=limit)

    def relevant_for(self, context: ActivityContext, limit: int = 6) -> list[MemoryRecord]:
        seen: dict[int, MemoryRecord] = {}
        for record in self.store.search(query=context.category, limit=limit):
            if record.id:
                seen[record.id] = record
        for app in context.apps[:3]:
            for record in self.store.search(query=app, limit=limit):
                if record.id:
                    seen.setdefault(record.id, record)
        ordered = sorted(seen.values(), key=lambda r: (r.hits, r.updated_at), reverse=True)
        return ordered[:limit]

    def get(self, memory_id: int) -> MemoryRecord | None:
        return self.store.get(memory_id)

    def edit(self, memory_id: int, **changes: Any) -> MemoryRecord | None:
        updated = self.store.update(memory_id, **changes)
        if updated:
            self.bus.publish(ev.Names.MEMORY_UPDATED, {"memory": updated.to_dict()}, source="memory")
        return updated

    def forget(self, memory_id: int) -> bool:
        deleted = self.store.delete(memory_id)
        if deleted:
            self.bus.publish(ev.Names.MEMORY_DELETED, {"id": memory_id}, source="memory")
        return deleted

    def clear(self, kind: str | None = None) -> int:
        count = self.store.clear(kind=kind)
        self.bus.publish(ev.Names.MEMORY_DELETED, {"kind": kind or "all", "count": count}, source="memory")
        return count

    def maybe_purge(self) -> int:
        if self.clock() - self._last_purge < self.config.purge_interval_seconds:
            return 0
        self._last_purge = self.clock()
        removed = self.store.purge_expired()
        self._trim_observations()
        if removed:
            log.info("purged %d expired memories", removed)
        return removed

    def _trim_observations(self) -> None:
        total = self.store.stats().get("total", 0)
        if total > self.config.max_observations:
            removals = total - self.config.max_observations
            removed = self.store.trim_oldest(removals)
            if removed:
                log.info("trimmed %d old memories", removed)

    def stats(self) -> dict[str, Any]:
        return self.store.stats()

    def export(self) -> list[dict[str, Any]]:
        return [record.to_dict() for record in self.store.search(limit=1000)]

    def describe(self, record: MemoryRecord) -> str:
        try:
            payload = json.loads(record.value)
            if isinstance(payload, dict):
                return ", ".join(f"{k}={v}" for k, v in payload.items() if k != "day")
        except (TypeError, ValueError):
            pass
        return record.value
