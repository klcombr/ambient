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


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        # Keep persisted runtime settings out of the real XDG state directory.
        cls.env = mock.patch.dict(os.environ, {
            "XDG_STATE_HOME": str(Path(cls.tmp.name) / "state"),
            "XDG_CONFIG_HOME": str(Path(cls.tmp.name) / "config"),
        })
        cls.env.start()
        config = Config()
        config.memory.db_path = str(Path(cls.tmp.name) / "api.db")
        config.actions.notes_path = str(Path(cls.tmp.name) / "notes.md")
        config.intelligence.provider = "local"
        cls.runtime = AmbientRuntime(config)
        cls.server = ApiServer(cls.runtime, "127.0.0.1", 0)
        cls.port = cls.server.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls.runtime.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path):
        with urllib.request.urlopen(self.url(path), timeout=5) as response:
            return response.status, json.loads(response.read())

    def post(self, path, payload=None, headers=None):
        data = json.dumps(payload or {}).encode()
        request = urllib.request.Request(
            self.url(path), data=data, method="POST",
            headers={"Content-Type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def delete(self, path):
        request = urllib.request.Request(self.url(path), method="DELETE")
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())

    def test_state_endpoint(self):
        status, data = self.get("/api/state")
        self.assertEqual(status, 200)
        self.assertIn("monitoring", data)
        self.assertIn("provider", data)
        self.assertIn("memory", data)
        self.assertEqual(data["provider"]["name"], "local")

    def test_index_is_served(self):
        with urllib.request.urlopen(self.url("/"), timeout=5) as response:
            body = response.read().decode()
            content_type = response.headers["Content-Type"]
        self.assertIn("Ambient", body)
        self.assertIn("text/html", content_type)

    def test_monitoring_toggle(self):
        status, data = self.post("/api/monitoring", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(data["monitoring"])
        _, state = self.get("/api/state")
        self.assertFalse(state["monitoring"]["enabled"])
        self.post("/api/monitoring", {"enabled": True})

    def test_memory_crud(self):
        status, data = self.post("/api/memories", {
            "kind": "preference", "category": "geral", "key": "tema", "value": "escuro",
        })
        self.assertEqual(status, 200)
        memory_id = data["memory"]["id"]
        _, listing = self.get("/api/memories?q=escuro")
        self.assertTrue(any(m["id"] == memory_id for m in listing["memories"]))

        patch = urllib.request.Request(
            self.url(f"/api/memories/{memory_id}"),
            data=json.dumps({"value": "claro"}).encode(),
            method="PATCH",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(patch, timeout=5) as response:
            updated = json.loads(response.read())
        self.assertEqual(updated["memory"]["value"], "claro")

        status, deleted = self.delete(f"/api/memories/{memory_id}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

    def test_foreign_origin_is_rejected(self):
        status, data = self.post("/api/monitoring", {"enabled": False}, headers={"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("origem", data["error"])

    def test_chat_offline_is_grounded(self):
        status, data = self.post("/api/chat", {"message": "o que estou fazendo?"})
        self.assertEqual(status, 200)
        self.assertEqual(data["provider"], "local")
        self.assertTrue(data["answer"])

    def test_analyze_returns_decision_shape(self):
        status, data = self.post("/api/analyze")
        self.assertEqual(status, 200)
        self.assertIn("context", data)
        self.assertIn("decision", data)

    def test_unknown_route(self):
        status, data = self.post("/api/nope")
        self.assertEqual(status, 404)

    def test_learning_endpoints(self):
        status, patterns = self.get("/api/patterns")
        self.assertEqual(status, 200)
        self.assertIn("patterns", patterns)
        self.assertIn("samples", patterns["stats"])

        status, predictions = self.get("/api/predictions")
        self.assertEqual(status, 200)
        self.assertIsInstance(predictions["predictions"], list)

        status, caps = self.get("/api/capabilities")
        self.assertEqual(status, 200)
        self.assertIn("granted_permissions", caps)
        status, reloaded = self.post("/api/capabilities/reload")
        self.assertEqual(status, 200)

    def test_workspace_lifecycle(self):
        status, created = self.post("/api/workspaces", {
            "name": "ws-api", "apps": ["code", "zathura"], "category": "coding",
        })
        self.assertEqual(status, 200)
        workspace_id = created["workspace"]["id"]

        _, listing = self.get("/api/workspaces")
        self.assertTrue(any(w["id"] == workspace_id for w in listing["workspaces"]))

        # restore is a sensitive action: it must be created pending approval
        status, restore = self.post(f"/api/workspaces/{workspace_id}/restore")
        self.assertEqual(status, 200)
        self.assertEqual(restore["action"]["status"], "pending")
        self.assertEqual(restore["action"]["tool"], "restore_workspace")

        status, deleted = self.delete(f"/api/workspaces/{workspace_id}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

    def test_presence_toggle(self):
        status, data = self.post("/api/presence", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(data["presence"]["enabled"])
        _, state = self.get("/api/state")
        self.assertTrue(state["presence"]["enabled"])
        self.post("/api/presence", {"enabled": False})

    def test_state_includes_learning_layers(self):
        _, state = self.get("/api/state")
        for key in ("patterns", "predictions", "workspaces", "capabilities", "presence", "interaction"):
            self.assertIn(key, state)
        self.assertIn("tool_count", state)

    def test_interaction_endpoint_and_disable_toggle(self):
        status, data = self.get("/api/interaction")
        self.assertEqual(status, 200)
        interaction = data["interaction"]
        for key in ("pending", "preferences", "recent_answers", "budget", "stats"):
            self.assertIn(key, interaction)
        status, data = self.post("/api/interaction", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(data["interaction"]["enabled"])
        self.post("/api/interaction", {"enabled": True})

    def test_voluntary_answer_and_preference_crud(self):
        status, data = self.post("/api/interaction", {
            "voluntary": {
                "pref_key": "project_current:api-test",
                "kind": "project",
                "value": "yes",
                "label": "Sim",
            }
        })
        self.assertEqual(status, 200)
        preferences = data["interaction"]["preferences"]
        self.assertTrue(any(p["key"] == "project_current:api-test" for p in preferences))
        preference = next(p for p in preferences if p["key"] == "project_current:api-test")

        patch = urllib.request.Request(
            self.url(f"/api/preferences/{preference['id']}"),
            data=json.dumps({"value": "no", "status": "confirmed"}).encode(),
            method="PATCH",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(patch, timeout=5) as response:
            updated = json.loads(response.read())
        self.assertEqual(updated["preference"]["value"], "no")

        status, deleted = self.delete(f"/api/preferences/{preference['id']}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["deleted"])

    def test_tools_and_config(self):
        _, tools = self.get("/api/tools")
        names = {tool["name"] for tool in tools["tools"]}
        self.assertEqual(names, {"notify", "clipboard_copy", "open_url", "append_note", "restore_workspace"})
        _, config = self.get("/api/config")
        serialized = json.dumps(config)
        self.assertNotIn('"api_key":', serialized)   # only the env var *name* is exposed
        self.assertNotIn("sk-", serialized)


if __name__ == "__main__":
    unittest.main()
