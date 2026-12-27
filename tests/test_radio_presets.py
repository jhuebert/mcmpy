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
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_SET_RADIO_PARAMS,
    CMD_SET_RADIO_TX_POWER,
    RESP_CODE_ERR,
    MeshCoreCompanionSession,
)

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class RadioPresetTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-presets-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_air_and_local_loopback_isolate_presets(self):
        a = mesh.Companion("a", port=None, ble=False, lib_path=LIB)
        b = mesh.Companion("b", port=None, ble=False, lib_path=LIB)
        a.add_channel("#test")
        b.add_channel("#test")
        b.radio.set(freq_khz=915000)
        seen_a = []
        seen_b = []

        @a.on("message", channel="#test")
        def on_a(msg):
            seen_a.append(msg.text)

        @b.on("message", channel="#test")
        def on_b(msg):
            seen_b.append(msg.text)

        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        a.send_channel_message("#test", "on-default", timestamp=1)
        dev.run_for(1200, step_ms=20)
        self.assertEqual(seen_b, [])
        self.assertEqual(dev.radio_preset_groups()[0]["freq_khz"], 869618)
        self.assertEqual(len(dev.radio_preset_groups()), 2)
        # Moving b onto a's preset lets traffic arrive again.
        b.radio.set(freq_khz=869618)
        self.assertEqual(len(dev.radio_preset_groups()), 1)
        a.send_channel_message("#test", "shared", timestamp=2)
        dev.run_for(1200, step_ms=20)
        self.assertEqual(seen_b, ["shared"])

    def test_explicit_app_bridge_and_targeted_rx(self):
        a = mesh.Companion("bridge-a", port=None, ble=False, lib_path=LIB)
        b = mesh.Companion("bridge-b", port=None, ble=False, lib_path=LIB)
        b.radio.set(freq_khz=915000)
        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        seen_a = []
        seen_b = []
        bridged = []

        @a.on("rx", types=mesh.RAW_CUSTOM)
        def on_a_rx(pkt):
            seen_a.append(pkt.payload)
            if pkt.payload == b"bridge-me":
                b.runtime.send(b"bridged", payload_type=mesh.RAW_CUSTOM)
                bridged.append(1)

        @b.on("rx", types=mesh.RAW_CUSTOM)
        def on_b_rx(pkt):
            seen_b.append(pkt.payload)

        key_a = (a.runtime.freq_khz, a.runtime.bw_hz, a.runtime.sf)
        frame = build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"bridge-me")
        # An air frame on preset A reaches only A, not B.
        dev.inject_rx(frame, preset=key_a)
        dev.run_for(500, step_ms=20)
        self.assertEqual(seen_a, [b"bridge-me"])
        self.assertEqual(seen_b, [])
        self.assertEqual(len(bridged), 1)
        # The app bridge transmitted explicitly through B on B's preset.
        self.assertEqual(len(dev.transmissions), 1)
        _now, source, raw, _airtime = dev.transmissions[-1]
        self.assertIs(source, b)
        self.assertEqual(mesh.Packet(raw).payload, b"bridged")
        dev.run_for(500, step_ms=20)
        self.assertEqual(seen_a, [b"bridge-me"])
        self.assertEqual(seen_b, [])

    def test_preset_groups_use_max_preamble(self):
        a = mesh.Companion("pre-a", port=None, ble=False, lib_path=LIB)
        b = mesh.Companion("pre-b", port=None, ble=False, lib_path=LIB)
        a.radio.set(preamble=12)
        b.radio.set(preamble=48)
        groups = mesh.get_device().radio_preset_groups()
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["preamble"], 48)
        self.assertEqual(groups[0]["cr"], 5)

    def test_cli_and_companion_radio_commands_are_per_node(self):
        rpt = mesh.Repeater("cmd-rpt", lib_path=LIB)
        comp = mesh.Companion("cmd-comp", port=None, ble=False, lib_path=LIB)
        extra = mesh.Companion("cmd-extra", port=None, ble=False, lib_path=LIB)
        self.assertEqual(rpt.runtime.freq_khz, 869618)
        self.assertEqual(comp.runtime.freq_khz, 869618)
        self.assertEqual(rpt.server.execute_cli("set radio 915,125,9,6"), "OK")
        self.assertEqual(rpt.runtime.freq_khz, 915000)
        self.assertEqual(comp.runtime.freq_khz, 869618)
        extra.radio.set(freq_khz=915000, bw_hz=125000, sf=9, cr=6)
        session = MeshCoreCompanionSession(comp.runtime, None, admin=True)
        resp = session.handle_payload(
            bytes((CMD_SET_RADIO_PARAMS,)) + struct.pack("<IIBB", 869495, 125000, 9, 6)
        )[0]
        self.assertEqual(resp, b"\x00")
        self.assertEqual(comp.runtime.freq_khz, 869495)
        self.assertEqual(rpt.runtime.freq_khz, 915000)
        resp = session.handle_payload(bytes((CMD_SET_RADIO_TX_POWER,)) + bytes((17,)))[0]
        self.assertEqual(resp, b"\x00")
        self.assertEqual(comp.runtime.tx_power, 17)
        self.assertEqual(rpt.runtime.tx_power, 22)
        # A node sharing the repeater's preset cannot move to a third preset.
        extra_session = MeshCoreCompanionSession(extra.runtime, None, admin=True)
        resp = extra_session.handle_payload(
            bytes((CMD_SET_RADIO_PARAMS,)) + struct.pack("<IIBB", 433000, 125000, 9, 6)
        )[0]
        self.assertEqual(resp[0], RESP_CODE_ERR)
        self.assertEqual(extra.runtime.freq_khz, 915000)
        self.assertEqual(extra.runtime.tx_power, 22)
        # CLI on the repeater also refuses a third preset without changing it.
        reply = rpt.server.execute_cli("set radio 433,125,9,6")
        self.assertTrue(reply.startswith("Error"), reply)
        self.assertEqual(rpt.runtime.freq_khz, 915000)


if __name__ == "__main__":
    unittest.main()
