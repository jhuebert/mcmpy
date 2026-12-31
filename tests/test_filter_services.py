import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import filtering as flt


class FilterServiceTests(unittest.TestCase):
    def test_dead_pair_correlation_and_probe_throttle(self):
        pair = flt.DeadPairFilter(ttl_ms=1000, probe_interval_ms=200, max_entries=8)
        pair.note_request(("peer", 1), now_ms=0)
        self.assertTrue(pair.has_pending(("peer", 1), now_ms=500))
        self.assertTrue(pair.allow_probe("peer", now_ms=300))
        pair.commit_probe("peer", now_ms=300)
        self.assertFalse(pair.allow_probe("peer", now_ms=350))
        self.assertTrue(pair.allow_probe("peer", now_ms=500))
        self.assertTrue(pair.note_reply(("peer", 1), now_ms=600))
        self.assertFalse(pair.has_pending(("peer", 1), now_ms=600))
        pair.note_request(("peer", 2), now_ms=0)
        self.assertEqual(pair.expire(now_ms=1000), 1)

        # Adaptive flood-request tracking marks a pair dead and throttles it.
        adaptive = flt.DeadPairFilter(ttl_ms=10000, probe_interval_ms=500, dead_after=2)
        for i in range(2):
            facts = flt.Facts()
            facts.set(flt.Field.IS_FLOOD, True)
            facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.REQ)
            facts.set(flt.Field.PACKET_PAYLOAD, b"\x44\x11payload")
            veto, obs = adaptive.probe(facts, now_ms=100 + i)
            self.assertFalse(veto)
            adaptive.commit(obs, True, now_ms=100 + i)
        facts = flt.Facts()
        facts.set(flt.Field.IS_FLOOD, True)
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.REQ)
        facts.set(flt.Field.PACKET_PAYLOAD, b"\x44\x11payload2")
        veto, obs = adaptive.probe(facts, now_ms=300)
        self.assertTrue(veto)
        self.assertEqual(adaptive.stats(now_ms=300)["dead"], 1)
        # One probe is allowed once the hold interval has elapsed.
        veto, obs = adaptive.probe(facts, now_ms=700)
        self.assertFalse(veto)
        self.assertEqual(obs[1], True)
        adaptive.commit(obs, True, now_ms=700)
        veto, _obs = adaptive.probe(facts, now_ms=800)
        self.assertTrue(veto)

    def test_spam_filter_warmup_and_commit_only_on_forward(self):
        sf = flt.SpamFilter(threshold=20, window_ms=10000, warmup_ms=100, enforce=True)
        sf.add_signal("repeat", 10, cap=30)
        facts = flt.Facts()
        facts.set(flt.Field.SENDER, "promo")
        facts.set(flt.Field.TEXT, "cheap stuff")
        self.assertIsNone(sf.probe(facts, now_ms=50))
        veto, obs = sf.probe(facts, now_ms=200)
        self.assertFalse(veto)
        self.assertIsNotNone(obs)
        # Dropped/non-forwarded traffic does not change learned history.
        sf.commit(obs, False, now_ms=200)
        self.assertEqual(sf.observations, [])
        # Commit two forwarded observations; repeat signal eventually vetoes.
        for t in (300, 400, 500):
            veto, obs = sf.probe(facts, now_ms=t)
            sf.commit(obs, True, now_ms=t)
            if veto:
                break
        self.assertTrue(veto)
        self.assertTrue(sf.observations)

    def test_node_filter_document_validation_and_multiple_files(self):
        relay = flt.FilterPolicy(rules=[
            flt.Rule(
                "drop-type",
                flt.ValueMatch(
                    flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM
                ),
                flt.Action(flt.ActionKind.DROP),
            )
        ])
        responder = flt.FilterPolicy(rules=[
            flt.Rule(
                "ping",
                flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "ping"),
                flt.Action(
                    flt.ActionKind.REPLY,
                    reply=flt.ReplyTemplate([flt.TemplatePart.literal("pong")]),
                ),
            )
        ])
        doc = flt.NodeFilterDocument(
            relay,
            [("ping", responder)],
            {"advert_limiter": {"enabled": True, "limit": 2, "window_ms": 5000}},
        )
        again = flt.NodeFilterDocument.from_dict(doc.to_dict())
        self.assertEqual(again.to_dict(), doc.to_dict())
        # Validation rejects invalid service settings and responder actions.
        with self.assertRaises(ValueError):
            flt.NodeFilterDocument(relay, [], {"advert_limiter": {"enabled": True, "limit": 0}})
        with self.assertRaises(ValueError):
            flt.NodeFilterDocument(relay, [], {"unknown": {}})
        with self.assertRaises(ValueError):
            flt.NodeFilterDocument(relay, [("bad", flt.FilterPolicy(rules=[
                flt.Rule(
                    "drop",
                    flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x"),
                    flt.Action(flt.ActionKind.DROP),
                )
            ]))])
        # Multiple independent filter files live side by side with envelopes.
        tmp = tempfile.mkdtemp(prefix="mcmpy-filters-")
        try:
            a = flt.FilterFile(os.path.join(tmp, "a.json"), "filters.node", flt.NodeFilterDocument)
            b = flt.FilterFile(os.path.join(tmp, "b.json"), "filters.node", flt.NodeFilterDocument)
            a.save(doc)
            b.save(flt.NodeFilterDocument())
            self.assertTrue(os.path.exists(os.path.join(tmp, "a.json")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "b.json")))
            self.assertEqual(a.load().to_dict(), doc.to_dict())
            self.assertEqual(b.load().relay.rules, [])
            # A different model kind cannot be silently loaded.
            wrong = flt.FilterFile(
                os.path.join(tmp, "a.json"), "filters.other", flt.NodeFilterDocument
            )
            with self.assertRaises(ValueError):
                wrong.load()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_static_plan_guards_and_predicates_not_serialized(self):
        guard = flt.FilterPolicy(rules=[
            flt.Rule(
                "builtin:guard",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                flt.Action(flt.ActionKind.DROP),
            )
        ])
        user = flt.FilterPolicy(rules=[
            flt.Rule(
                "allow-all",
                flt.Predicate(lambda facts: True),
                flt.Action(flt.ActionKind.ALLOW),
            )
        ])
        plan = flt.RelayPolicy(guards_before=(("builtin", guard),), operator=("user", user))
        with self.assertRaises(ValueError):
            user.to_dict()
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.GRP_TXT)
        decision = plan.evaluate(facts)
        self.assertTrue(decision.is_drop())
        self.assertEqual(decision.rule_id, "builtin:guard")


if __name__ == "__main__":
    unittest.main()
