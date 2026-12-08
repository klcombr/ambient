"""Interactive ASK engine.

Asks a short, contextual question only when the evidence is *intermediate*: the
system has a plausible reading but not enough certainty to act on it, and the
answer is not already known. Questions never block anything — they are stored,
listed in the interface and expire on their own.

Every gate exists because a context layer that asks too much is worse than one
that stays quiet: cooldown, hourly budget, pending limit, quiet hours, repeat
window and a per-question dismissal limit.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
import time
import uuid
from typing import Any, Callable

from .. import events as ev
from ..config import InteractionConfig
from ..events import EventBus
from .preferences import PreferenceLearner
from .store import InteractionStore, Question

log = logging.getLogger("ambient.ask")

ACTIVITY_LABELS = {
    "coding": "desenvolvendo software",
    "terminal": "trabalhando no terminal",
    "study": "estudando",
    "notes": "escrevendo anotações",
    "browsing": "pesquisando na web",
}


class AskEngine:
    def __init__(
        self,
        bus: EventBus,
        config: InteractionConfig,
        store: InteractionStore,
        learner: PreferenceLearner,
        clock: Callable[[], float] = time.time,
        enabled: bool | None = None,
    ) -> None:
        self.bus = bus
        self.config = config
        self.store = store
        self.learner = learner
        self.clock = clock
        self.enabled = config.enabled if enabled is None else enabled
        self._last_asked_at = 0.0
        self._lock = threading.RLock()
        self._suppressed = {
            "disabled": 0, "idle": 0, "pending": 0, "budget": 0,
            "cooldown": 0, "quiet": 0, "known": 0, "repeat": 0, "dismissed": 0,
        }

    # -- gates ------------------------------------------------------------
    def _in_quiet_hours(self, timestamp: float) -> bool:
        if not self.config.quiet_hours:
            return False
        hour = dt.datetime.fromtimestamp(timestamp).hour
        start, end = self.config.quiet_hours[0], self.config.quiet_hours[-1]
        return start <= hour < end if start <= end else (hour >= start or hour < end)

    def _band(self, value: float) -> bool:
        return self.config.min_confidence <= value <= self.config.max_confidence

    # -- candidates -------------------------------------------------------
    def _candidate(
        self,
        *,
        pref_key: str,
        kind: str,
        prompt: str,
        options: list[dict[str, str]],
        confidence: float,
        fingerprint: str,
        context_key: str = "",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "pref_key": pref_key,
            "kind": kind,
            "prompt": prompt,
            "options": options,
            "confidence": round(float(confidence), 3),
            "fingerprint": fingerprint,
            "context_key": context_key,
            "payload": payload or {},
        }

    def _activity_candidate(self, context, semantic) -> dict[str, Any] | None:
        if context is None or context.category == "unknown":
            return None
        if context.category not in ACTIVITY_LABELS:
            return None
        evidence = " ".join(context.evidence or [])
        study_signal = "title:reading" in evidence or "title:learning" in evidence
        code_signal = (
            "title:source-file" in evidence
            or "title:dev-tool" in evidence
            or "title:dev-docs" in evidence
        )
        if study_signal and code_signal:
            # The classifier itself is torn: ask the two readings directly.
            return self._candidate(
                pref_key="activity_domain",
                kind="activity",
                prompt="Neste momento você está estudando ou desenvolvendo?",
                options=[
                    {"value": "study", "label": "Estudando"},
                    {"value": "coding", "label": "Desenvolvendo"},
                ],
                confidence=0.5,
                fingerprint="activity_domain:study|coding",
                context_key=context.key(),
                payload={"evidence": context.evidence[:4]},
            )
        confidence = getattr(semantic, "confidence", 0.0) if semantic is not None else context.confidence
        if not confidence:
            confidence = context.confidence
        if not self._band(confidence):
            return None
        label = ACTIVITY_LABELS[context.category]
        return self._candidate(
            pref_key="activity_domain",
            kind="activity",
            prompt=f"Continuo considerando que você está {label}?",
            options=[
                {"value": context.category, "label": f"Sim, {label}"},
                {"value": "other", "label": "Não, outra atividade"},
            ],
            confidence=confidence,
            fingerprint=f"activity_domain:{context.category}",
            context_key=context.key(),
            payload={"evidence": context.evidence[:4]},
        )

    def _project_candidate(self, semantic) -> dict[str, Any] | None:
        project = str(getattr(semantic, "project", "") or "") if semantic is not None else ""
        if not project:
            return None
        confidence = float(getattr(semantic, "confidence", 0.0) or 0.0)
        gap = float(getattr(semantic, "project_gap_days", 0.0) or 0.0)
        if not (self._band(confidence) or gap >= 1.0):
            return None
        return self._candidate(
            pref_key=f"project_current:{project}",
            kind="project",
            prompt=f"Esse projeto ainda é o “{project}”?",
            options=[
                {"value": "yes", "label": "Sim, é este projeto"},
                {"value": "no", "label": "Não, é outro"},
            ],
            confidence=confidence,
            fingerprint=f"project_current:{project}",
            payload={"project": project, "gap_days": round(gap, 1)},
        )

    def _reference_candidate(self, semantic) -> dict[str, Any] | None:
        if semantic is None:
            return None
        reference = str(getattr(semantic, "reference", "") or "")
        project = str(getattr(semantic, "project", "") or "")
        confidence = float(getattr(semantic, "confidence", 0.0) or 0.0)
        if not reference or not project or not self._band(confidence):
            return None
        return self._candidate(
            pref_key="reference_association",
            kind="reference",
            prompt=f"Quer associar esta referência a “{project}”?",
            options=[
                {"value": "yes", "label": "Sim, associar"},
                {"value": "no", "label": "Não agora"},
            ],
            confidence=confidence,
            fingerprint="reference_association",
            payload={"reference": reference[:120], "project": project},
        )

    def _continuation_candidate(self, context) -> dict[str, Any] | None:
        if context is None or context.category not in ACTIVITY_LABELS:
            return None
        label = ACTIVITY_LABELS[context.category]
        return self._candidate(
            pref_key=f"continuation:{context.category}",
            kind="continuation",
            prompt=f"Você pretende continuar {label} depois?",
            options=[
                {"value": "yes", "label": "Sim, pretendo continuar"},
                {"value": "no", "label": "Não, já encerrei"},
            ],
            confidence=context.confidence,
            fingerprint=f"continuation:{context.category}",
            context_key=context.key(),
        )

    def _candidates(self, context, semantic, trigger: str) -> list[dict[str, Any]]:
        if trigger == "resume":
            order = [self._continuation_candidate(context)]
        else:
            order = [
                self._project_candidate(semantic),
                self._activity_candidate(context, semantic),
                self._reference_candidate(semantic),
            ]
        return [candidate for candidate in order if candidate]

    # -- evaluation -------------------------------------------------------
    def evaluate(self, context, semantic=None, trigger: str = "context") -> Question | None:
        """One non-blocking evaluation. Returns the question it created, if any."""
        now = self.clock()
        with self._lock:
            if not self.enabled:
                self._suppressed["disabled"] += 1
                return None
            self.store.expire_questions(now)
            if len(self.store.pending_questions(now)) >= self.config.max_pending:
                self._suppressed["pending"] += 1
                return None
            if self.store.questions_since(now - 3600) >= self.config.questions_per_hour:
                self._suppressed["budget"] += 1
                return None
            last = max(self._last_asked_at, self.store.last_question_at())
            if last and now - last < self.config.cooldown_seconds:
                self._suppressed["cooldown"] += 1
                return None
            if self._in_quiet_hours(now):
                self._suppressed["quiet"] += 1
                return None
            if context is None:
                self._suppressed["repeat"] += 1
                return None
            if trigger != "resume":
                context_since = float(getattr(context, "since", 0.0) or 0.0)
                if context_since and now - context_since < self.config.min_settle_seconds:
                    self._suppressed["repeat"] += 1
                    return None

            for candidate in self._candidates(context, semantic, trigger):
                fingerprint = candidate["fingerprint"]
                preference = self.learner.confirmed(candidate["pref_key"])
                if preference is not None:
                    self._suppressed["known"] += 1
                    continue
                if self.store.dismissed_count(fingerprint) >= self.config.dismiss_limit:
                    self._suppressed["dismissed"] += 1
                    continue
                if self.store.question_asked_recently(
                    fingerprint, now - self.config.repeat_after_seconds
                ):
                    self._suppressed["repeat"] += 1
                    continue
                return self._create(candidate, now)
        return None

    def _create(self, candidate: dict[str, Any], now: float) -> Question:
        question = Question(
            key=candidate["fingerprint"],
            prompt=candidate["prompt"],
            options=candidate["options"],
            kind=candidate["kind"],
            pref_key=candidate["pref_key"],
            confidence=candidate["confidence"],
            id=uuid.uuid4().hex[:12],
            created_at=now,
            expires_at=now + int(self.config.question_ttl_seconds),
            context_key=candidate.get("context_key", ""),
            payload=candidate.get("payload") or {},
        )
        self.store.add_question(question)
        self._last_asked_at = now
        self.bus.publish(
            ev.Names.QUESTION_ASKED,
            {"question": question.to_dict()},
            source="ask",
        )
        log.info("question asked: %s", question.prompt)
        return question

    # -- answers ----------------------------------------------------------
    def answer(self, question_id: str, value: str) -> dict[str, Any]:
        question = self.store.get_question(question_id)
        if question is None:
            raise ValueError("pergunta não encontrada")
        now = self.clock()
        if question.status == "expired" or (
            question.expires_at is not None and question.expires_at <= now
        ):
            self.store.mark_question(question_id, "expired")
            raise ValueError("pergunta expirada")
        if question.status != "pending":
            raise ValueError(f"pergunta já foi respondida ({question.status})")
        value = str(value).strip()
        if value not in question.option_values():
            raise ValueError("resposta fora das opções")
        self.store.mark_question(question_id, "answered", value)
        self.store.add_answer(question, value, question.option_label(value), question_id=question_id)
        preference = self.learner.record(question, value, question.option_label(value))
        self.store.trim_answers(self.config.max_answers_retention)
        self.bus.publish(
            ev.Names.QUESTION_ANSWERED,
            {
                "question": {**question.to_dict(), "status": "answered", "answer": value},
                "answer": value,
                "label": question.option_label(value),
                "preference": preference,
            },
            source="ask",
        )
        self.bus.publish(ev.Names.PREFERENCE_LEARNED, {"preference": preference}, source="ask")
        return {"question": question.to_dict(), "answer": value, "preference": preference}

    def dismiss(self, question_id: str) -> dict[str, Any]:
        question = self.store.get_question(question_id)
        if question is None:
            raise ValueError("pergunta não encontrada")
        if question.status != "pending":
            raise ValueError(f"pergunta já foi resolvida ({question.status})")
        updated = self.store.mark_question(question_id, "dismissed")
        self.bus.publish(
            ev.Names.QUESTION_DISMISSED,
            {"question": (updated or question).to_dict()},
            source="ask",
        )
        return (updated or question).to_dict()

    # -- control ----------------------------------------------------------
    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.config.enabled = enabled

    def set_frequency(self, questions_per_hour: int) -> None:
        self.config.questions_per_hour = max(0, min(12, int(questions_per_hour)))

    def set_cooldown(self, seconds: float) -> None:
        self.config.cooldown_seconds = max(60.0, min(86400.0, float(seconds)))

    def payload(self) -> dict[str, Any]:
        now = self.clock()
        pending = self.store.pending_questions(now)
        return {
            "enabled": self.enabled,
            "budget": {
                "questions_per_hour": self.config.questions_per_hour,
                "cooldown_seconds": self.config.cooldown_seconds,
                "max_pending": self.config.max_pending,
                "question_ttl_seconds": self.config.question_ttl_seconds,
                "band": [self.config.min_confidence, self.config.max_confidence],
                "learn_min_answers": self.config.learn_min_answers,
            },
            "pending": [question.to_dict() for question in pending],
            "recent_answers": self.store.recent_answers(8),
            "preferences": self.learner.list(),
            "history": self.store.question_history(12),
            "stats": {
                **self._suppressed,
                **self.store.stats(),
                "questions_last_hour": self.store.questions_since(now - 3600),
                "last_asked_at": self.store.last_question_at(),
            },
        }
