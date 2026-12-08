"""Context Graph: light explicit relations in SQLite (no vector database).

Nodes are ``kind:name`` pairs (project, app, technology, activity, memory);
edges carry a relation name and a weight. This is what lets Ambient connect
"projeto Ambient -> Python -> VS Code -> desenvolvimento" instead of treating
window events as isolated facts.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_nodes (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    name       TEXT NOT NULL,
    meta       TEXT NOT NULL DEFAULT '{}',
    weight     REAL NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_graph_kind ON graph_nodes(kind);

CREATE TABLE IF NOT EXISTS graph_edges (
    src        TEXT NOT NULL,
    dst        TEXT NOT NULL,
    relation   TEXT NOT NULL,
    weight     REAL NOT NULL DEFAULT 1,
    updated_at REAL NOT NULL,
    PRIMARY KEY (src, dst, relation)
);
CREATE INDEX IF NOT EXISTS idx_graph_src ON graph_edges(src);
CREATE INDEX IF NOT EXISTS idx_graph_dst ON graph_edges(dst);
"""

ALLOWED_KINDS = {"project", "app", "technology", "activity", "memory", "intent"}


def node_id(kind: str, name: str) -> str:
    return f"{kind}:{name.strip().lower()[:120]}"


class ContextGraph:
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
    def upsert_node(self, kind: str, name: str, meta: dict[str, Any] | None = None, weight: float = 1.0) -> str:
        clean_kind = kind if kind in ALLOWED_KINDS else "memory"
        clean_name = str(name).strip()
        if not clean_name:
            raise ValueError("nome do nó é obrigatório")
        ident = node_id(clean_kind, clean_name)
        now = self.clock()
        with self._lock:
            row = self._conn.execute("SELECT weight, meta FROM graph_nodes WHERE id=?", (ident,)).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO graph_nodes (id, kind, name, meta, weight, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (ident, clean_kind, clean_name[:120], json.dumps(meta or {}, ensure_ascii=False), weight, now, now),
                )
            else:
                merged = meta or {}
                if row["meta"]:
                    try:
                        previous = json.loads(row["meta"])
                        if isinstance(previous, dict):
                            merged = {**previous, **merged}
                    except (TypeError, ValueError):
                        pass
                self._conn.execute(
                    "UPDATE graph_nodes SET weight=weight+?, meta=?, updated_at=? WHERE id=?",
                    (weight, json.dumps(merged, ensure_ascii=False), now, ident),
                )
            self._conn.commit()
        return ident

    def link(self, src: tuple[str, str], dst: tuple[str, str], relation: str, weight: float = 1.0) -> None:
        src_id = self.upsert_node(*src)
        dst_id = self.upsert_node(*dst)
        if src_id == dst_id:
            return
        now = self.clock()
        with self._lock:
            self._conn.execute(
                "INSERT INTO graph_edges (src, dst, relation, weight, updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(src, dst, relation) DO UPDATE SET weight=weight+excluded.weight, "
                "updated_at=excluded.updated_at",
                (src_id, dst_id, str(relation)[:40], weight, now),
            )
            self._conn.commit()

    # -- reads ------------------------------------------------------------
    def node(self, kind: str, name: str) -> dict[str, Any] | None:
        ident = node_id(kind, name)
        with self._lock:
            row = self._conn.execute("SELECT * FROM graph_nodes WHERE id=?", (ident,)).fetchone()
        return self._row_node(row) if row else None

    def last_seen(self, kind: str, name: str) -> float:
        node = self.node(kind, name)
        return float(node["updated_at"]) if node else 0.0

    def neighbors(self, kind: str, name: str, limit: int = 12) -> list[dict[str, Any]]:
        ident = node_id(kind, name)
        with self._lock:
            rows = self._conn.execute(
                "SELECT e.relation, e.weight, n.id, n.kind, n.name "
                "FROM graph_edges e JOIN graph_nodes n ON n.id = e.dst WHERE e.src=? "
                "ORDER BY e.weight DESC LIMIT ?",
                (ident, max(1, int(limit))),
            ).fetchall()
            incoming = self._conn.execute(
                "SELECT e.relation, e.weight, n.id, n.kind, n.name "
                "FROM graph_edges e JOIN graph_nodes n ON n.id = e.src WHERE e.dst=? "
                "ORDER BY e.weight DESC LIMIT ?",
                (ident, max(1, int(limit))),
            ).fetchall()
        out = [
            {"relation": row["relation"], "weight": round(float(row["weight"]), 2),
             "kind": row["kind"], "name": row["name"], "direction": "out"}
            for row in rows
        ]
        out.extend(
            {"relation": row["relation"], "weight": round(float(row["weight"]), 2),
             "kind": row["kind"], "name": row["name"], "direction": "in"}
            for row in incoming
        )
        return out

    def summary(self, limit: int = 60) -> dict[str, Any]:
        with self._lock:
            nodes = self._conn.execute(
                "SELECT * FROM graph_nodes ORDER BY weight DESC, updated_at DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
            ids = [row["id"] for row in nodes]
            edges = []
            if ids:
                placeholders = ",".join("?" * len(ids))
                edges = self._conn.execute(
                    f"SELECT * FROM graph_edges WHERE src IN ({placeholders}) AND dst IN ({placeholders}) "
                    "ORDER BY weight DESC LIMIT ?",
                    (*ids, *ids, max(1, int(limit))),
                ).fetchall()
            totals = self._conn.execute("SELECT COUNT(*) AS n FROM graph_nodes").fetchone()["n"]
            total_edges = self._conn.execute("SELECT COUNT(*) AS n FROM graph_edges").fetchone()["n"]
        return {
            "nodes": [self._row_node(row) for row in nodes],
            "edges": [
                {"src": row["src"], "dst": row["dst"], "relation": row["relation"],
                 "weight": round(float(row["weight"]), 2)}
                for row in edges
            ],
            "total_nodes": int(totals),
            "total_edges": int(total_edges),
        }

    def explain(self, kind: str, name: str) -> dict[str, Any] | None:
        node = self.node(kind, name)
        if node is None:
            return None
        return {"node": node, "relations": self.neighbors(kind, name)}

    @staticmethod
    def _row_node(row: sqlite3.Row) -> dict[str, Any]:
        try:
            meta = json.loads(row["meta"])
        except (TypeError, ValueError):
            meta = {}
        return {
            "id": row["id"],
            "kind": row["kind"],
            "name": row["name"],
            "meta": meta if isinstance(meta, dict) else {},
            "weight": round(float(row["weight"]), 2),
            "updated_at": row["updated_at"],
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
