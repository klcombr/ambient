import tempfile
import unittest
from pathlib import Path

from ambient.actions.registry import ActionEngine, ParamSpec, Tool, ToolRegistry
from ambient.actions.tools import _append_note, build_registry
from ambient.config import ActionsConfig
from ambient.events import EventBus


class ActionTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.registry = ToolRegistry()
        self.registry.register(Tool(
            name="echo",
            description="echo",
            params=(ParamSpec("text", "string", True, "texto", 50),),
            risk="low",
            handler=lambda params: self.calls.append(params) or {"ok": True, "detail": "echoed"},
        ))
        self.registry.register(Tool(
            name="write",
            description="writer",
            params=(ParamSpec("text", "string", True, "texto", 50),),
            risk="medium",
            handler=lambda params: self.calls.append(params) or {"ok": True},
            always_confirm=True,
        ))
        self.config = ActionsConfig(enabled=["echo", "write"])
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe("*", lambda e: self.events.append(e))
        self.engine = ActionEngine(self.registry, self.config, self.bus)

    def test_low_risk_executes_without_confirmation_but_is_logged(self):
        action, errors = self.engine.request("echo", {"text": "hi"})
        self.assertEqual(errors, [])
        self.assertFalse(action.requires_confirmation)
        self.assertEqual(action.status, "completed")
        self.assertEqual(self.calls, [{"text": "hi"}])
        names = [e.name for e in self.events]
        self.assertIn("action_requested", names)
        self.assertIn("action_approved", names)
        self.assertIn("action_completed", names)

    def test_low_risk_can_be_policy_escalated(self):
        engine = ActionEngine(
            self.registry, ActionsConfig(enabled=["echo"], confirm_risk=["low", "medium", "high"]), self.bus
        )
        action, _ = engine.request("echo", {"text": "hi"})
        self.assertEqual(action.status, "pending")
        self.assertEqual(self.calls, [])
        approved, error = engine.approve(action.id)
        self.assertEqual(error, "")
        self.assertEqual(approved.status, "completed")
        self.assertEqual(self.calls, [{"text": "hi"}])

    def test_confirmation_required_for_medium(self):
        action, errors = self.engine.request("write", {"text": "x"})
        self.assertEqual(errors, [])
        self.assertTrue(action.requires_confirmation)
        self.assertEqual(action.status, "pending")

    def test_auto_approve_low_risk_option(self):
        engine = ActionEngine(self.registry, self.config, self.bus, auto_approve_low_risk=True)
        action, _ = engine.request("echo", {"text": "auto"})
        self.assertEqual(action.status, "completed")

    def test_rejection_prevents_execution(self):
        action, _ = self.engine.request("write", {"text": "x"})
        rejected, error = self.engine.reject(action.id, "não")
        self.assertEqual(error, "")
        self.assertEqual(rejected.status, "rejected")
        self.assertEqual(self.calls, [])

    def test_unknown_tool_and_bad_params(self):
        action, errors = self.engine.request("nope", {})
        self.assertIsNone(action)
        self.assertIn("ferramenta desconhecida", errors[0])
        _, errors = self.engine.request("echo", {})
        self.assertTrue(any("obrigatório" in e for e in errors))
        _, errors = self.engine.request("echo", {"text": "a" * 51})
        self.assertTrue(any("máximo" in e for e in errors))
        _, errors = self.engine.request("echo", {"text": "ok", "extra": 1})
        self.assertTrue(any("desconhecidos" in e for e in errors))

    def test_disabled_tool_is_denied(self):
        engine = ActionEngine(self.registry, ActionsConfig(enabled=[]), self.bus)
        action, errors = engine.request("echo", {"text": "x"})
        self.assertIsNone(action)
        self.assertIn("desativada", errors[0])

    def test_failing_handler_reports_failure(self):
        registry = ToolRegistry()
        registry.register(Tool(
            name="boom", description="fail", params=(), risk="low",
            handler=lambda _p: {"ok": False, "detail": "falhou"},
        ))
        engine = ActionEngine(registry, ActionsConfig(enabled=["boom"]), self.bus)
        action, _ = engine.request("boom", {})
        self.assertEqual(action.status, "failed")
        self.assertIn("falhou", action.error)

    def test_pending_listing(self):
        self.engine.request("write", {"text": "a"})
        self.engine.request("write", {"text": "b"})
        self.engine.approve(self.engine.pending()[0]["id"])
        self.assertEqual(len(self.engine.pending()), 1)


class RealToolTest(unittest.TestCase):
    def test_open_url_rejects_non_http(self):
        registry = build_registry(ActionsConfig())
        result = registry.get("open_url").handler({"url": "file:///etc/passwd"})
        self.assertFalse(result["ok"])

    def test_append_note_writes_inside_configured_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = ActionsConfig(notes_path=str(Path(tmp) / "notes.md"))
            result = _append_note({"text": "referência testada"}, config)
            self.assertTrue(result["ok"])
            content = (Path(tmp) / "notes.md").read_text(encoding="utf-8")
            self.assertIn("referência testada", content)

    def test_registry_exposes_schemas(self):
        schema = {tool["name"]: tool for tool in build_registry(ActionsConfig()).schemas()}
        self.assertEqual(schema["append_note"]["risk"], "medium")
        self.assertTrue(schema["append_note"]["always_confirm"])
        self.assertEqual(len(schema["notify"]["parameters"]), 3)


if __name__ == "__main__":
    unittest.main()
