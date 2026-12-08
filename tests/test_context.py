import unittest

from ambient import events as ev
from ambient.config import Config
from ambient.context.engine import ContextEngine, WindowState
from ambient.events import EventBus
from ambient.integrations.hyprland import Snapshot
from ambient.models import WindowInfo


class FakeClock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def window(app, title, address):
    return WindowInfo(address=address, app_class=app, title=title, workspace="1")


class ContextEngineTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.config = Config()
        self.config.monitor.backend = "poll"
        self.bus = EventBus()
        self.engine = ContextEngine(self.bus, self.config, clock=self.clock)
        self.events = []
        self.bus.subscribe("*", lambda e: self.events.append(e))

    def snapshot(self, current, clients):
        self.engine.inject_snapshot(Snapshot(window=current, clients=clients, workspace="1"))

    def test_detects_window_change_and_opens(self):
        a = window("zathura", "book.pdf", "0x1")
        self.snapshot(a, [a])
        self.clock.advance(5)
        b = window("code", "main.py", "0x2")
        self.snapshot(b, [a, b])

        changes = [e for e in self.events if e.name == ev.Names.ACTIVE_WINDOW_CHANGED]
        self.assertEqual(len(changes), 2)
        self.assertEqual(changes[1].payload["window"]["app_class"], "code")
        self.assertEqual(changes[1].payload["previous"]["app_class"], "zathura")
        opened = [e.payload["app_class"] for e in self.events if e.name == ev.Names.APPLICATION_OPENED]
        self.assertEqual(opened, ["zathura", "code"])

    def test_title_change_does_not_create_new_session(self):
        a = window("code", "main.py", "0x1")
        self.snapshot(a, [a])
        self.clock.advance(10)
        a2 = window("code", "other.py", "0x1")
        self.snapshot(a2, [a2])
        titles = [e for e in self.events if e.name == ev.Names.WINDOW_TITLE_CHANGED]
        self.assertEqual(titles[0].payload["title"], "other.py")
        state = self.engine.state()
        self.assertAlmostEqual(state.session.duration, 10.0, places=3)

    def test_closed_application_event(self):
        a = window("code", "main.py", "0x1")
        b = window("discord", "chat", "0x2")
        self.snapshot(a, [a, b])
        self.clock.advance(3)
        self.snapshot(a, [a])
        closed = [e.payload["app_class"] for e in self.events if e.name == ev.Names.APPLICATION_CLOSED]
        self.assertEqual(closed, ["discord"])

    def test_ignored_classes_are_not_tracked(self):
        a = window("hyprlock", "locked", "0x1")
        self.snapshot(a, [a])
        self.assertIsNone(self.engine.state().current)
        self.assertEqual(self.events, [])

    def test_session_closed_emits_observation_after_min_duration(self):
        a = window("zathura", "book.pdf", "0x1")
        b = window("code", "main.py", "0x2")
        self.snapshot(a, [a])
        self.clock.advance(40)
        self.snapshot(b, [a, b])
        observations = [e for e in self.events if e.name == ev.Names.OBSERVATION_RECORDED]
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].payload["session"]["app_class"], "zathura")
        self.assertAlmostEqual(observations[0].payload["session"]["duration"], 40.0, places=3)

    def test_short_sessions_are_discarded(self):
        a = window("zathura", "book.pdf", "0x1")
        b = window("code", "main.py", "0x2")
        self.snapshot(a, [a])
        self.clock.advance(3)
        self.snapshot(b, [a, b])
        observations = [e for e in self.events if e.name == ev.Names.OBSERVATION_RECORDED]
        self.assertEqual(observations, [])

    def test_recent_app_focus_accounts_time(self):
        a = window("code", "a.py", "0x1")
        b = window("brave-browser", "docs", "0x2")
        self.snapshot(a, [a])
        self.clock.advance(30)
        self.snapshot(b, [a, b])
        self.clock.advance(10)
        focus = self.engine.recent_app_focus()
        self.assertAlmostEqual(focus["code"], 30.0, places=1)
        self.assertAlmostEqual(focus["brave-browser"], 10.0, places=1)


class WindowStateTest(unittest.TestCase):
    def test_serialization_handles_empty_state(self):
        data = WindowState().to_dict()
        self.assertIsNone(data["current"])
        self.assertEqual(data["open_apps"], [])


if __name__ == "__main__":
    unittest.main()
