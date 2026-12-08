import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from ambient.actions.capabilities import CapabilityManager
from ambient.actions.registry import ParamSpec, Tool, ToolRegistry
from ambient.config import ActionsConfig

MODULE_SOURCE = """
def start(params):
    return {"ok": True, "detail": "capability executada: " + params["text"]}
"""

MANIFEST = """
name = "demo"
description = "capability de teste"
permissions = ["desktop.notify"]

[[tools]]
name = "demo_tool"
description = "faz demo"
risk = "low"
handler = "cap_demo:start"

[[tools.params]]
name = "text"
type = "string"
required = true
description = "texto"
"""


class CapabilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.caps_dir = root / "capabilities"
        self.caps_dir.mkdir()
        (root / "cap_demo.py").write_text(MODULE_SOURCE, encoding="utf-8")
        sys.path.insert(0, str(root))
        self.addCleanup(lambda: sys.path.remove(str(root)) if str(root) in sys.path else None)
        self.registry = ToolRegistry()
        self.config = ActionsConfig()

    def write_manifest(self, name="demo.toml", content=MANIFEST):
        path = self.caps_dir / name
        path.write_text(textwrap.dedent(content), encoding="utf-8")
        return path

    def manager(self):
        return CapabilityManager(self.registry, self.config, base_dir=self.caps_dir)

    def test_loads_and_executes_capability(self):
        self.write_manifest()
        statuses = self.manager().load()
        self.assertEqual(len(statuses), 1)
        self.assertTrue(statuses[0].ok, statuses[0].reason)
        tool = self.registry.get("demo_tool")
        self.assertIsNotNone(tool)
        self.assertEqual(tool.risk, "low")
        self.assertEqual(tool.params[0].name, "text")
        result = tool.handler({"text": "ok"})
        self.assertTrue(result["ok"])
        self.assertIn("ok", result["detail"])

    def test_permission_must_be_granted(self):
        self.write_manifest(content=MANIFEST.replace('"desktop.notify"', '"network.http"'))
        statuses = self.manager().load()
        self.assertFalse(statuses[0].ok)
        self.assertIn("não concedidas", statuses[0].reason)
        self.assertIsNone(self.registry.get("demo_tool"))

    def test_duplicate_tool_name_is_refused(self):
        self.registry.register(Tool(
            name="demo_tool", description="interno", params=(), risk="low", handler=lambda _p: {"ok": True},
        ))
        self.write_manifest()
        statuses = self.manager().load()
        self.assertFalse(statuses[0].ok)
        self.assertIn("já registrada", statuses[0].reason)

    def test_bad_handler_is_refused_without_breaking(self):
        self.write_manifest(content=MANIFEST.replace("cap_demo:start", "cap_demo:missing"))
        statuses = self.manager().load()
        self.assertFalse(statuses[0].ok)
        self.assertIn("missing", statuses[0].reason)

    def test_reload_unregisters_previous_tools(self):
        self.write_manifest()
        manager = self.manager()
        manager.load()
        self.assertIsNotNone(self.registry.get("demo_tool"))
        (self.caps_dir / "demo.toml").unlink()
        manager.load()
        self.assertIsNone(self.registry.get("demo_tool"))

    def test_missing_directory_is_not_an_error(self):
        manager = CapabilityManager(self.registry, self.config, base_dir=Path(self.tmp.name) / "nope")
        self.assertEqual(manager.load(), [])

    def test_summary_exposes_granted_permissions(self):
        self.write_manifest()
        manager = self.manager()
        manager.load()
        summary = manager.summary()
        self.assertIn("desktop.notify", summary["granted_permissions"])
        self.assertEqual(summary["capabilities"][0]["name"], "demo")


if __name__ == "__main__":
    unittest.main()
