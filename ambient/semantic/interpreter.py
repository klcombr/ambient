"""Semantic Interpreter: combine source facts into one honest description.

Deterministic and local. Outputs are refused when the evidence is too thin, and
observed facts are always kept separate from inferences.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from typing import Any, Callable, Iterable

from ..interpreter.engine import CATEGORY_LABELS
from .models import Fact, SemanticContext

INTENT_RULES: list[tuple[str, str]] = [
    (r"tests?|pytest|spec|coverage", "escrevendo ou executando testes"),
    (r"\b(fix|bug|debug|traceback|erro|error|exception|hotfix)\b", "investigando um erro"),
    (r"\b(refactor|refator|cleanup|rename)\b", "refatorando código"),
    (r"\b(readme|docs?|documenta|manual|reference|api)\b", "consultando referência"),
    (r"\b(toml|yaml|yml|json|conf|config|settings)\b", "ajustando configuração"),
    (r"\b(migration|migra|schema|sql)\b", "trabalhando com dados"),
]

DEFAULT_INTENTS = {
    "coding": "implementando uma funcionalidade",
    "terminal": "operando ferramentas no terminal",
    "browsing": "pesquisando informação",
    "study": "estudando um assunto",
    "notes": "registrando anotações",
    "communication": "respondendo mensagens",
    "media": "consumindo mídia",
    "design": "criando material visual",
    "office": "editando documentos",
    "unknown": "atividade não identificada",
}

ACTIVITY_LABELS = {
    "coding": "Desenvolvimento de software",
    "terminal": "Trabalho em terminal",
    "browsing": "Pesquisa na web",
    "study": "Estudo e leitura",
    "notes": "Anotações",
    "communication": "Comunicação",
    "media": "Consumo de mídia",
    "design": "Design",
    "office": "Documentos e escritório",
    "unknown": "Atividade não identificada",
}

NOISE_TECH = {"Markdown", "TOML", "JSON", "SQL", "HTML", "CSS", "Shell", "Make"}


def infer_intent(category: str, title: str, entities: Iterable[str], technologies: Iterable[str]) -> tuple[str, str]:
    """Return (intent, evidence). Title keywords win over the category default."""
    haystack = " ".join([title or "", *entities, *technologies]).lower()
    for pattern, intent in INTENT_RULES:
        if re.search(pattern, haystack):
            return intent, f"intenção por palavra-chave ({pattern.strip('\\b[]')})"
    # Document type gives a gentler hint than the title.
    if category == "study":
        return DEFAULT_INTENTS["study"], "categoria de estudo sem sinal contrário"
    return DEFAULT_INTENTS.get(category, DEFAULT_INTENTS["unknown"]), f"padrão da categoria {category}"


class SemanticInterpreter:
    """Weighted evidence combination with an explicit refusal path."""

    def __init__(self, clock: Callable[[], float] = time.time, min_confidence: float = 0.45) -> None:
        self.clock = clock
        self.min_confidence = min_confidence

    def interpret(
        self,
        facts: list[Fact],
        base_category: str = "unknown",
        gap_days: float = 0.0,
        shared: bool = False,
    ) -> SemanticContext | None:
        if not facts:
            return None
        facts = [fact for fact in facts if fact.value]
        if not facts:
            return None

        activity_facts = [fact for fact in facts if fact.kind == "activity"]
        project_facts = [fact for fact in facts if fact.kind == "project"]
        tech_facts = [fact for fact in facts if fact.kind == "technology"]
        doc_facts = [fact for fact in facts if fact.kind == "document"]
        reference_facts = [fact for fact in facts if fact.kind == "reference"]
        entities = _unique(fact.value for fact in facts if fact.kind in {"entity", "document"})
        sources = sorted({fact.source for fact in facts})
        apps = _unique(fact.value for fact in facts if fact.kind == "app")

        # Activity: strongest activity fact, else the base category label.
        activity = ""
        activity_confidence = 0.0
        if activity_facts:
            best = max(activity_facts, key=lambda fact: fact.confidence)
            activity = str(best.meta.get("label") or best.value)
            activity_confidence = best.confidence
            category = str(best.meta.get("category") or base_category)
        else:
            category = base_category
            activity = ACTIVITY_LABELS.get(category, ACTIVITY_LABELS["unknown"])
            activity_confidence = 0.3

        project = max(project_facts, key=lambda fact: fact.confidence).value if project_facts else ""
        branch = ""
        for fact in project_facts:
            if fact.meta.get("branch"):
                branch = str(fact.meta["branch"])
        technologies = [tech for tech in _unique(fact.value for fact in tech_facts)]
        technologies.sort(key=lambda name: (name in NOISE_TECH, name))

        title = ""
        for fact in facts:
            if fact.kind == "document" and fact.meta.get("title"):
                title = str(fact.meta["title"])
                break

        intent, intent_evidence = infer_intent(category, title, entities, technologies)

        # Refusal: one weak, single-source fact is not a semantic description.
        strong = sum(1 for fact in facts if fact.confidence >= 0.75)
        if not (strong >= 2 or (project and strong >= 1) or (len(sources) >= 2 and len(facts) >= 2) or shared):
            return None

        distinct_sources = len(sources)
        evidence_strength = min(1.0, len(facts) / 6.0)
        confidence = (
            0.28
            + 0.32 * activity_confidence
            + 0.10 * min(distinct_sources, 3) / 3
            + 0.12 * evidence_strength
            + (0.10 if project else 0.0)
        )
        if activity_facts and activity_facts[0].fact is False:
            confidence -= 0.03
        if shared:
            confidence += 0.06
        confidence = round(max(0.1, min(0.95, confidence)), 3)

        if confidence < self.min_confidence:
            return None

        fact_lines = [f"{fact.kind}: {fact.value} ({fact.source})" for fact in facts if fact.fact]
        inference_lines = [f"{fact.kind}: {fact.value} ({fact.source})" for fact in facts if not fact.fact]
        return SemanticContext(
            activity=activity,
            intent=intent,
            project=project,
            application=apps[0] if apps else "",
            category=category,
            technologies=technologies[:6],
            entities=entities[:8],
            evidence=[f"{fact.source}: {fact.evidence}" for fact in facts][:12],
            facts=fact_lines[:10],
            inferences=[intent_evidence, *inference_lines][:8],
            source_types=sources,
            confidence=confidence,
            timestamp=self.clock(),
            branch=branch,
            reference=reference_facts[0].value if reference_facts else "",
            shared=shared,
            project_gap_days=round(gap_days, 1),
            base_category=base_category,
        )


def _unique(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        clean = str(value).strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out
