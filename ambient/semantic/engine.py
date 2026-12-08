"""Semantic Engine: orchestration of sources, interpreter, graph and memory."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict
from typing import Any, Callable

from ..config import SemanticConfig
from ..context.engine import WindowState
from ..models import ActivityContext
from .graph import ContextGraph
from .interpreter import SemanticInterpreter
from .models import Fact, SemanticContext
from .sources import SourceInput, SourceRegistry
from .sources.browser import BrowserSource
from .sources.document import DocumentSource
from .sources.explicit import ExplicitSource
from .sources.project import ProjectIndex, ProjectSource
from .sources.window import WindowSource

log = logging.getLogger("ambient.semantic")

SHARED_TTL_SECONDS = 30 * 60


class SemanticEngine:
    def __init__(
        self,
        config: SemanticConfig,
        graph: ContextGraph,
        memory=None,
        registry: SourceRegistry | None = None,
        interpreter: SemanticInterpreter | None = None,
        project_index: ProjectIndex | None = None,
        clock: Callable[[], float] = time.time,
        preference_provider: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self.config = config
        self._lock = threading.RLock()
        self.preference_provider = preference_provider
        self.graph = graph
        self.memory = memory
        self.clock = clock
        self.project_index = project_index or ProjectIndex(config, clock=clock)
        self.registry = registry or SourceRegistry([
            WindowSource(enabled="window" in config.sources),
            ProjectSource(self.project_index, enabled="project" in config.sources),
            DocumentSource(enabled="document" in config.sources),
            BrowserSource(enabled="browser" in config.sources),
            ExplicitSource(config, enabled="explicit" in config.sources),
        ])
        self.explicit = self.registry.get("explicit")
        self.interpreter = interpreter or SemanticInterpreter(clock=clock, min_confidence=config.min_confidence)
        self.current: SemanticContext | None = None
        self.last_update_at = 0.0
        self.updates = 0
        self.refusals = 0
        self._shared: list[dict[str, Any]] = []
        self._last_key = ""
        self._last_persist = 0.0
        self._project_seen: dict[str, float] = {}

    # -- update -----------------------------------------------------------
    def update(
        self,
        context: ActivityContext | None,
        state: WindowState | None,
        force: bool = False,
        now: float | None = None,
    ) -> SemanticContext | None:
        if not self.config.enabled:
            return None
        stamp = now if now is not None else self.clock()
        if state is None:
            return self.current
        with self._lock:
            return self._update(context, state, stamp, force)

    def _update(
        self,
        context: ActivityContext | None,
        state: WindowState,
        stamp: float,
        force: bool,
    ) -> SemanticContext | None:
        self._expire_shared(stamp)
        data = SourceInput(context=context, state=state, shared=list(self._shared), clock=self.clock)
        facts = self.registry.collect(data)
        facts.extend(self._preference_facts())
        base_category = context.category if context else "unknown"
        gap_days = self._project_gap(facts, stamp)
        semantic = self.interpreter.interpret(
            facts,
            base_category=base_category,
            gap_days=gap_days,
            shared=any(not item.get("stale") for item in self._shared),
        )
        self.updates += 1
        self.last_update_at = stamp
        if semantic is None:
            self.refusals += 1
            # Keep the previous description only while it is still relevant.
            if self.current is not None and stamp - self.current.timestamp > 300:
                self.current = None
            return self.current

        previous_key = self._last_key
        self.current = semantic
        self._last_key = semantic.key()
        self._persist(semantic, stamp, force=force or previous_key != semantic.key())
        if semantic.project:
            # Enables "back after N days" without depending on the graph's clock.
            self._project_seen[semantic.project] = stamp
        return semantic

    def _preference_facts(self) -> list[Fact]:
        """Only confirmed preferences become evidence; inferences never do."""
        if self.preference_provider is None:
            return []
        try:
            items = self.preference_provider() or []
        except Exception:  # noqa: BLE001 - a preference lookup must never break semantics
            log.exception("preference provider failed")
            return []
        out: list[Fact] = []
        for item in items:
            kind = str(item.get("kind") or "")
            value = str(item.get("value") or "")
            if kind not in {"activity", "project"} or not value:
                continue
            out.append(Fact(
                kind=kind,
                value=value,
                source="preference",
                evidence=str(item.get("evidence") or "preferência confirmada"),
                confidence=float(item.get("confidence", 0.7)),
                fact=False,
                meta={
                    "label": item.get("label", value),
                    "category": item.get("category", value),
                },
            ))
        return out

    def _project_gap(self, facts, stamp: float) -> float:
        project_fact = next((fact for fact in facts if fact.kind == "project"), None)
        if project_fact is None:
            return 0.0
        last = self._project_seen.get(project_fact.value) or self.graph.last_seen("project", project_fact.value)
        if not last:
            return 0.0
        return max(0.0, (stamp - last) / 86400)

    def _persist(self, semantic: SemanticContext, stamp: float, force: bool) -> None:
        """Graph + memory writes. Throttled: the graph is not a per-second log."""
        if not force and stamp - self._last_persist < 60:
            return
        self._last_persist = stamp
        try:
            if semantic.project:
                self.graph.upsert_node("project", semantic.project, {
                    "branch": semantic.branch,
                    "path": self._project_path(semantic.project),
                })
                self.graph.link(("project", semantic.project), ("activity", semantic.activity), "envolve")
                for technology in semantic.technologies:
                    self.graph.link(("project", semantic.project), ("technology", technology), "usa")
                if semantic.application:
                    self.graph.link(("project", semantic.project), ("app", semantic.application), "aberto_em")
            for technology in semantic.technologies:
                if semantic.application:
                    self.graph.link(("app", semantic.application), ("technology", technology), "presente_em")
        except Exception:  # noqa: BLE001 - graph must never block interpretation
            log.exception("graph update failed")

        if semantic.project and semantic.confidence >= 0.6 and self.memory is not None:
            try:
                summary = ", ".join(semantic.technologies[:4]) or "sem stack identificada"
                self.memory.remember(
                    kind="project",
                    category="project",
                    key=f"project:{semantic.project}",
                    value=f"projeto {semantic.project} · {summary} · atividade: {semantic.activity.lower()}",
                    confidence=semantic.confidence,
                    source="semantic",
                    tags=[semantic.project, *semantic.technologies[:3]],
                    ttl_seconds=60 * 60 * 24 * 120,
                )
            except Exception:  # noqa: BLE001
                log.exception("project memory write failed")

    def _project_path(self, name: str) -> str:
        project = self.project_index.by_name(name)
        return project.path if project else ""

    # -- explicit sharing -------------------------------------------------
    def _expire_shared(self, stamp: float) -> None:
        kept = []
        for item in self._shared:
            age = stamp - float(item.get("at", stamp))
            if age > SHARED_TTL_SECONDS:
                continue
            item["stale"] = age > 600
            kept.append(item)
        self._shared = kept

    def share(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Accept explicit context. Returns what was accepted (never silent)."""
        with self._lock:
            return self._share(kind, payload)

    def _share(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        kind = (kind or "text").strip().lower()
        item: dict[str, Any] = {"kind": kind, "at": self.clock()}
        if kind == "text":
            text = str(payload.get("text") or "").strip()
            if not text:
                raise ValueError("texto vazio")
            item["text"] = text[:4000]
            value = f"texto compartilhado: {text[:120]}"
        elif kind == "project":
            name = str(payload.get("name") or "").strip()
            if not name:
                raise ValueError("informe o nome do projeto")
            item["name"] = name[:80]
            self.graph.upsert_node("project", item["name"], {"shared": True})
            value = f"projeto atual informado: {item['name']}"
        elif kind == "url":
            url = str(payload.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                raise ValueError("apenas URLs http(s)")
            item["url"] = url[:1000]
            value = f"referência compartilhada: {url[:160]}"
        elif kind == "file":
            raw_path = str(payload.get("path") or "").strip()
            if not raw_path:
                raise ValueError("informe o caminho do arquivo")
            if self.explicit is None:
                raise ValueError("fonte 'explicit' desativada")
            info = self.explicit.read_shared_file(raw_path)  # type: ignore[attr-defined]
            item.update({"path": info["path"], "name": info["name"]})
            if info.get("image"):
                value = f"imagem compartilhada: {info['name']} (metadados apenas)"
            else:
                text = str(info.get("text") or "")
                item["text"] = text[:4000]
                value = f"arquivo compartilhado: {info['name']} ({len(text)} caracteres lidos)"
        else:
            raise ValueError("tipo de compartilhamento inválido (text, project, url, file)")

        self._shared.append(item)
        self._shared = self._shared[-8:]
        if self.memory is not None:
            self.memory.remember(
                kind="context",
                category="shared",
                key=f"shared:{kind}",
                value=value[:400],
                confidence=1.0,
                source="user",
                tags=[kind],
                ttl_seconds=60 * 60 * 24 * 14,
            )
        return {"accepted": True, "kind": kind, "value": value, "expires_in_seconds": SHARED_TTL_SECONDS}

    def shared_items(self) -> list[dict[str, Any]]:
        with self._lock:
            self._expire_shared(self.clock())
            return [
                {key: value for key, value in item.items() if key != "text"}
                for item in self._shared
            ]

    def clear_shared(self) -> int:
        with self._lock:
            count = len(self._shared)
            self._shared = []
            return count

    # -- sources ----------------------------------------------------------
    def set_source_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        changed = self.registry.set_enabled(name, enabled)
        if not changed and enabled:
            source = self.registry.get(name)
            detail = getattr(source, "last_error", "fonte indisponível") if source else "fonte desconhecida"
            raise ValueError(f"não foi possível ativar '{name}': {detail}")
        if not changed:
            raise ValueError(f"fonte desconhecida: {name}")
        names = {source.name for source in self.registry.enabled_sources()}
        self.config.sources = sorted(names)
        return self.sources_state()

    def sources_state(self) -> list[dict[str, Any]]:
        return [dict(item, **{"is_enabled": item["enabled"]}) for item in self.registry.describe()]

    def graph_snapshot(self) -> dict[str, Any]:
        return self.graph.summary(self.config.graph_limit)

    def explain(self, kind: str, name: str) -> dict[str, Any] | None:
        return self.graph.explain(kind, name)

    # -- read model -------------------------------------------------------
    def stats(self) -> dict[str, Any]:
        current = self.current.to_dict() if self.current else None
        return {
            "enabled": self.config.enabled,
            "current": current,
            "confidence": current["confidence"] if current else 0.0,
            "updates": self.updates,
            "refusals": self.refusals,
            "last_update_at": self.last_update_at,
            "sources": self.sources_state(),
            "shared": self.shared_items(),
            "graph": self.graph_snapshot(),
            "projects": [project.to_dict() for project in self.project_index.refresh()[:6]],
            "roots": [str(root) for root in self.project_index.roots()],
            "allow_llm": self.config.allow_llm,
        }

    def as_payload(self) -> dict[str, Any]:
        return {
            "context": self.current.to_dict() if self.current else None,
            "sources": self.sources_state(),
            "graph": self.graph_snapshot(),
            "shared": self.shared_items(),
            "roots": [str(root) for root in self.project_index.roots()],
            "projects": [project.to_dict() for project in self.project_index.refresh()[:6]],
            "allow_llm": self.config.allow_llm,
        }
