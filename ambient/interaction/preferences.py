"""Preference learning from explicit answers.

The rule that matters: **one answer is not a preference**. A single reply is kept
as `inferred` with a TTL. A preference only becomes `confirmed` after repeated,
consistent answers (default: 2 answers on at least 2 different days, or 3
answers). Contradictory answers mark it `contested` instead of silently picking
a side — the user can always edit or delete the row.
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from typing import Any, Callable

from ..config import InteractionConfig
from .store import InteractionStore, Question

log = logging.getLogger("ambient.preferences")

CONFIRMED = "confirmed"
INFERRED = "inferred"
CONTESTED = "contested"


class PreferenceLearner:
    def __init__(
        self,
        store: InteractionStore,
        config: InteractionConfig,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.config = config
        self.clock = clock

    # -- learning ---------------------------------------------------------
    def record(self, question: Question, answer: str, answer_label: str = "") -> dict[str, Any]:
        """Aggregate every answer for this preference key and decide its status."""
        rows = self.store.answers_for(question.pref_key)
        if not rows:
            rows = [{"answer": answer, "day": time.strftime("%Y-%m-%d"), "created_at": self.clock()}]

        counts: Counter[str] = Counter(row["answer"] for row in rows)
        days_per_answer: dict[str, set[str]] = defaultdict(set)
        for row in rows:
            days_per_answer[row["answer"]].add(str(row.get("day") or ""))
        leader, leader_count = counts.most_common(1)[0]
        total = sum(counts.values())
        consistency = leader_count / total if total else 0.0
        days = len(days_per_answer.get(leader, set())) or 1
        label = answer_label or question.option_label(leader)

        if total >= 2 and consistency < 0.66:
            status = CONTESTED
            confidence = round(min(0.5, 0.3 + 0.2 * consistency), 3)
        elif (
            leader_count >= self.config.learn_min_answers
            and (days >= self.config.learn_min_days or leader_count >= self.config.learn_min_answers + 1)
            and consistency >= 0.66
        ):
            status = CONFIRMED
            confidence = round(min(0.95, 0.6 + 0.1 * leader_count + 0.05 * days), 3)
        else:
            status = INFERRED
            confidence = round(min(0.6, 0.45 + 0.05 * leader_count), 3)

        ttl = None if status == CONFIRMED else int(self.config.learn_ttl_seconds)
        record = {
            "key": question.pref_key,
            "category": question.kind,
            "value": leader,
            "label": label,
            "confidence": confidence,
            "status": status,
            "evidence": total,
            "distinct_days": days,
            "source": "answer",
            "payload": {
                "answers": dict(counts),
                "question": question.prompt,
                "values": question.option_values(),
            },
            "ttl_seconds": ttl,
        }
        stored = self.store.upsert_preference(record)
        log.info("preference %s -> %s (%s, %d answers)", question.pref_key, leader, status, total)
        return stored

    def record_voluntary(
        self,
        pref_key: str,
        kind: str,
        value: str,
        label: str = "",
        confidence: float = 0.6,
    ) -> dict[str, Any]:
        """Record an answer the user volunteers without a pending question."""
        synthetic = Question(
            key=f"voluntary:{pref_key}:{value}",
            prompt=f"preferência informada: {label or value}",
            options=[{"value": value, "label": label or value}],
            kind=kind,
            pref_key=pref_key,
            confidence=confidence,
        )
        self.store.add_answer(synthetic, value, label or value, source="user")
        return self.record(synthetic, value, label or value)

    # -- lookups ----------------------------------------------------------
    def resolve(self, pref_key: str) -> dict[str, Any] | None:
        record = self.store.preference(pref_key)
        if record is None:
            return None
        ttl = record.get("ttl_seconds")
        if ttl is not None and record["created_at"] + float(ttl) < self.clock():
            return None
        return record

    def confirmed(self, pref_key: str) -> dict[str, Any] | None:
        record = self.resolve(pref_key)
        return record if record and record["status"] == CONFIRMED else None

    def list(self) -> list[dict[str, Any]]:
        return self.store.preferences()

    def as_map(self) -> dict[str, dict[str, Any]]:
        return {record["key"]: record for record in self.store.preferences()}

    def as_semantic_facts(self) -> list[dict[str, Any]]:
        """Confirmed preferences the semantic interpreter may use (never guesses)."""
        facts: list[dict[str, Any]] = []
        for record in self.store.preferences():
            if record["status"] != CONFIRMED:
                continue
            if record["category"] == "activity":
                facts.append({
                    "kind": "activity",
                    "value": record["value"],
                    "label": record["label"] or record["value"],
                    "category": record["value"],
                    "confidence": record["confidence"],
                    "evidence": f"preferência confirmada ({record['evidence']} respostas)",
                })
            elif record["category"] == "project":
                facts.append({
                    "kind": "project",
                    "value": record["value"],
                    "confidence": record["confidence"],
                    "evidence": "projeto confirmado pelo usuário",
                })
        return facts

    # -- management -------------------------------------------------------
    def edit(self, preference_id: int, **changes: Any) -> dict[str, Any] | None:
        if "status" in changes and changes["status"] not in {CONFIRMED, INFERRED, CONTESTED}:
            raise ValueError("status inválido")
        if "confidence" in changes:
            changes["confidence"] = max(0.0, min(1.0, float(changes["confidence"])))
        if "status" in changes and changes["status"] == CONFIRMED:
            changes.setdefault("ttl_seconds", None)
        return self.store.update_preference(preference_id, **changes)

    def delete(self, preference_id: int) -> bool:
        return self.store.delete_preference(preference_id)
