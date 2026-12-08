import unittest

from ambient import events as ev
from ambient.events import EventBus


class EventBusTest(unittest.TestCase):
    def test_delivers_in_order_and_supports_wildcards(self):
        bus = EventBus()
        seen = []
        bus.subscribe("x", lambda e: seen.append(("x", e.payload["n"])))
        bus.subscribe("*", lambda e: seen.append(("all", e.payload["n"])))
        bus.publish("x", {"n": 1})
        bus.publish("x", {"n": 2})
        self.assertEqual(seen, [("x", 1), ("all", 1), ("x", 2), ("all", 2)])

    def test_unsubscribe_stops_delivery(self):
        bus = EventBus()
        seen = []
        off = bus.subscribe("x", lambda e: seen.append(1))
        bus.publish("x")
        off()
        bus.publish("x")
        self.assertEqual(len(seen), 1)

    def test_failing_handler_is_isolated(self):
        bus = EventBus()
        seen = []

        def boom(_event):
            raise RuntimeError("bad handler")

        bus.subscribe("x", boom)
        bus.subscribe("x", lambda e: seen.append("ok"))
        bus.publish("x")
        self.assertEqual(seen, ["ok"])
        self.assertEqual(bus.error_count, 1)

    def test_cyclic_publish_is_ignored(self):
        bus = EventBus()
        calls = []

        def handler(event):
            calls.append(event.name)
            bus.publish("x", {"loop": True})

        bus.subscribe("x", handler)
        bus.publish("x")
        self.assertEqual(calls, ["x"])

    def test_nested_chain_is_delivered(self):
        bus = EventBus()
        seen = []
        bus.subscribe("a", lambda e: bus.publish("b", {"from": "a"}))
        bus.subscribe("b", lambda e: seen.append(e.payload["from"]))
        bus.publish("a")
        self.assertEqual(seen, ["a"])

    def test_history_and_filter(self):
        bus = EventBus()
        bus.publish(ev.Names.ACTIVE_WINDOW_CHANGED, {"window": None})
        bus.publish(ev.Names.CONTEXT_CHANGED, {"context": {}})
        self.assertEqual(len(bus.recent(10)), 2)
        only = bus.recent(10, names=[ev.Names.CONTEXT_CHANGED])
        self.assertEqual([e["name"] for e in only], [ev.Names.CONTEXT_CHANGED])


if __name__ == "__main__":
    unittest.main()
