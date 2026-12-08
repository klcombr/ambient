"""Persistence for learning: focus samples, suggestion feedback, workspaces.

Lives in the same SQLite file as memories but in separate tables, so the memory
engine stays untouched. Only app classes, inferred categories and timestamps are
stored — never window titles or document contents.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS focus_samples (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    day       TEXT NOT NULL,
    hour      INTEGER NOT NULL,
    weekday   INTEGER NOT NULL,
    app       TEXT NOT NULL,
    category  TEXT NOT NULL,
    prev_app  TEXT
);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON focus_samples(ts);
CREATE INDEX IF NOT EXISTS idx_samples_app ON focus_samples(app);

CREATE TABLE IF NOT EXISTS suggestion_feedback (
    key       TEXT PRIMARY KEY,
    accepted  INTEGER NOT NULL DEFAULT 0,
    rejected  INTEGER NOT NULL DEFAULT 0,
    last_at   REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS workspaces (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    category   TEXT NOT NULL,
    apps       TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    uses       INTEGER NOT NULL DEFAULT 0
);
"""


@dataclass
class Workspace:
    id: int
    name: str
    category: str
    apps: list[str]
    created_at: float
    updated_at: float
    uses: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "apps": self.apps,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "uses": self.uses,
        }


class PatternStore:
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

    # -- samples ----------------------------------------------------------
    def add_sample(self, ts: float, app: str, category: str, prev_app: str | None) -> None:
        stamp = time.localtime(ts)
        with self._lock:
            self._conn.execute(
                "INSERT INTO focus_samples (ts, day, hour, weekday, app, category, prev_app) VALUES (?,?,?,?,?,?,?)",
                (ts, time.strftime("%Y-%m-%d", stamp), stamp.tm_hour, stamp.tm_wday, app, category, prev_app),
            )
            self._conn.commit()

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) AS n FROM focus_samples").fetchone()["n"])

    def prune(self, retention_days: int, max_samples: int) -> int:
        cutoff = self.clock() - retention_days * 86400
        removed = 0
        with self._lock:
            removed += self._conn.execute("DELETE FROM focus_samples WHERE ts < ?", (cutoff,)).rowcount
            total = int(self._conn.execute("SELECT COUNT(*) AS n FROM focus_samples").fetchone()["n"])
            if total > max_samples:
                removed += self._conn.execute(
                    "DELETE FROM focus_samples WHERE id IN "
                    "(SELECT id FROM focus_samples ORDER BY ts ASC LIMIT ?)",
                    (total - max_samples,),
                ).rowcount
            self._conn.commit()
        return removed

    def pair_counts(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT prev_app AS src, app AS dst, COUNT(*) AS n, COUNT(DISTINCT day) AS days "
                "FROM focus_samples WHERE prev_app IS NOT NULL AND prev_app <> app "
                "GROUP BY prev_app, app"
            ).fetchall()

    def pair_hours(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT prev_app AS src, app AS dst, hour, COUNT(*) AS n "
                "FROM focus_samples WHERE prev_app IS NOT NULL AND prev_app <> app "
                "GROUP BY prev_app, app, hour"
            ).fetchall()

    def app_hours(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT app, hour, COUNT(*) AS n, COUNT(DISTINCT day) AS days "
                "FROM focus_samples GROUP BY app, hour"
            ).fetchall()

    def app_totals(self) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT app, COUNT(*) AS n, COUNT(DISTINCT day) AS days FROM focus_samples GROUP BY app"
            ).fetchall()

    # -- feedback ---------------------------------------------------------
    def record_feedback(self, key: str, accepted: bool) -> dict[str, int]:
        now = self.clock()
        column = "accepted" if accepted else "rejected"
        with self._lock:
            self._conn.execute(
                "INSERT INTO suggestion_feedback (key, accepted, rejected, last_at) VALUES (?,?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET "
                f"{column} = {column} + 1, last_at = excluded.last_at",
                (key, 1 if accepted else 0, 0 if accepted else 1, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT accepted, rejected FROM suggestion_feedback WHERE key=?", (key,)
            ).fetchone()
        return {"accepted": int(row["accepted"]), "rejected": int(row["rejected"])}

    def feedback(self, key: str) -> tuple[int, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT accepted, rejected FROM suggestion_feedback WHERE key=?", (key,)
            ).fetchone()
        return (int(row["accepted"]), int(row["rejected"])) if row else (0, 0)

    def all_feedback(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT key, accepted, rejected, last_at FROM suggestion_feedback ORDER BY last_at DESC LIMIT 100"
            ).fetchall()
        return [dict(row) for row in rows]

    # -- workspaces -------------------------------------------------------
    def create_workspace(self, name: str, category: str, apps: list[str]) -> Workspace:
        now = self.clock()
        clean = sorted({app for app in apps if app})
        with self._lock:
            self._conn.execute(
                "INSERT INTO workspaces (name, category, apps, created_at, updated_at, uses) VALUES (?,?,?,?,?,0) "
                "ON CONFLICT(name) DO UPDATE SET category=excluded.category, apps=excluded.apps, "
                "updated_at=excluded.updated_at",
                (name, category, json.dumps(clean), now, now),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM workspaces WHERE name=?", (name,)).fetchone()
        return self._row_to_workspace(row)

    def workspaces(self) -> list[Workspace]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM workspaces ORDER BY updated_at DESC").fetchall()
        return [self._row_to_workspace(row) for row in rows]

    def workspace(self, workspace_id: int) -> Workspace | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
        return self._row_to_workspace(row) if row else None

    def workspace_by_name(self, name: str) -> Workspace | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM workspaces WHERE name=?", (name,)).fetchone()
        return self._row_to_workspace(row) if row else None

    def delete_workspace(self, workspace_id: int) -> bool:
        with self._lock:
            removed = self._conn.execute("DELETE FROM workspaces WHERE id=?", (workspace_id,)).rowcount
            self._conn.commit()
        return removed > 0

    def touch_workspace(self, workspace_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE workspaces SET uses = uses + 1, updated_at=? WHERE id=?", (self.clock(), workspace_id)
            )
            self._conn.commit()

    @staticmethod
    def _row_to_workspace(row: sqlite3.Row) -> Workspace:
        try:
            apps = json.loads(row["apps"])
        except (TypeError, ValueError):
            apps = []
        return Workspace(
            id=int(row["id"]),
            name=str(row["name"]),
            category=str(row["category"]),
            apps=[str(app) for app in apps] if isinstance(apps, list) else [],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            uses=int(row["uses"]),
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()
