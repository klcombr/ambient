import unittest

from ambient.actions.registry import ActionEngine
from ambient.actions.tools import build_registry
from ambient.config import ActionsConfig, IntelligenceConfig, ProactiveConfig
from ambient.context.engine import WindowState
from ambient.events import EventBus
from ambient.intelligence.engine import IntelligenceEngine
from ambient.intelligence.providers import LocalProvider
from ambient.models import ActivityContext, AppSession, Decision, Suggestion, WindowInfo
from ambient.patterns.store import Workspace


def workspace(id_=1, name="estudo", category="study", apps=("zathura", "obsidian")):
    return Workspace(id=id_, name=name, category=category, apps=list(apps), created_at=0.0, updated_at=0.0, uses=2)


def state(open_apps, seconds=120):
    return WindowState(
        current=WindowInfo(address="0x1", app_class=open_apps[0] if open_apps else "", title="x"),
        session=AppSession(
            app_class=open_apps[0] if open_apps else "",
            title="x", address="0x1", started_at=0.0, last_seen=float(seconds),
        ),
        open_apps=list(open_apps),
    )


class WorkspaceSuggestionTest(unittest.TestCase):
    def engine(self, workspaces):
        return IntelligenceEngine(
            provider=LocalProvider(),
            config=IntelligenceConfig(),
            proactive=ProactiveConfig(min_confidence=0.5),
            clock=lambda: 1000.0,
            workspace_provider=lambda: workspaces,
        )

    def test_suggests_restoring_missing_apps(self):
        context = ActivityContext(category="study", label="Estudando", confidence=0.85, apps=["zathura"])
        decision = self.engine([workspace()]).decide(context, state(["zathura"]))
        self.assertEqual(decision.kind, "SUGGEST")
        self.assertTrue(decision.suggestion.key.startswith("workspace:"))
        self.assertEqual(decision.suggestion.payload["workspace_id"], 1)
        self.assertIn("obsidian", decision.suggestion.payload["missing"])

    def test_no_suggestion_when_all_apps_open(self):
        context = ActivityContext(category="study", label="Estudando", confidence=0.85, apps=["zathura"])
        decision = self.engine([workspace()]).decide(context, state(["zathura", "obsidian"]))
        self.assertEqual(decision.kind, "IGNORE")

    def test_category_must_match(self):
        context = ActivityContext(category="coding", label="Dev", confidence=0.85, apps=["code"])
        decision = self.engine([workspace()]).decide(context, state(["code"]))
        self.assertEqual(decision.kind, "IGNORE")


class RestoreToolTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.focused = []
        self.config = ActionsConfig()

    def registry(self, provider=None, clients=("zathura", "obsidian"), focus=lambda app: True):
        def do_focus(app):
            self.focused.append(app)
            return focus(app)

        return build_registry(
            self.config,
            workspace_provider=provider or (lambda wid: workspace(wid).to_dict()),
            list_clients=lambda: [
                WindowInfo(address=f"0x{i}", app_class=app, title="x") for i, app in enumerate(clients)
            ],
            focus=do_focus,
        )

    def test_focuses_only_open_windows(self):
        result = self.registry(clients=("zathura",)).get("restore_workspace").handler({"workspace_id": 1})
        self.assertTrue(result["ok"])
        self.assertEqual(result["focused"], ["zathura"])
        self.assertEqual(result["skipped"], ["obsidian"])
        self.assertEqual(self.focused, ["zathura"])

    def test_reports_failure_when_nothing_open(self):
        result = self.registry(clients=()).get("restore_workspace").handler({"workspace_id": 1})
        self.assertFalse(result["ok"])
        self.assertIn("nenhuma janela", result["detail"])

    def test_missing_workspace(self):
        result = self.registry(provider=lambda _wid: None).get("restore_workspace").handler({"workspace_id": 99})
        self.assertFalse(result["ok"])

    def test_policy_requires_confirmation_and_permission(self):
        registry = self.registry()
        engine = ActionEngine(registry, ActionsConfig(), EventBus())
        action, errors = engine.request("restore_workspace", {"workspace_id": 1})
        self.assertEqual(errors, [])
        self.assertEqual(action.status, "pending")
        self.assertTrue(action.requires_confirmation)

    def test_permission_revocation_blocks_execution(self):
        registry = self.registry()
        config = ActionsConfig(granted_permissions=[])
        engine = ActionEngine(registry, config, EventBus())
        action, errors = engine.request("restore_workspace", {"workspace_id": 1})
        self.assertIsNone(action)
        self.assertIn("permissões não concedidas", errors[0])


class Brain:
    """Minimal intelligence stub returning a real Decision object."""

    def __init__(self, key="workspace:1", category="study"):
        self.decision = Decision(
            kind="SUGGEST",
            rationale="stub",
            confidence=0.9,
            suggestion=Suggestion(key=key, title="t", body="b", category=category, confidence=0.9),
        )

    def decide(self, context, state, recent_events=None, memories=None):
        return self.decision


class FeedbackSuppressionTest(unittest.TestCase):
    def test_repeatedly_rejected_suggestion_is_not_repeated(self):
        from ambient.proactive.engine import ProactiveEngine

        engine = ProactiveEngine(
            bus=EventBus(),
            config=ProactiveConfig(debounce_seconds=0.0, cooldown_seconds=0.0, max_suggestions_per_hour=10),
            intelligence=Brain(),
            context_provider=lambda: ActivityContext(category="study", label="E", confidence=0.9),
            state_provider=lambda: state(["zathura"]),
            feedback_provider=lambda key: (0, 2),
        )
        self.assertIsNone(engine.evaluate_now())
        self.assertEqual(engine.stats()["suppressed"]["feedback"], 1)

    def test_dismiss_records_rejection(self):
        from ambient.proactive.engine import ProactiveEngine

        recorded = []
        engine = ProactiveEngine(
            bus=EventBus(),
            config=ProactiveConfig(debounce_seconds=0.0, cooldown_seconds=0.0),
            intelligence=Brain(key="predict:kitty", category="coding"),
            context_provider=lambda: ActivityContext(category="coding", label="Dev", confidence=0.9),
            state_provider=lambda: state(["code"]),
            feedback_recorder=lambda key, accepted: recorded.append((key, accepted)),
        )
        suggestion = engine.evaluate_now()
        self.assertTrue(engine.dismiss(suggestion.id))
        self.assertEqual(recorded, [("predict:kitty", False)])


class PredictedNextRuleTest(unittest.TestCase):
    def test_requires_settled_session_and_strong_prediction(self):
        from ambient.models import Prediction

        def prediction(confidence=0.8):
            return Prediction(
                next_app="kitty", category="coding", label="voltar para kitty",
                confidence=confidence, rationale="3 dias", pattern_key="seq:code->kitty",
            )

        engine = IntelligenceEngine(
            provider=LocalProvider(),
            config=IntelligenceConfig(),
            proactive=ProactiveConfig(min_confidence=0.5),
            clock=lambda: 1000.0,
            prediction_provider=lambda: [prediction(0.8)],
        )
        context = ActivityContext(category="coding", label="Dev", confidence=0.85, apps=["code"], app="code")
        fresh = engine.decide(context, state(["code"], seconds=10))
        self.assertEqual(fresh.kind, "IGNORE")
        settled = engine.decide(context, state(["code"], seconds=600))
        self.assertEqual(settled.kind, "SUGGEST")
        self.assertIn("predict:kitty", settled.suggestion.key)

    def test_low_confidence_prediction_is_not_used(self):
        from ambient.models import Prediction

        engine = IntelligenceEngine(
            provider=LocalProvider(),
            config=IntelligenceConfig(),
            proactive=ProactiveConfig(min_confidence=0.5),
            prediction_provider=lambda: [Prediction(
                next_app="kitty", category="coding", label="x", confidence=0.6,
                rationale="r", pattern_key="k",
            )],
        )
        context = ActivityContext(category="coding", label="Dev", confidence=0.85, apps=["code"], app="code")
        self.assertEqual(engine.decide(context, state(["code"], seconds=600)).kind, "IGNORE")


if __name__ == "__main__":
    unittest.main()
