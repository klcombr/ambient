import json
import tempfile
import unittest
from pathlib import Path

from ambient.config import Config
from ambient.system.settings import RuntimeSettings


class RuntimeSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "settings.json"
        self.settings = RuntimeSettings(self.path)

    def test_values_persist_across_instances(self):
        self.settings.set_many({"monitoring": False, "proactive": True, "presence": True})
        again = RuntimeSettings(self.path)
        values = again.load()
        self.assertFalse(values["monitoring"])
        self.assertTrue(values["proactive"])
        self.assertTrue(values["presence"])

    def test_apply_overrides_config(self):
        self.settings.set_many({
            "monitoring": False,
            "silent": True,
            "proactive": False,
            "presence": True,
            "idle_enabled": False,
            "idle_threshold": 600,
            "ask_enabled": False,
            "ask_per_hour": 4,
            "ask_cooldown": 300,
            "semantic_sources": ["window", "explicit"],
        })
        config = Config()
        config.idle.idle_after_seconds = 300
        RuntimeSettings(self.path).apply(config)
        self.assertFalse(config.monitor.enabled)
        self.assertTrue(config.proactive.silent)
        self.assertFalse(config.proactive.enabled)
        self.assertTrue(config.presence.enabled)
        self.assertFalse(config.idle.enabled)
        self.assertEqual(config.idle.idle_after_seconds, 600)
        self.assertFalse(config.interaction.enabled)
        self.assertEqual(config.interaction.questions_per_hour, 4)
        self.assertEqual(config.interaction.cooldown_seconds, 300)
        self.assertEqual(config.semantic.sources, ["explicit", "window"])

    def test_invalid_values_are_clamped_or_ignored(self):
        self.settings.set_many({"idle_threshold": "not-a-number", "ask_per_hour": 99})
        config = Config()
        RuntimeSettings(self.path).apply(config)
        self.assertEqual(config.idle.idle_after_seconds, 300)   # default kept
        self.assertEqual(config.interaction.questions_per_hour, 12)
        with self.assertRaises(KeyError):
            self.settings.set("unknown_key", 1)

    def test_corrupt_file_falls_back_to_defaults(self):
        self.path.write_text("{not json", encoding="utf-8")
        config = Config()
        RuntimeSettings(self.path).apply(config)   # must not raise
        self.assertTrue(config.monitor.enabled)

    def test_file_is_written_atomically(self):
        self.settings.set("monitoring", False)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertFalse(data["values"]["monitoring"])
        self.assertFalse(self.path.with_suffix(".tmp").exists())


if __name__ == "__main__":
    unittest.main()
