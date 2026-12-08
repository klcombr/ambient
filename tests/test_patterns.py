import tempfile
import time
import unittest
from pathlib import Path

from ambient.models import ActivityContext
from ambient.patterns.engine import PatternConfig, PatternEngine
from ambient.patterns.store import PatternStore


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value


def day_ts(day_offset: int, hour: int = 10) -> float:
    """Local-time timestamp for a given day/hour (hour buckets use localtime)."""
    base = time.mktime((2023, 11, 6, 0, 0, 0, 0, 0, -1))
    return base + day_offset * 86400 + hour * 3600


class PatternTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.store = PatternStore(Path(self.tmp.name) / "p.db", clock=self.clock)
        self.engine = PatternEngine(
            self.store,
            PatternConfig(min_support_days=3, min_occurrences=3, recompute_seconds=0.0),
            clock=self.clock,
        )

    def tearDown(self):
        self.store.close()

    def seed_transition(self, src: str, dst: str, days: int, per_day: int, hour: int = 10):
        for day in range(days):
            for index in range(per_day):
                self.store.add_sample(day_ts(day, hour) + index * 60, dst, "coding", src)


class SequencePatternTest(PatternTestBase):
    def test_reliable_sequence_across_days_is_detected(self):
        self.seed_transition("code", "kitty", days=3, per_day=2)
        patterns = self.engine.patterns(force=True)
        sequence = [p for p in patterns if p.kind == "sequence"]
        self.assertEqual(len(sequence), 1)
        self.assertEqual(sequence[0].apps, ["code", "kitty"])
        self.assertTrue(sequence[0].reliable)
        self.assertGreaterEqual(sequence[0].confidence, 0.55)
        self.assertEqual(sequence[0].support_days, 3)

    def test_single_day_burst_is_a_coincidence(self):
        self.seed_transition("code", "kitty", days=1, per_day=8)
        patterns = self.engine.patterns(force=True)
        self.assertEqual([p for p in patterns if p.kind == "sequence"], [])

    def test_rare_transition_is_ignored(self):
        self.seed_transition("code", "kitty", days=3, per_day=2)
        self.store.add_sample(day_ts(5, 12), "mpv", "media", "code")
        patterns = self.engine.patterns(force=True)
        pairs = {tuple(p.apps) for p in patterns if p.kind == "sequence"}
        self.assertIn(("code", "kitty"), pairs)
        self.assertNotIn(("code", "mpv"), pairs)

    def test_temporal_pattern(self):
        for day in range(4):
            for index in range(2):
                self.store.add_sample(day_ts(day, 9) + index * 90, "zathura", "study", None)
        patterns = self.engine.patterns(force=True)
        temporal = [p for p in patterns if p.kind == "temporal"]
        self.assertTrue(temporal)
        self.assertEqual(temporal[0].apps, ["zathura"])
        self.assertEqual(temporal[0].hour, 8)
        self.assertTrue(temporal[0].reliable)

    def test_prune_removes_old_samples(self):
        self.store.add_sample(self.clock() - 40 * 86400, "code", "coding", None)
        self.store.add_sample(self.clock(), "code", "coding", None)
        removed = self.store.prune(retention_days=21, max_samples=100)
        self.assertEqual(removed, 1)
        self.assertEqual(self.store.count(), 1)

    def test_record_context_is_throttled_and_skips_long_gaps(self):
        context = ActivityContext(category="coding", label="Dev", confidence=0.8, app="code")
        self.engine.record_context(context)
        self.engine.record_context(context)
        self.assertEqual(self.store.count(), 1)
        self.clock.value += 40
        self.engine.record_context(context)
        self.assertEqual(self.store.count(), 2)
        # long gap: no transition invented
        self.clock.value += 3600
        self.engine.record_context(ActivityContext(category="study", label="E", confidence=0.8, app="zathura"))
        rows = self.store.pair_counts()
        self.assertFalse(any(row["src"] == "code" for row in rows))


class WorkspaceStoreTest(PatternTestBase):
    def test_create_update_list_delete(self):
        created = self.engine.save_workspace("estudo", "study", ["zathura", "obsidian"])
        self.assertEqual(created.apps, ["obsidian", "zathura"])
        updated = self.engine.save_workspace("estudo", "study", ["zathura"])
        self.assertEqual(updated.id, created.id)
        self.assertEqual(len(self.engine.workspaces()), 1)
        self.assertTrue(self.engine.delete_workspace(created.id))
        self.assertEqual(self.engine.workspaces(), [])

    def test_touch_increments_uses(self):
        workspace = self.engine.save_workspace("dev", "coding", ["code"])
        self.store.touch_workspace(workspace.id)
        self.assertEqual(self.engine.workspace(workspace.id).uses, 1)


class FeedbackStoreTest(PatternTestBase):
    def test_feedback_counters(self):
        self.engine.record_feedback("predict:kitty", False)
        self.engine.record_feedback("predict:kitty", False)
        self.engine.record_feedback("predict:kitty", True)
        self.assertEqual(self.engine.feedback("predict:kitty"), (1, 2))
        self.assertEqual(len(self.engine.feedback_summary()), 1)


if __name__ == "__main__":
    unittest.main()
