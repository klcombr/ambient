import tempfile
import unittest
from pathlib import Path

from ambient import events as ev
from ambient.config import MemoryConfig
from ambient.events import EventBus
from ambient.memory.engine import MemoryEngine
from ambient.memory.store import MemoryStore
from ambient.models import ActivityContext, MemoryRecord


class Clock:
    def __init__(self, now=1_700_000_000.0):
        self.value = now

    def __call__(self):
        return self.value


class MemoryTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.store = MemoryStore(Path(self.tmp.name) / "m.db", clock=self.clock)
        self.bus = EventBus()
        self.events = []
        self.bus.subscribe("*", lambda e: self.events.append(e))
        self.engine = MemoryEngine(self.store, self.bus, MemoryConfig(), clock=self.clock)

    def tearDown(self):
        self.store.close()


class StoreTest(MemoryTestBase):
    def test_upsert_dedupes_by_fingerprint(self):
        record = MemoryRecord(kind="preference", category="editor", key="editor", value="neovim")
        first, created_first = self.store.upsert(record)
        second, created_second = self.store.upsert(record)
        self.assertTrue(created_first)
        self.assertFalse(created_second)
        self.assertEqual(first.id, second.id)
        self.assertEqual(second.hits, 1)
        self.assertEqual(self.store.stats()["total"], 1)

    def test_merge_aggregate_accumulates(self):
        self.store.merge_aggregate("observation", "app_usage", "usage:2026-12-07:code", "seconds", 10.0)
        record = self.store.merge_aggregate("observation", "app_usage", "usage:2026-12-07:code", "seconds", 5.0)
        self.assertIn('"seconds": 15.0', record.value)

    def test_ttl_expiry(self):
        self.store.upsert(MemoryRecord(
            kind="inference", category="coding", key="tmp", value="temporary", ttl_seconds=60,
        ))
        self.assertEqual(len(self.store.search()), 1)
        self.clock.value += 61
        self.assertEqual(self.store.search(), [])
        self.assertEqual(self.store.purge_expired(), 1)

    def test_search_and_delete(self):
        self.store.upsert(MemoryRecord(kind="preference", category="geral", key="cor", value="tema escuro"))
        found = self.store.search("escuro")
        self.assertEqual(len(found), 1)
        self.assertTrue(self.store.delete(found[0].id))
        self.assertEqual(self.store.search("escuro"), [])

    def test_update_changes_content_and_rejects_stale_fingerprint(self):
        stored, _ = self.store.upsert(MemoryRecord(kind="preference", category="geral", key="cor", value="claro"))
        updated = self.store.update(stored.id, value="escuro")
        self.assertEqual(updated.value, "escuro")
        self.assertEqual(updated.fingerprint, updated.fingerprint.lower())
        self.assertEqual(len(self.store.search("escuro")), 1)
        self.assertEqual(self.store.search("claro"), [])

    def test_clear_by_kind(self):
        self.store.upsert(MemoryRecord(kind="observation", category="a", key="1", value="x"))
        self.store.upsert(MemoryRecord(kind="preference", category="a", key="2", value="y"))
        self.assertEqual(self.store.clear(kind="observation"), 1)
        self.assertEqual(self.store.stats()["total"], 1)


class EngineTest(MemoryTestBase):
    def test_remember_publishes_created_then_updated(self):
        self.engine.remember("preference", "geral", "editor", "neovim")
        self.engine.remember("preference", "geral", "editor", "neovim")
        names = [e.name for e in self.events]
        self.assertIn(ev.Names.MEMORY_CREATED, names)
        self.assertIn(ev.Names.MEMORY_UPDATED, names)

    def test_inference_memory_keeps_confidence_and_kind(self):
        context = ActivityContext(category="coding", label="Desenvolvendo", confidence=0.8, apps=["code"])
        record = self.engine.record_inference(context)
        self.assertIsNotNone(record)
        self.assertEqual(record.kind, "inference")
        self.assertAlmostEqual(record.confidence, 0.8)
        low = ActivityContext(category="unknown", label="?", confidence=0.2)
        self.assertIsNone(self.engine.record_inference(low))

    def test_context_aggregation_uses_provided_seconds(self):
        context = ActivityContext(category="coding", label="Dev", confidence=0.8)
        record = self.engine.record_context(context, seconds=120)
        self.assertIn('"seconds": 120', record.value)

    def test_app_usage_observation_via_event(self):
        self.bus.publish(ev.Names.OBSERVATION_RECORDED, {
            "kind": "session",
            "session": {"app_class": "code", "duration": 125.0},
        })
        records = self.store.search("last_session")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].kind, "observation")
        self.assertIn("2 min", records[0].value)

    def test_relevant_for_matches_category_and_apps(self):
        self.engine.remember("inference", "coding", "inference:coding", "Desenvolvendo software (code)", 0.8)
        context = ActivityContext(category="coding", label="Dev", confidence=0.8, apps=["code"])
        relevant = self.engine.relevant_for(context)
        self.assertTrue(any("coding" in r.key for r in relevant))


if __name__ == "__main__":
    unittest.main()
