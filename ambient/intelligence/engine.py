"""Intelligence Engine.

Produces structured decisions from context + memories + recent events. The
proactive path is deterministic and local (cheap on an 8 GB laptop); an optional
provider is used only for chat / explanation, never for executing actions.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..config import IntelligenceConfig, ProactiveConfig
from ..context.engine import WindowState
from ..models import ActivityContext, Decision, MemoryRecord, Pattern, Prediction, Suggestion
from ..memory.engine import MemoryEngine
from ..interpreter.engine import reference_signal
from .providers import Provider, ProviderError

log = logging.getLogger("ambient.intelligence")

SYSTEM_PROMPT = """Você é o Ambient, uma camada de inteligência contextual que roda localmente no Linux.
Regras:
- Seja conciso (máx. 3 frases).
- Nunca invente fatos sobre o que o usuário está fazendo; use apenas o CONTEXTO e as MEMÓRIAS fornecidos.
- Separe o que é observado do que é inferido.
- Não proponha comandos destrutivos nem execução arbitrária de shell.
- Responda em português do Brasil.
"""


@dataclass
class DecisionRules:
    """Tunables for deterministic decisions."""

    long_focus_seconds: float = 45 * 60
    switch_threshold: int = 12
    study_no_notes_seconds: float = 12 * 60
    docs_reference_window: float = 300.0
    prediction_min_confidence: float = 0.7
    prediction_settle_seconds: float = 5 * 60
    workspace_min_seconds: float = 60.0


class IntelligenceEngine:
    def __init__(
        self,
        provider: Provider,
        config: IntelligenceConfig,
        proactive: ProactiveConfig,
        memory: MemoryEngine | None = None,
        clock: Callable[[], float] = time.time,
        rules: DecisionRules | None = None,
        pattern_provider: Callable[[], list[Pattern]] | None = None,
        prediction_provider: Callable[[], list[Prediction]] | None = None,
        workspace_provider: Callable[[], list] | None = None,
        semantic_provider: Callable[[], Any] | None = None,
    ) -> None:
        self.provider = provider
        self.config = config
        self.proactive = proactive
        self.memory = memory
        self.clock = clock
        self.rules = rules or DecisionRules()
        self.pattern_provider = pattern_provider
        self.prediction_provider = prediction_provider
        self.workspace_provider = workspace_provider
        self.semantic_provider = semantic_provider
        self.last_error = ""

    # -- decisions --------------------------------------------------------
    def decide(
        self,
        context: ActivityContext | None,
        state: WindowState | None,
        recent_events: list[dict[str, Any]] | None = None,
        memories: list[MemoryRecord] | None = None,
    ) -> Decision:
        started = time.perf_counter()
        if context is None:
            return Decision(kind="IGNORE", rationale="sem contexto disponível", confidence=0.0)

        candidates: list[Decision] = []
        rules = [self._long_focus, self._docs_reference, self._window_thrash]
        if self.prediction_provider is not None:
            rules.append(self._predicted_next)
        if self.workspace_provider is not None:
            rules.append(self._workspace_restore)
        if self.semantic_provider is not None:
            rules.extend([self._semantic_project_return, self._semantic_reference])
        for rule in rules:
            decision = rule(context, state, recent_events or [], memories or [])
            if decision:
                candidates.append(decision)
        latency = (time.perf_counter() - started) * 1000

        if not candidates:
            decision = Decision(
                kind="IGNORE",
                rationale=f"nada acionável em '{context.category}' (confiança {context.confidence:.2f})",
                confidence=context.confidence,
                latency_ms=latency,
            )
            return decision

        best = max(candidates, key=lambda d: d.confidence)
        best.latency_ms = latency
        if best.confidence < self.proactive.min_confidence:
            return Decision(
                kind="IGNORE",
                rationale=f"candidato abaixo do limiar ({best.confidence:.2f} < {self.proactive.min_confidence})",
                confidence=best.confidence,
                latency_ms=latency,
            )
        return best

    def _long_focus(self, context, state, recent_events, memories) -> Decision | None:
        session = state.session if state else None
        if session is None or context.category not in {"coding", "study", "office", "design"}:
            return None
        minutes = session.duration / 60
        if session.duration < self.rules.long_focus_seconds:
            return None
        confidence = min(0.9, 0.55 + minutes / 240)
        suggestion = Suggestion(
            key=f"long_focus:{context.category}",
            title=f"{int(minutes)} min de foco contínuo",
            body=(
                f"Você está em '{context.label.lower()}' há {int(minutes)} minutos, sem trocar de janela. "
                "Uma pausa curta costuma manter a qualidade; quer que eu apenas registre uma pausa?"
            ),
            category=context.category,
            confidence=confidence,
            source="rules",
            expires_at=self.clock() + 1800,
        )
        return Decision(
            kind="SUGGEST",
            rationale=f"sessão contínua de {int(minutes)} min em {context.category}",
            confidence=confidence,
            suggestion=suggestion,
        )

    def _docs_reference(self, context, state, recent_events, memories) -> Decision | None:
        """Docs open right before coding -> offer to capture the reference."""
        if context.category != "coding" or not state or not state.current:
            return None
        now = self.clock()
        reference = None
        for event in reversed(recent_events[-40:]):
            if event.get("name") != "active_window_changed":
                continue
            if now - float(event.get("ts", 0)) > self.rules.docs_reference_window:
                break
            window = (event.get("payload") or {}).get("previous") or {}
            title = str(window.get("title", ""))
            if reference_signal(title):
                reference = title
                break
        if not reference:
            return None
        suggestion = Suggestion(
            key=f"docs_capture:{reference[:60]}",
            title="Guardar a referência que você acabou de consultar?",
            body=(
                f"Você consultou \"{reference[:90]}\" e voltou ao código. "
                "Posso anexar essa referência às suas notas do Ambient."
            ),
            category="coding",
            confidence=0.7,
            source="rules",
            expires_at=self.clock() + 900,
        )
        return Decision(
            kind="SUGGEST",
            rationale="referência de documentação usada imediatamente antes do editor",
            confidence=0.7,
            suggestion=suggestion,
        )

    def _window_thrash(self, context, state, recent_events, memories) -> Decision | None:
        if not state or state.switch_count_10m < self.rules.switch_threshold:
            return None
        confidence = min(0.75, 0.5 + state.switch_count_10m / 60)
        suggestion = Suggestion(
            key=f"thrash:{context.category}",
            title=f"{state.switch_count_10m} trocas de janela em 10 min",
            body=(
                "Muitas alternâncias de foco no mesmo contexto. "
                "Costuma ajudar mover as referências para um segundo workspace e manter o editor isolado."
            ),
            category=context.category,
            confidence=confidence,
            source="rules",
            expires_at=self.clock() + 900,
        )
        return Decision(
            kind="SUGGEST",
            rationale="alternância frequente de janelas detectada",
            confidence=confidence,
            suggestion=suggestion,
        )

    def _predicted_next(self, context, state, recent_events, memories) -> Decision | None:
        """Suggestion grounded in a reliable, machine-learned sequence."""
        if not state or not state.session or state.session.duration < self.rules.prediction_settle_seconds:
            return None
        try:
            predictions = self.prediction_provider() or []
        except Exception:  # noqa: BLE001 - prediction must never break decisions
            log.exception("prediction provider failed")
            return None
        for prediction in predictions:
            if prediction.already_open:
                continue
            if prediction.confidence < self.rules.prediction_min_confidence:
                continue
            suggestion = Suggestion(
                key=f"predict:{prediction.next_app}",
                title=f"Provavelmente você vai precisar de {prediction.next_app}",
                body=(
                    f"Padrão aprendido: {prediction.rationale}. "
                    "Posso deixar essa janela em foco quando você terminar aqui."
                ),
                category=context.category,
                confidence=prediction.confidence,
                source="pattern",
                expires_at=self.clock() + 1200,
                payload={"prediction": prediction.to_dict(), "next_app": prediction.next_app},
            )
            return Decision(
                kind="SUGGEST",
                rationale=f"previsão {prediction.pattern_key} ({prediction.confidence:.2f})",
                confidence=prediction.confidence,
                suggestion=suggestion,
            )
        return None

    def _workspace_restore(self, context, state, recent_events, memories) -> Decision | None:
        """A known context is active but part of its usual toolkit is missing."""
        if not state or not state.session or state.session.duration < self.rules.workspace_min_seconds:
            return None
        try:
            workspaces = self.workspace_provider() or []
        except Exception:  # noqa: BLE001
            log.exception("workspace provider failed")
            return None
        open_apps = set(state.open_apps)
        best = None
        for workspace in workspaces:
            apps = set(getattr(workspace, "apps", []) or [])
            category = getattr(workspace, "category", "")
            missing = sorted(app for app in apps if app not in open_apps)
            if category != context.category or not missing:
                continue
            if best is None or getattr(workspace, "uses", 0) > getattr(best, "uses", 0):
                best = (workspace, missing)
        if best is None:
            return None
        workspace, missing = best
        key = f"workspace:{getattr(workspace, 'id', getattr(workspace, 'name', '?'))}"
        suggestion = Suggestion(
            key=key,
            title=f"Restaurar contexto “{getattr(workspace, 'name', 'workspace')}”?",
            body=(
                f"Neste mesmo tipo de atividade você costuma usar também: {', '.join(missing)}. "
                "Posso trazer essas janelas de volta ao foco."
            ),
            category=context.category,
            confidence=0.72,
            source="pattern",
            expires_at=self.clock() + 900,
            payload={"workspace_id": getattr(workspace, "id", None), "missing": missing},
        )
        return Decision(
            kind="SUGGEST",
            rationale=f"workspace compatível com apps ausentes: {', '.join(missing)}",
            confidence=0.72,
            suggestion=suggestion,
        )

    # -- semantic rules ---------------------------------------------------
    def _semantic_context(self):
        if self.semantic_provider is None:
            return None
        try:
            return self.semantic_provider()
        except Exception:  # noqa: BLE001 - semantics must never break decisions
            log.exception("semantic provider failed")
            return None

    def _semantic_project_return(self, context, state, recent_events, memories) -> Decision | None:
        """Back in a known project after days away: offer the previous context."""
        semantic = self._semantic_context()
        if semantic is None or not getattr(semantic, "project", ""):
            return None
        if getattr(semantic, "project_gap_days", 0.0) < 2.0:
            return None
        if getattr(semantic, "confidence", 0.0) < 0.6:
            return None
        project = semantic.project
        days = int(round(semantic.project_gap_days))
        technologies = ", ".join(getattr(semantic, "technologies", [])[:3]) or "sem stack identificada"
        suggestion = Suggestion(
            key=f"semantic:project:{project}",
            title=f"Contexto anterior de “{project}” encontrado",
            body=(
                f"Você não trabalha em {project} há {days} dias. O último contexto era "
                f"{getattr(semantic, 'activity', 'atividade').lower()} ({technologies}). "
                "Quer retomar esse contexto?"
            ),
            category=getattr(semantic, "category", context.category),
            confidence=0.7,
            source="semantic",
            expires_at=self.clock() + 1800,
            payload={"project": project, "gap_days": round(semantic.project_gap_days, 1)},
        )
        return Decision(
            kind="SUGGEST",
            rationale=f"projeto {project} reaberto após {days} dias",
            confidence=0.7,
            suggestion=suggestion,
        )

    def _semantic_reference(self, context, state, recent_events, memories) -> Decision | None:
        """A technical reference is open next to code with a known project."""
        semantic = self._semantic_context()
        if semantic is None:
            return None
        reference = getattr(semantic, "reference", "")
        project = getattr(semantic, "project", "")
        if not reference or not project:
            return None
        if getattr(semantic, "confidence", 0.0) < 0.55:
            return None
        if getattr(semantic, "category", "") not in {"coding", "terminal"}:
            return None
        suggestion = Suggestion(
            key=f"semantic:reference:{project}:{reference[:40]}",
            title=f"Associar esta referência a “{project}”?",
            body=(
                f"Você está alternando entre código e a referência “{reference[:80]}”. "
                "Posso registrar isso nas notas do projeto."
            ),
            category=getattr(semantic, "category", context.category),
            confidence=0.66,
            source="semantic",
            expires_at=self.clock() + 1200,
            payload={"project": project, "reference": reference},
        )
        return Decision(
            kind="SUGGEST",
            rationale=f"referência {reference[:40]} ao lado do projeto {project}",
            confidence=0.66,
            suggestion=suggestion,
        )

    # -- chat -------------------------------------------------------------
    def build_context_prompt(self, context: ActivityContext | None, memories: list[MemoryRecord]) -> str:
        lines = [SYSTEM_PROMPT, "", "CONTEXTO OBSERVADO:"]
        if context:
            lines.append(f"- categoria inferida: {context.category} (confiança {context.confidence:.2f})")
            lines.append(f"- janela ativa: {context.window_title or 'desconhecida'}")
            lines.append(f"- apps recentes: {', '.join(context.apps) or 'nenhum'}")
        else:
            lines.append("- nenhum contexto no momento")
        lines.append("")
        lines.append("MEMÓRIAS RELEVANTES:")
        if memories:
            for record in memories[:8]:
                lines.append(f"- [{record.kind}] {record.key}: {record.value} (conf. {record.confidence:.2f})")
        else:
            lines.append("- nenhuma memória relevante")
        lines.append("")
        lines.append("Responda com base apenas nisso.")
        return "\n".join(lines)

    def chat(self, question: str, context: ActivityContext | None, memories: list[MemoryRecord] | None = None) -> dict[str, Any]:
        memories = memories or []
        system = self.build_context_prompt(context, memories)
        messages = [{"role": "user", "content": question}]
        started = time.perf_counter()
        try:
            if not self.config.allow_remote and self.config.provider != "local":
                raise ProviderError("provider remoto desativado (allow_remote = false)")
            answer = self.provider.complete(system, messages, max_tokens=self.config.max_tokens)
            error = ""
        except ProviderError as exc:
            self.last_error = str(exc)
            log.warning("provider failed: %s", exc)
            answer = (
                "Não consegui falar com o provedor configurado. "
                f"Detalhe: {exc}. O contexto e as memórias continuam disponíveis."
            )
            error = str(exc)
        return {
            "answer": answer,
            "provider": self.provider.name,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": error,
            "grounded_on": [record.id for record in memories[:8] if record.id],
        }
