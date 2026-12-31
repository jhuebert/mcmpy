import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy._runtime import Runtime
from mcmpy._model import build_packet

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name="policy"):
    rt = Runtime(name=name, lib_path=LIB)
    rt.start(0)
    return rt


def inject(rt, now, payload, ptype=mesh.PacketType.RAW_CUSTOM, route=mesh.Route.DIRECT):
    raw = build_packet(route, ptype, payload)
    return rt.backend.inject_rx(raw, -20, -70, now)


def settle(rt, now):
    rt.step(now)


def policy(*rules, **kwargs):
    return flt.FilterPolicy(rules=list(rules), **kwargs)


def drop_rule(rule_id, when):
    return flt.Rule(rule_id, when, flt.Action(flt.ActionKind.DROP))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.rt = make_rt()

    def test_admission_drop_runs_before_listeners(self):
        seen = []

        @self.rt.listen(flt.Events.RX)
        def on_raw(ctx):
            seen.append(ctx.source.payload)

        prefix = flt.Predicate(
            lambda f: bytes(f.get(flt.Field.PACKET_PAYLOAD)).startswith(b"spam")
        )
        admission = flt.AdmissionPolicy(
            operator=policy(drop_rule("prefix-spam", prefix), default=flt.DefaultAction.FORWARD)
        )
        self.rt.set_policy(flt.Stages.ADMIT, admission)
        self.assertEqual(self.rt.stage_revision(flt.Stages.ADMIT), 1)
        self.assertEqual(inject(self.rt, 10, b"spam1"), mesh.RX_DROPPED_GATE)
        settle(self.rt, 10)
        self.assertEqual(inject(self.rt, 20, b"good1"), mesh.RX_LOCAL)
        settle(self.rt, 20)
        self.assertEqual(seen, [b"good1"])
        self.assertEqual(self.rt.stats()["gate_drops"], 1)
        # Diagnostics record the rule locally.
        records = self.rt.decision_records()
        self.assertEqual(records[-2].rule_id, "prefix-spam")
        self.assertEqual(records[-2].verdict, "drop")
        self.rt.remove_policy(flt.Stages.ADMIT)
        self.assertEqual(inject(self.rt, 30, b"spam2"), mesh.RX_LOCAL)
        settle(self.rt, 30)
        self.assertEqual(seen[-1], b"spam2")

    def test_drop_type_and_channel(self):
        self.rt.add_channel("home", psk=b"secret")
        home = mesh.Channel("home")
        self.rt.set_policy(
            flt.Stages.ADMIT,
            flt.AdmissionPolicy(
                operator=policy(
                    drop_rule(
                        "home-channel",
                        flt.All([
                            flt.ValueMatch(
                                flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT
                            ),
                            flt.ValueMatch(
                                flt.Field.CHANNEL_HASH, flt.Operator.IS, home.hash or 0x2B
                            ),
                        ]),
                    )
                )
            ),
        )
        self.assertEqual(inject(self.rt, 10, b"\x2bhello", mesh.PacketType.GRP_TXT), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 11, b"\x41hello", mesh.PacketType.GRP_TXT), mesh.RX_LOCAL)
        self.rt.set_policy(
            flt.Stages.ADMIT,
            flt.AdmissionPolicy(
                operator=policy(
                    drop_rule(
                        "raw-only",
                        flt.ValueMatch(
                            flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM
                        ),
                    )
                )
            ),
        )
        self.assertEqual(inject(self.rt, 20, b"x", mesh.PacketType.RAW_CUSTOM), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 21, b"x", mesh.PacketType.CONTROL), mesh.RX_LOCAL)

    def test_rate_limit_commits_accepted_only(self):
        check = flt.RateLimitCheck(2, window_ms=1000)
        self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(adaptive=[check]))
        self.assertEqual(inject(self.rt, 100, b"a1"), mesh.RX_LOCAL)
        settle(self.rt, 100)
        self.assertEqual(inject(self.rt, 200, b"a2"), mesh.RX_LOCAL)
        settle(self.rt, 200)
        self.assertEqual(inject(self.rt, 300, b"a3"), mesh.RX_DROPPED_GATE)
        settle(self.rt, 300)
        self.assertEqual(inject(self.rt, 1200, b"a5"), mesh.RX_LOCAL)
        settle(self.rt, 1200)
        self.assertEqual(inject(self.rt, 1300, b"a6"), mesh.RX_LOCAL)
        settle(self.rt, 1300)
        self.assertEqual(inject(self.rt, 1400, b"a7"), mesh.RX_DROPPED_GATE)

    def test_quiet_hours(self):
        check = flt.QuietHoursCheck(22 * 60, 6 * 60)
        self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(adaptive=[check]))
        base = int(self.rt.now_seconds())
        for hour, expected in ((23, mesh.RX_DROPPED_GATE), (5, mesh.RX_DROPPED_GATE),
                               (6, mesh.RX_LOCAL), (12, mesh.RX_LOCAL)):
            self.rt.time_offset = (hour * 3600 - (base % 86400)) % 86400
            self.rt.step(0)
            self.assertEqual(inject(self.rt, hour * 10, ("x%d" % hour).encode()), expected)

    def test_battery_gate(self):
        check = flt.BatteryGateCheck(3300)
        self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(adaptive=[check]))
        self.rt.battery_mv = 3000
        self.assertEqual(inject(self.rt, 10, b"low"), mesh.RX_DROPPED_GATE)
        self.rt.battery_mv = 3500
        self.assertEqual(inject(self.rt, 20, b"ok"), mesh.RX_LOCAL)
        self.rt.battery_mv = 0
        self.assertEqual(inject(self.rt, 30, b"unknown"), mesh.RX_LOCAL)

    def test_guards_cannot_be_bypassed_by_allow(self):
        guard = policy(
            drop_rule(
                "builtin:guard",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
            )
        )
        operator = policy(
            flt.Rule(
                "user:allow",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                flt.Action(flt.ActionKind.ALLOW),
            ),
            flt.Rule(
                "user:raw-drop",
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
                flt.Action(flt.ActionKind.DROP),
            ),
        )
        relay = flt.RelayPolicy(
            guards_before=(("builtin", guard),),
            operator=("user", operator),
        )
        self.rt.set_policy(flt.Stages.RELAY, relay)
        before = self.rt.stats()["rx_forwarded"]
        self.assertEqual(inject(self.rt, 10, b"g1", mesh.PacketType.GRP_TXT), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 11, b"g2", mesh.PacketType.RAW_CUSTOM), mesh.RX_LOCAL)
        self.assertEqual(self.rt.stats()["rx_forwarded"], before)
        # A flood packet not matched by operator/guards forwards normally.
        self.assertEqual(
            inject(self.rt, 20, b"ok", mesh.PacketType.CONTROL, route=mesh.Route.FLOOD), mesh.RX_OK
        )
        self.assertEqual(self.rt.stats()["rx_forwarded"], before + 1)
        recs = self.rt.decision_records()
        self.assertTrue(any(r.rule_id == "builtin:guard" for r in recs))

    def test_allow_exempts_adaptive_and_shadow_does_not_enforce(self):
        called = []

        class Veto:
            name = "veto"

            def probe(self, facts, now_ms=None):
                called.append(True)
                return (True, None)

            def commit(self, observation, forwarded, now_ms=None):
                pass

        allow = policy(
            flt.Rule(
                "allow-safe",
                flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#safe"),
                flt.Action(flt.ActionKind.ALLOW),
            )
        )
        self.rt.set_policy(
            flt.Stages.RELAY,
            flt.RelayPolicy(operator=("user", allow), adaptive=[Veto()]),
        )
        self.rt.add_channel("#safe", psk=b"safe-key")
        from mcmpy._model import Packet
        pkt = Packet(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x"))
        facts = flt.Facts.from_packet(pkt)
        # Channel facts only exist after decryption; emulate decoded facts.
        facts.set(flt.Field.CHANNEL, "#safe")
        decision = self.rt.policy(flt.Stages.RELAY).evaluate(facts, 10)
        self.assertTrue(decision.is_allow())
        self.assertEqual(called, [])

        shadow = flt.RelayPolicy(operator=("shadow", allow), mode=flt.Mode.SHADOW,
                                  adaptive=[Veto()])
        decision = shadow.evaluate(facts, 10)
        self.assertEqual(decision.verdict, flt.Verdict.PASS)
        self.assertFalse(decision.enforce)

    def test_atomic_replacement_and_validation(self):
        good = policy(drop_rule(
            "r1", flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM)
        ))
        h = self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(operator=good))
        rev = self.rt.stage_revision(flt.Stages.ADMIT)
        bad = policy(flt.Rule(
            "bad",
            flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x"),
            flt.Action(flt.ActionKind.DROP),
        ))
        with self.assertRaises(ValueError):
            self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(operator=bad))
        self.assertEqual(self.rt.stage_revision(flt.Stages.ADMIT), rev)
        self.assertEqual(self.rt.policy(flt.Stages.ADMIT).operator[1].rules[0].id, "r1")
        h.close()
        self.assertIsNone(self.rt.policy(flt.Stages.ADMIT))

    def test_prefix_and_adaptive_advert_limiter(self):
        limiter = flt.AdvertLimiter(limit=1, window_ms=1000)
        self.rt.set_policy(flt.Stages.ADMIT, flt.AdmissionPolicy(adaptive=[limiter]))
        # Advert payload starts with a 32-byte origin pubkey.
        adv = bytes(range(32)) + b"body"
        self.assertEqual(inject(self.rt, 10, adv, mesh.PacketType.ADVERT), mesh.RX_LOCAL)
        settle(self.rt, 10)
        self.assertEqual(inject(self.rt, 20, adv + b"2", mesh.PacketType.ADVERT), mesh.RX_DROPPED_GATE)
        settle(self.rt, 2000)
        self.assertEqual(inject(self.rt, 2010, adv + b"3", mesh.PacketType.ADVERT), mesh.RX_LOCAL)


if __name__ == "__main__":
    unittest.main()
