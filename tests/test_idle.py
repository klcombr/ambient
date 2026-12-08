import tempfile
import unittest
from pathlib import Path

from ambient import events as ev
from ambient.config import Config, IdleConfig
from ambient.events import EventBus
from ambient.runtime import AmbientRuntime
from ambient.system.idle import IdleMonitor


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value


class IdleMonitorTest(unittest.TestCase):
    def make(self, *, logind=None, fingerprints=None, threshold=300, source="auto"):
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe(ev.Names.IDLE_CHANGED, lambda event: self.events.append(event.payload))
        self.clock = Clock()
        self.fingerprints = list(fingerprints or ["a"])
        self.logind = logind
        monitor = IdleMonitor(
            self.bus,
            IdleConfig(enabled=True, source=source, idle_after_seconds=threshold, check_interval=0.01),
            clock=self.clock,
            idle_probe=lambda: (self.logind, "stub"),
            activity_probe=lambda: (self._next_fingerprint(), "stub-hypr"),
        )
        return monitor

    def _next_fingerprint(self):
        if len(self.fingerprints) > 1:
            return self.fingerprints.pop(0)
        return self.fingerprints[0]

    def test_enters_idle_after_threshold_and_resumes_on_activity(self):
        monitor = self.make(fingerprints=["a"], threshold=60)
        monitor.check()                       # seeds the fingerprint, active
        self.assertFalse(monitor.state.idle)
        self.clock.value += 61
        monitor.check()                       # same fingerprint for > threshold
        self.assertTrue(monitor.state.idle)
        self.assertEqual(monitor.state.source, "heuristic")
        self.assertEqual(len([e for e in self.events if e["idle"]]), 1)

        monitor.report_activity("teste")
        self.assertFalse(monitor.state.idle)
        # Seeding the probe does not emit an "active" event (nothing changed).
        self.assertEqual([e["idle"] for e in self.events], [True, False])

    def test_no_duplicate_transition_events(self):
        monitor = self.make(fingerprints=["a"], threshold=30)
        monitor.check()
        self.clock.value += 31
        monitor.check()
        monitor.check()
        monitor.check()
        idles = [e for e in self.events if e["idle"]]
        self.assertEqual(len(idles), 1)
        self.assertEqual(monitor.state.idles, 1)

    def test_cursor_change_keeps_user_present(self):
        monitor = self.make(fingerprints=["a", "b", "c"], threshold=30)
        monitor.check()                       # seeds "a"
        self.clock.value += 20
        monitor.check()                       # "b" is activity
        self.clock.value += 20
        monitor.check()                       # "c" is activity again
        self.assertFalse(monitor.state.idle)

    def test_logind_source_is_authoritative(self):
        monitor = self.make(logind=True, source="auto")
        monitor.check()
        self.assertTrue(monitor.state.idle)
        self.assertEqual(monitor.state.source, "logind")
        self.assertEqual(monitor.snapshot()["active_source"], "logind")

    def test_fallback_when_logind_is_unavailable(self):
        monitor = self.make(logind=None, fingerprints=["a"], threshold=10, source="auto")
        monitor.check()
        self.assertEqual(monitor.snapshot()["active_source"], "heuristic")
        self.clock.value += 11
        monitor.check()
        self.assertTrue(monitor.state.idle)

    def test_logind_mode_does_not_fake_activity_when_unavailable(self):
        monitor = self.make(logind=None, source="logind")
        monitor.check()
        self.assertFalse(monitor.state.idle)
        self.assertIn("logind", monitor.snapshot()["detail"])

    def test_disable_stops_counting(self):
        monitor = self.make(fingerprints=["a"], threshold=10)
        monitor.check()
        self.clock.value += 20
        monitor.check()
        self.assertTrue(monitor.state.idle)
        monitor.set_enabled(False)
        self.assertFalse(monitor.state.idle)
        self.assertEqual(monitor.state.enabled, False)
        self.clock.value += 300
        self.assertFalse(monitor.check())

    def test_threshold_is_clamped(self):
        monitor = self.make()
        self.assertEqual(monitor.set_threshold(5), 30.0)
        self.assertEqual(monitor.set_threshold(99999), 7200.0)

    def test_manual_toggle_emits_once(self):
        monitor = self.make()
        monitor.set_manual(True)
        monitor.set_manual(True)
        self.assertEqual([e["idle"] for e in self.events], [True])
        self.assertEqual(monitor.snapshot()["source"], "manual")


class RuntimeIdleIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = Config()
        config.memory.db_path = str(Path(self.tmp.name) / "idle.db")
        config.idle.source = "heuristic"
        self.runtime = AmbientRuntime(config)
        self.addCleanup(self.runtime.store.close)
        self.addCleanup(self.runtime.patterns_store.close)
        self.addCleanup(self.runtime.graph.close)

    def test_idle_pauses_patterns_and_proactivity(self):
        self.runtime.idle.set_manual(True)
        self.assertTrue(self.runtime.patterns._paused)
        self.assertTrue(self.runtime.proactive._paused)
        self.runtime.idle.set_manual(False)
        self.assertFalse(self.runtime.patterns._paused)
        self.assertFalse(self.runtime.proactive._paused)

    def test_idle_does_not_record_usage(self):
        self.runtime._usage_app = "code"
        self.runtime._usage_started = self.runtime.clock() - 120
        self.runtime.idle.set_manual(True)
        before = self.runtime.memory.stats()["total"]
        self.runtime._flush_usage(self.runtime.clock())
        self.assertEqual(self.runtime.memory.stats()["total"], before)

    def test_proactive_suppression_counts_idle(self):
        self.runtime.idle.set_manual(True)
        self.runtime.proactive.evaluate_now(force=False)
        self.assertGreaterEqual(self.runtime.proactive.stats()["suppressed"]["idle"], 1)


if __name__ == "__main__":
    unittest.main()
