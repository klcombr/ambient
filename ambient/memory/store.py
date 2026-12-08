"""SQLite-backed memory store (stdlib only).

Design notes
------------
* Observations and inferences live in the same table but are separated by
  `kind`, so the UI and the intelligence layer can weigh facts vs. guesses.
* Dedupe uses a stable fingerprint over (kind, category, key, value).
* Merging by `key` is used for aggregates (daily app usage, recurring context).
* TTL is stored per row and enforced on read/write; nothing is silently kept.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterable

from ..models import MemoryRecord

log = logging.getLogger("ambient.memory")

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    category    TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    confidence  REAL NOT NULL DEFAULT 1.0,
    source      TEXT NOT NULL DEFAULT 'ambient',
    tags        TEXT NOT NULL DEFAULT '[]',
    ttl_seconds INTEGER,
    fingerprint TEXT NOT NULL UNIQUE,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    hits        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_mem_kind ON memories(kind);
CREATE INDEX IF NOT EXISTS idx_mem_category ON memories(category);
CREATE INDEX IF NOT EXISTS idx_mem_key ON memories(key);
CREATE INDEX IF NOT EXISTS idx_mem_updated ON memories(updated_at DESC);
"""


def fingerprint(kind: str, category: str, key: str, value: str) -> str:
    normalized = "|".join([kind, category, key, " ".join(value.split())[:400]])
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


def _row_to_record(row: sqlite3.Row) -> MemoryRecord:
    try:
        tags = json.loads(row["tags"])
    except (TypeError, ValueError):
        tags = []
    return MemoryRecord(
        id=row["id"],
        kind=row["kind"],
        category=row["category"],
        key=row["key"],
        value=row["value"],
        confidence=row["confidence"],
        source=row["source"],
        tags=tags if isinstance(tags, list) else [],
        ttl_seconds=row["ttl_seconds"],
        fingerprint=row["fingerprint"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        hits=row["hits"],
    )


class MemoryStore:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass
        self._conn.commit()

    # -- writes -----------------------------------------------------------
    def upsert(self, record: MemoryRecord) -> tuple[MemoryRecord, bool]:
        """Insert, or bump an existing row with the same fingerprint.

        Returns (record, created).
        """
        fp = record.fingerprint or fingerprint(record.kind, record.category, record.key, record.value)
        now = self.clock()
        with self._lock:
            existing = self._conn.execute("SELECT * FROM memories WHERE fingerprint = ?", (fp,)).fetchone()
            if existing:
                confidence = max(float(existing["confidence"]), float(record.confidence))
                ttl = record.ttl_seconds if record.ttl_seconds is not None else existing["ttl_seconds"]
                self._conn.execute(
                    "UPDATE memories SET updated_at=?, hits=hits+1, confidence=?, ttl_seconds=?, source=? WHERE id=?",
                    (now, confidence, ttl, record.source, existing["id"]),
                )
                self._conn.commit()
                return replace(_row_to_record(self._conn.execute("SELECT * FROM memories WHERE id=?", (existing["id"],)).fetchone())), False

            cursor = self._conn.execute(
                """INSERT INTO memories
                   (kind, category, key, value, confidence, source, tags, ttl_seconds,
                    fingerprint, created_at, updated_at, hits)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,0)""",
                (
                    record.kind, record.category, record.key, record.value,
                    float(record.confidence), record.source, json.dumps(record.tags),
                    record.ttl_seconds, fp, record.created_at if record.created_at > 0 else now, now,
                ),
            )
            self._conn.commit()
            stored = self.get(int(cursor.lastrowid))
            assert stored is not None
            return stored, True

    def merge_aggregate(
        self,
        kind: str,
        category: str,
        key: str,
        numeric_field: str,
        delta: float,
        defaults: dict[str, Any] | None = None,
        ttl_seconds: int | None = None,
        source: str = "ambient",
        tags: Iterable[str] = (),
    ) -> MemoryRecord:
        """Add `delta` to a JSON numeric field of the row identified by key."""
        now = self.clock()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE kind=? AND key=? ORDER BY updated_at DESC LIMIT 1",
                (kind, key),
            ).fetchone()
            if row is None:
                payload: dict[str, Any] = dict(defaults or {})
                payload[numeric_field] = round(float(delta), 2)
                record = MemoryRecord(
                    kind=kind,  # type: ignore[arg-type]
                    category=category,
                    key=key,
                    value=json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    confidence=1.0,
                    source=source,
                    tags=list(tags),
                    ttl_seconds=ttl_seconds,
                )
                stored, _ = self.upsert(record)
                return stored
            try:
                payload = json.loads(row["value"])
                if not isinstance(payload, dict):
                    payload = {}
            except (TypeError, ValueError):
                payload = {}
            payload[numeric_field] = round(float(payload.get(numeric_field, 0)) + float(delta), 2)
            for name, value in (defaults or {}).items():
                payload.setdefault(name, value)
            self._conn.execute(
                "UPDATE memories SET value=?, updated_at=?, hits=hits+1 WHERE id=?",
                (json.dumps(payload, ensure_ascii=False, sort_keys=True), now, row["id"]),
            )
            self._conn.commit()
            stored = self.get(int(row["id"]))
            assert stored is not None
            return stored

    def update(self, memory_id: int, **changes: Any) -> MemoryRecord | None:
        allowed = {"value", "confidence", "tags", "ttl_seconds", "category", "key", "kind"}
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if row is None:
                return None
            merged = {key: value for key, value in changes.items() if key in allowed}
            if "tags" in merged and isinstance(merged["tags"], list):
                merged["tags"] = json.dumps(merged["tags"])
            if not merged:
                return _row_to_record(row)
            merged["updated_at"] = self.clock()
            columns = ", ".join(f"{name}=?" for name in merged)
            self._conn.execute(f"UPDATE memories SET {columns} WHERE id=?", (*merged.values(), memory_id))
            # keep fingerprint consistent with content
            fresh = self._conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if fresh is None:
                self._conn.commit()
                return None
            new_fp = fingerprint(fresh["kind"], fresh["category"], fresh["key"], fresh["value"])
            duplicate = self._conn.execute(
                "SELECT id FROM memories WHERE fingerprint=? AND id<>?", (new_fp, memory_id)
            ).fetchone()
            if duplicate is None:
                self._conn.execute("UPDATE memories SET fingerprint=? WHERE id=?", (new_fp, memory_id))
            self._conn.commit()
            return self.get(memory_id)

    def delete(self, memory_id: int) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM memories WHERE id=?", (memory_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def clear(self, kind: str | None = None, category: str | None = None) -> int:
        clauses, params = [], []
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if category:
            clauses.append("category=?")
            params.append(category)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            cursor = self._conn.execute(f"DELETE FROM memories {where}", tuple(params))
            self._conn.commit()
            return cursor.rowcount

    def purge_expired(self) -> int:
        now = self.clock()
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM memories WHERE ttl_seconds IS NOT NULL AND created_at + ttl_seconds < ?",
                (now,),
            )
            self._conn.commit()
            return cursor.rowcount

    # -- reads ------------------------------------------------------------
    def get(self, memory_id: int) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
        return _row_to_record(row) if row else None

    def search(
        self,
        query: str = "",
        kind: str | None = None,
        category: str | None = None,
        limit: int = 25,
        include_expired: bool = False,
        touch: bool = False,
    ) -> list[MemoryRecord]:
        clauses, params = [], []
        if query:
            like = f"%{query.strip()}%"
            clauses.append("(key LIKE ? OR value LIKE ? OR category LIKE ? OR tags LIKE ?)")
            params.extend([like] * 4)
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if category:
            clauses.append("category=?")
            params.append(category)
        if not include_expired:
            clauses.append("(ttl_seconds IS NULL OR created_at + ttl_seconds >= ?)")
            params.append(self.clock())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memories {where} ORDER BY hits DESC, updated_at DESC LIMIT ?",
                (*params, max(1, int(limit))),
            ).fetchall()
            if touch and rows:
                ids = [row["id"] for row in rows]
                self._conn.executemany("UPDATE memories SET hits=hits+1 WHERE id=?", [(i,) for i in ids])
                self._conn.commit()
                rows = self._conn.execute(
                    f"SELECT * FROM memories WHERE id IN ({','.join('?' * len(ids))}) "
                    "ORDER BY hits DESC, updated_at DESC",
                    tuple(ids),
                ).fetchall()
        return [_row_to_record(row) for row in rows]

    def trim_oldest(self, overflow: int) -> int:
        """Drop the oldest `overflow` rows (retention policy owned by the engine)."""
        if overflow <= 0:
            return 0
        with self._lock:
            removed = self._conn.execute(
                "DELETE FROM memories WHERE id IN "
                "(SELECT id FROM memories ORDER BY updated_at ASC LIMIT ?)",
                (int(overflow),),
            ).rowcount
            self._conn.commit()
        return removed

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
            by_kind = {
                row["kind"]: row["n"]
                for row in self._conn.execute("SELECT kind, COUNT(*) AS n FROM memories GROUP BY kind")
            }
            expired = self._conn.execute(
                "SELECT COUNT(*) AS n FROM memories WHERE ttl_seconds IS NOT NULL AND created_at + ttl_seconds < ?",
                (self.clock(),),
            ).fetchone()["n"]
        return {"total": total, "by_kind": by_kind, "expired_pending": expired, "path": str(self.path)}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
