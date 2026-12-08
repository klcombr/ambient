import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ambient.config import Config, InteractionConfig
from ambient.events import EventBus
from ambient.intelligence.scoring import SuggestionScorer
from ambient.interaction.ask import AskEngine
from ambient.interaction.preferences import CONFIRMED, CONTESTED, INFERRED, PreferenceLearner
from ambient.interaction.store import InteractionStore, Question
from ambient.models import ActivityContext, Suggestion


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def context(confidence=0.55, category="coding", evidence=None, since=None):
    return ActivityContext(
        category=category,
        label="Desenvolvimento de software",
        confidence=confidence,
        app="code",
        apps=["code"],
        evidence=evidence or ["app:code", "title:source-file"],
        since=since if since is not None else 1_699_999_000.0,
    )


class InteractionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "interaction.db"
        self.clock = Clock()
        self.store = InteractionStore(self.path, clock=self.clock)
        self.addCleanup(self.store.close)
        self.config = InteractionConfig(
            cooldown_seconds=0,
            questions_per_hour=10,
            min_settle_seconds=0,
            repeat_after_seconds=60,
            question_ttl_seconds=60,
            quiet_hours=[],
        )
        self.learner = PreferenceLearner(self.store, self.config, clock=self.clock)
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe("*", lambda event: self.events.append(event))
        self.engine = AskEngine(self.bus, self.config, self.store, self.learner, clock=self.clock)

    def ask(self, **kwargs):
        return self.engine.evaluate(context(**kwargs))

    # -- confidence band --------------------------------------------------
    def test_intermediate_confidence_asks(self):
        question = self.ask(confidence=0.55)
        self.assertIsNotNone(question)
        self.assertEqual(question.kind, "activity")
        self.assertIn("question_asked", [event.name for event in self.events])
        self.assertEqual(len(self.store.pending_questions(self.clock())), 1)

    def test_high_confidence_does_not_ask(self):
        self.assertIsNone(self.ask(confidence=0.9))
        self.assertIn("repeat", self.engine.payload()["stats"])

    def test_ambiguous_study_vs_development_question(self):
        question = self.ask(
            confidence=0.55,
            evidence=["app:zathura", "title:reading", "app:code", "title:source-file"],
        )
        self.assertIsNotNone(question)
        self.assertIn("estudando ou desenvolvendo", question.prompt)
        self.assertEqual(question.option_values(), ["study", "coding"])

    # -- anti-repetition --------------------------------------------------
    def test_same_question_is_not_asked_twice(self):
        self.assertIsNotNone(self.ask())
        self.clock.advance(5)
        self.assertIsNone(self.ask())
        stats = self.engine.payload()["stats"]
        self.assertGreaterEqual(stats["repeat"], 1)
        self.assertEqual(len(self.store.pending_questions(self.clock())), 1)

    def test_dismissed_question_is_never_asked_again(self):
        first = self.ask()
        self.engine.dismiss(first.id)
        self.clock.advance(61)
        second = self.ask()
        self.assertIsNotNone(second)
        self.engine.dismiss(second.id)
        self.clock.advance(61)
        self.assertIsNone(self.ask())
        self.assertGreaterEqual(self.engine.payload()["stats"]["dismissed"], 1)

    def test_disabled_engine_asks_nothing(self):
        self.engine.set_enabled(False)
        self.assertIsNone(self.ask())
        self.assertGreaterEqual(self.engine.payload()["stats"]["disabled"], 1)
        self.engine.set_enabled(True)
        self.config.enabled = False

    def test_answered_question_cannot_be_answered_twice(self):
        question = self.ask()
        self.engine.answer(question.id, "coding")
        with self.assertRaises(ValueError):
            self.engine.answer(question.id, "coding")
        with self.assertRaises(ValueError):
            self.engine.dismiss(question.id)

    def test_answer_outside_options_is_rejected(self):
        question = self.ask()
        with self.assertRaises(ValueError):
            self.engine.answer(question.id, "whatever")

    # -- expiry -----------------------------------------------------------
    def test_question_expires_and_cannot_be_answered(self):
        question = self.ask()
        self.clock.advance(120)
        self.assertEqual(self.store.pending_questions(self.clock()), [])
        with self.assertRaises(ValueError) as ctx:
            self.engine.answer(question.id, "coding")
        self.assertIn("expirada", str(ctx.exception))

    def test_expired_question_does_not_block_a_fresh_one(self):
        self.ask()
        self.clock.advance(120)
        self.engine.evaluate(context())
        self.assertEqual(len(self.store.pending_questions(self.clock())), 1)
        statuses = {item["status"] for item in self.store.question_history(10)}
        self.assertIn("expired", statuses)

    # -- persistence ------------------------------------------------------
    def test_answers_and_preferences_survive_restart(self):
        question = self.ask()
        self.engine.answer(question.id, "coding")
        self.store.close()

        reopened = InteractionStore(self.path, clock=self.clock)
        self.addCleanup(reopened.close)
        learner = PreferenceLearner(reopened, self.config, clock=self.clock)
        preferences = learner.list()
        self.assertEqual(len(preferences), 1)
        self.assertEqual(preferences[0]["key"], "activity_domain")
        self.assertEqual(preferences[0]["value"], "coding")
        self.assertEqual(len(reopened.recent_answers(5)), 1)

    # -- learning rules ---------------------------------------------------
    def test_single_answer_is_inference_not_preference(self):
        question = self.ask()
        result = self.engine.answer(question.id, "coding")
        self.assertEqual(result["preference"]["status"], INFERRED)
        self.assertIsNotNone(result["preference"]["ttl_seconds"])

    def test_two_answers_on_different_days_confirm(self):
        first = self.ask()
        self.engine.answer(first.id, "coding")
        self.clock.advance(86_400)
        second = self.ask()
        self.assertIsNotNone(second)
        result = self.engine.answer(second.id, "coding")
        self.assertEqual(result["preference"]["status"], CONFIRMED)
        self.assertIsNone(result["preference"]["ttl_seconds"])
        self.assertGreaterEqual(result["preference"]["distinct_days"], 2)

    def test_contradictory_answers_are_marked_contested(self):
        first = self.ask()
        self.engine.answer(first.id, "coding")
        self.clock.advance(61)
        second = self.ask()
        result = self.engine.answer(second.id, "other")
        self.assertEqual(result["preference"]["status"], CONTESTED)
        self.assertLessEqual(result["preference"]["confidence"], 0.5)

    def test_confirmed_preference_stops_the_question(self):
        # Three consistent answers confirm it without needing distinct days.
        for _ in range(3):
            question = self.ask()
            self.assertIsNotNone(question)
            self.engine.answer(question.id, "coding")
            self.clock.advance(61)
        self.assertIsNotNone(self.learner.confirmed("activity_domain"))
        self.assertIsNone(self.ask())
        self.assertGreaterEqual(self.engine.payload()["stats"]["known"], 1)

    def test_preferences_can_be_edited_and_deleted(self):
        question = self.ask()
        self.engine.answer(question.id, "coding")
        preference = self.learner.list()[0]
        edited = self.learner.edit(preference["id"], value="study", status=CONFIRMED)
        self.assertEqual(edited["value"], "study")
        self.assertTrue(self.learner.delete(preference["id"]))
        self.assertEqual(self.learner.list(), [])

    def test_voluntary_answer_is_recorded(self):
        preference = self.learner.record_voluntary("project_current:Ambient", "project", "yes", "Sim")
        self.assertEqual(preference["value"], "yes")
        self.assertEqual(len(self.store.recent_answers(5)), 1)

    # -- semantic integration ---------------------------------------------
    def test_confirmed_preference_becomes_semantic_evidence(self):
        for _ in range(3):
            question = Question(
                key="activity_domain",
                prompt="p",
                options=[{"value": "coding", "label": "Desenvolvimento"}],
                kind="activity",
                pref_key="activity_domain",
                id=f"q{_}",
            )
            self.store.add_answer(question, "coding", "Desenvolvimento")
            self.learner.record(question, "coding", "Desenvolvimento")
        facts = self.learner.as_semantic_facts()
        self.assertEqual(facts[0]["kind"], "activity")
        self.assertEqual(facts[0]["value"], "coding")


class ScoringTest(unittest.TestCase):
    def scorer(self, feedback, prefixes=None, preferences=None):
        return SuggestionScorer(
            feedback_provider=lambda key: feedback.get(key, (0, 0)),
            prefix_provider=lambda: prefixes or {},
            preference_provider=lambda: preferences or {},
            clock=Clock(),
        )

    def suggestion(self, key="predict:kitty", confidence=0.7):
        return Suggestion(key=key, title="t", body="b", category="coding", confidence=confidence)

    def test_neutral_history_keeps_base_confidence(self):
        detail = self.scorer({}).score(self.suggestion())
        self.assertAlmostEqual(detail["score"], 0.7, delta=0.06)
        self.assertIn("score", detail)

    def test_acceptance_raises_and_rejection_lowers_score(self):
        high = self.scorer({"predict:kitty": (4, 0)}).score(self.suggestion())["score"]
        low = self.scorer({"predict:kitty": (0, 4)}).score(self.suggestion())["score"]
        self.assertGreater(high, low)
        self.assertLess(low, 0.62)

    def test_prefix_history_is_considered(self):
        detail = self.scorer(
            {}, prefixes={"predict": {"accepted": 5, "rejected": 0}}
        ).score(self.suggestion())
        self.assertTrue(any("família" in reason for reason in detail["reasons"]))

    def test_confirmed_reference_preference_changes_priority(self):
        base = self.scorer({}).score(self.suggestion("semantic:reference:a:b"))
        refused = self.scorer(
            {}, preferences={"reference_association": {"status": "confirmed", "value": "no"}}
        ).score(self.suggestion("semantic:reference:a:b"))
        self.assertLess(refused["score"], base["score"])
        self.assertTrue(any("não associar" in reason for reason in refused["reasons"]))


class RuntimeInteractionTest(unittest.TestCase):
    def test_runtime_state_exposes_interaction_and_persists_settings(self):
        from ambient.runtime import AmbientRuntime

        with tempfile.TemporaryDirectory() as tmp:
            env = mock.patch.dict(
                "os.environ",
                {"XDG_STATE_HOME": str(Path(tmp) / "state"), "XDG_CONFIG_HOME": str(Path(tmp) / "config")},
            )
            env.start()
            self.addCleanup(env.stop)
            config = Config()
            config.memory.db_path = str(Path(tmp) / "runtime.db")
            config.interaction.min_settle_seconds = 0
            runtime = AmbientRuntime(config)
            try:
                runtime.coordinator.current = context(confidence=0.55)
                runtime._maybe_ask()
                payload = runtime.interaction_payload()
                self.assertEqual(len(payload["pending"]), 1)
                question = payload["pending"][0]
                runtime.answer_question(question["id"], "coding")
                self.assertEqual(len(runtime.interaction_payload()["preferences"]), 1)

                runtime.set_interaction_enabled(False)
                self.assertFalse(runtime.settings.load()["ask_enabled"])
                self.assertFalse(runtime.interaction_payload()["enabled"])
            finally:
                runtime.stop()


if __name__ == "__main__":
    unittest.main()
