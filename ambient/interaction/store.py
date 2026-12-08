"""Persistence for the interaction layer (questions, answers, preferences).

Same SQLite file as memories and patterns, separate tables. Everything stored
here is either written by the user (an answer) or derived from those answers;
observed window titles never reach this layer.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS interaction_questions (
    id           TEXT PRIMARY KEY,
    fingerprint  TEXT NOT NULL,
    pref_key     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    prompt       TEXT NOT NULL,
    options      TEXT NOT NULL DEFAULT '[]',
    payload      TEXT NOT NULL DEFAULT '{}',
    confidence   REAL NOT NULL DEFAULT 0.5,
    context_key  TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    expires_at   REAL,
    status       TEXT NOT NULL DEFAULT 'pending',
    answer       TEXT NOT NULL DEFAULT '',
    answered_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_questions_status ON interaction_questions(status);
CREATE INDEX IF NOT EXISTS idx_questions_fp ON interaction_questions(fingerprint);

CREATE TABLE IF NOT EXISTS interaction_answers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL,
    pref_key    TEXT NOT NULL,
    kind        TEXT NOT NULL,
    prompt      TEXT NOT NULL DEFAULT '',
    answer      TEXT NOT NULL,
    answer_label TEXT NOT NULL DEFAULT '',
    confidence  REAL NOT NULL DEFAULT 1.0,
    context_key TEXT NOT NULL DEFAULT '',
    day         TEXT NOT NULL,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_answers_pref ON interaction_answers(pref_key);
CREATE INDEX IF NOT EXISTS idx_answers_created ON interaction_answers(created_at DESC);

CREATE TABLE IF NOT EXISTS learned_preferences (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key           TEXT NOT NULL UNIQUE,
    category      TEXT NOT NULL,
    value         TEXT NOT NULL,
    label         TEXT NOT NULL DEFAULT '',
    confidence    REAL NOT NULL DEFAULT 0.5,
    status        TEXT NOT NULL DEFAULT 'inferred',
    evidence      INTEGER NOT NULL DEFAULT 0,
    distinct_days INTEGER NOT NULL DEFAULT 0,
    source        TEXT NOT NULL DEFAULT 'answer',
    payload       TEXT NOT NULL DEFAULT '{}',
    ttl_seconds   INTEGER,
    first_seen    REAL NOT NULL,
    updated_at    REAL NOT NULL
);
"""


@dataclass
class Question:
    """A short, contextual question with a bounded answer set."""

    key: str
    prompt: str
    options: list[dict[str, str]]
    kind: str = "activity"
    pref_key: str = ""
    confidence: float = 0.5
    id: str = ""
    created_at: float = 0.0
    expires_at: float | None = None
    status: str = "pending"
    answer: str = ""
    context_key: str = ""
    payload: dict[str, Any] = field(default_factory=dict)

    def option_values(self) -> list[str]:
        return [str(option.get("value", "")) for option in self.options]

    def option_label(self, value: str) -> str:
        for option in self.options:
            if str(option.get("value", "")) == value:
                return str(option.get("label") or value)
        return value

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "key": self.key,
            "prompt": self.prompt,
            "options": list(self.options),
            "kind": self.kind,
            "pref_key": self.pref_key,
            "confidence": round(self.confidence, 3),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "answer": self.answer,
            "context_key": self.context_key,
            "payload": self.payload,
        }


def _loads(raw: Any, fallback: Any) -> Any:
    try:
        value = json.loads(raw)
        return value if isinstance(value, type(fallback)) else fallback
    except (TypeError, ValueError):
        return fallback


def _row_to_question(row: sqlite3.Row) -> Question:
    return Question(
        id=str(row["id"]),
        key=str(row["fingerprint"]),
        prompt=str(row["prompt"]),
        options=_loads(row["options"], []),
        kind=str(row["kind"]),
        pref_key=str(row["pref_key"]),
        confidence=float(row["confidence"]),
        created_at=float(row["created_at"]),
        expires_at=float(row["expires_at"]) if row["expires_at"] is not None else None,
        status=str(row["status"]),
        answer=str(row["answer"] or ""),
        context_key=str(row["context_key"] or ""),
        payload=_loads(row["payload"], {}),
    )


class InteractionStore:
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

    # -- questions --------------------------------------------------------
    def add_question(self, question: Question) -> Question:
        with self._lock:
            self._conn.execute(
                """INSERT INTO interaction_questions
                   (id, fingerprint, pref_key, kind, prompt, options, payload, confidence,
                    context_key, created_at, expires_at, status, answer)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    question.id, question.key, question.pref_key, question.kind, question.prompt,
                    json.dumps(question.options, ensure_ascii=False),
                    json.dumps(question.payload, ensure_ascii=False),
                    float(question.confidence), question.context_key, question.created_at,
                    question.expires_at, question.status, question.answer,
                ),
            )
            self._conn.commit()
        return question

    def get_question(self, question_id: str) -> Question | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM interaction_questions WHERE id=?", (question_id,)
            ).fetchone()
        return _row_to_question(row) if row else None

    def pending_questions(self, now: float | None = None) -> list[Question]:
        stamp = self.clock() if now is None else now
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM interaction_questions WHERE status='pending' "
                "AND (expires_at IS NULL OR expires_at > ?) ORDER BY created_at DESC",
                (stamp,),
            ).fetchall()
        return [_row_to_question(row) for row in rows]

    def mark_question(self, question_id: str, status: str, answer: str = "") -> Question | None:
        with self._lock:
            self._conn.execute(
                "UPDATE interaction_questions SET status=?, answer=?, answered_at=? WHERE id=?",
                (status, answer, self.clock(), question_id),
            )
            self._conn.commit()
        return self.get_question(question_id)

    def expire_questions(self, now: float | None = None) -> int:
        stamp = self.clock() if now is None else now
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE interaction_questions SET status='expired' "
                "WHERE status='pending' AND expires_at IS NOT NULL AND expires_at <= ?",
                (stamp,),
            )
            self._conn.commit()
        return cursor.rowcount

    def question_asked_recently(self, fingerprint: str, since: float) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM interaction_questions WHERE fingerprint=? AND created_at>=? LIMIT 1",
                (fingerprint, since),
            ).fetchone()
        return row is not None

    def dismissed_count(self, fingerprint: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM interaction_questions WHERE fingerprint=? AND status='dismissed'",
                (fingerprint,),
            ).fetchone()
        return int(row["n"]) if row else 0

    def questions_since(self, since: float) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM interaction_questions WHERE created_at>=?", (since,)
            ).fetchone()
        return int(row["n"]) if row else 0

    def last_question_at(self) -> float:
        with self._lock:
            row = self._conn.execute("SELECT MAX(created_at) AS t FROM interaction_questions").fetchone()
        return float(row["t"]) if row and row["t"] is not None else 0.0

    def question_history(self, limit: int = 12) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM interaction_questions ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [_row_to_question(row).to_dict() for row in rows]

    # -- answers ----------------------------------------------------------
    def add_answer(
        self,
        question: Question,
        answer: str,
        answer_label: str = "",
        question_id: str = "",
        source: str = "user",
    ) -> dict[str, Any]:
        now = self.clock()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        with self._lock:
            cursor = self._conn.execute(
                """INSERT INTO interaction_answers
                   (question_id, fingerprint, pref_key, kind, prompt, answer, answer_label,
                    confidence, context_key, day, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    question_id or question.id, question.key, question.pref_key, question.kind,
                    question.prompt, answer, answer_label or question.option_label(answer),
                    float(question.confidence), question.context_key, day, now,
                ),
            )
            self._conn.commit()
        return {
            "id": int(cursor.lastrowid),
            "question_id": question_id or question.id,
            "pref_key": question.pref_key,
            "kind": question.kind,
            "answer": answer,
            "answer_label": answer_label or question.option_label(answer),
            "day": day,
            "created_at": now,
            "source": source,
        }

    def answers_for(self, pref_key: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT answer, answer_label, day, created_at FROM interaction_answers "
                "WHERE pref_key=? ORDER BY created_at ASC",
                (pref_key,),
            ).fetchall()
        return [dict(row) for row in rows]

    def recent_answers(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM interaction_answers ORDER BY created_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def answer_count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) AS n FROM interaction_answers").fetchone()["n"])

    def trim_answers(self, keep: int) -> int:
        with self._lock:
            total = self.answer_count()
            if total <= keep:
                return 0
            removed = self._conn.execute(
                "DELETE FROM interaction_answers WHERE id IN "
                "(SELECT id FROM interaction_answers ORDER BY created_at ASC LIMIT ?)",
                (total - keep,),
            ).rowcount
            self._conn.commit()
        return removed

    # -- preferences ------------------------------------------------------
    def upsert_preference(self, record: dict[str, Any]) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            existing = self._conn.execute(
                "SELECT first_seen FROM learned_preferences WHERE key=?", (record["key"],)
            ).fetchone()
            first_seen = float(existing["first_seen"]) if existing else now
            self._conn.execute(
                """INSERT INTO learned_preferences
                   (key, category, value, label, confidence, status, evidence, distinct_days,
                    source, payload, ttl_seconds, first_seen, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(key) DO UPDATE SET
                     category=excluded.category, value=excluded.value, label=excluded.label,
                     confidence=excluded.confidence, status=excluded.status,
                     evidence=excluded.evidence, distinct_days=excluded.distinct_days,
                     source=excluded.source, payload=excluded.payload,
                     ttl_seconds=excluded.ttl_seconds, updated_at=excluded.updated_at""",
                (
                    record["key"], record["category"], record["value"], record.get("label", ""),
                    float(record.get("confidence", 0.5)), record.get("status", "inferred"),
                    int(record.get("evidence", 0)), int(record.get("distinct_days", 0)),
                    record.get("source", "answer"),
                    json.dumps(record.get("payload") or {}, ensure_ascii=False),
                    record.get("ttl_seconds"), first_seen, now,
                ),
            )
            self._conn.commit()
        return self.preference(record["key"]) or {}

    def preference(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM learned_preferences WHERE key=?", (key,)
            ).fetchone()
        return self._preference_row(row) if row else None

    def preferences(self, include_expired: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM learned_preferences ORDER BY updated_at DESC"
            ).fetchall()
        items = [self._preference_row(row) for row in rows]
        if include_expired:
            return items
        now = self.clock()
        return [
            item for item in items
            if item["ttl_seconds"] is None or item["created_at"] + item["ttl_seconds"] >= now
        ]

    def update_preference(self, preference_id: int, **changes: Any) -> dict[str, Any] | None:
        allowed = {"value", "label", "confidence", "status", "ttl_seconds", "category"}
        merged = {key: value for key, value in changes.items() if key in allowed}
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM learned_preferences WHERE id=?", (preference_id,)
            ).fetchone()
            if row is None:
                return None
            if not merged:
                return self._preference_row(row)
            merged["updated_at"] = self.clock()
            columns = ", ".join(f"{name}=?" for name in merged)
            self._conn.execute(
                f"UPDATE learned_preferences SET {columns} WHERE id=?",
                (*merged.values(), preference_id),
            )
            self._conn.commit()
            fresh = self._conn.execute(
                "SELECT * FROM learned_preferences WHERE id=?", (preference_id,)
            ).fetchone()
        return self._preference_row(fresh) if fresh else None

    def delete_preference(self, preference_id: int) -> bool:
        with self._lock:
            removed = self._conn.execute(
                "DELETE FROM learned_preferences WHERE id=?", (preference_id,)
            ).rowcount
            self._conn.commit()
        return removed > 0

    def clear_preferences(self) -> int:
        with self._lock:
            removed = self._conn.execute("DELETE FROM learned_preferences").rowcount
            self._conn.commit()
        return removed

    @staticmethod
    def _preference_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "key": str(row["key"]),
            "category": str(row["category"]),
            "value": str(row["value"]),
            "label": str(row["label"] or ""),
            "confidence": float(row["confidence"]),
            "status": str(row["status"]),
            "evidence": int(row["evidence"]),
            "distinct_days": int(row["distinct_days"]),
            "source": str(row["source"]),
            "payload": _loads(row["payload"], {}),
            "ttl_seconds": row["ttl_seconds"],
            "created_at": float(row["first_seen"]),
            "updated_at": float(row["updated_at"]),
        }

    # -- read model -------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        with self._lock:
            pending = self._conn.execute(
                "SELECT COUNT(*) AS n FROM interaction_questions WHERE status='pending'"
            ).fetchone()["n"]
            answered = self._conn.execute(
                "SELECT COUNT(*) AS n FROM interaction_questions WHERE status='answered'"
            ).fetchone()["n"]
            dismissed = self._conn.execute(
                "SELECT COUNT(*) AS n FROM interaction_questions WHERE status='dismissed'"
            ).fetchone()["n"]
            preferences = self._conn.execute(
                "SELECT COUNT(*) AS n FROM learned_preferences"
            ).fetchone()["n"]
            confirmed = self._conn.execute(
                "SELECT COUNT(*) AS n FROM learned_preferences WHERE status='confirmed'"
            ).fetchone()["n"]
        return {
            "pending": int(pending),
            "answered": int(answered),
            "dismissed": int(dismissed),
            "preferences": int(preferences),
            "confirmed_preferences": int(confirmed),
            "answers": self.answer_count(),
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
