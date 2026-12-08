import json
import os
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from ambient.api import ApiServer
from ambient.config import Config
from ambient.runtime import AmbientRuntime


class SystemApiTest(unittest.TestCase):
    """Real HTTP requests against the production handler (no query mocks)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(Path(cls.tmp.name) / "config"),
            "XDG_STATE_HOME": str(Path(cls.tmp.name) / "state"),
        })
        cls.env.start()
        config = Config()
        config.memory.db_path = str(Path(cls.tmp.name) / "api3.db")
        config.actions.notes_path = str(Path(cls.tmp.name) / "notes.md")
        config.semantic.project_roots = [str(Path(cls.tmp.name))]
        cls.runtime = AmbientRuntime(config)
        cls.server = ApiServer(cls.runtime, "127.0.0.1", 0)
        cls.port = cls.server.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.runtime.store.close()
        cls.runtime.patterns_store.close()
        cls.runtime.graph.close()
        cls.env.stop()
        cls.tmp.cleanup()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with urllib.request.urlopen(self.url(path), timeout=10) as response:
            return response.status, json.loads(response.read())

    def post(self, path, payload=None):
        request = urllib.request.Request(
            self.url(path),
            data=json.dumps(payload or {}).encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_semantic_endpoint_shape(self):
        status, data = self.get("/api/semantic")
        self.assertEqual(status, 200)
        self.assertIn("context", data)
        self.assertIn("sources", data)
        self.assertIn("graph", data)
        self.assertEqual(len(data["sources"]), 5)

    def test_idle_endpoint_and_manual_override(self):
        _, data = self.get("/api/idle")
        self.assertIn("idle", data)
        self.assertFalse(data["idle"]["idle"])

        status, data = self.post("/api/idle", {"idle": True})
        self.assertEqual(status, 200)
        self.assertTrue(data["idle"]["idle"])
        self.assertEqual(data["idle"]["source"], "manual")

        status, data = self.post("/api/idle", {"idle": False, "threshold_seconds": 120})
        self.assertEqual(status, 200)
        self.assertFalse(data["idle"]["idle"])
        self.assertEqual(data["idle"]["idle_after_seconds"], 120)

        status, data = self.post("/api/idle", {"threshold_seconds": "abc"})
        self.assertEqual(status, 400)

    def test_source_toggle(self):
        status, data = self.post("/api/sources/window", {"enabled": False})
        self.assertEqual(status, 200)
        window = next(item for item in data["sources"] if item["name"] == "window")
        self.assertFalse(window["active"])
        self.post("/api/sources/window", {"enabled": True})

        status, data = self.post("/api/sources/inexistente", {"enabled": True})
        self.assertEqual(status, 400)

    def test_share_context(self):
        status, data = self.post("/api/semantic/share", {"kind": "text", "text": "corrigindo erro de python"})
        self.assertEqual(status, 200)
        self.assertTrue(data["accepted"])
        _, semantic = self.get("/api/semantic")
        self.assertTrue(any(item["kind"] == "text" for item in semantic["shared"]))

        status, data = self.post("/api/semantic/share", {"kind": "text", "text": ""})
        self.assertEqual(status, 400)
        status, data = self.post("/api/semantic/share", {"kind": "url", "url": "javascript:alert(1)"})
        self.assertEqual(status, 400)

    def test_system_status_is_real_state(self):
        status, data = self.get("/api/system")
        self.assertEqual(status, 200)
        system = data["system"]
        self.assertIn("active_state", system)
        self.assertIn("startup_enabled", system)
        self.assertIn("unit", system)
        self.assertIsInstance(system["supported"], bool)

    def test_unknown_system_action_is_rejected(self):
        status, data = self.post("/api/system/nuke", {})
        self.assertEqual(status, 400)
        self.assertIn("desconhecida", data["error"])

    def test_onboarding_state_and_defer(self):
        # This test runs after the "complete" one alphabetically: reset it first.
        from ambient.system.onboarding import marker_path
        from ambient import paths

        marker_path().unlink(missing_ok=True)
        paths.user_config_path().unlink(missing_ok=True)
        status, data = self.get("/api/onboarding")
        self.assertEqual(status, 200)
        self.assertTrue(data["needed"])
        status, data = self.post("/api/onboarding", {"action": "defer"})
        self.assertEqual(status, 200)
        self.assertTrue(data["choose_later"])
        _, again = self.get("/api/onboarding")
        self.assertFalse(again["needed"])

    def test_onboarding_complete_applies_safe_defaults(self):
        choices = {"startup": False, "monitoring": False, "memory": True, "proactive": False, "idle_detection": True}
        status, data = self.post("/api/onboarding", {"action": "complete", "choices": choices})
        self.assertEqual(status, 200)
        self.assertTrue(data["completed"])
        self.assertFalse(data["startup_error"])
        self.assertFalse(self.runtime.config.monitor.enabled)
        self.assertFalse(self.runtime.config.proactive.enabled)
        self.assertTrue(self.runtime.config.idle.enabled)
        self.assertTrue(Path(data["config_written"]).is_file())

    def test_doctor_reports_checks(self):
        status, data = self.get("/api/doctor")
        self.assertEqual(status, 200)
        self.assertIn("checks", data)
        names = {check["name"] for check in data["checks"]}
        self.assertIn("python", names)
        self.assertIn("hyprland", names)

    def test_state_includes_new_layers(self):
        _, state = self.get("/api/state")
        for key in ("semantic", "idle", "system", "onboarding"):
            self.assertIn(key, state)


if __name__ == "__main__":
    unittest.main()
