import asyncio
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import node as node_mod  # noqa: E402
from mcmpy.meshcore_companion import RESP_CODE_SELF_INFO  # noqa: E402
from mcmpy.sim import VirtualMesh  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))
SEED = bytes(range(32))
SEED2 = bytes(range(32, 64))


class FakePin:
    def __init__(self, num, mode=None, value=0):
        self.num = num
        self.mode = mode
        self.val = value

    def value(self, v=None):
        if v is None:
            return self.val
        self.val = v


class FakePinClass:
    IN = "IN"
    OUT = "OUT"

    def __new__(cls, num, mode=None, value=0):
        return FakePin(num, mode, value)


class FakeSPI:
    def __init__(self, bus, **kwargs):
        self.bus = bus
        self.kwargs = kwargs


class FakeMachine:
    Pin = FakePinClass

    @staticmethod
    def SPI(bus, **kwargs):
        return FakeSPI(bus, **kwargs)


class FakeRadioMod:
    def __init__(self):
        self.init_calls = []
        self.set_calls = []

    def radio_init(self, spi, cs, busy, **kwargs):
        self.init_calls.append(kwargs)

    def radio_status(self):
        return (1, 0, 0)

    def radio_set_frequency(self, hz):
        self.set_calls.append(("freq", hz))
        return 0

    def radio_set_modem(self, bw, sf, cr):
        self.set_calls.append(("modem", bw, sf, cr))
        return 0

    def radio_set_tx_power(self, dbm):
        self.set_calls.append(("power", dbm))
        return 0


def frame(payload):
    return b"<" + struct.pack("<H", len(payload)) + payload


class SimpleApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-simple-")
        self.state = os.path.join(self.tmp, "state.bin")
        self.boards = os.path.join(self.tmp, "boards")
        os.mkdir(self.boards)

    def tearDown(self):
        node_mod._current_radio = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _copy_profile(self, profile_id):
        with open(os.path.join(ROOT, "boards", profile_id + ".json")) as f:
            data = f.read()
        with open(os.path.join(self.boards, profile_id + ".json"), "w") as f:
            f.write(data)
        return json.loads(data)

    def test_init_radio_auto_detects_and_settings_flow_to_node(self):
        self._copy_profile("heltec_v3")
        fake = FakeRadioMod()
        radio = mesh.init_radio(boards_dir=self.boards, machine=FakeMachine, radio=fake)
        self.assertIsInstance(radio, mesh.Radio)
        self.assertEqual((radio.freq_khz, radio.bw_hz, radio.sf, radio.cr), (869525, 62500, 8, 5))
        self.assertTrue(fake.init_calls)

        radio.set_settings(freq_khz=915000, bw_hz=125000, sf=9, cr=6)
        radio.set_tx_power(20)

        rep = mesh.Repeater(
            name="hilltop", seed=SEED, state_path=self.state, lib_path=LIB
        )
        rt = rep.runtime
        self.assertEqual((rt.freq_khz, rt.bw_hz, rt.sf, rt.cr), (915000, 125000, 9, 6))
        self.assertEqual(rt.tx_power, 20)

        # After the node exists, radio calls apply immediately.
        radio.set_tx_power(17)
        self.assertEqual(rt.tx_power, 17)
        radio.set_settings(sf=10)
        self.assertEqual(rt.sf, 10)

    def test_init_radio_ambiguous_or_missing_profile(self):
        with self.assertRaises(ValueError):
            mesh.init_radio(boards_dir=self.boards, machine=FakeMachine, radio=FakeRadioMod())
        self._copy_profile("heltec_v3")
        self._copy_profile("waveshare_rp2040_lora")
        with self.assertRaises(ValueError):
            mesh.init_radio(boards_dir=self.boards, machine=FakeMachine, radio=FakeRadioMod())
        # Explicit id works among many.
        radio = mesh.init_radio(
            "waveshare_rp2040_lora", boards_dir=self.boards,
            machine=FakeMachine, radio=FakeRadioMod(),
        )
        self.assertEqual(radio.profile["id"], "waveshare_rp2040_lora")

    def test_repeater_region_and_persistence(self):
        rep = mesh.Repeater(
            name="hilltop", seed=SEED, state_path=self.state, radio=False, lib_path=LIB
        )
        rep.set_position_microdegrees(45500000, -122500000)
        self.assertIs(rep.add_region("#oma"), rep)
        key = hashlib.sha256(b"#oma").digest()[:16]
        exp_hash = hashlib.sha256(key).digest()[0]
        chan = rep.channel("#oma")
        self.assertIsNotNone(chan)
        self.assertEqual(chan.hash, exp_hash)
        self.assertEqual(rep.regions, [("#oma", key)])
        self.assertEqual(rep.runtime.default_scope_name, "#oma")
        self.assertEqual(rep.runtime.default_scope_key, key)

        rep.add_contact(b"\xaa" * 32, "alice", 1, 0)
        rep.save()

        rep2 = mesh.Repeater(
            name="hilltop", seed=SEED2, state_path=self.state, radio=False, lib_path=LIB
        )
        self.assertEqual(rep2.pubkey, rep.pubkey)  # snapshot identity wins over seed=
        self.assertEqual([c.name for c in rep2.contacts()], ["alice"])
        self.assertIsNotNone(rep2.channel("#oma"))  # channel (and PSK) persisted
        # Documented caveat: own position is not in the snapshot; main.py
        # re-asserts it every boot (as in the example).
        self.assertEqual(rep2.runtime.latitude, 0)

    def test_companion_config_and_persistence(self):
        comp = mesh.Companion(
            name="my-companion", seed=SEED, state_path=self.state, radio=False,
            transport="tcp", host="127.0.0.1", port=0, lib_path=LIB,
        )
        comp.set_position(45.5, -122.5)
        comp.add_channel("home", psk=b"public shared secret")
        comp.add_channel("private", psk=b"only the two of us")
        comp.add_contact(b"\xaa" * 32, "alice")
        comp.add_contact(b"\xbb" * 32, "bob")
        comp.save()

        comp2 = mesh.Companion(
            name="my-companion", seed=SEED2, state_path=self.state, radio=False,
            transport="tcp", host="127.0.0.1", port=0, lib_path=LIB,
        )
        self.assertEqual(comp2.pubkey, comp.pubkey)
        self.assertEqual(sorted(c.name for c in comp2.contacts()), ["alice", "bob"])
        self.assertEqual(sorted(c.name for c in comp2.channels()), ["home", "private"])
        with self.assertRaises(ValueError):
            mesh.Companion(transport="smoke-signals")

    def test_bot_over_virtual_mesh(self):
        sim = VirtualMesh()
        user = sim.add_node("user", lib_path=LIB)
        bot_rt = sim.add_node("botnode", lib_path=LIB)
        user.add_channel("home", psk=b"correct horse battery staple")

        bot = mesh.Bot(
            runtime=bot_rt, channel="home", psk=b"correct horse battery staple",
            state_path=None, radio=False,
        )
        bot.command("!ping", "pong")

        @bot.command("!time")
        def _time(msg):
            return "t=%d" % msg.timestamp

        seen = []

        @user.on("message", channel="home")
        def _seen(msg):
            seen.append(msg.text)

        user.send_channel_message("home", "!ping")
        user.send_channel_message("home", "!time please", timestamp=4242)
        user.send_channel_message("home", "unrelated chatter")
        sim.run_for(3000, step_ms=10)
        self.assertIn("botnode: pong", seen)
        self.assertTrue(any("t=4242" in s for s in seen), seen)

    def test_declarative_constructor_and_auto_radio(self):
        # Common case needs no init_radio() call: the node brings the radio
        # up itself at start() when a single board profile is present.
        import types

        self._copy_profile("heltec_v3")
        fake = FakeRadioMod()
        fake_mod = types.ModuleType("_mcmpy")
        fake_mod.radio_init = fake.radio_init
        fake_mod.radio_status = fake.radio_status
        fake_mod.radio_set_frequency = fake.radio_set_frequency
        fake_mod.radio_set_modem = fake.radio_set_modem
        fake_mod.radio_set_tx_power = fake.radio_set_tx_power
        fake_machine = types.ModuleType("machine")
        fake_machine.Pin = FakePinClass
        fake_machine.SPI = FakeMachine.SPI
        rep = mesh.Repeater(
            name="auto", seed=SEED, state_path=self.state, lib_path=LIB,
            boards_dir=self.boards, regions=["#oma"], position=(45.5, -122.5),
            freq_khz=915000, bw_hz=125000, sf=9, cr=6, tx_power=20,
        )
        self.assertIsNone(rep.radio)  # not initialized at construction
        self.assertEqual(rep.runtime.latitude, 45500000)
        self.assertIsNotNone(rep.channel("#oma"))
        # Inject fakes only around start(): putting a fake _mcmpy in
        # sys.modules earlier would hijack Runtime backend selection.
        old = {k: sys.modules.get(k) for k in ("machine", "_mcmpy")}
        sys.modules["machine"] = fake_machine
        sys.modules["_mcmpy"] = fake_mod
        try:
            rep.start(0)
            self.assertIsNotNone(rep.radio)
            self.assertEqual(rep.radio.profile["id"], "heltec_v3")
            self.assertEqual(len(fake.init_calls), 1)
            self.assertEqual(
                (rep.radio.freq_khz, rep.radio.bw_hz, rep.radio.sf, rep.radio.cr, rep.radio.tx_power),
                (915000, 125000, 9, 6, 20),
            )
        finally:
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_declarative_companion_channels_contacts(self):
        comp = mesh.Companion(
            name="decl", seed=SEED, state_path=self.state, radio=False,
            transport="tcp", host="127.0.0.1", port=0, lib_path=LIB,
            channels={"home": b"public shared secret", "private": b"only us"},
            contacts=[(b"\xaa" * 32, "alice"), (b"\xbb" * 32, "bob", 1, 0)],
        )
        self.assertEqual(sorted(c.name for c in comp.channels()), ["home", "private"])
        self.assertEqual(sorted(c.name for c in comp.contacts()), ["alice", "bob"])

    def test_run_with_repl_accepts_node(self):
        rep = mesh.Repeater(
            name="bg", seed=SEED, state_path=self.state, radio=False, lib_path=LIB
        )
        try:
            self.assertTrue(mesh.run_with_repl(rep, step_ms=2))
        finally:
            rep.runtime.stop()


class CompanionServeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-simple-serve-")
        self.state = os.path.join(self.tmp, "state.bin")

    def tearDown(self):
        node_mod._current_radio = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_companion_serves_tcp(self):
        comp = mesh.Companion(
            name="serve-me", seed=SEED, state_path=self.state, radio=False,
            transport="tcp", host="127.0.0.1", port=0, lib_path=LIB,
        )
        comp.add_channel("home", psk=b"secret")
        await comp._start_companion()
        try:
            self.assertIsNotNone(comp._server)
            port = comp._server.sockets[0].getsockname()[1]
            self.assertIn("listening", comp.status())
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(frame(bytes((1, 3))))  # APP_START v3
                await writer.drain()
                prefix = await asyncio.wait_for(reader.readexactly(1), timeout=2)
                self.assertEqual(prefix, b">")
                n = struct.unpack("<H", await asyncio.wait_for(reader.readexactly(2), timeout=2))[0]
                payload = await asyncio.wait_for(reader.readexactly(n), timeout=2)
                self.assertEqual(payload[0], RESP_CODE_SELF_INFO)
                self.assertEqual(payload[4:36], comp.pubkey)
            finally:
                writer.close()
                await writer.wait_closed()
        finally:
            comp.stop()
            await comp._server.wait_closed() if comp._server else None


if __name__ == "__main__":
    unittest.main()
