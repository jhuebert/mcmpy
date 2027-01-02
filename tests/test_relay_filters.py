import hashlib
import os
import struct
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy._runtime import Runtime
from mcmpy._model import build_packet

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))
PSK = b"secret-key-01234"
CHASH = hashlib.sha256(PSK).digest()[0]


def make_rt(name="relay"):
    rt = Runtime(name=name, lib_path=LIB)
    rt.start(0)
    return rt


def _encrypt_group(rt, sender, text, ts=100):
    from mcmpy.messaging import _channel_secret32

    plain = struct.pack("<IB", ts, 0) + (sender + ": " + text).encode()
    enc = rt.backend.encrypt_then_mac(_channel_secret32(PSK), plain)
    raw = build_packet(
        mesh.Route.FLOOD,
        mesh.PacketType.GRP_TXT,
        bytes((CHASH,)) + enc,
        path=b"\x01\x02",
        path_hash_size=1,
    )
    return raw


class RelayFilterTests(unittest.TestCase):
    def test_compiled_predicates_cover_fork_fields(self):
        rule = flt.RelayRule(
            "all",
            "Everything",
            "drop",
            {
                "types": ["grp_txt"],
                "route": "flood",
                "hops": [1, 3],
                "length": [1, 40],
                "snr": [-20, 10],
                "rssi": [-120, -20],
                "src": ["44"],
                "path": {"hashes": ["01", "02"], "anchor": "first"},
                "path_sizes": [1],
                "channels": ["Public"],
                "channel_hash": CHASH,
                "regions": ["unscoped"],
                "sender": "^promo",
                "text": "buy",
            },
        )
        compiled = rule.to_rule()
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.GRP_TXT)
        facts.set(flt.Field.ROUTE, mesh.Route.FLOOD)
        facts.set(flt.Field.HOPS, 2)
        facts.set(flt.Field.LENGTH, 20)
        facts.set(flt.Field.SNR, 5.0)
        facts.set(flt.Field.RSSI, -70)
        facts.set(flt.Field.SRC_HASH, 0x44)
        facts.set(flt.Field.IS_FLOOD, True)
        facts.set(flt.Field.PACKET_PATH_BYTES, b"\x01\x02\x03")
        facts.set(flt.Field.PACKET_PATH_HASH_SIZE, 1)
        facts.set(flt.Field.CHANNEL, "Public")
        facts.set(flt.Field.CHANNEL_HASH, CHASH)
        facts.set(flt.Field.REGION, "unscoped")
        facts.set(flt.Field.SENDER, "promo")
        facts.set(flt.Field.TEXT, "buy now")
        self.assertEqual(compiled.when.evaluate(facts).result, flt.MatchResult.TRUE)

    def test_path_anchors_and_flood_only(self):
        base = {
            flt.Field.IS_FLOOD: True,
            flt.Field.PACKET_PATH_BYTES: b"\x0a\x0b\x0c",
            flt.Field.PACKET_PATH_HASH_SIZE: 1,
        }
        facts = flt.Facts(base)
        self.assertEqual(
            flt.PathMatch([b"\x0a", b"\x0b"], "first").evaluate(facts).result,
            flt.MatchResult.TRUE,
        )
        self.assertEqual(
            flt.PathMatch([b"\x0b", b"\x0c"], "last").evaluate(facts).result,
            flt.MatchResult.TRUE,
        )
        self.assertEqual(
            flt.PathMatch([b"\x0a", b"\x0b", b"\x0c"], "whole").evaluate(facts).result,
            flt.MatchResult.TRUE,
        )
        self.assertEqual(
            flt.PathMatch([b"\x0a", b"\x0c"], "any").evaluate(facts).result,
            flt.MatchResult.FALSE,
        )
        facts.set(flt.Field.IS_FLOOD, False)
        self.assertEqual(
            flt.PathMatch([b"\x0a"], "any").evaluate(facts).result,
            flt.MatchResult.FALSE,
        )

    def test_gates_probability_throttle_and_monitor(self):
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.RAW_CUSTOM)
        facts.set(flt.Field.IS_FLOOD, False)
        facts.set(flt.Field.PACKET_HASH, b"\x01\x02\x03\x04\x05\x06\x07\x08")
        throttle = flt.Rule(
            "throttled",
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
            flt.Action(flt.ActionKind.DROP),
            throttle_s=10,
        )
        policy = flt.FilterPolicy(rules=[throttle])
        first = policy.evaluate(facts, now_ms=1000)
        self.assertFalse(first.matched)
        second = policy.evaluate(facts, now_ms=2000)
        self.assertTrue(second.matched)
        self.assertTrue(second.is_drop())
        third = policy.evaluate(facts, now_ms=12000)
        self.assertFalse(third.matched)
        fourth = policy.evaluate(facts, now_ms=12500)
        self.assertTrue(fourth.matched)
        # Probability is deterministic per rule id and packet hash, and can fail.
        def make_prob_rule():
            return flt.Rule(
                "half",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
                flt.Action(flt.ActionKind.DROP),
                probability=50,
            )

        outcomes = []
        for idx in range(24):
            facts.set(flt.Field.PACKET_HASH, bytes((idx,) * 8))
            matched = flt.FilterPolicy(rules=[make_prob_rule()]).evaluate(facts).matched
            repeated = flt.FilterPolicy(rules=[make_prob_rule()]).evaluate(facts).matched
            self.assertEqual(matched, repeated)
            outcomes.append(matched)
        self.assertTrue(any(outcomes))
        self.assertFalse(all(outcomes))
        self.assertTrue(
            flt.FilterPolicy(rules=[flt.Rule(
                "always",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
                flt.Action(flt.ActionKind.DROP),
            )]).evaluate(facts).matched
        )

    def test_filter_channel_content_rule_and_outcome_record(self):
        rt = make_rt()
        doc = flt.RelayFilterDocument(
            rules=[
                flt.RelayRule(
                    "r1",
                    "Drop promo",
                    "drop",
                    {
                        "types": ["grp_txt"],
                        "channels": ["Public"],
                        "sender": "^promo$",
                        "text": "buy",
                    },
                )
            ],
            channels=[flt.RelayChannel("Public", PSK)],
        )
        compiled = doc.compile()
        rt.set_filter_channels(compiled["channels"])
        rt.set_policy(flt.Stages.RELAY, compiled["policy"])
        seen = []
        rt.add_outcome_listener(lambda record: seen.append(record))
        raw = _encrypt_group(rt, "promo", "buy now")
        status = rt.backend.inject_rx(raw, 0, -50, 100)
        rt.step(100)
        self.assertEqual(status, mesh.RX_LOCAL)
        self.assertEqual(len(seen), 1)
        record = seen[0]
        self.assertEqual(record["outcome"], "blocked")
        self.assertEqual(record["channel"], "Public")
        self.assertEqual(record["sender"], "promo")
        self.assertEqual(record["text"], "buy now")
        self.assertEqual(record["decisions"][0]["rule_id"], "r1")
        # A non-matching message still gets decoded but is not blocked by r1.
        raw2 = _encrypt_group(rt, "promo", "hello")
        seen.clear()
        rt.backend.inject_rx(raw2, 0, -50, 200)
        rt.step(200)
        self.assertEqual(seen[0]["outcome"], "forwarded")
        self.assertEqual(seen[0]["channel"], "Public")
        self.assertFalse(any(d.get("rule_id") == "r1" for d in seen[0]["decisions"]))

    def test_monitor_mode_records_without_dropping(self):
        rt = make_rt()
        doc = flt.RelayFilterDocument(
            rules=[
                flt.RelayRule(
                    "r1",
                    "Drop raw",
                    "drop",
                    {"types": ["raw_custom"]},
                )
            ],
            monitor=True,
        )
        compiled = doc.compile()
        rt.set_policy(flt.Stages.RELAY, compiled["policy"])
        seen = []
        rt.add_outcome_listener(lambda record: seen.append(record))
        raw = build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"x")
        status = rt.backend.inject_rx(raw, 0, -50, 100)
        rt.step(100)
        self.assertEqual(status, mesh.RX_LOCAL)
        self.assertEqual(seen[0]["outcome"], "local")
        decision = seen[0]["decisions"][0]
        self.assertEqual(decision["rule_id"], "r1")
        self.assertEqual(decision["verdict"], "drop")
        self.assertFalse(decision["enforce"])

    def test_services_compile(self):
        doc = flt.RelayFilterDocument(
            services={
                "advert_limiter": {"enabled": True, "hours": 2},
                "dead_pair": {"enabled": True},
            }
        )
        compiled = doc.compile()
        self.assertTrue(compiled["active"])
        self.assertEqual(compiled["advert_limiter"].window_ms, 2 * 3600000)
        self.assertIsNotNone(compiled["dead_pair"])
        policy = compiled["policy"]
        facts = flt.Facts()
        facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.ADVERT)
        facts.set(flt.Field.PACKET_PAYLOAD, bytes(range(32)) + b"x")
        facts.set(flt.Field.PACKET_ORIGIN, bytes(range(32)))
        first = policy.evaluate(facts, now_ms=1000)
        self.assertEqual(first.verdict, flt.Verdict.PASS)
        policy.commit(first, True, now_ms=1000)
        second = policy.evaluate(facts, now_ms=2000)
        self.assertEqual(second.verdict, flt.Verdict.DROP)
        self.assertEqual(second.rule_id, "advert_limiter")


if __name__ == "__main__":
    unittest.main()
