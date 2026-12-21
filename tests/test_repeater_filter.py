import hashlib
import importlib.util
import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402
from mcmpy.messaging import _channel_secret32  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def channel_secret(name):
    return _channel_secret32(hashlib.sha256(name.encode()).digest()[:16])


def channel_hash(name):
    return hashlib.sha256(hashlib.sha256(name.encode()).digest()[:16]).digest()[0]


def load_fork_example():
    path = os.path.join(ROOT, "examples", "repeater_fork.py")
    spec = importlib.util.spec_from_file_location("example_repeater_fork", path)
    mod = importlib.util.module_from_spec(spec)
    orig_run = mesh.run
    mesh.run = lambda *a, **k: None
    try:
        spec.loader.exec_module(mod)
    finally:
        mesh.run = orig_run
        mesh.reset()
    return mod


FORK = None


def setUpModule():
    global FORK
    mesh.reset()
    mesh.clock.set_unix(1700000000)
    mesh.clock._set_now_ms(0)
    old_root = config_mod._CONFIG_ROOT
    load_root = tempfile.mkdtemp(prefix="mcmpy-fork-load-")
    config_mod._CONFIG_ROOT = load_root
    try:
        FORK = load_fork_example()
    finally:
        config_mod._CONFIG_ROOT = old_root
        shutil.rmtree(load_root, ignore_errors=True)


class TinyPatternTests(unittest.TestCase):
    def test_tinyregex_dialect(self):
        TinyPattern = FORK.TinyPattern
        cases = [
            (r"^Bot$", "Bot", True),
            (r"^Bot$", "Bot2", False),
            (r"Bot", "MyBot2", True),
            (r"^Bot[0-9]+$", "Bot42", True),
            (r"^\d\d\d$", "042", True),
            (r"^\d\d\d$", "0422", False),
            (r"^Alice$|^Bob$", "Bob", True),
            (r"^Alice|Bob$", "Alice2", True),
            (r"^(Alice\|Bob)$", "(Alice|Bob)", True),
            (r"^(Alice|Bob)$", "Bob", False),
            (r"*Bot", "Bot", False),
            (r"A^B", "A^B", False),
            (r"a**", "aaa", False),
            (r"^v1\.2$", "v1.2", True),
            (r"^colou?r$", "color", True),
            (r"^RX\s+OK$", "RX  OK", True),
            (r"[|]", "|", True),
            (r"^..$", "é", True),
            (r"\bBot", "bBot", True),
            (r"\bBot", " Bot", False),
            (r"^\d{3}$", "123", False),
        ]
        for pat, s, want in cases:
            self.assertEqual(TinyPattern(pat).match(s), want, (pat, s))

    def test_pattern_validation(self):
        with self.assertRaises(ValueError):
            FORK.TinyPattern("a|")
        with self.assertRaises(ValueError):
            FORK.TinyPattern("|".join(["a"] * 9))
        with self.assertRaises(ValueError):
            FORK.parse_pattern("x" * 32, 31)


class SpamScorerTests(unittest.TestCase):
    def test_rate_floor_and_warmup_gate(self):
        scorer = FORK.SpamScorer()
        scorer.mode = FORK.SpamScorer.MODE_DROP
        self.assertEqual(scorer.evaluate("Alice", "hello there friend today", 9, 0x11, 30000), 0)
        self.assertFalse(scorer.is_warming())
        score = 0
        for _ in range(32):
            score = scorer.evaluate("FloodBot", "x", 9, 0x11, 30010)
        self.assertEqual(score, 100)
        self.assertTrue(scorer.should_drop(score))
        self.assertGreaterEqual(scorer.flagged, 1)

    def test_shadow_never_drops(self):
        scorer = FORK.SpamScorer()
        scorer.set_mode(FORK.SpamScorer.MODE_SHADOW, 0)
        for _ in range(40):
            scorer.evaluate("FloodBot", "hello there friend today", 3, 0x11, 30000)
        self.assertFalse(scorer.is_warming())
        self.assertFalse(scorer.should_drop(100))


class ForkExampleTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-fork-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _repeater(self, name="rpt"):
        node = FORK.make_fork_repeater(
            name,
            features_path=os.path.join(self.tmp, name + "-features.json"),
            lib_path=LIB,
        )
        node.runtime.start(0)
        return node

    def _inject_grp(self, r, chan, sender, text, now_ms, ts=1700000000, path=b""):
        plain = struct.pack("<IB", ts, 0) + ("%s: %s" % (sender, text)).encode()
        enc = r.runtime.backend.encrypt_then_mac(channel_secret(chan), plain)
        payload = bytes((channel_hash(chan),)) + enc
        raw = build_packet(mesh.FLOOD, mesh.GRP_TXT, payload, path=path)
        return r.runtime.backend.inject_rx(raw, -20, -70, now_ms)

    def _inject_raw(self, r, ptype, payload, now_ms, path=b""):
        raw = build_packet(mesh.FLOOD, ptype, payload, path=path)
        return r.runtime.backend.inject_rx(raw, -20, -70, now_ms)

    def test_cli_rule_lifecycle(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(
            cmd("filter"),
            "on; rules 0/32; chans 0/32; ratelimit advert 0h; cache 0; limiter 0; aborted 0",
        )
        self.assertEqual(cmd("filter add chan=#memes"), "OK - rule 0 added")
        self.assertEqual(
            cmd(r"filter add type=txt sender=^SpamBot$ text=^BEACON hops=[2,*]"),
            "OK - rule 1 added",
        )
        self.assertEqual(
            cmd("filter list"),
            "0: drop chan=#memes\n1: drop type=txt hops=[2,*] sender=^SpamBot$ text=^BEACON",
        )
        self.assertEqual(
            cmd("filter get 1"),
            "drop type=txt hops=[2,*] sender=^SpamBot$ text=^BEACON hits=0 air=0s",
        )
        self.assertEqual(cmd("filter disable 1"), "OK - rule 1 disabled")
        self.assertEqual(cmd("filter enable 1"), "OK - rule 1 enabled")
        self.assertEqual(cmd("filter move 1 0"), "OK - rule 1 moved to 0")
        self.assertTrue(cmd("filter list").startswith("0: drop type=txt"))
        self.assertEqual(cmd("filter insert 0 chan=#news"), "OK - rule 0 inserted")
        self.assertEqual(cmd("filter replace 0 chan=#alerts"), "OK - rule 0 replaced")
        self.assertEqual(cmd("filter del 0"), "OK - rule 0 deleted")
        self.assertEqual(cmd("filter clear"), "OK - rules cleared (chans kept)")
        self.assertEqual(cmd("filter list"), "no rules")
        self.assertEqual(cmd("filter off"), "OK - filter off")
        self.assertEqual(cmd("filter on"), "OK - filter on")
        # Remote admin CLI reaches the same commands through server fallback.
        self.assertEqual(r.server.execute_cli("filter list", 0), "no rules")

    def test_cli_errors(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(cmd("filter add prob=0"), "Err - range")
        self.assertEqual(cmd("filter add prob=101"), "Err - range")
        self.assertEqual(cmd("filter add bogus=1"), "Err - not found")
        self.assertEqual(cmd("filter add nonsense"), "Err - value")
        self.assertEqual(cmd("filter add type=bogus"), "Err - not found")
        self.assertEqual(cmd("filter add route=sideways"), "Err - value")
        self.assertEqual(cmd("filter add hops=[5,2]"), "Err - value")
        self.assertEqual(cmd("filter add sender=^" + "x" * 40), "Err - value")
        self.assertEqual(cmd("filter add chan=nosuchchan"), "Err - not found")
        self.assertEqual(cmd("filter add type=req sender=^Bot$"), "Err - value")
        self.assertEqual(cmd("filter get 0"), "Err - not found")
        self.assertEqual(cmd("filter get x"), "Err - value")
        self.assertEqual(cmd("filter bogus"), "Err - usage")
        self.assertEqual(cmd('filter add text="unterminated'), "Err - usage")
        self.assertEqual(cmd("filter list"), "no rules")

    def test_chan_store_cli(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(cmd("filter chan list"), "no channels")
        self.assertEqual(cmd("filter chan add privchan zz"), "Err - psk")
        self.assertEqual(cmd("filter chan add privchan"), "Err - psk")
        self.assertEqual(
            cmd("filter chan add #local"),
            "OK - chan #local h=%02X (derived)" % channel_hash("#local"),
        )
        self.assertEqual(cmd("filter chan add #local"), "Err - exists")
        self.assertIn("0:#local:", cmd("filter chan list"))
        self.assertEqual(cmd("filter chan del #local"), "OK - chan #local deleted")
        self.assertEqual(cmd("filter chan del #local"), "Err - not found")

    def test_forward_drop_and_terminal_forward(self):
        r = self._repeater()
        r.add_channel("#memes")
        cmd = r.run_command
        self.assertEqual(cmd(r"filter add chan=#memes sender=^SpamBot$"), "OK - rule 0 added")
        self.assertEqual(self._inject_grp(r, "#memes", "SpamBot", "BEACON 1", 1000), mesh.RX_LOCAL)
        self.assertEqual(self._inject_grp(r, "#memes", "Alice", "hello", 2000), mesh.RX_OK)
        self.assertIn("0:1", cmd("filter stats"))
        self.assertEqual(cmd(r"filter insert 0 chan=#memes sender=^Alice$ action=forward"), "OK - rule 0 inserted")
        self.assertEqual(cmd("filter add chan=#memes"), "OK - rule 2 added")
        self.assertEqual(self._inject_grp(r, "#memes", "Alice", "again", 3000), mesh.RX_OK)
        self.assertEqual(self._inject_grp(r, "#memes", "Carol", "noisy", 4000), mesh.RX_LOCAL)

    def test_hops_interval_and_type(self):
        r = self._repeater()
        r.add_channel("#test")
        cmd = r.run_command
        self.assertEqual(cmd("filter add chan=#test hops=[2,*]"), "OK - rule 0 added")
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "one hop", 1000, path=b"\xaa"), mesh.RX_OK)
        self.assertEqual(
            self._inject_grp(r, "#test", "Alice", "two hops", 2000, ts=1700000001, path=b"\xaa\xbb"),
            mesh.RX_LOCAL,
        )
        self.assertEqual(cmd("filter add type=advert"), "OK - rule 1 added")
        self.assertEqual(self._inject_raw(r, mesh.ADVERT, b"\x07" * 40, 3000), mesh.RX_LOCAL)

    def test_throttle_passes_one_per_window(self):
        r = self._repeater()
        r.add_channel("#test")
        cmd = r.run_command
        self.assertEqual(cmd("filter add chan=#test throttle=60"), "OK - rule 0 added")
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "m1", 1000), mesh.RX_OK)
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "m2", 2000), mesh.RX_LOCAL)
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "m3", 62000), mesh.RX_OK)
        get = cmd("filter get 0")
        self.assertIn("hits=1", get)
        self.assertIn("pass=2", get)

    def test_advert_limiter(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(cmd("filter ratelimit advert 1"), "OK - advert ratelimit 1h")

        def advert(origin_byte, seq, now):
            payload = bytes((origin_byte,)) * 32 + struct.pack("<IB", 1700000000 + seq, 2) + bytes((seq & 0xFF,))
            return self._inject_raw(r, mesh.ADVERT, payload, now)

        self.assertEqual(advert(0x11, 1, 1000), mesh.RX_OK)
        self.assertEqual(advert(0x11, 2, 2000), mesh.RX_LOCAL)
        self.assertEqual(advert(0x22, 3, 3000), mesh.RX_OK)
        self.assertIn("lim:1", cmd("filter stats"))
        self.assertEqual(cmd("filter ratelimit"), "ratelimit advert 1h; cache 2")
        self.assertEqual(cmd("filter ratelimit clear"), "OK - advert cache cleared")
        self.assertEqual(advert(0x11, 4, 4000), mesh.RX_OK)

    def test_deadpair_backoff_and_revival(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(cmd("filter deadpair on"), "OK - deadpair on")

        def req(seq, now_ms):
            return self._inject_raw(r, mesh.REQ, bytes((0xAA, 0xBB, seq)) + b"padpad", now_ms)

        minute = 60000
        for i in range(8):
            self.assertEqual(req(i + 1, i * minute), mesh.RX_OK)
        self.assertEqual(req(9, 8 * minute), mesh.RX_OK)
        self.assertEqual(req(10, 119 * minute), mesh.RX_OK)
        self.assertEqual(req(11, 121 * minute), mesh.RX_LOCAL)
        status = cmd("filter deadpair")
        self.assertIn("dead 1", status)
        self.assertIn("refused req 1", status)
        self._inject_raw(r, mesh.RESPONSE, bytes((0xBB, 0xAA, 1)), 122 * minute)
        self.assertEqual(req(12, 123 * minute), mesh.RX_OK)
        self.assertEqual(cmd("filter deadpair clear"), "OK - deadpair cleared")

    def test_spam_shadow_counts(self):
        r = self._repeater()
        r.add_channel("#test")
        cmd = r.run_command
        self.assertEqual(cmd("filter spam shadow"), "OK - spam shadow")
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "hello there friend today", 1000), mesh.RX_OK)
        self.assertIn("scored 1", cmd("filter spam"))
        self.assertEqual(cmd("filter spam reset"), "OK - spam counters reset")
        self.assertIn("scored 0", cmd("filter spam"))

    def test_battery_cli_validation(self):
        r = self._repeater()
        cmd = r.run_command
        self.assertEqual(cmd("battery"), "batt 0mV; gate off; drops 0")
        self.assertEqual(cmd("battery 0"), "Err - range")
        self.assertEqual(cmd("battery 10001"), "Err - range")
        self.assertEqual(cmd("battery abc"), "Err - usage")
        self.assertEqual(cmd("battery on"), "Err - usage")
        self.assertEqual(cmd("battery 3300 3200"), "Err - value")
        self.assertEqual(cmd("battery 3300 3500 junk"), "Err - usage")
        self.assertEqual(cmd("battery 9801"), "Err - range")
        self.assertEqual(cmd("battery 9800"), "OK - gate on; suspend <9800mV; resume >=10000mV")
        self.assertEqual(cmd("battery off"), "OK - battery gate off")
        self.assertEqual(
            cmd("battery"),
            "batt 0mV; gate off; suspend <9800mV; resume >=10000mV; drops 0",
        )

    def test_battery_suspends_forwarding_with_debounce(self):
        r = self._repeater()
        r.add_channel("#test")
        cmd = r.run_command
        app = r._fork_app
        self.assertEqual(cmd("battery 3300"), "OK - gate on; suspend <3300mV; resume >=3500mV")
        r.runtime.battery_mv = 3200

        def sample_steps(n):
            for _ in range(n):
                app._tick()
                r.runtime.now_ms += 30000

        sample_steps(3)
        self.assertTrue(app.battery.suspended)
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "held", 1000), mesh.RX_LOCAL)
        status = cmd("battery")
        self.assertIn("SUSPENDED", status)
        self.assertIn("drops 1", status)
        r.runtime.battery_mv = 3600
        sample_steps(3)
        self.assertFalse(app.battery.suspended)
        self.assertEqual(self._inject_grp(r, "#test", "Alice", "free", 2000), mesh.RX_OK)

    def test_rules_persist_across_restart(self):
        features = os.path.join(self.tmp, "features.json")
        r = FORK.make_fork_repeater("persist1", features_path=features, lib_path=LIB)
        r.runtime.start(0)
        self.assertEqual(r.run_command("filter add chan=#memes"), "OK - rule 0 added")
        self.assertEqual(r.run_command("filter ratelimit advert 24"), "OK - advert ratelimit 24h")
        self.assertEqual(r.run_command("battery 3300 3600"), "OK - gate on; suspend <3300mV; resume >=3600mV")
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        r2 = FORK.make_fork_repeater("persist1", features_path=features, lib_path=LIB)
        self.assertEqual(r2.run_command("filter list"), "0: drop chan=#memes")
        self.assertEqual(r2.run_command("filter ratelimit"), "ratelimit advert 24h; cache 0")
        self.assertIn("suspend <3300mV; resume >=3600mV", r2.run_command("battery"))

    def test_bot_cli_and_reply(self):
        node = self._repeater("botrpt")
        cmd = node.run_command
        self.assertEqual(cmd("bot"), "bot: off, name (node), chan (none)")
        self.assertEqual(cmd("bot on"), "OK - bot on")
        self.assertEqual(cmd("bot name TestBot"), "OK - name set")
        self.assertEqual(cmd("bot chan #test"), "OK - chan h=%02X" % channel_hash("#test"))
        alice = mesh.Companion("alice", port=None, ble=False, lib_path=LIB)
        alice.add_channel("#test")
        got = []

        @alice.on("message", channel="#test")
        def on_chan(msg):
            if msg.kind == "channel":
                got.append((msg.sender, msg.text))

        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        alice.send_channel_message("#test", "ping", sender_name="Alice")
        dev.run_for(6000, step_ms=20)
        self.assertIn(("TestBot", "@[Alice]"), got)

    def test_meshclock_median_steps_clock(self):
        node = self._repeater("clockrpt")
        cmd = node.run_command
        mesh.clock.set_unix(1800000000)
        node.runtime.time_offset = 0
        self.assertEqual(cmd("clock mesh slots 3 2"), "OK - mesh clock slots 3/2")
        self.assertEqual(cmd("clock mesh tolerance 60 0"), "OK - mesh clock tolerance 60/0")
        self.assertEqual(cmd("clock mesh on"), "OK - mesh clock sync on")
        mc = node._fork_app.meshclock
        base = 1800000000
        for i in range(3):
            pub = bytearray(32)
            pub[8] = i + 1
            pub[14] = i + 2
            pub[20] = i + 3
            pub[26] = i + 4
            mc.on_advert({"verified": True, "pubkey": bytes(pub), "timestamp": base + 10})
        self.assertEqual(node.runtime.now_seconds(), base + 10)
        self.assertIn("median=+10s", cmd("clock mesh stats"))
        self.assertIn("last=set(+10 s)", cmd("clock mesh"))
        # Remote CLI dispatch reaches the mesh clock command too.
        self.assertIn("mode=mesh", node.server.execute_cli("clock mesh", 0))

    def test_ham_cli_classify_and_gate(self):
        node = self._repeater("hamrpt")
        cmd = node.run_command
        self.assertEqual(cmd("ham"), "off - all packets use normal tx power")
        self.assertEqual(cmd("ham on"), "OK - ham on")
        self.assertEqual(cmd("ham"), "waiting - no callsign")
        self.assertEqual(cmd("ham callsign n0call"), "OK - callsign set to N0CALL")
        self.assertEqual(cmd("ham"), "waiting - node name must include N0CALL")
        node.name("N0CALL repeater")
        status = cmd("ham")
        self.assertTrue(status.startswith("on - call N0CALL"), status)
        self.assertEqual(cmd("ham tx 99"), "Err - range")
        self.assertEqual(cmd("ham tx 22"), "OK - ham tx set to 22 dBm")
        self.assertEqual(cmd("ham channel add #test"), "OK - #test now uses ham power")
        self.assertEqual(cmd("ham channel list"), "Public, #test")
        app = node._fork_app
        self.assertTrue(app.ham.classify(mesh.ADVERT, b"\x00" * 40))
        self.assertFalse(app.ham.classify(mesh.REQ, b"\x00" * 40))
        # Public channel group text verifies as public; unknown channel secret does not.
        plain = struct.pack("<IB", 1800000000, 0) + b"Alice: hello"
        enc = node.runtime.backend.encrypt_then_mac(
            _channel_secret32(FORK.PUBLIC_PSK), plain
        )
        payload = bytes((hashlib.sha256(FORK.PUBLIC_PSK).digest()[0],)) + enc
        self.assertTrue(app.ham.classify(mesh.GRP_TXT, payload))
        self.assertTrue(app.ham.active())

    def test_fleet_script_ack_and_dedup(self):
        node = self._repeater("fleetrpt")
        cmd = node.run_command
        psk_hex = "ab" * 16
        self.assertEqual(cmd("fleet on"), "OK - fleet on")
        self.assertEqual(
            cmd("fleet chan set " + psk_hex),
            "OK - fleet channel set h=%02X (PSK holder = admin)" % hashlib.sha256(bytes.fromhex(psk_hex)).digest()[0],
        )
        self.assertEqual(cmd("fleet reply 1"), "OK - reply window 1s")
        alice = mesh.Companion("alice", port=None, ble=False, lib_path=LIB)
        alice.add_channel("mcmpy-fleet", psk=bytes.fromhex(psk_hex))
        got = []

        @alice.on("message")
        def on_msg(msg):
            if msg.kind == "channel":
                got.append((msg.sender, msg.text))

        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        script = "!id job1\n!ack\nfilter add chan=#news"
        alice.send_channel_message("mcmpy-fleet", script, sender_name="Boss")
        dev.run_for(8000, step_ms=20)
        self.assertEqual(node.run_command("filter list"), "0: drop chan=#news")
        self.assertIn(("fleetrpt", "job1\nOK - rule 0 added"), got)
        # Resend of the same key is a duplicate: no second rule added.
        got.clear()
        alice.send_channel_message("mcmpy-fleet", script, sender_name="Boss")
        dev.run_for(4000, step_ms=20)
        self.assertEqual(node.run_command("filter list"), "0: drop chan=#news")
        status = node.run_command("fleet")
        self.assertIn("dup:1", status)


if __name__ == "__main__":
    unittest.main()
