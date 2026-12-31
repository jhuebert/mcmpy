import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402


class FilteringTest(unittest.TestCase):
    def test_enums_and_validation(self):
        with self.assertRaises(ValueError):
            flt.ValueMatch(flt.Field.SENDER, "regex", "x")
        with self.assertRaises(ValueError):
            flt.Action("drop")
        with self.assertRaises(ValueError):
            flt.FilterPolicy(default="drop")
        match = flt.ValueMatch(
            flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT
        )
        self.assertEqual(
            match.to_dict(),
            {
                "field": "packet.payload_type",
                "operator": "is",
                "value": "grp_txt",
            },
        )
        decoded = flt.ValueMatch.from_dict(match.to_dict())
        self.assertEqual(decoded.value, mesh.PacketType.GRP_TXT)
        with self.assertRaises(ValueError):
            flt.ValueMatch(flt.Field.SENDER, flt.Operator.REGEX, "(unclosed")
        catalog = flt.FieldCatalog()
        custom = catalog.define("station.health", flt.ValueType.NUMBER)
        condition = flt.ValueMatch(custom, flt.Operator.INTERVAL, [1, 5], catalog=catalog)
        self.assertEqual(condition.to_dict()["field"], "station.health")
        facts = flt.Facts(catalog=catalog)
        facts.set(custom, 3)
        self.assertEqual(condition.evaluate(facts).result, flt.MatchResult.TRUE)

    def test_condition_tri_state_and_negation(self):
        match = flt.ValueMatch(flt.Field.SENDER, flt.Operator.IS, "Alice")
        facts = flt.Facts()
        self.assertEqual(match.evaluate(facts).result, flt.MatchResult.UNKNOWN)
        self.assertEqual(flt.Not(match).evaluate(facts).result, flt.MatchResult.UNKNOWN)
        facts.set(flt.Field.SENDER, "Alice")
        self.assertEqual(flt.Not(match).evaluate(facts).result, flt.MatchResult.FALSE)
        facts.set(flt.Field.SENDER, "Bob")
        self.assertEqual(flt.Not(match).evaluate(facts).result, flt.MatchResult.TRUE)
        all_unknown = flt.All([match, flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "hi")])
        facts = flt.Facts()
        facts.set(flt.Field.SENDER, "Alice")
        self.assertEqual(all_unknown.evaluate(facts).result, flt.MatchResult.UNKNOWN)

    def test_captures_and_reply_template(self):
        condition = flt.All([
            flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, r"^cmd (\w+)$", capture="arg"),
            flt.Not(flt.ValueMatch(flt.Field.SENDER, flt.Operator.REGEX, r"bot", capture="hidden")),
        ])
        template = flt.ReplyTemplate([
            flt.TemplatePart.literal("Hi "),
            flt.TemplatePart.message(flt.Field.SENDER),
            flt.TemplatePart.literal(" / "),
            flt.TemplatePart.capture("arg", 1),
            flt.TemplatePart.literal(" / "),
            flt.TemplatePart.node_state(flt.NodeField.BATTERY_MV),
        ])
        policy = flt.FilterPolicy(rules=[
            flt.Rule(
                "bot",
                condition,
                flt.Action(
                    flt.ActionKind.REPLY,
                    reply=template,
                ),
            )
        ])
        facts = flt.Facts()
        facts.set(flt.Field.TEXT, "cmd test").set(flt.Field.SENDER, "Alice")
        decision = policy.evaluate(facts)
        self.assertTrue(decision.matched)
        self.assertEqual(decision.verdict, flt.Verdict.PASS)
        self.assertIn("arg", decision.captures)
        self.assertNotIn("hidden", decision.captures)
        rendered = decision.replies[0].render(
            facts,
            decision.captures,
            {flt.NodeField.BATTERY_MV: 3900},
        )
        self.assertEqual(rendered, "Hi Alice / test / 3900")
        self.assertIsNone(
            decision.replies[0].render(facts, decision.captures, {})
        )
        with self.assertRaises(ValueError):
            flt.Rule(
                "bad-ref",
                flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x"),
                flt.Action(
                    flt.ActionKind.REPLY,
                    reply=flt.ReplyTemplate([flt.TemplatePart.capture("missing")]),
                ),
            )

    def test_policy_roundtrip_nested_objects_and_arrays(self):
        policy = flt.FilterPolicy(
            enabled=True,
            default=flt.DefaultAction.FORWARD,
            mode=flt.Mode.ENFORCE,
            rules=[
                flt.Rule(
                    "drop-sales",
                    flt.All([
                        flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                        flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IN, ["#trade", "#ads"]),
                        flt.Any([
                            flt.ValueMatch(flt.Field.SENDER, flt.Operator.REGEX, "^(Bot|Promo)"),
                            flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, "(cheap|sale|promo)"),
                        ]),
                        flt.Not(flt.ValueMatch(flt.Field.SENDER, flt.Operator.IS, "Alice")),
                        flt.ValueMatch(flt.Field.SNR, flt.Operator.INTERVAL, [-20, 0]),
                    ]),
                    flt.Action(flt.ActionKind.DROP, reason="sales spam"),
                ),
                flt.Rule(
                    "answer-help",
                    flt.All([
                        flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, "^help$"),
                    ]),
                    flt.Action(
                        flt.ActionKind.REPLY,
                        reply=flt.ReplyTemplate([
                            flt.TemplatePart.literal("Try #support"),
                        ], 30),
                    ),
                ),
            ],
        )
        doc = policy.to_dict()
        again = flt.FilterPolicy.from_dict(doc)
        self.assertEqual(again.to_dict(), doc)
        self.assertEqual(doc["rules"][0]["when"]["all"][2]["any"][0]["value"], "^(Bot|Promo)")
        self.assertEqual(doc["rules"][1]["then"]["reply"]["cooldown_s"], 30)

    def test_filter_file_roundtrip_fallback_and_no_write_on_load(self):
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "nested", "rules.json")
        store = flt.FilterFile(path, "filters.rules", flt.FilterPolicy)
        default = store.load()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(default.rules, [])
        policy = flt.FilterPolicy(rules=[
            flt.Rule(
                "r1",
                flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#x"),
                flt.Action(flt.ActionKind.DROP),
            )
        ])
        store.save(policy)
        self.assertTrue(os.path.exists(path))
        loaded = store.load()
        self.assertEqual(loaded.to_dict(), policy.to_dict())
        with open(path, "rb") as f:
            saved = f.read()
        with open(path + ".bak", "wb") as f:
            f.write(saved)
        with open(path, "w") as f:
            f.write("{broken")
        loaded = store.load()
        self.assertEqual(loaded.to_dict(), policy.to_dict())
        with open(path, "w") as f:
            f.write('{"kind":"wrong","format":1,"document":{}}')
        os.remove(path + ".bak")
        with self.assertRaises(ValueError):
            store.load()

    def test_static_plan_order_shadow_and_errors(self):
        builtin = flt.FilterPolicy(rules=[
            flt.Rule(
                "builtin:guard",
                flt.ValueMatch(flt.Field.IS_GROUP, flt.Operator.IS, True),
                flt.Action(flt.ActionKind.DROP, reason="guard"),
            )
        ])
        shadow = flt.FilterPolicy(mode=flt.Mode.SHADOW, rules=[
            flt.Rule(
                "shadow:advert",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.ADVERT),
                flt.Action(flt.ActionKind.DROP),
            )
        ])
        user = flt.FilterPolicy(rules=[
            flt.Rule(
                "user:allow",
                flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#safe"),
                flt.Action(flt.ActionKind.ALLOW),
            ),
            flt.Rule(
                "user:drop",
                flt.ValueMatch(flt.Field.TEXT, flt.Operator.CONTAINS, "bad"),
                flt.Action(flt.ActionKind.DROP),
            ),
        ])
        plan = flt.FilterPlan(
            [("builtin", builtin), ("user", user), ("fallback", shadow)],
            default=flt.DefaultAction.FORWARD,
        )
        facts = flt.Facts()
        facts.set(flt.Field.IS_GROUP, True).set(flt.Field.CHANNEL, "#safe")
        decision = plan.evaluate(facts)
        self.assertTrue(decision.is_drop())
        self.assertEqual(decision.rule_id, "builtin:guard")
        self.assertEqual(decision.source, "builtin")
        self.assertFalse(plan.evaluate(facts).is_allow())
        facts = flt.Facts()
        facts.set(flt.Field.CHANNEL, "#safe")
        decision = plan.evaluate(facts)
        self.assertEqual(decision.rule_id, "user:allow")
        self.assertTrue(decision.is_allow())
        self.assertTrue(decision.adaptive_exempt)
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.ADVERT).set(flt.Field.TEXT, "bad")
        decision = plan.evaluate(facts)
        self.assertEqual(decision.rule_id, "user:drop")
        self.assertTrue(decision.is_drop())
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.ADVERT)
        decision = plan.evaluate(facts)
        self.assertEqual(decision.rule_id, "shadow:advert")
        self.assertEqual(decision.verdict, flt.Verdict.DROP)
        self.assertFalse(decision.enforce)
        self.assertFalse(decision.is_drop())

        class Broken:
            def evaluate(self, facts):
                raise RuntimeError("boom")

            def to_dict(self):
                return {}

        broken = flt.FilterPolicy(rules=[
            flt.Rule("broken", Broken(), flt.Action(flt.ActionKind.DROP)),
            flt.Rule("after", flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#a"),
                     flt.Action(flt.ActionKind.FORWARD)),
        ])
        facts = flt.Facts()
        facts.set(flt.Field.CHANNEL, "#a")
        decision = broken.evaluate(facts)
        self.assertEqual(decision.rule_id, "after")
        self.assertEqual(decision.errors[0][0], "broken")

    def test_packet_facts_wire_and_unknown_content(self):
        raw = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"abc", path=b"\x01\x02", path_hash_size=1)
        from mcmpy._model import Packet
        pkt = Packet(raw, snr_q4=-40, rssi=-90, timestamp_ms=10)
        facts = flt.Facts.from_packet(pkt)
        self.assertEqual(facts.get(flt.Field.HOPS), 2)
        self.assertEqual(facts.get(flt.Field.LENGTH), 3)
        self.assertEqual(facts.get(flt.Field.SNR), -10.0)
        self.assertEqual(facts.get(flt.Field.RSSI), -90)
        self.assertEqual(facts.get(flt.Field.SENDER), flt.MISSING)
        self.assertEqual(facts.get(flt.Field.TEXT), flt.MISSING)

    def test_bounded_table_ttl_and_eviction(self):
        table = flt.BoundedTable(2, ttl_ms=100)
        table.put("a", 1, now_ms=0)
        table.put("b", 2, now_ms=10)
        self.assertEqual(table.get("a", now_ms=50), 1)
        self.assertEqual(table.get("a", now_ms=110), None)
        table.put("c", 3, now_ms=20)
        table.put("d", 4, now_ms=30)
        self.assertEqual(sorted(table.keys(now_ms=50)), ["c", "d"])

        def prefer_low(items):
            best = items[0]
            for item in items:
                if item[1] < best[1]:
                    best = item
            return best[0]

        table = flt.BoundedTable(2)
        table.put("a", 10, now_ms=0)
        table.put("b", 1, now_ms=1)
        table.put("c", 20, now_ms=2, evict=prefer_low)
        self.assertEqual(sorted(table.keys(now_ms=2)), ["a", "c"])

    def test_bloom_rotating_and_rate_gate(self):
        bloom = flt.BloomFilter(64, 3)
        self.assertFalse(bloom.contains(b"a"))
        bloom.add(b"a")
        self.assertTrue(bloom.contains(b"a"))
        self.assertGreater(bloom.count(), 0)
        self.assertEqual(len(bloom.bits()), 64)
        bloom.clear()
        self.assertFalse(bloom.contains(b"a"))

        rotating = flt.RotatingBloom(64, 2, window_ms=100, buckets=2)
        rotating.add(b"a", now_ms=0)
        self.assertTrue(rotating.contains(b"a", now_ms=50))
        self.assertTrue(rotating.contains(b"a", now_ms=150))
        self.assertFalse(rotating.contains(b"a", now_ms=250))

        gate = flt.RateGate(1, 1000, max_keys=4)
        self.assertTrue(gate.probe("a", now_ms=0))
        self.assertTrue(gate.probe("a", now_ms=0))
        self.assertTrue(gate.commit("a", now_ms=0))
        self.assertFalse(gate.probe("a", now_ms=10))
        self.assertFalse(gate.allow("a", now_ms=10))
        self.assertTrue(gate.probe("a", now_ms=1000))
        self.assertTrue(gate.allow("a", now_ms=1000))
        self.assertTrue(gate.allow("b", now_ms=1000))

    def test_correlator_scorer_and_fingerprints(self):
        corr = flt.Correlator(max_entries=4, default_ttl_ms=100)
        corr.open(("a", 1), "pending", now_ms=0)
        self.assertEqual(corr.peek(("a", 1), now_ms=50), "pending")
        self.assertEqual(corr.take(("a", 1), now_ms=50), "pending")
        self.assertIsNone(corr.take(("a", 1), now_ms=50))
        corr.open("x", 1, now_ms=0)
        self.assertEqual(corr.expire(now_ms=100), 1)

        scorer = flt.Scorer(limit=100, warmup_ms=1000)
        scorer.add_signal("repeat", 15, cap=40)
        scorer.add_signal("names", 5)
        result = scorer.score({"repeat": 3, "names": 100}, now_ms=50, enabled_ms=0)
        self.assertTrue(result.warming)
        self.assertEqual(result.score, 100)
        self.assertEqual(result.raw_score, 40 + 500)
        self.assertEqual(len(result.contributions), 2)
        result = scorer.score({"repeat": 1}, now_ms=2000, enabled_ms=0)
        self.assertFalse(result.warming)
        self.assertEqual(result.score, 15)

        a = flt.fingerprint("text", "hello")
        b = flt.fingerprint("sender", "hello")
        self.assertNotEqual(a, b)
        self.assertEqual(flt.text_fingerprint("  Hello  World "), flt.text_fingerprint("hello world"))
        self.assertEqual(flt.token_fingerprint("a b"), flt.token_fingerprint("b a"))
        self.assertNotEqual(flt.token_fingerprint("a b"), flt.token_fingerprint("a c"))
        self.assertEqual(flt.canonical_text("A\t B\nC"), "a b c")


if __name__ == "__main__":
    unittest.main()