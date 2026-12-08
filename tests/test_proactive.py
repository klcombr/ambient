import unittest

from ambient.config import ProactiveConfig
from ambient.context.engine import WindowState
from ambient.events import EventBus
from ambient.models import ActivityContext, AppSession, Decision, Suggestion, WindowInfo
from ambient.proactive.engine import ProactiveEngine
from ambient.intelligence.engine import IntelligenceEngine
from ambient.config import IntelligenceConfig
from ambient.intelligence.providers import LocalProvider


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class StubIntelligence:
    def __init__(self, keys=("k1",)):
        self.keys = list(keys)
        self.calls = 0

    def decide(self, context, state, recent_events=None, memories=None):
        self.calls += 1
        key = self.keys[min(self.calls - 1, len(self.keys) - 1)]
        return Decision(
            kind="SUGGEST",
            rationale="stub",
            confidence=0.9,
            suggestion=Suggestion(key=key, title="t", body="b", category="coding", confidence=0.9),
        )


def context():
    return ActivityContext(category="coding", label="Dev", confidence=0.9, apps=["code"])


def window_state():
    return WindowState(
        current=WindowInfo(address="0x1", app_class="code", title="main.py"),
        session=AppSession(app_class="code", title="main.py", address="0x1", started_at=0.0, last_seen=60.0),
    )


class ProactiveTest(unittest.TestCase):
    def make(self, intelligence=None, **overrides):
        config = ProactiveConfig(
            debounce_seconds=0.0,
            cooldown_seconds=overrides.pop("cooldown_seconds", 0.0),
            max_suggestions_per_hour=overrides.pop("max_suggestions_per_hour", 10),
            max_pending=overrides.pop("max_pending", 5),
            min_confidence=overrides.pop("min_confidence", 0.5),
            **overrides,
        )
        self.clock = Clock()
        bus = EventBus()
        engine = ProactiveEngine(
            bus=bus,
            config=config,
            intelligence=intelligence or StubIntelligence(),
            context_provider=context,
            state_provider=window_state,
            clock=self.clock,
        )
        self.events = []
        bus.subscribe("*", lambda e: self.events.append(e))
        return engine, bus

    def test_creates_suggestion_and_publishes_event(self):
        engine, _ = self.make()
        suggestion = engine.evaluate_now()
        self.assertIsNotNone(suggestion)
        self.assertIn("suggestion_created", [e.name for e in self.events])
        self.assertEqual(len(engine.active_suggestions()), 1)

    def test_global_cooldown_blocks_second_suggestion(self):
        engine, _ = self.make(StubIntelligence(keys=("a", "b")), cooldown_seconds=600)
        self.assertIsNotNone(engine.evaluate_now())
        self.clock.advance(10)
        self.assertIsNone(engine.evaluate_now())
        self.assertEqual(engine.stats()["suppressed"]["cooldown"], 1)
        self.clock.advance(700)
        self.assertIsNotNone(engine.evaluate_now())

    def test_dedupe_blocks_repeated_key(self):
        engine, _ = self.make()
        self.assertIsNotNone(engine.evaluate_now())
        self.clock.advance(30)
        self.assertIsNone(engine.evaluate_now())
        self.assertEqual(engine.stats()["suppressed"]["dedupe"], 1)

    def test_hourly_budget(self):
        engine, _ = self.make(StubIntelligence(keys=("a", "b", "c")), max_suggestions_per_hour=1)
        self.assertIsNotNone(engine.evaluate_now())
        self.clock.advance(5)
        self.assertIsNone(engine.evaluate_now())
        self.assertEqual(engine.stats()["suppressed"]["budget"], 1)

    def test_silent_mode_and_disabled(self):
        engine, _ = self.make()
        engine.set_silent(True)
        self.assertIsNone(engine.evaluate_now())
        engine.set_silent(False)
        engine.set_enabled(False)
        self.assertIsNone(engine.evaluate_now())

    def test_low_confidence_context_is_ignored(self):
        engine, _ = self.make(min_confidence=0.8, )
        low = ActivityContext(category="unknown", label="?", confidence=0.2)
        self.assertIsNone(engine.evaluate_now(context=low))

    def test_force_bypasses_gates(self):
        engine, _ = self.make(cooldown_seconds=10_000, silent=True)
        self.assertIsNotNone(engine.evaluate_now(force=True))

    def test_dismiss_marks_suggestion(self):
        engine, _ = self.make()
        suggestion = engine.evaluate_now()
        self.assertTrue(engine.dismiss(suggestion.id))
        self.assertEqual(engine.active_suggestions(), [])
        self.assertIn("suggestion_dismissed", [e.name for e in self.events])

    def test_quiet_hours_gate(self):
        engine, _ = self.make()
        engine.config.quiet_hours = [0, 24]
        self.assertIsNone(engine.evaluate_now())  # clock hour is 2023-11-14 22:13 UTC-ish, hour>=0 and <24
        self.assertEqual(engine.stats()["suppressed"]["gate"], 1)


class RealIntelligenceTest(unittest.TestCase):
    def test_long_focus_rule_produces_suggestion(self):
        engine = IntelligenceEngine(
            provider=LocalProvider(),
            config=IntelligenceConfig(),
            proactive=ProactiveConfig(min_confidence=0.5),
            clock=lambda: 5000.0,
        )
        session = AppSession(app_class="code", title="a.py", address="0x1", started_at=0.0, last_seen=3300.0)
        state = WindowState(
            current=WindowInfo(address="0x1", app_class="code", title="a.py"),
            session=session,
        )
        ctx = ActivityContext(category="coding", label="Desenvolvendo software", confidence=0.8, apps=["code"])
        decision = engine.decide(ctx, state, recent_events=[])
        self.assertEqual(decision.kind, "SUGGEST")
        self.assertIn("long_focus", decision.suggestion.key)

    def test_nothing_actionable_returns_ignore(self):
        engine = IntelligenceEngine(provider=LocalProvider(), config=IntelligenceConfig(), proactive=ProactiveConfig())
        ctx = ActivityContext(category="media", label="Mídia", confidence=0.8, apps=["mpv"])
        state = WindowState(current=WindowInfo(address="0x1", app_class="mpv", title="video"))
        decision = engine.decide(ctx, state)
        self.assertEqual(decision.kind, "IGNORE")

    def test_docs_reference_rule(self):
        engine = IntelligenceEngine(
            provider=LocalProvider(), config=IntelligenceConfig(), proactive=ProactiveConfig(), clock=lambda: 1000.0
        )
        state = WindowState(current=WindowInfo(address="0x2", app_class="code", title="raft.py"))
        events = [{
            "name": "active_window_changed",
            "ts": 999.0,
            "payload": {"previous": {"app_class": "brave-browser", "title": "docs.rs — raft"}},
        }]
        ctx = ActivityContext(category="coding", label="Dev", confidence=0.8, apps=["code"], window_title="raft.py")
        decision = engine.decide(ctx, state, recent_events=events)
        self.assertEqual(decision.kind, "SUGGEST")
        self.assertTrue(decision.suggestion.key.startswith("docs_capture"))


if __name__ == "__main__":
    unittest.main()
