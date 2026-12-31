import asyncio
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
from mcmpy._backend_ctypes import CtypesBackend  # noqa: E402
from mcmpy._model import build_packet, parse_packet  # noqa: E402
from mcmpy._runtime import Runtime  # noqa: E402
from tests.virtual_mesh import VirtualMesh  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name, **kwargs):
    return Runtime(name=name, lib_path=LIB, **kwargs)


class PacketModelTests(unittest.TestCase):
    def test_roundtrip(self):
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"hello", path=b"\x01\x02", path_hash_size=1)
        p = parse_packet(raw)
        self.assertEqual(p["route"], mesh.Route.FLOOD)
        self.assertEqual(p["payload_type"], mesh.PacketType.RAW_CUSTOM)
        self.assertEqual(p["payload"], b"hello")
        self.assertEqual(p["path"], b"\x01\x02")
        self.assertEqual(p["path_hash_count"], 2)

    def test_invalid(self):
        with self.assertRaises(ValueError):
            parse_packet(b"\x01")
        with self.assertRaises(ValueError):
            parse_packet(b"\x01\xc0\x00")  # reserved hash size
        with self.assertRaises(ValueError):
            build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x", path=b"\x01", path_hash_size=2)
        with self.assertRaises(ValueError):
            parse_packet(b"\x40\x00\x01")  # reserved payload version 1
        with self.assertRaises(ValueError):
            build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x", payload_version=1)

    def test_packet_hash_matches_kernel(self):
        import hashlib
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.TXT, b"hello", path=b"\x01")
        p = mesh.Packet(raw)
        self.assertEqual(p.packet_hash, hashlib.sha256(b"\x02hello").digest()[:8])
        trace = build_packet(mesh.Route_FLOOD if hasattr(mesh, "Route_FLOOD") else mesh.Route.FLOOD,
                             mesh.PacketType.TRACE, b"payload", path=b"\x01\x02",
                             path_hash_size=1)
        tp = mesh.Packet(trace)
        self.assertEqual(
            tp.packet_hash,
            hashlib.sha256(bytes((mesh.PacketType.TRACE, 2, 0)) + b"payload").digest()[:8],
        )

    def test_channel_hash(self):
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x42rest")
        p = mesh.Packet(raw)
        self.assertEqual(p.channel_hash, 0x42)
        self.assertIsNone(mesh.Packet(build_packet(mesh.Route.FLOOD, mesh.PacketType.TXT, b"x")).channel_hash)


class BackendTests(unittest.TestCase):
    def test_state_and_stats(self):
        rt = make_rt("backend")
        self.assertEqual(rt.add_channel("home", psk=b"secret"), mesh.Channel("home", 0x2B))
        self.assertEqual(rt.channel("home").hash, 0x2B)
        self.assertIsNone(rt.channel("missing"))
        self.assertEqual(rt.add_contact(b"\x01" * 32, "alice", 1, 0), 0)
        self.assertEqual(rt.contacts()[0].name, "alice")
        self.assertEqual(rt.contact_find(b"\x01\x01").name, "alice")
        self.assertTrue(rt.remove_contact(b"\x01\x01"))
        self.assertEqual(rt.contacts(), [])
        self.assertTrue(rt.kv_set("a", b"123"))
        self.assertEqual(rt.kv_get("a"), b"123")
        self.assertEqual(rt.kv_list(), ["a"])
        self.assertTrue(rt.kv_del("a"))
        self.assertIsNone(rt.kv_get("a"))
        self.assertEqual(rt.stats()["tx_total"], 0)

    def test_diagnostics_reports_aggregate_table_capacity(self):
        rt = make_rt("diag")
        d = rt.diagnostics()
        self.assertGreater(d["memory"]["kernel_bytes"], 0)
        self.assertGreater(d["memory"]["table_bytes"], 0)
        self.assertEqual(
            d["memory"]["total_bytes"],
            d["memory"]["kernel_bytes"] + d["memory"]["table_bytes"],
        )
        self.assertEqual(d["resources"]["contacts"]["limit"], 255)
        self.assertEqual(d["resources"]["channels"]["limit"], 255)
        self.assertEqual(d["resources"]["kv"]["limit"], 48)
        self.assertEqual(d["resources"]["timers"]["limit"], 32)
        self.assertEqual(d["resources"]["events"]["limit"], 32)
        self.assertEqual(d["resources"]["outbound"]["limit"], 16)
        self.assertEqual(d["resources"]["dedup"]["limit"], 160)
        self.assertEqual(d["resources"]["events"]["allocated"], 4)
        self.assertEqual(d["resources"]["outbound"]["allocated"], 2)
        self.assertEqual(d["resources"]["dedup"]["allocated"], 16)
        initial_tables = d["memory"]["table_bytes"]

        for i in range(5):
            self.assertEqual(rt.add_contact(bytes((0x30 + i,)) + b"\x00" * 31, "c%d" % i), i)
        self.assertEqual(rt.add_channel("diag", psk=b"secret"), mesh.Channel("diag", 0x2B))
        self.assertTrue(rt.kv_set("diag", b"v"))
        tid = rt.backend.timer_add(0, 100, 0)
        self.assertTrue(tid)
        after = rt.diagnostics()
        self.assertEqual(after["resources"]["contacts"]["used"], 5)
        self.assertGreaterEqual(after["resources"]["contacts"]["allocated"], 5)
        self.assertEqual(after["resources"]["channels"]["used"], 1)
        self.assertEqual(after["resources"]["kv"]["used"], 1)
        self.assertEqual(after["resources"]["timers"]["used"], 1)
        self.assertEqual(after["resources"]["timers"]["slots"], 1)
        self.assertGreater(after["memory"]["table_bytes"], initial_tables)
        rt.dispose()

    def test_dispose_releases_kernel(self):
        rt = make_rt("dispose")
        self.assertIsNotNone(rt.backend.k)
        rt.dispose()
        self.assertIsNone(rt.backend.k)
        rt.dispose()

    def test_ctypes_backend_imported_lazily(self):
        # _backend must not pull in the CPython-only ctypes backend at import
        # time: firmware images freeze _backend without _backend_ctypes.
        env = dict(os.environ)
        env["PYTHONPATH"] = os.path.join(ROOT, "sdk")
        res = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; import mcmpy._backend as b;"
                " print('mcmpy._backend_ctypes' in sys.modules, hasattr(b, 'CtypesBackend'))",
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.split(), ["False", "False"])


    def test_snapshot_roundtrip(self):
        rt = make_rt("snap-src")
        rt.add_channel("home", psk=b"secret")
        rt.add_contact(b"\x02" * 32, "carol", 1, 0)
        rt.kv_set("persist", b"yes")
        data = rt.snapshot()
        self.assertIsNotNone(data)
        self.assertTrue(data.startswith(b"MCMP"))

        rt2 = make_rt("snap-dst")
        self.assertTrue(rt2.restore(data))
        self.assertEqual(rt2.channel("home").hash, 0x2B)
        self.assertEqual(rt2.contacts()[0].name, "carol")
        self.assertEqual(rt2.kv_get("persist"), b"yes")

        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            path = tmp.name
        try:
            self.assertTrue(rt.save(path))
            rt3 = make_rt("snap-file")
            self.assertTrue(rt3.load(path))
            self.assertEqual(rt3.kv_get("persist"), b"yes")
            self.assertFalse(rt3.load(path + ".missing"))
        finally:
            os.unlink(path)

    def test_admission_policy_and_forwarding(self):
        rt = make_rt("node")
        tx = []
        rt.set_tx_hook(lambda frame, airtime: tx.append((frame, airtime)))
        decisions = []

        @rt.listen(flt.Events.RX)
        def observe(ctx):
            decisions.append(ctx.source.payload)

        def is_drop(facts):
            return bytes(facts.get(flt.Field.PACKET_PAYLOAD)) == b"drop"

        rt.set_policy(
            flt.Stages.ADMIT,
            flt.AdmissionPolicy(
                operator=flt.FilterPolicy(
                    rules=[flt.Rule("drop", flt.Predicate(is_drop),
                                    flt.Action(flt.ActionKind.DROP))]
                )
            ),
        )
        rt.start()
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"drop")
        self.assertEqual(rt.backend.inject_rx(raw, -40, -50, 100), mesh.RX_DROPPED_GATE)
        rt.step(100)
        self.assertEqual(len(decisions), 0)
        self.assertEqual(len(tx), 0)
        self.assertEqual(rt.stats()["rx_dropped_gate"], 1)

        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"keep")
        self.assertEqual(rt.backend.inject_rx(raw, -40, -50, 200), mesh.RX_OK)
        rt.step(200)
        self.assertEqual(decisions, [b"keep"])
        self.assertEqual(rt.stats()["rx_forwarded"], 1)
        rt.step(200 + 1000)
        self.assertEqual(len(tx), 1)
        self.assertTrue(tx[0][1] > 0)

    def test_listeners_stay_active_and_exception_logged(self):
        rt = make_rt("node2")
        calls = []

        @rt.listen(flt.Events.RX)
        def slow(ctx):
            calls.append(1)
            time.sleep(0.01)

        @rt.listen(flt.Events.RX)
        def broken(ctx):
            raise RuntimeError("boom")

        rt.start()
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x")
        rt.backend.inject_rx(raw, 0, -50, 0)
        rt.step(0)
        raw2 = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"y")
        rt.backend.inject_rx(raw2, 0, -50, 10)
        rt.step(10)
        self.assertEqual(len(calls), 2)
        self.assertTrue(any(e[0] == "broken" for e in rt.errors()))

    def test_c_side_event_mask(self):
        rt = make_rt("mask-node")
        rt.start(0)
        # No RAW_CUSTOM handler and no tx hook: RAW_CUSTOM RX and TX events are
        # suppressed in C, but forwarding still happens.
        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"quiet"), -20, -50, 0)
        self.assertIsNone(rt.backend.pop_event())
        tx = []
        rt.set_tx_hook(lambda frame, airtime: tx.append(frame))
        rt.step(1000)
        self.assertEqual(len(tx), 1)
        # Adding an RX handler after start updates the C mask immediately.
        seen = []

        @rt.listen(
            flt.Events.RX,
            when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
        )
        def on_raw(ctx):
            seen.append(ctx.source.payload)

        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"loud"), -20, -50, 1000)
        rt.step(1000)
        self.assertEqual(seen, [b"loud"])
        # A raw event listener requests all RX types; removing it narrows again.
        all_seen = []
        listener = lambda kind, pkt: all_seen.append((kind, pkt.payload_type))
        rt.add_event_listener(listener)
        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.CONTROL, b"ctl"), -20, -50, 2000)
        rt.step(2000)
        self.assertIn(("rx", mesh.PacketType.CONTROL), all_seen)
        rt.remove_event_listener(listener)
        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.CONTROL, b"ctl2"), -20, -50, 3000)
        rt.step(3000)
        self.assertEqual(all_seen.count(("rx", mesh.PacketType.CONTROL)), 1)

    def test_timers(self):
        rt = make_rt("timer")
        hits = []

        @rt.every(seconds=0.1)
        def every_tick():
            hits.append("every")

        @rt.after(seconds=0.25)
        def once():
            hits.append("once")

        rt.start(0)
        for t in range(0, 351, 10):
            rt.step(t)
        self.assertEqual(hits.count("every"), 3)
        self.assertEqual(hits.count("once"), 1)


class RuntimeTests(unittest.TestCase):
    def test_now_seconds_uses_shared_clock(self):
        rt = make_rt("clockrt")
        old_offset = mesh.clock._offset_s
        try:
            mesh.clock.set_unix(1800000000)
            self.assertGreaterEqual(rt.now_seconds(), 1800000000)
            rt.time_offset = 60
            self.assertGreaterEqual(rt.now_seconds(), 1800000060)
        finally:
            mesh.clock._offset_s = old_offset

    def test_commands_and_config(self):
        rt = make_rt("cfg")
        cfg = mesh.Config(
            "mqtt",
            topic=mesh.Str("meshcore/home"),
            enabled=mesh.Bool(True),
            interval=mesh.Int(30, min=1, max=3600),
        )
        rt.register_config(cfg)

        @rt.command("ping")
        def ping(ctx):
            ctx.reply("pong " + ctx.args)

        @rt.command("secret", admin=True)
        def secret(ctx):
            ctx.reply("ok")

        rt.start()
        self.assertIn("mqtt.topic", rt.run_command("apps"))
        self.assertEqual(rt.run_command("get mqtt.topic"), "meshcore/home")
        self.assertEqual(rt.run_command("set mqtt.topic home/mesh"), "ok mqtt.topic = home/mesh")
        self.assertEqual(cfg.topic, "home/mesh")
        self.assertEqual(rt.kv_get("mqtt.topic"), b"home/mesh")
        self.assertTrue(rt.run_command("set mqtt.interval nope").startswith("error:"))
        self.assertEqual(rt.run_command("set mqtt.interval 60"), "ok mqtt.interval = 60")
        self.assertEqual(rt.run_command("ping hi"), "pong hi")
        self.assertEqual(rt.run_command("secret"), "error: admin required")
        self.assertEqual(rt.run_command("secret", admin=True), "ok")
        self.assertIn("stats", rt.run_command("help"))

        # New Config on same runtime picks up persisted values.
        cfg2 = mesh.Config("mqtt", topic=mesh.Str("default"), interval=mesh.Int(5))
        rt.register_config(cfg2)
        self.assertEqual(cfg2.topic, "home/mesh")
        self.assertEqual(cfg2.interval, 60)

    def test_channel_filter(self):
        rt = make_rt("filter")
        rt.add_channel("home", psk=b"secret")
        home = mesh.Channel("home")
        seen = []

        @rt.listen(
            flt.Events.RX,
            when=flt.All([
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                flt.ValueMatch(flt.Field.CHANNEL_HASH, flt.Operator.IS, 0x2B),
            ]),
        )
        def on_home(ctx):
            seen.append(ctx.source.payload)

        rt.start()
        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x2bhi"), 0, -50, 0)
        rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x99no"), 0, -50, 1)
        rt.step(1)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], b"\x2bhi")
        self.assertEqual(rt._channel_hash(home), 0x2B)

    def test_invalid_event_fields_are_rejected(self):
        rt = make_rt("missing")
        with self.assertRaises(ValueError):
            rt.listen(
                flt.Events.RX,
                when=flt.ValueMatch(flt.Field.ADVERT_VERIFIED, flt.Operator.IS, True),
            )
        with self.assertRaises(ValueError):
            rt.listen(flt.Events.DEVICE_RX, lambda ctx: None)

    def test_sim_forwarding_and_dedup(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        c = sim.add_node("carol")
        seen = {"b": [], "c": []}

        raw_condition = flt.ValueMatch(
            flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM
        )

        @b.listen(flt.Events.RX, when=raw_condition)
        def on_b(ctx):
            seen["b"].append(ctx.source)

        @c.listen(flt.Events.RX, when=raw_condition)
        def on_c(ctx):
            seen["c"].append(ctx.source)

        a.send(b"hello", payload_type=mesh.PacketType.RAW_CUSTOM)
        sim.run_for(3000, step_ms=10)
        self.assertEqual(len(seen["b"]), 1)
        self.assertEqual(len(seen["c"]), 1)
        self.assertEqual(seen["b"][0].payload, b"hello")
        self.assertEqual(len(sim.transmissions), 3)
        self.assertEqual(a.stats()["rx_dup"], 2)
        self.assertEqual(b.stats()["rx_forwarded"], 1)
        self.assertEqual(c.stats()["rx_forwarded"], 1)

    def test_sim_gate_blocks(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        c = sim.add_node("carol")
        sim.disconnect("alice", "carol")
        seen = []

        b.set_policy(
            flt.Stages.ADMIT,
            flt.AdmissionPolicy(
                operator=flt.FilterPolicy(
                    rules=[flt.Rule(
                        "drop-spam",
                        flt.Predicate(
                            lambda facts: bytes(facts.get(flt.Field.PACKET_PAYLOAD)) == b"spam"
                        ),
                        flt.Action(flt.ActionKind.DROP),
                    )]
                )
            ),
        )

        @c.listen(
            flt.Events.RX,
            when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
        )
        def on_c(ctx):
            seen.append(ctx.source.payload)

        a.send(b"spam", payload_type=mesh.PacketType.RAW_CUSTOM)
        a.send(b"good", payload_type=mesh.PacketType.RAW_CUSTOM)
        sim.run_for(3000, step_ms=10)
        self.assertEqual(seen, [b"good"])
        self.assertEqual(b.stats()["rx_dropped_gate"], 1)
        self.assertEqual(b.stats()["rx_forwarded"], 1)

    def test_async_handler_and_reply(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        replies = []

        raw_condition = flt.ValueMatch(
            flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM
        )

        @b.listen(flt.Events.RX, when=raw_condition)
        async def bot(ctx):
            await asyncio.sleep(0)
            b.reply(ctx.source, b"re:" + ctx.source.payload)

        @a.listen(flt.Events.RX, when=raw_condition)
        def on_reply(ctx):
            replies.append(ctx.source.payload)

        a.send(b"ping", payload_type=mesh.PacketType.RAW_CUSTOM)
        asyncio.run(sim.run_for_async(3000, step_ms=10))
        self.assertEqual(replies, [b"re:ping"])

    def test_direct_reply_path(self):
        rt = make_rt("direct")
        tx = []
        rt.set_tx_hook(lambda frame, airtime: tx.append(frame))
        rt.start()
        raw = build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"hi", path=b"\x01\x02\x03", path_hash_size=1)
        pkt = mesh.Packet(raw)
        rt.reply(pkt, b"yo")
        rt.step(0)
        self.assertEqual(len(tx), 1)
        out = parse_packet(tx[0])
        self.assertEqual(out["route"], mesh.Route.DIRECT)
        self.assertEqual(out["path"], b"\x03\x02\x01")
        self.assertEqual(out["payload"], b"yo")

    def test_sim_timer(self):
        sim = VirtualMesh()
        rt = sim.add_node("ticker")
        hits = []

        @rt.every(seconds=0.1)
        def tick():
            hits.append(sim.now_ms)

        @rt.after(seconds=0.25)
        def once():
            hits.append(("once", sim.now_ms))

        sim.run_for(500, step_ms=5)
        self.assertEqual(len([h for h in hits if isinstance(h, int)]), 5)
        self.assertEqual(len([h for h in hits if isinstance(h, tuple)]), 1)


if __name__ == "__main__":
    unittest.main()
