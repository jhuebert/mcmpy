import os
import sys
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name="policy"):
    rt = Runtime(name=name, lib_path=LIB)
    rt.start(0)
    return rt


def inject(rt, now, payload, ptype=mesh.RAW_CUSTOM):
    raw = build_packet(mesh.DIRECT, ptype, payload)
    return rt.backend.inject_rx(raw, -20, -70, now)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.rt = make_rt()

    def test_drop_prefix_runs_before_python_gates(self):
        gate_calls = []
        seen = []

        @self.rt.gate("rx")
        def gate(pkt):
            gate_calls.append(pkt.payload)
            return mesh.PASS

        @self.rt.on("rx", types=mesh.RAW_CUSTOM)
        def on_raw(pkt):
            seen.append(pkt.payload)

        idx = self.rt.drop_prefix(b"spam")
        self.assertEqual(idx, 0)
        self.assertEqual(self.rt.policy_count(), 1)
        self.assertEqual(inject(self.rt, 10, b"spam1"), mesh.RX_DROPPED_GATE)
        self.assertEqual(gate_calls, [])
        self.assertEqual(seen, [])
        self.assertEqual(self.rt.stats()["gate_drops"], 1)
        self.assertEqual(self.rt.stats()["gate_calls"], 0)
        self.rt.step(10)
        self.assertEqual(seen, [])
        # Non-matching packet reaches the gate and handler.
        self.assertEqual(inject(self.rt, 20, b"good1"), mesh.RX_LOCAL)
        self.rt.step(20)
        self.assertEqual(gate_calls, [b"good1"])
        self.assertEqual(seen, [b"good1"])
        self.assertEqual(self.rt.stats()["gate_calls"], 1)
        self.rt.clear_policies()
        self.assertEqual(self.rt.policy_count(), 0)
        self.assertEqual(inject(self.rt, 30, b"spam2"), mesh.RX_LOCAL)
        self.rt.step(30)
        self.assertEqual(seen[-1], b"spam2")

    def test_drop_type_and_channel(self):
        self.rt.add_channel("home", psk=b"secret")
        home = mesh.Channel("home")
        self.assertEqual(self.rt.drop_channel(home), 0)
        self.assertEqual(home.hash, 0x2B)
        self.assertEqual(inject(self.rt, 10, b"\x2bhello", mesh.GRP_TXT), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 11, b"\x41hello", mesh.GRP_TXT), mesh.RX_LOCAL)
        self.rt.clear_policies()
        self.assertEqual(self.rt.drop_channel("home"), 0)
        self.assertEqual(inject(self.rt, 12, b"\x2bhello2", mesh.GRP_TXT), mesh.RX_DROPPED_GATE)
        self.rt.clear_policies()
        self.rt.drop_type(mesh.RAW_CUSTOM)
        self.assertEqual(inject(self.rt, 20, b"x", mesh.RAW_CUSTOM), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 21, b"x", mesh.CONTROL), mesh.RX_LOCAL)
        # Prefix + payload type filter.
        self.rt.clear_policies()
        self.rt.drop_prefix(b"bad", payload_type=mesh.CONTROL)
        self.assertEqual(inject(self.rt, 30, b"badctl", mesh.CONTROL), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 31, b"badraw", mesh.RAW_CUSTOM), mesh.RX_LOCAL)

    def test_rate_limit_window(self):
        self.rt.rate_limit(2, window_ms=1000)
        self.assertEqual(inject(self.rt, 100, b"a1"), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 200, b"a2"), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 300, b"a3"), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 400, b"a4"), mesh.RX_DROPPED_GATE)
        self.assertEqual(inject(self.rt, 1200, b"a5"), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 1300, b"a6"), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 1400, b"a7"), mesh.RX_DROPPED_GATE)
        # Filtered rate limit only counts matching payloads.
        self.rt.clear_policies()
        self.rt.rate_limit(1, window_ms=1000, payload_type=mesh.CONTROL, prefix=b"ctl")
        self.assertEqual(inject(self.rt, 2000, b"other", mesh.RAW_CUSTOM), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 2001, b"ctl1", mesh.CONTROL), mesh.RX_LOCAL)
        self.assertEqual(inject(self.rt, 2002, b"ctl2", mesh.CONTROL), mesh.RX_DROPPED_GATE)

    def test_quiet_hours(self):
        self.rt.quiet_hours(22 * 60, 6 * 60)
        self.rt.time_offset = 0
        base = int(self.rt.now_seconds())
        # 23:00 local
        self.rt.time_offset = (23 * 3600 - (base % 86400)) % 86400
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 10, b"night"), mesh.RX_DROPPED_GATE)
        # 05:00 still quiet (wraps midnight)
        self.rt.time_offset = (5 * 3600 - (base % 86400)) % 86400
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 20, b"early"), mesh.RX_DROPPED_GATE)
        # 06:00 quiet ends
        self.rt.time_offset = (6 * 3600 - (base % 86400)) % 86400
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 30, b"morning"), mesh.RX_LOCAL)
        # 12:00 passes
        self.rt.time_offset = (12 * 3600 - (base % 86400)) % 86400
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 40, b"noon"), mesh.RX_LOCAL)

    def test_battery_gate(self):
        self.rt.battery_gate(3300)
        self.rt.battery_mv = 3000
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 10, b"low"), mesh.RX_DROPPED_GATE)
        self.rt.battery_mv = 3500
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 20, b"ok"), mesh.RX_LOCAL)
        # Unknown battery (0) does not gate traffic.
        self.rt.battery_mv = 0
        self.rt.step(0)
        self.assertEqual(inject(self.rt, 30, b"unknown"), mesh.RX_LOCAL)

    def test_limits_and_validation(self):
        with self.assertRaises(ValueError):
            self.rt.drop_prefix(b"123456789")
        for i in range(16):
            self.assertEqual(self.rt.drop_type(mesh.RAW_CUSTOM), i)
        self.assertEqual(self.rt.drop_type(mesh.RAW_CUSTOM), -1)
        self.rt.clear_policies()
        self.assertEqual(self.rt.policy_count(), 0)


if __name__ == "__main__":
    unittest.main()
