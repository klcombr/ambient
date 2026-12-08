import time
import unittest

from ambient.intelligence.predictor import IntentPredictor, PredictorConfig
from ambient.models import ActivityContext, Pattern


def context(app="code", category="coding"):
    return ActivityContext(category=category, label="Dev", confidence=0.8, app=app, apps=[app])


def sequence(key="seq:code->kitty", confidence=0.8, hour=10, days=4, occurrences=8):
    return Pattern(
        kind="sequence", key=key, description="depois de code, kitty",
        confidence=confidence, support_days=days, occurrences=occurrences,
        apps=["code", "kitty"], hour=hour, reliable=True,
    )


class PredictorTest(unittest.TestCase):
    def setUp(self):
        self.clock = lambda: 1_700_000_000.0
        self.predictor = IntentPredictor(clock=self.clock, config=PredictorConfig(min_confidence=0.6))

    def test_sequence_prediction_for_current_app(self):
        predictions = self.predictor.predict(context("code"), [sequence()], open_apps=[], hour=10)
        self.assertEqual(len(predictions), 1)
        self.assertEqual(predictions[0].next_app, "kitty")
        self.assertGreaterEqual(predictions[0].confidence, 0.7)
        self.assertFalse(predictions[0].already_open)

    def test_marks_already_open_windows(self):
        predictions = self.predictor.predict(context("code"), [sequence()], open_apps=["kitty"], hour=10)
        self.assertTrue(predictions[0].already_open)

    def test_ignores_fragile_patterns(self):
        weak = sequence(confidence=0.45)
        weak.reliable = False
        self.assertEqual(self.predictor.predict(context("code"), [weak], hour=10), [])

    def test_ignores_unrelated_source_app(self):
        self.assertEqual(self.predictor.predict(context("zathura"), [sequence()], hour=10), [])

    def test_temporal_pattern_requires_matching_hour(self):
        temporal = Pattern(
            kind="temporal", key="time:obsidian:08-10", description="obsidian de manhã",
            confidence=0.8, support_days=5, occurrences=12, apps=["obsidian"], hour=8, reliable=True,
        )
        matches = self.predictor.predict(context("code"), [temporal], hour=9)
        self.assertTrue(any(p.next_app == "obsidian" for p in matches))
        self.assertEqual(self.predictor.predict(context("code"), [temporal], hour=20), [])

    def test_time_of_day_bonus(self):
        near = self.predictor.predict(context("code"), [sequence(hour=10)], hour=10)[0]
        far = self.predictor.predict(context("code"), [sequence(hour=22)], hour=9)[0]
        self.assertGreater(near.confidence, far.confidence)

    def test_limit_and_ordering(self):
        patterns = [sequence(key=f"seq:code->app{i}", confidence=0.7 + i / 100) for i in range(4)]
        for i, pattern in enumerate(patterns):
            pattern.apps = ["code", f"app{i}"]
        predictions = self.predictor.predict(context("code"), patterns, hour=10)
        self.assertLessEqual(len(predictions), 3)
        confidences = [p.confidence for p in predictions]
        self.assertEqual(confidences, sorted(confidences, reverse=True))


if __name__ == "__main__":
    unittest.main()
