import unittest

from ambient.context.engine import WindowState
from ambient.interpreter.engine import ContextInterpreter, app_category
from ambient.models import AppSession, WindowInfo


class InterpreterTest(unittest.TestCase):
    def setUp(self):
        self.interpreter = ContextInterpreter(clock=lambda: 1000.0)

    def state(self, app, title, history=None, session=None, switches=0):
        return WindowState(
            current=WindowInfo(address="0x1", app_class=app, title=title),
            session=session,
            history=history or [{"app": app, "title": title, "ts": 999.0}],
            switch_count_10m=switches,
            updated_at=1000.0,
        )

    def test_app_categories(self):
        self.assertEqual(app_category("code"), "coding")
        self.assertEqual(app_category("org.telegram.desktop"), "communication")
        self.assertEqual(app_category("brave-browser"), "browsing")
        self.assertEqual(app_category("zathura"), "study")
        self.assertEqual(app_category("totally-unknown"), "unknown")

    def test_editor_with_python_file_is_coding(self):
        context = self.interpreter.interpret(self.state("code", "raft.py — ambient"))
        self.assertEqual(context.category, "coding")
        self.assertGreater(context.confidence, 0.4)
        self.assertLessEqual(context.confidence, 0.92)
        self.assertTrue(any(item.startswith("app:code") for item in context.evidence))
        self.assertTrue(any("source-file" in item for item in context.evidence))

    def test_reading_then_notes_infers_study_with_sequence_evidence(self):
        history = [
            {"app": "zathura", "title": "chapter 3.pdf", "ts": 900.0},
            {"app": "obsidian", "title": "taking notes", "ts": 950.0},
            {"app": "zathura", "title": "chapter 3.pdf", "ts": 999.0},
        ]
        context = self.interpreter.interpret(self.state("zathura", "chapter 3.pdf", history))
        self.assertEqual(context.category, "study")
        self.assertIn("sequence:reading+notes", context.evidence)
        self.assertGreater(context.confidence, 0.55)

    def test_unknown_activity_has_low_confidence(self):
        context = self.interpreter.interpret(self.state("mystery-app", "whatever"))
        self.assertEqual(context.category, "unknown")
        self.assertLess(context.confidence, 0.2)

    def test_browser_dev_docs_strengthen_coding(self):
        history = [
            {"app": "code", "title": "server.py", "ts": 980.0},
            {"app": "brave-browser", "title": "docs.rs — tokio", "ts": 999.0},
        ]
        context = self.interpreter.interpret(self.state("brave-browser", "docs.rs — tokio", history))
        self.assertEqual(context.category, "coding")
        self.assertIn("sequence:code+reference", context.evidence)

    def test_session_duration_increases_confidence(self):
        short = self.interpreter.interpret(self.state("code", "main.rs"))
        session = AppSession(app_class="code", title="main.rs", address="0x1", started_at=700.0, last_seen=1000.0)
        long = self.interpreter.interpret(self.state("code", "main.rs", session=session))
        self.assertGreater(long.confidence, short.confidence)
        self.assertEqual(long.since, 700.0)

    def test_confidence_is_bounded(self):
        session = AppSession(app_class="code", title="a.py", address="0x1", started_at=0.0, last_seen=1000.0)
        context = self.interpreter.interpret(self.state("code", "a.py", session=session, switches=40))
        self.assertGreaterEqual(context.confidence, 0.0)
        self.assertLessEqual(context.confidence, 0.92)


if __name__ == "__main__":
    unittest.main()
