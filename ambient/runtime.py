"""Runtime: the only place where modules are wired together.

Dependency direction is strictly:
    integrations -> context -> interpreter -> memory / patterns / intelligence
                 -> proactive -> actions
with every module exchanging `models` values and `events` only.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from . import events as ev
from . import paths
from .actions.capabilities import CapabilityManager
from .actions.registry import ActionEngine
from .actions.tools import build_registry
from .config import Config
from .context.engine import ContextCoordinator, ContextEngine
from .events import Event, EventBus
from .intelligence.engine import IntelligenceEngine
from .intelligence.predictor import IntentPredictor
from .intelligence.providers import build_provider
from .intelligence.scoring import SuggestionScorer
from .interaction.ask import AskEngine
from .interaction.preferences import PreferenceLearner
from .interaction.store import InteractionStore
from .interpreter.engine import ContextInterpreter
from .memory.engine import MemoryEngine
from .memory.store import MemoryStore
from .models import ActivityContext, Pattern, Prediction, Suggestion
from .patterns.engine import PatternConfig, PatternEngine
from .patterns.store import PatternStore
from .presence import PresenceNotifier
from .proactive.engine import ProactiveEngine
from .semantic.engine import SemanticEngine
from .semantic.graph import ContextGraph
from .system.diagnostics import doctor as run_doctor
from .system.idle import IdleMonitor
from .system.onboarding import Onboarding
from .system.service_manager import ServiceManager
from .system.settings import RuntimeSettings

log = logging.getLogger("ambient.runtime")


class AmbientRuntime:
    def __init__(self, config: Config, clock=time.time) -> None:
        self.config = config
        self.clock = clock
        # Interface toggles survive restarts: stored values win over the TOML.
        self.settings = RuntimeSettings(paths.state_dir() / "settings.json", clock=clock)
        self.settings.apply(config)
        self.bus = EventBus()

        self.store = MemoryStore(config.db_path(), clock=clock)
        self.memory = MemoryEngine(self.store, self.bus, config.memory, clock=clock)

        self.patterns_store = PatternStore(config.db_path(), clock=clock)
        self.patterns = PatternEngine(
            self.patterns_store,
            PatternConfig(**vars(config.patterns)),
            clock=clock,
        )
        self.predictor = IntentPredictor(clock=clock)

        self.interpreter = ContextInterpreter(clock=clock)
        self.context = ContextEngine(self.bus, config, clock=clock)
        self.coordinator = ContextCoordinator(self.bus, self.context, self.interpreter, clock=clock)

        self.provider = build_provider(config.intelligence)
        self.graph = ContextGraph(config.db_path(), clock=clock)

        self.interaction_store = InteractionStore(config.db_path(), clock=clock)
        self.preferences = PreferenceLearner(self.interaction_store, config.interaction, clock=clock)
        self.semantic = SemanticEngine(
            config.semantic,
            self.graph,
            memory=self.memory,
            clock=clock,
            preference_provider=self.preferences.as_semantic_facts,
        )
        self.ask = AskEngine(
            self.bus,
            config.interaction,
            self.interaction_store,
            self.preferences,
            clock=clock,
        )
        self.scorer = SuggestionScorer(
            feedback_provider=self.patterns.feedback,
            prefix_provider=self.patterns.feedback_prefixes,
            preference_provider=self.preferences.as_map,
            clock=clock,
        )
        self.idle = IdleMonitor(self.bus, config.idle, clock=clock)
        self.service = ServiceManager(config.system)
        self.onboarding = Onboarding(config, self.service)
        self.intelligence = IntelligenceEngine(
            provider=self.provider,
            config=config.intelligence,
            proactive=config.proactive,
            memory=self.memory,
            clock=clock,
            pattern_provider=self.patterns.patterns,
            prediction_provider=self.predictions,
            workspace_provider=self.patterns.workspaces,
            semantic_provider=lambda: self.semantic.current,
        )
        self.registry = build_registry(
            config.actions,
            workspace_provider=self._workspace_payload,
            list_clients=self.context.client.clients,
        )
        self.capabilities = CapabilityManager(self.registry, config.actions)
        try:
            self.capabilities.load()
        except Exception:  # noqa: BLE001 - a broken capability dir must not block startup
            log.exception("capability discovery failed")

        self.actions = ActionEngine(
            self.registry,
            config.actions,
            self.bus,
            clock=clock,
            auto_approve_low_risk=config.actions.auto_approve_low_risk,
        )
        self.proactive = ProactiveEngine(
            bus=self.bus,
            config=config.proactive,
            intelligence=self.intelligence,
            context_provider=lambda: self.coordinator.current,
            state_provider=self.context.state,
            action_for=self._action_for_suggestion,
            clock=clock,
            feedback_provider=self.patterns.feedback,
            feedback_recorder=self.patterns.record_feedback,
            scorer=self.scorer,
        )
        self.presence = PresenceNotifier(self.bus, config.presence, clock=clock)

        self.started_at = clock()
        self._running = False
        self._tick_thread: threading.Thread | None = None
        self._ctx_started = clock()
        self._usage_started = clock()
        self._usage_app = ""
        self._action_suggestions: dict[str, str] = {}

        self.bus.subscribe(ev.Names.CONTEXT_CHANGED, self._on_context_changed)
        self.bus.subscribe(ev.Names.ACTIVE_WINDOW_CHANGED, self._on_window_changed)
        self.bus.subscribe(ev.Names.IDLE_CHANGED, self._on_idle_changed)
        self.bus.subscribe(ev.Names.APPLICATION_CLOSED, lambda _e: self._flush_usage(self.clock()))
        self.bus.subscribe(
            [ev.Names.ACTION_COMPLETED, ev.Names.ACTION_REJECTED, ev.Names.ACTION_FAILED],
            self._on_action_outcome,
        )

    # -- lifecycle --------------------------------------------------------
    def start(self) -> str:
        backend = self.context.start()
        self._running = True
        self._ctx_started = self.clock()
        self._usage_started = self.clock()
        self.idle.start()
        self._tick_thread = threading.Thread(target=self._tick_loop, name="ambient-tick", daemon=True)
        self._tick_thread.start()
        self.bus.publish(
            ev.Names.MONITORING_STATE_CHANGED,
            {"enabled": self.config.monitor.enabled, "backend": backend},
            source="runtime",
        )
        log.info("ambient runtime started (backend=%s)", backend)
        return backend

    def stop(self) -> None:
        self._running = False
        # Cancel the debounce timer first: it must not evaluate against closed stores.
        self.proactive.shutdown()
        thread, self._tick_thread = self._tick_thread, None
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        now = self.clock()
        self._flush_usage(now)
        self._record_context_delta(now)
        self.idle.stop()
        self.context.stop()
        self.interaction_store.close()
        self.patterns_store.close()
        self.graph.close()
        self.store.close()

    # -- accumulation -----------------------------------------------------
    def _ongoing_context(self) -> ActivityContext | None:
        return self.coordinator.current

    def _record_context_delta(self, now: float) -> None:
        context = self._ongoing_context()
        if context is None or not self.context.enabled() or self.idle.state.idle:
            self._ctx_started = now
            return
        seconds = now - self._ctx_started
        if seconds < 1:
            return
        self._ctx_started = now
        self.memory.record_context(context, seconds=min(seconds, 3600))

    def _flush_usage(self, now: float) -> None:
        seconds = now - self._usage_started
        self._usage_started = now
        if not self._usage_app or seconds <= 0 or not self.context.enabled() or self.idle.state.idle:
            return
        self.memory.record_app_usage(self._usage_app, min(seconds, 3600))

    def _on_window_changed(self, event: Event) -> None:
        now = self.clock()
        self._flush_usage(now)
        self.idle.report_activity("janela")
        window = event.payload.get("window") or {}
        self._usage_app = str(window.get("app_class") or "")
        if not self.idle.state.idle:
            # Semantic context follows window changes, not only category changes.
            self.semantic.update(self.coordinator.current, self.context.state(), now=now)

    def _on_context_changed(self, event: Event) -> None:
        now = self.clock()
        self._record_context_delta(now)
        context = self._ongoing_context()
        if context is None:
            return
        if self.idle.state.idle:
            return   # an empty desk must not become a habit or a memory
        self.memory.record_inference(context)
        self.patterns.record_context(context)
        self.semantic.update(context, self.context.state(), now=now)
        self._maybe_ask()

    def _on_idle_changed(self, event: Event) -> None:
        idle = bool(event.payload.get("idle"))
        now = self.clock()
        if idle:
            # Close the current slices so the away time is never counted.
            self._flush_usage(now)
            self._record_context_delta(now)
            self._usage_app = ""
        else:
            self._usage_started = now
            self._ctx_started = now
        self.patterns.set_paused(idle)
        self.proactive.set_paused(idle)
        if not idle:
            # Back at the desk: one chance to ask about continuing, if allowed.
            self._maybe_ask(trigger="resume")

    def _tick_loop(self) -> None:
        first = True
        while self._running:
            if not first:
                time.sleep(60)
            first = False
            if not self._running:
                break
            try:
                now = self.clock()
                if not self.idle.state.idle:
                    self._record_context_delta(now)
                    self._flush_usage(now)
                    self.semantic.update(self._ongoing_context(), self.context.state(), now=now)
                    self._maybe_ask()
                self.memory.maybe_purge()
                if self.config.patterns.enabled:
                    self.patterns.patterns()
            except Exception:  # noqa: BLE001
                log.exception("tick failed")

    def _maybe_ask(self, trigger: str = "context") -> None:
        """Non-blocking: a question never waits for an answer."""
        try:
            self.ask.evaluate(self.coordinator.current, self.semantic.current, trigger=trigger)
        except Exception:  # noqa: BLE001 - asking must never break observation
            log.exception("ask evaluation failed")

    # -- learning ---------------------------------------------------------
    def predictions(self) -> list[Prediction]:
        state = self.context.state()
        return self.predictor.predict(
            self.coordinator.current,
            self.patterns.patterns(),
            state.open_apps,
        )

    def _workspace_payload(self, workspace_id: int) -> dict[str, Any] | None:
        workspace = self.patterns.workspace(int(workspace_id))
        return workspace.to_dict() if workspace else None

    def _on_action_outcome(self, event: Event) -> None:
        action = event.payload.get("action") or {}
        if event.name == ev.Names.ACTION_FAILED:
            self._action_suggestions.pop(str(action.get("id")), None)
            return
        key = self._action_suggestions.pop(str(action.get("id")), None)
        if not key:
            return
        if event.name == ev.Names.ACTION_COMPLETED:
            self.patterns.record_feedback(key, True)
            if action.get("tool") == "restore_workspace":
                workspace_id = (action.get("params") or {}).get("workspace_id")
                if isinstance(workspace_id, int):
                    self.patterns_store.touch_workspace(workspace_id)
        elif event.name == ev.Names.ACTION_REJECTED:
            self.patterns.record_feedback(key, False)

    # -- assistance flows -------------------------------------------------
    def _action_for_suggestion(self, suggestion: Suggestion):
        """Attach a concrete, confirmation-gated action to a suggestion."""
        action = None
        if suggestion.key.startswith("docs_capture"):
            reference = suggestion.body.split('"')
            text = reference[1] if len(reference) > 2 else suggestion.title
            action, errors = self.actions.request(
                "append_note",
                {"text": f"referência consultada: {text}"},
                reason=suggestion.title,
                source="proactive",
            )
            if errors:
                log.warning("could not attach action: %s", errors)
                return None
        elif suggestion.key.startswith("workspace:"):
            workspace_id = suggestion.payload.get("workspace_id")
            if not isinstance(workspace_id, int):
                return None
            action, errors = self.actions.request(
                "restore_workspace",
                {"workspace_id": workspace_id},
                reason=suggestion.title,
                source="proactive",
            )
            if errors:
                log.warning("could not attach restore action: %s", errors)
                return None
        elif suggestion.key.startswith("semantic:reference:"):
            reference = str(suggestion.payload.get("reference") or "")
            project = str(suggestion.payload.get("project") or "projeto atual")
            if not reference:
                return None
            action, errors = self.actions.request(
                "append_note",
                {"text": f"referência de {project}: {reference[:200]}"},
                reason=suggestion.title,
                source="proactive",
            )
            if errors:
                log.warning("could not attach reference note: %s", errors)
                return None
        if action is not None:
            self._action_suggestions[action.id] = suggestion.key
        return action

    def analyze(self) -> dict[str, Any]:
        suggestion = self.proactive.evaluate_now(force=True)
        context = self.coordinator.current
        return {
            "context": context.to_dict() if context else None,
            "suggestion": suggestion.to_dict() if suggestion else None,
            "decision": self.proactive.decisions[-1] if self.proactive.decisions else None,
            "predictions": [p.to_dict() for p in self.predictions()],
        }

    def chat(self, message: str) -> dict[str, Any]:
        context = self.coordinator.current
        memories = self.memory.relevant_for(context) if context else self.memory.recall(limit=6)
        return self.intelligence.chat(message, context, memories)

    # -- workspaces -------------------------------------------------------
    def workspaces(self) -> list[dict[str, Any]]:
        return [workspace.to_dict() for workspace in self.patterns.workspaces()]

    def save_workspace(self, name: str, apps: list[str] | None = None, category: str | None = None) -> dict[str, Any]:
        name = name.strip()
        if not name:
            raise ValueError("nome do workspace é obrigatório")
        state = self.context.state()
        chosen = sorted({app for app in (apps or state.open_apps) if app})
        if not chosen:
            raise ValueError("nenhuma janela aberta para salvar")
        context = self.coordinator.current
        workspace = self.patterns.save_workspace(name, category or (context.category if context else "unknown"), chosen)
        return workspace.to_dict()

    def delete_workspace(self, workspace_id: int) -> bool:
        return self.patterns.delete_workspace(workspace_id)

    def restore_workspace(self, workspace_id: int) -> tuple[dict[str, Any] | None, list[str]]:
        action, errors = self.actions.request(
            "restore_workspace",
            {"workspace_id": workspace_id},
            reason="restauração manual de workspace",
            source="user",
        )
        return (action.to_dict() if action else None), errors

    # -- capabilities -----------------------------------------------------
    def capabilities_summary(self) -> dict[str, Any]:
        return self.capabilities.summary()

    def reload_capabilities(self) -> dict[str, Any]:
        self.capabilities.load()
        return self.capabilities.summary()

    # -- semantic ---------------------------------------------------------
    def semantic_payload(self) -> dict[str, Any]:
        self.semantic.update(self.coordinator.current, self.context.state(), force=True)
        return self.semantic.as_payload()

    def share_context(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.semantic.share(kind, payload)
        self.semantic.update(self.coordinator.current, self.context.state(), force=True)
        return result

    def set_source_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        state = self.semantic.set_source_enabled(name, enabled)
        self.settings.set("semantic_sources", self.config.semantic.sources)
        return state

    # -- interaction ------------------------------------------------------
    def _semantic_preferences(self) -> list[dict[str, Any]]:
        return self.preferences.as_semantic_facts()

    def interaction_payload(self) -> dict[str, Any]:
        payload = self.ask.payload()
        payload["feedback"] = self.patterns.feedback_summary()[:12]
        payload["feedback_prefixes"] = self.patterns.feedback_prefixes()
        payload["settings_path"] = str(self.settings.path)
        return payload

    def set_interaction_enabled(self, enabled: bool) -> dict[str, Any]:
        self.ask.set_enabled(enabled)
        self.settings.set("ask_enabled", enabled)
        return self.interaction_payload()

    def configure_interaction(
        self,
        questions_per_hour: int | None = None,
        cooldown_seconds: float | None = None,
    ) -> dict[str, Any]:
        changes: dict[str, Any] = {}
        if questions_per_hour is not None:
            self.ask.set_frequency(int(questions_per_hour))
            changes["ask_per_hour"] = self.ask.config.questions_per_hour
        if cooldown_seconds is not None:
            self.ask.set_cooldown(float(cooldown_seconds))
            changes["ask_cooldown"] = self.ask.config.cooldown_seconds
        if changes:
            self.settings.set_many(changes)
        return self.interaction_payload()

    def answer_question(self, question_id: str, value: str) -> dict[str, Any]:
        return self.ask.answer(question_id, value)

    def dismiss_question(self, question_id: str) -> dict[str, Any]:
        return self.ask.dismiss(question_id)

    def record_voluntary_answer(
        self,
        pref_key: str,
        kind: str,
        value: str,
        label: str = "",
    ) -> dict[str, Any]:
        if not pref_key or not value:
            raise ValueError("pref_key e value são obrigatórios")
        preference = self.preferences.record_voluntary(pref_key, kind, value, label)
        self.bus.publish(ev.Names.PREFERENCE_LEARNED, {"preference": preference}, source="user")
        return preference

    def edit_preference(self, preference_id: int, changes: dict[str, Any]) -> dict[str, Any] | None:
        return self.preferences.edit(preference_id, **changes)

    def delete_preference(self, preference_id: int) -> bool:
        return self.preferences.delete(preference_id)

    def idle_state(self) -> dict[str, Any]:
        return self.idle.snapshot()

    def set_idle_enabled(self, enabled: bool) -> None:
        self.idle.set_enabled(enabled)
        if not enabled:
            self.patterns.set_paused(False)
            self.proactive.set_paused(False)
        self.settings.set("idle_enabled", enabled)

    def set_idle_threshold(self, seconds: float) -> float:
        value = self.idle.set_threshold(seconds)
        self.settings.set("idle_threshold", value)
        return value

    # -- system integration -----------------------------------------------
    def system_summary(self) -> dict[str, Any]:
        return self.service.summary()

    def system_logs(self, lines: int = 40) -> dict[str, Any]:
        return self.service.logs(lines)

    def system_action(self, action: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = body or {}
        if action == "start":
            status = self.service.start()
        elif action == "stop":
            status = self.service.stop()
        elif action == "restart":
            status = self.service.restart()
        elif action == "enable":
            status = self.service.enable(start_now=bool(body.get("start", True)))
        elif action == "disable":
            status = self.service.disable(stop_now=bool(body.get("stop", False)))
        elif action == "install":
            path = self.service.install()
            return {"ok": True, "unit_path": path, "status": self.service.summary()}
        else:
            raise ValueError(f"ação de serviço desconhecida: {action}")
        return {"ok": True, "status": status.to_dict(), "system": self.service.summary()}

    def doctor(self) -> dict[str, Any]:
        return run_doctor(self.config, self.service)

    def onboarding_state(self) -> dict[str, Any]:
        return self.onboarding.state()

    def complete_onboarding(self, choices: dict[str, Any]) -> dict[str, Any]:
        result = self.onboarding.complete(choices)
        self.patterns.set_paused(self.idle.state.idle)
        clean = result.get("choices") or {}
        self.settings.set_many({
            "monitoring": bool(clean.get("monitoring", self.config.monitor.enabled)),
            "proactive": bool(clean.get("proactive", self.config.proactive.enabled)),
            "idle_enabled": bool(clean.get("idle_detection", self.config.idle.enabled)),
        })
        return result

    def defer_onboarding(self) -> dict[str, Any]:
        return self.onboarding.choose_later()

    # -- control ----------------------------------------------------------
    def set_monitoring(self, enabled: bool) -> None:
        self.context.set_enabled(enabled)
        if not enabled:
            self._usage_app = ""
            self._ctx_started = self.clock()
        self.settings.set("monitoring", enabled)

    def set_silent(self, silent: bool) -> None:
        self.proactive.set_silent(silent)
        self.settings.set("silent", silent)

    def set_proactive(self, enabled: bool) -> None:
        self.proactive.set_enabled(enabled)
        self.settings.set("proactive", enabled)

    def set_presence(self, enabled: bool) -> None:
        self.presence.set_enabled(enabled)
        self.settings.set("presence", enabled)

    # -- read model -------------------------------------------------------
    def state(self) -> dict[str, Any]:
        context = self.coordinator.current
        window_state = self.context.state()
        actions_pending = self.actions.pending()
        patterns: list[Pattern] = self.patterns.patterns()
        return {
            "monitoring": {
                "enabled": self.config.monitor.enabled and self.context.enabled(),
                "backend": self.context._backend_name,
                "hyprland_socket": bool(self.context._source is not None),
            },
            "proactive": self.proactive.stats(),
            "context": context.to_dict() if context else None,
            "window": window_state.to_dict(),
            "memory": self.memory.stats(),
            "patterns": {
                "stats": self.patterns.stats(),
                "items": [pattern.to_dict() for pattern in patterns[:8]],
                "feedback": self.patterns.feedback_summary()[:8],
            },            "predictions": [prediction.to_dict() for prediction in self.predictions()],
            "workspaces": self.workspaces(),
            "capabilities": self.capabilities_summary(),
            "tool_count": len(self.registry.all()),
            "presence": self.presence.stats(),
            "suggestions": self.proactive.active_suggestions(),
            "actions": {"pending": actions_pending, "recent": self.actions.recent(10)},
            "provider": {
                "name": self.provider.name,
                "model": self.config.intelligence.model,
                "allow_remote": self.config.intelligence.allow_remote,
                "configured": self.config.intelligence.provider,
            },
            "counts": {
                "events": len(self.bus.recent(300)),
                "event_errors": self.bus.error_count,
                "suggestions": len(self.proactive.suggestions),
                "pending_actions": len(actions_pending),
            },
            "semantic": self.semantic.as_payload(),
            "interaction": self.interaction_payload(),
            "idle": self.idle.snapshot(),
            "system": self.service.summary(),
            "onboarding": self.onboarding.state(),
            "uptime_seconds": round(self.clock() - self.started_at, 1),
            "config_source": self.config.source_path,
        }

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.bus.recent(limit)

    def tools(self) -> list[dict[str, Any]]:
        return self.registry.schemas()

    def redacted_config(self) -> dict[str, Any]:
        return self.config.to_dict()
