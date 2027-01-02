import asyncio
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import battery, clock, util  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402
from mcmpy.meshcore_companion import RESP_CODE_SELF_INFO  # noqa: E402

from _helpers import frame

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))
SEED = bytes(range(32))
SEED2 = bytes(range(32, 64))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-config-")
        config_mod._CONFIG_ROOT = self.tmp
        self.path = os.path.join(self.tmp, "filter") + "/"
        self.config_file = os.path.join(self.path, "config.json")

    def tearDown(self):
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_typed_fields_get_set_schema_and_persistence(self):
        cfg = mesh.Config(
            "filter",
            min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold"),
            count=mesh.Int(3, min=0, max=10),
            label=mesh.Str("hi", max_len=8),
            enabled=mesh.Bool(True),
            token=mesh.Bytes(b"abc", min_len=1, max_len=8, secret=True),
        )
        self.assertTrue(cfg.autosave())
        self.assertFalse(os.path.exists(self.config_file))  # construction alone writes nothing
        self.assertEqual(cfg.min_snr.get(), -12.0)
        self.assertEqual(cfg.token.get(), b"abc")
        self.assertEqual(cfg.min_snr.schema()["type"], "float")
        self.assertEqual(cfg.min_snr.schema()["min"], -30.0)
        self.assertIn("help", cfg.min_snr.schema())
        self.assertEqual(sorted(cfg.schema().keys()),
                         ["count", "enabled", "label", "min_snr", "token"])
        # no generic key/value API
        self.assertFalse(hasattr(cfg, "get"))
        self.assertFalse(hasattr(cfg, "set"))
        with self.assertRaises(AttributeError):
            cfg.min_snr = 1.0

        cfg.min_snr.set(-5.0)          # autosave default true
        self.assertEqual(cfg.path, self.path)
        self.assertTrue(os.path.exists(self.config_file))
        cfg.label.set("hello")
        cfg.enabled.set(False)
        cfg.token.set(b"\x01\x02")
        cfg.count.set(7)
        with self.assertRaises(ValueError):
            cfg.count.set(99)
        with self.assertRaises(TypeError):
            cfg.count.set("7")
        with self.assertRaises(TypeError):
            cfg.min_snr.set("nope")

        cfg2 = mesh.Config(
            "filter",
            min_snr=mesh.Float(0.0),
            count=mesh.Int(0),
            label=mesh.Str(""),
            enabled=mesh.Bool(False),
            token=mesh.Bytes(b""),
        )
        self.assertEqual(cfg2.min_snr.get(), -5.0)
        self.assertEqual(cfg2.count.get(), 7)
        self.assertEqual(cfg2.label.get(), "hello")
        self.assertFalse(cfg2.enabled.get())
        self.assertEqual(cfg2.token.get(), b"\x01\x02")

        cfg.autosave(False)
        cfg.min_snr.set(-1.0)
        self.assertEqual(mesh.Config("filter",
                                    min_snr=mesh.Float(0.0)).min_snr.get(), -5.0)
        cfg.save()
        self.assertEqual(mesh.Config("filter",
                                    min_snr=mesh.Float(0.0)).min_snr.get(), -1.0)

    def test_flat_json_document_and_schema_evolution(self):
        cfg = mesh.Config(
            "filter",
            min_snr=mesh.Float(-12.0),
            count=mesh.Int(3),
            label=mesh.Str("hi"),
            enabled=mesh.Bool(True),
            token=mesh.Bytes(b"abc"),
        )
        cfg.min_snr.set(-5.0)  # autosave
        with open(self.config_file, "r") as f:
            doc = json.load(f)
        # Config files are flat JSON key/value documents (no wrapper/header).
        self.assertEqual(doc["min_snr"], -5.0)
        self.assertEqual(doc["count"], 3)
        self.assertEqual(doc["label"], "hi")
        self.assertIs(doc["enabled"], True)
        self.assertEqual(doc["token"], "616263")
        self.assertNotIn("fields", doc)
        self.assertNotIn("format", doc)
        self.assertNotIn("name", doc)

        # Unknown/deleted keys are ignored on load; new fields default and are
        # written on the next save.
        with open(self.config_file, "w") as f:
            json.dump({"min_snr": -4.0, "label": "kept", "obsolete": 123}, f)
        cfg2 = mesh.Config(
            "filter",
            min_snr=mesh.Float(0.0),
            count=mesh.Int(4),
            label=mesh.Str("default"),
            added_later=mesh.Str("new-default"),
        )
        self.assertEqual(cfg2.min_snr.get(), -4.0)
        self.assertEqual(cfg2.label.get(), "kept")
        self.assertEqual(cfg2.count.get(), 4)
        self.assertEqual(cfg2.added_later.get(), "new-default")
        self.assertTrue(cfg2.save())
        with open(self.config_file, "r") as f:
            doc = json.load(f)
        self.assertEqual(
            doc,
            {
                "min_snr": -4.0,
                "count": 4,
                "label": "kept",
                "added_later": "new-default",
            },
        )
        self.assertNotIn("obsolete", doc)

    def test_config_dir_default_path_and_bak_fallback(self):
        self.assertEqual(mesh.Config("hilltop").path, os.path.join(self.tmp, "hilltop") + "/")
        old_root = config_mod._CONFIG_ROOT
        config_mod._CONFIG_ROOT = "/config"
        try:
            self.assertEqual(mesh.Config("hilltop").path, "/config/hilltop/")
        finally:
            config_mod._CONFIG_ROOT = old_root
        cfg = mesh.Config("fallback", value=mesh.Int(5))
        cfg.value.set(7)
        fallback_file = os.path.join(self.tmp, "fallback", "config.json")
        os.rename(fallback_file, fallback_file + ".bak")
        cfg2 = mesh.Config("fallback", value=mesh.Int(0))
        self.assertEqual(cfg2.value.get(), 7)

    def test_in_memory_config_and_invalid_fields(self):
        cfg = mesh.Config("mem", a=mesh.Int(1))
        # default path may fail on CPython; values still work in memory
        cfg.a.set(4)
        self.assertEqual(cfg.a.get(), 4)
        with self.assertRaises(TypeError):
            mesh.Config("bad", x=3)
        with self.assertRaises(ValueError):
            mesh.Config("bad", app=mesh.Int(1))  # reserved

    def test_node_configs_are_fixed(self):
        mesh.reset()
        r = mesh.Repeater("r", lib_path=LIB)
        rcfg = r.config()
        self.assertIn("private_key", rcfg.schema())
        self.assertEqual(rcfg.version.get(), 1)
        self.assertEqual(rcfg.public_key.get(), r.pubkey)
        self.assertEqual(r.name(), "r")
        self.assertTrue(rcfg.repeat.get())
        self.assertEqual(rcfg.advert_loc_policy.get(), 2)
        self.assertEqual(rcfg.direct_tx_delay_factor.get(), 0.3)
        with self.assertRaises(TypeError):
            mesh.RepeaterConfig("r", extra=mesh.Int(1))
        with self.assertRaises(TypeError):
            mesh.Repeater(mesh.RepeaterConfig("r2"), lib_path=LIB)
        c = mesh.Companion("c", lib_path=LIB)
        ccfg = c.config()
        self.assertEqual(c.name(), "c")
        self.assertFalse(ccfg.repeat.get())
        self.assertEqual(ccfg.advert_loc_policy.get(), 0)
        self.assertEqual(ccfg.direct_tx_delay_factor.get(), 0.2)
        with self.assertRaises(AttributeError):
            ccfg.min_snr = 1
        with self.assertRaises(TypeError):
            mesh.Companion(ccfg, lib_path=LIB)
        with self.assertRaises(TypeError):
            mesh.RadioConfig("r", extra=mesh.Int(1))
        mesh.reset()


class UtilityTests(unittest.TestCase):
    def test_random_seed_rejects_failed_and_stuck_rng(self):
        from unittest import mock
        from mcmpy.util import random_seed_32

        with mock.patch("mcmpy.util.os.urandom", side_effect=OSError("no rng")):
            with self.assertRaises(RuntimeError):
                random_seed_32()
        with mock.patch("mcmpy.util.os.urandom", return_value=b"\x00" * 64):
            with self.assertRaises(RuntimeError):
                random_seed_32()
        with mock.patch("mcmpy.util.os.urandom", return_value=bytes(range(64))):
            self.assertEqual(random_seed_32(), bytes(range(32)))

    def test_rate_limiter(self):
        clock._set_now_ms(1000)
        lim = util.RateLimiter(2)
        self.assertTrue(lim.allow())
        clock._set_now_ms(1500)
        self.assertFalse(lim.allow())
        clock._set_now_ms(3100)
        self.assertTrue(lim.allow())
        keyed = util.RateLimiter(5, max_keys=2)
        clock._set_now_ms(5000)
        self.assertTrue(keyed.allow("a"))
        self.assertTrue(keyed.allow("b"))
        self.assertFalse(keyed.allow("a"))
        clock._set_now_ms(7000)
        self.assertTrue(keyed.allow("c"))
        clock._set_now_ms(0)

    def test_hysteresis(self):
        sw = util.Hysteresis(3300, 3500, samples=3)
        self.assertFalse(sw.update(3200))
        self.assertFalse(sw.update(3200))
        self.assertFalse(sw.active)
        self.assertTrue(sw.update(3200))
        self.assertTrue(sw.active)
        self.assertFalse(sw.update(3400))
        self.assertFalse(sw.update(3400))
        self.assertFalse(sw.update(3600))
        self.assertFalse(sw.update(3600))
        self.assertTrue(sw.update(3600))
        self.assertFalse(sw.active)
        with self.assertRaises(ValueError):
            util.Hysteresis(5, 5)

    def test_queue_median_jitter(self):
        q = util.Queue(3)
        for i in range(5):
            q.push(i)
        self.assertEqual(len(q), 3)
        self.assertEqual(q.pop(), 2)
        self.assertEqual(q.pop(), 3)
        self.assertEqual(q.pop(), 4)
        self.assertIsNone(q.pop())
        self.assertTrue(q.empty())
        self.assertEqual(util.median([3, 1, 2]), 2)
        self.assertEqual(util.median([4, 1, 2, 3]), 3)  # upper-middle
        self.assertIsNone(util.median([]))
        self.assertEqual(util.average([1, 2, 3]), 2)
        self.assertEqual(util.average([2, 4]), 3.0)
        self.assertIsNone(util.average([]))
        self.assertEqual((min([3, 1, 2]), max([3, 1, 2])), (1, 3))
        self.assertTrue(1 <= util.jitter_ms(1, 1) <= 1)


def _record_gate(seen, facts):
    seen.append(facts.get(flt.Field.CHANNEL_HASH))
    return True


class NodeApiTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        battery.set_voltage_mv(None)
        clock.set_unix(1700000000)
        clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-node-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cfg_file(self, name):
        return os.path.join(self.tmp, name, "config.json")

    def test_radio_is_global_settings(self):
        self.assertFalse(hasattr(mesh.radio, "settings"))
        cfg = mesh.radio.config()
        self.assertIsInstance(cfg, mesh.RadioConfig)
        self.assertEqual(cfg.path, os.path.join(self.tmp, "radio") + "/")
        radio_file = os.path.join(self.tmp, "radio", "config.json")
        self.assertFalse(os.path.exists(radio_file))  # construction writes nothing
        self.assertEqual(cfg.freq_khz.get(), 869618)
        self.assertEqual(cfg.bw_hz.get(), 62500)
        self.assertEqual(cfg.sf.get(), 8)
        self.assertEqual(cfg.cr.get(), 5)
        self.assertEqual(cfg.tx_power.get(), 22)
        self.assertEqual(cfg.preamble.get(), 0)  # 0 = automatic by SF
        self.assertEqual(cfg.tx_duty_cycle.get(), 50.0)
        self.assertTrue(cfg.cad_enabled.get())
        self.assertEqual(cfg.rx_power_saving.get(), "off")
        before = mesh.radio.status()
        self.assertEqual(before["preamble"], 32)
        self.assertTrue(before["preamble_auto"])
        for key in (
            "rx_frames", "tx_dropped", "tx_queue_len", "tx_queue_capacity",
            "tx_queue_limit", "kernel_count", "kernel_capacity", "tx_in_flight",
            "last_rx_snr_db", "last_rx_rssi_dbm", "noise_floor_dbm", "cad_busy_count",
            "tx_duty_cycle", "airtime_factor", "cad_enabled",
            "rx_power_saving", "rx_power_saving_rx_us",
            "rx_power_saving_sleep_us", "rx_power_saving_error",
        ):
            self.assertIn(key, before)
        self.assertIsNone(before["last_rx_snr_db"])
        self.assertIsNone(before["last_rx_rssi_dbm"])
        cfg.freq_khz.set(915000)
        cfg.bw_hz.set(125000)
        cfg.sf.set(9)
        cfg.cr.set(6)
        cfg.tx_power.set(17)
        cfg.tx_duty_cycle.set(10.0)
        cfg.cad_enabled.set(False)
        st = mesh.radio.status()
        self.assertEqual(st["freq_khz"], 915000)
        self.assertEqual(st["cr"], 6)
        self.assertEqual(st["preamble"], 16)  # auto: SF>8 -> 16
        self.assertTrue(st["preamble_auto"])
        self.assertEqual(st["tx_power"], 17)
        self.assertEqual(st["tx_duty_cycle"], 10.0)
        self.assertEqual(st["airtime_factor"], 9.0)
        self.assertFalse(st["cad_enabled"])
        self.assertTrue(os.path.exists(radio_file))
        r = mesh.Repeater("rglob", lib_path=LIB)
        self.assertEqual((r.runtime.freq_khz, r.runtime.sf), (915000, 9))
        self.assertEqual(r.runtime.preamble, 16)
        self.assertTrue(r.runtime.preamble_auto)
        self.assertAlmostEqual(r.runtime.airtime_factor, 9.0, places=6)
        self.assertEqual(r.runtime.cad_enabled, 0)
        cfg.sf.set(7)
        self.assertEqual(mesh.radio.status()["preamble"], 32)
        self.assertEqual(r.runtime.preamble, 32)
        # Explicit override, then back to automatic with 0.
        cfg.preamble.set(12)
        self.assertEqual(mesh.radio.status()["preamble"], 12)
        self.assertFalse(mesh.radio.status()["preamble_auto"])
        self.assertEqual(r.runtime.preamble, 12)
        self.assertFalse(r.runtime.preamble_auto)
        cfg.sf.set(10)
        self.assertEqual(mesh.radio.status()["preamble"], 12)  # pinned
        self.assertEqual(r.runtime.preamble, 12)
        cfg.preamble.set(0)
        self.assertEqual(mesh.radio.status()["preamble"], 16)
        self.assertTrue(mesh.radio.status()["preamble_auto"])
        self.assertEqual(r.runtime.preamble, 16)
        self.assertTrue(r.runtime.preamble_auto)
        cfg.rx_power_saving.set("balanced")
        st = mesh.radio.status()
        self.assertEqual(st["rx_power_saving"], "balanced")
        self.assertGreater(st["rx_power_saving_rx_us"], 0)
        self.assertGreater(st["rx_power_saving_sleep_us"], 0)
        self.assertEqual(st["rx_power_saving_error"], "")
        cfg.rx_power_saving.set("off")
        with self.assertRaises(ValueError):
            cfg.sf.set(20)
        with self.assertRaises(ValueError):
            cfg.rx_power_saving.set("overdrive")
        # Only the SX1262 discrete bandwidth codes are accepted.
        for bad_bw in (12345, 63000, 450000):
            with self.assertRaises(ValueError):
                cfg.bw_hz.set(bad_bw)
        with self.assertRaises(ValueError):
            mesh.radio.update_config({"bw_hz": 12345})
        self.assertIn(62500, cfg.bw_hz.schema()["choices"])
        with self.assertRaises(ValueError):
            cfg.tx_power.set(30)
        with self.assertRaises(ValueError):
            cfg.preamble.set(-1)
        # Config persistence across a reload of the config object.
        mesh.radio._radio_config = None
        cfg2 = mesh.radio.config()
        self.assertEqual(cfg2.freq_khz.get(), 915000)
        self.assertEqual(cfg2.bw_hz.get(), 125000)
        self.assertEqual(cfg2.sf.get(), 10)
        self.assertEqual(cfg2.cr.get(), 6)
        self.assertEqual(cfg2.tx_power.get(), 17)
        self.assertEqual(cfg2.preamble.get(), 0)
        self.assertEqual(cfg2.tx_duty_cycle.get(), 10.0)
        self.assertFalse(cfg2.cad_enabled.get())
        self.assertEqual(cfg2.rx_power_saving.get(), "off")
        # Node snapshots no longer carry radio configuration in KV.
        self.assertIsNone(r.runtime.kv_get("sys.freq"))
        self.assertIsNone(r.runtime.kv_get("sys.tx_power"))

    def test_rx_power_saving_and_global_radio_propagation(self):
        cf = mesh.radio.config()
        self.assertIsNone(mesh.radio.rx_power_saving_periods(
            "off", 8, 62500, 32, transition_us=2600))
        cons = mesh.radio.rx_power_saving_periods(
            "conservative", 8, 62500, 32, transition_us=2600)
        bal = mesh.radio.rx_power_saving_periods(
            "balanced", 8, 62500, 32, transition_us=2600)
        best = mesh.radio.rx_power_saving_periods(
            "max", 8, 62500, 32, transition_us=2600)
        self.assertGreater(cons[0], bal[0])
        self.assertGreater(bal[0], best[0])
        self.assertLess(cons[1], bal[1])
        self.assertLess(bal[1], best[1])
        self.assertGreater(cons[0], 0)
        self.assertGreater(cons[1], 0)
        with self.assertRaises(ValueError):
            mesh.radio.rx_power_saving_periods("bogus", 8, 62500, 32)
        with self.assertRaises(ValueError):
            mesh.radio.rx_power_saving_periods("balanced", 8, 62500, 8)
        rpt = mesh.Repeater("duty-rpt", lib_path=LIB)
        comp = mesh.Companion("duty-comp", port=None, ble=False, lib_path=LIB)
        self.assertEqual(rpt.server.execute_cli("set radio 915,125,9,6"), "OK")
        self.assertEqual(
            (comp.runtime.freq_khz, comp.runtime.bw_hz, comp.runtime.sf, comp.runtime.cr),
            (915000, 125000, 9, 6),
        )
        self.assertEqual(rpt.server.execute_cli("set dutycycle 10"), "OK - 10.0%")
        self.assertAlmostEqual(rpt.runtime.airtime_factor, 9.0, places=3)
        self.assertAlmostEqual(comp.runtime.airtime_factor, 9.0, places=3)
        self.assertEqual(rpt.server.execute_cli("get dutycycle"), "> 10.0%")
        self.assertEqual(comp.runtime.run_command("set cad off", role="admin"), "OK")
        self.assertEqual(rpt.runtime.cad_enabled, 0)
        self.assertEqual(comp.runtime.cad_enabled, 0)
        self.assertEqual(rpt.server.execute_cli("get cad"), "> off; channel busy: 0")
        res = mesh.radio.update_config({
            "freq_khz": 869618,
            "rx_power_saving": "max",
            "cad_enabled": True,
            "tx_duty_cycle": 50.0,
        })
        self.assertEqual(res["radio"]["rx_power_saving"], "max")
        self.assertGreater(res["radio"]["rx_power_saving_rx_us"], 0)
        self.assertEqual(rpt.runtime.cad_enabled, 1)
        self.assertEqual(comp.runtime.cad_enabled, 1)
        self.assertAlmostEqual(rpt.runtime.airtime_factor, 1.0, places=5)
        self.assertEqual(comp.runtime.freq_khz, 869618)
        with self.assertRaises(ValueError):
            mesh.radio.update_config({"preamble": 8, "rx_power_saving": "balanced"})
        self.assertEqual(cf.rx_power_saving.get(), "max")

    def test_live_radio_apply_and_rxps_periods(self):
        class FakeRadioModule:
            def __init__(self):
                self.calls = []
                self.rx_duty_rc = 0
                self.fail_modem = False

            def radio_status(self):
                return (1, 1, 0, 0, 0, 0, -100, 0)

            def radio_set_frequency(self, freq_hz):
                self.calls.append(("freq", freq_hz))
                return 0

            def radio_set_modem(self, bw_hz, sf, cr):
                self.calls.append(("modem", bw_hz, sf, cr))
                if self.fail_modem:
                    self.fail_modem = False
                    return 1
                return 0

            def radio_set_preamble(self, preamble):
                self.calls.append(("preamble", preamble))
                return 0

            def radio_set_tx_power(self, dbm):
                self.calls.append(("tx_power", dbm))
                return 0

            def radio_set_rx_duty_cycle(self, rx_us, sleep_us):
                self.calls.append(("rx_duty", rx_us, sleep_us))
                return self.rx_duty_rc

        fake = FakeRadioModule()
        saved = (
            mesh.radio._mod, mesh.radio._initialized, mesh.radio._profile,
            mesh.radio._applied_state,
        )
        try:
            mesh.radio._mod = fake
            mesh.radio._initialized = True
            mesh.radio._profile = {"radio": {"tcxo_voltage": 1.8, "tcxo_start_us": 5000}}
            cfg = mesh.radio.config()
            cfg.freq_khz.set(915000)
            cfg.bw_hz.set(125000)
            cfg.sf.set(9)
            cfg.cr.set(6)
            cfg.tx_power.set(17)
            cfg.preamble.set(16)
            cfg.tx_duty_cycle.set(12.5)
            cfg.cad_enabled.set(False)
            res = mesh.radio.update_config({"rx_power_saving": "balanced"})
            self.assertTrue(res["applied"])
            self.assertEqual(res["error"], "")
            rx_us, sleep_us = mesh.radio.rx_power_saving_periods(
                "balanced", 9, 125000, 16, transition_us=6000
            )
            self.assertEqual(res["radio"]["rx_power_saving_rx_us"], rx_us)
            self.assertEqual(res["radio"]["rx_power_saving_sleep_us"], sleep_us)
            self.assertIn(("freq", 915000000), fake.calls)
            self.assertIn(("modem", 125000, 9, 6), fake.calls)
            self.assertIn(("preamble", 16), fake.calls)
            self.assertIn(("tx_power", 17), fake.calls)
            self.assertIn(("rx_duty", rx_us, sleep_us), fake.calls)
            self.assertFalse(mesh.radio.status()["cad_enabled"])
            # A mid-apply failure rolls the hardware back to the last applied
            # state while the saved config keeps the validated new settings.
            fake.calls[:] = []
            fake.fail_modem = True
            res = mesh.radio.update_config({"freq_khz": 915500, "sf": 8})
            self.assertFalse(res["applied"])
            self.assertIn("radio set modem failed", res["error"])
            self.assertEqual(
                fake.calls[0], ("freq", 915500000)
            )
            self.assertEqual(fake.calls[1], ("modem", 125000, 8, 6))
            self.assertIn(("freq", 915000000), fake.calls[2:])
            self.assertIn(("modem", 125000, 9, 6), fake.calls[2:])
            self.assertEqual(mesh.radio._applied_state["freq_khz"], 915000)
            self.assertEqual(mesh.radio._applied_state["sf"], 9)
            self.assertEqual(mesh.radio.status()["freq_khz"], 915500)
            self.assertEqual(mesh.radio.status()["sf"], 8)
            fake.rx_duty_rc = 1
            res = mesh.radio.update_config({"rx_power_saving": "max"})
            self.assertFalse(res["applied"])
            self.assertIn("RX power saving", res["error"])
            self.assertEqual(mesh.radio.status()["rx_power_saving"], "max")
        finally:
            (mesh.radio._mod, mesh.radio._initialized, mesh.radio._profile,
             mesh.radio._applied_state) = saved
            mesh.radio._last_apply_error = ""

    def test_region_key_matches_firmware_derivation(self):
        self.assertEqual(
            mesh.region_key("#test").hex(), "9cd8fcf22a47333b591d96a2b848b73f"
        )
        self.assertEqual(mesh.region_key("test"), mesh.region_key("#test"))
        long_name = "#" + "a" * 28 + "\u00e9"
        expected = hashlib.sha256(b"#" + b"a" * 28 + b"\xc3").digest()[:16]
        self.assertEqual(mesh.region_key(long_name), expected)
        with self.assertRaises(ValueError):
            mesh.region_key("$private")
        with self.assertRaises(ValueError):
            mesh.region_key("*")
        r = mesh.Repeater("region-private", lib_path=LIB)
        r.add_region("#oma")
        psk = b"\x11" * 16
        r.add_region("$private", psk=psk)
        self.assertIn(("$private", psk), r.regions)
        with self.assertRaises(ValueError):
            r.add_region("$nokey")
        with self.assertRaises(ValueError):
            r.add_region("*")

    def test_repeater_provisioning_autosave_and_reload(self):
        r = mesh.Repeater("hilltop", lib_path=LIB)
        self.assertIsInstance(r, mesh.BaseNode)
        r.private_key(SEED)
        r.set_position(45.5, -122.5)
        self.assertIs(r.autoadd_config(0x1F), r)
        self.assertIs(r.manual_add_contacts(3), r)
        self.assertEqual(r.autoadd_config(), 0x1F)
        self.assertEqual(r.manual_add_contacts(), 3)
        self.assertIs(r.add_region("#oma"), r)
        self.assertIs(r.add_channel("#test"), r)
        r.add_contact("alice", b"\xaa" * 32)
        self.assertEqual(r.name(), "hilltop")
        from mcmpy import _backend
        self.assertEqual(r.pubkey, _backend.ed25519_public(SEED))
        self.assertEqual(r.position(), (45.5, -122.5))
        self.assertTrue(os.path.exists(self.cfg_file("hilltop")))
        key = hashlib.sha256(b"#oma").digest()[:16]
        self.assertEqual(r.regions, [("#oma", key)])
        self.assertEqual(r.channel("#oma").hash, hashlib.sha256(key).digest()[0])
        self.assertEqual(r.channel("#test").hash,
                         hashlib.sha256(hashlib.sha256(b"#test").digest()[:16]).digest()[0])
        self.assertEqual(r.channel("missing"), None)
        self.assertEqual(r.contact("alice").pubkey, b"\xaa" * 32)
        self.assertTrue(r.remove_contact("alice"))

        pub = r.pubkey
        mesh.reset()
        r2 = mesh.Repeater("hilltop", lib_path=LIB)
        self.assertEqual(r2.pubkey, pub)
        self.assertEqual(r2.name(), "hilltop")
        self.assertEqual(r2.position(), (45.5, -122.5))
        self.assertEqual(r2.autoadd_config(), 0x1F)
        self.assertEqual(r2.manual_add_contacts(), 3)
        self.assertIsNotNone(r2.channel("#oma"))
        self.assertIsNotNone(r2.channel("#test"))
        self.assertEqual(r2.regions, [("#oma", key)])

        with self.assertRaises(ValueError):
            mesh.Repeater("r2", lib_path=LIB)
        with self.assertRaises(TypeError):
            mesh.Companion(mesh.RepeaterConfig("r3"),
                           lib_path=LIB)

    def test_dynamic_contacts_and_admin_password(self):
        r = mesh.Repeater("dyn", lib_path=LIB)
        r.config().autosave(False)
        for i in range(40):
            r.add_contact("c%d" % i, bytes((i + 1,)) * 32)
        self.assertEqual(len(r.contacts()), 40)
        self.assertEqual(r.contact("c39").pubkey, bytes((40,)) * 32)
        self.assertTrue(r.remove_contact("c0"))
        self.assertEqual(len(r.contacts()), 39)
        r.admin_password("secret")
        self.assertTrue(r.check_admin_password("secret"))
        self.assertFalse(r.check_admin_password("wrong"))
        r.admin_password(None)
        self.assertFalse(r.check_admin_password("secret"))

    def test_private_channels_and_contacts(self):
        r = mesh.Repeater("ch",
                          lib_path=LIB)
        psk = b"0123456789abcdef"
        r.add_channel("home", psk=psk)
        self.assertEqual(r.channel("home").hash, hashlib.sha256(psk).digest()[0])
        with self.assertRaises(ValueError):
            r.add_channel("nopsk")
        with self.assertRaises(TypeError):
            r.add_channel("x", psk="notbytes")
        r.add_contact(name="bob", pubkey=b"\xbb" * 32, type=2, flags=1)
        c = r.contact("bob")
        self.assertEqual((c.name, c.type, c.flags), ("bob", 2, 1))
        self.assertEqual(r.channel("home"), "home")

    def test_node_commands_roles_and_config_changes(self):
        r = mesh.Repeater("cmd",
                          lib_path=LIB)
        APP = mesh.Config(
            "settings",
            interval=mesh.Int(30, min=5, max=3600),
            label=mesh.Str("node"),
        )
        r.register_config(APP)

        @r.command("show")
        def show(ctx):
            ctx.reply("interval=%d" % APP.interval.get())

        @r.command("interval", role="admin")
        def set_interval(ctx):
            APP.interval.set(int(ctx.args))
            ctx.reply("interval=%d" % APP.interval.get())

        @r.command("op", roles=("operator", "admin"))
        def op(ctx):
            ctx.reply("op:" + ctx.args)

        self.assertEqual(r.run_command("show"), "interval=30")
        self.assertEqual(r.run_command("interval 10"), "interval=10")
        self.assertEqual(APP.interval.get(), 10)
        self.assertTrue(os.path.exists(self.cfg_file("settings")))
        self.assertEqual(r.run_command("op x"), "op:x")
        self.assertEqual(r.runtime.run_command("interval 9", role="client"),
                         "error: admin required")
        self.assertEqual(r.runtime.run_command("interval 9", role="admin"),
                         "interval=9")
        self.assertEqual(APP.interval.get(), 9)
        self.assertEqual(r.runtime.run_command("op x", role="operator"), "op:x")

    def test_headless_preset_and_default_scope(self):
        c = mesh.Companion(
            "headless-preset", port=None, ble=False,
            public_channel=False, lib_path=LIB,
        )
        self.assertIs(c.configure_headless(), c)
        self.assertFalse(c.repeat())
        self.assertFalse(c.multi_acks())
        self.assertEqual(c.manual_add_contacts(), 1)
        self.assertEqual(c.autoadd_config(), 0)
        self.assertEqual(c.path_hash_mode(), 1)
        self.assertTrue(c.runtime.suppress_requests)
        self.assertTrue(c.runtime.suppress_contact_writes)
        self.assertEqual(c.config().manual_add_contacts.get(), 1)
        self.assertEqual(c.config().autoadd_config.get(), 0)
        self.assertEqual(c.config().path_hash_mode.get(), 1)
        with self.assertRaises(ValueError):
            c.configure_headless(path_hash_mode=3)
        # Default scope helper sets and clears a configured region.
        c.add_region("#oma")
        self.assertIs(c.set_default_scope("#oma"), c)
        self.assertEqual(c.runtime.default_scope_name, "#oma")
        self.assertEqual(c.runtime.default_scope_key, mesh.region_key("#oma"))
        c.save()
        pub = c.pubkey
        mesh.reset()
        c2 = mesh.Companion(
            "headless-preset", port=None, ble=False,
            public_channel=False, lib_path=LIB,
        )
        self.assertEqual(c2.pubkey, pub)
        self.assertEqual(c2.runtime.default_scope_name, "#oma")
        self.assertEqual(c2.runtime.default_scope_key, mesh.region_key("#oma"))
        c2.configure_headless(path_hash_mode=2)
        self.assertEqual(c2.path_hash_mode(), 2)
        with self.assertRaises(ValueError):
            c2.set_default_scope("#missing")
        self.assertIs(c2.set_default_scope(""), c2)
        self.assertEqual(c2.runtime.default_scope_name, "")
        self.assertEqual(c2.runtime.default_scope_key, b"\x00" * 16)
        self.assertEqual(c2.runtime.kv_get("sys.scope"), None)

    def test_companion_public_channel_and_ble_pin_api(self):
        bare = mesh.Companion("bare", port=None, ble=False, public_channel=False, lib_path=LIB)
        self.assertEqual(bare.channels(), [])
        self.assertEqual(bare.ble_pin(), 0)
        with self.assertRaises(ValueError):
            bare.ble_pin(654321)
        with self.assertRaises(ValueError):
            bare.ble_pin(0)
        self.assertEqual(bare.config().ble_pin.get(), 0)
        ble_comp = mesh.Companion(
            "ble-pin", port=None, ble=True, public_channel=False, lib_path=LIB
        )
        self.assertEqual(ble_comp.ble_name(), "MeshCore-ble-pin")
        ble_comp.ble_pin(654321)
        self.assertEqual(ble_comp.ble_pin(), 654321)
        self.assertEqual(ble_comp.config().ble_pin.get(), 654321)
        self.assertIs(ble_comp.ble_pin(0), ble_comp)
        self.assertEqual(ble_comp.ble_pin(), 0)
        with self.assertRaises(ValueError):
            ble_comp.ble_pin(1000000)
        ble_comp.name("renamed-ble")
        self.assertEqual(ble_comp.ble_name(), "MeshCore-renamed-ble")
        public = mesh.Companion("public-default", port=None, ble=False, lib_path=LIB)
        self.assertEqual([c.name for c in public.channels()], ["Public"])

    def test_dm_decorator_and_send_dm(self):
        def make(name, seed):
            c = mesh.Companion(name, port=None, ble=False, lib_path=LIB)
            c.private_key(seed)
            return c

        alice = make("alice", SEED)
        bob = make("bob", SEED2)
        carol = make("carol", bytes(range(64, 96)))
        alice.add_contact("bob", bob.pubkey)
        alice.add_contact("carol", carol.pubkey)
        bob.add_contact("alice", alice.pubkey)
        bob.add_contact("carol", carol.pubkey)
        carol.add_contact("bob", bob.pubkey)

        any_dm = []
        alice_dm = []

        @bob.listen(
            flt.Events.MESSAGE,
            when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
        )
        def on_any_dm(ctx):
            msg = ctx.source
            any_dm.append((msg.contact_name, msg.text))
            ctx.reply("re:" + msg.text)

        @bob.listen(
            flt.Events.MESSAGE,
            when=flt.All([
                flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
                flt.ValueMatch(flt.Field.MESSAGE_CONTACT, flt.Operator.IS, "alice"),
            ]),
        )
        def on_alice_dm(ctx):
            alice_dm.append(ctx.source.text)

        dev = mesh.get_device()
        dev.simulate_air = True
        dev.start(0)
        res = alice.send_dm("bob", "from alice", timestamp=10)
        self.assertTrue(res.success)
        dev.run_for(1500, step_ms=20)
        self.assertEqual(any_dm, [("alice", "from alice")])
        self.assertEqual(alice_dm, ["from alice"])
        reply = alice.runtime.next_message()
        self.assertIsNotNone(reply)
        self.assertEqual(reply.contact_name, "bob")
        self.assertEqual(reply.text, "re:from alice")

        carol.send_dm("bob", "from carol", timestamp=11)
        dev.run_for(1500, step_ms=20)
        self.assertEqual(any_dm[-1], ("carol", "from carol"))
        self.assertEqual(alice_dm, ["from alice"])
        reply2 = carol.runtime.next_message()
        self.assertIsNotNone(reply2)
        self.assertEqual(reply2.text, "re:from carol")

    def test_multi_acks_config_persists(self):
        comp = mesh.Companion("acks", port=None, ble=False, lib_path=LIB)
        self.assertFalse(comp.multi_acks())
        self.assertFalse(comp.config().multi_acks.get())
        comp.multi_acks(True)
        self.assertTrue(comp.multi_acks())
        self.assertTrue(comp.config().multi_acks.get())
        with open(self.cfg_file("acks"), "r") as f:
            doc = json.load(f)
        self.assertIs(doc["multi_acks"], True)
        with self.assertRaises(TypeError):
            comp.multi_acks("yes")

        mesh.reset()
        comp2 = mesh.Companion("acks", port=None, ble=False, lib_path=LIB)
        self.assertTrue(comp2.config().multi_acks.get())
        self.assertTrue(comp2.multi_acks())

    def test_multi_node_fanout_and_shared_radio(self):
        def make_comp(name, seed):
            c = mesh.Companion(name, port=None, ble=False, lib_path=LIB)
            c.private_key(seed)
            c.add_channel("#test")
            return c

        a = make_comp("alice", SEED)
        b = make_comp("bob", SEED2)
        self.assertEqual(len(mesh.get_device().nodes), 2)
        seen = []
        adv_seen = []
        dev_rx = []
        dev_tx = []

        @b.listen(
            flt.Events.MESSAGE,
            when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#test"),
        )
        def on_b(ctx):
            msg = ctx.source
            seen.append((msg.sender, msg.text, msg.channel, msg.hops))

        @mesh.listen(flt.Events.DEVICE_ADVERT)
        def on_adv(ctx):
            adv_seen.append(ctx.source)

        @mesh.listen(flt.Events.DEVICE_RX)
        def on_rx(ctx):
            dev_rx.append(ctx.source)

        @mesh.listen(flt.Events.DEVICE_TX)
        def on_tx(ctx):
            dev_tx.append(ctx.source)

        mesh.get_device().simulate_air = True
        mesh.get_device().start(0)
        a.send_channel_message("#test", "hello", timestamp=1)
        mesh.get_device().run_for(2500, step_ms=50)
        self.assertEqual(seen, [("alice", "hello", "#test", 0)])
        self.assertEqual(len(dev_tx), 1)
        self.assertEqual(len(dev_rx), 1)
        self.assertEqual(dev_tx[0].origin, a)
        self.assertIsInstance(dev_rx[0], mesh.Packet)

        a.send_advert(timestamp=123)
        mesh.get_device().run_for(2500, step_ms=50)
        self.assertEqual(len(adv_seen), 1)
        self.assertTrue(adv_seen[0].verified)
        self.assertEqual(adv_seen[0].name, "alice")
        self.assertEqual(adv_seen[0].timestamp, 123)
        self.assertEqual(adv_seen[0].adv_type, 1)  # Companion -> ADV_TYPE_CHAT

    def test_companion_defaults_headless(self):
        comp = mesh.Companion(
            "headless-default", lib_path=LIB
        )
        self.assertEqual(comp.name(), "headless-default")
        self.assertTrue(comp.admin)
        self.assertEqual(comp.role, "admin")
        self.assertFalse(comp.config().repeat.get())
        self.assertIsNone(comp.port)
        self.assertFalse(comp.ble)
        self.assertIsNone(comp._server)
        self.assertIsNone(comp._ble_service)
        self.assertIn("headless", comp.status())
        client = mesh.Companion("headless-client", admin=False, lib_path=LIB)
        self.assertFalse(client.admin)
        self.assertEqual(client.role, "client")

    def test_repeater_core_advert_schedule_and_persistence(self):
        rpt = mesh.Repeater("autoadv", lib_path=LIB)
        comp = mesh.Companion(
            "autoadv-comp", port=None, lib_path=LIB
        )
        rpt.private_key(SEED)
        comp.private_key(SEED2)
        self.assertEqual(rpt.advert_interval(), 0)
        self.assertEqual(rpt.flood_advert_interval(), 47 * 3600)
        rpt.advert_interval(10)
        rpt.flood_advert_interval(20)
        self.assertEqual(rpt.advert_interval(), 10)
        self.assertEqual(rpt.flood_advert_interval(), 20)

        dev = mesh.get_device()
        dev.simulate_air = False
        dev.start(0)
        # No advert on boot, from either node.
        self.assertEqual(dev.transmissions, [])
        dev.run_for(10100, step_ms=100)
        tx_local = list(dev.transmissions)
        self.assertEqual(len(tx_local), 1)
        src, frame = tx_local[0][1], tx_local[0][2]
        self.assertIs(src, rpt)
        pkt = mesh.Packet(frame)
        self.assertEqual(pkt.payload_type, mesh.PacketType.ADVERT)
        self.assertTrue(pkt.is_direct)  # zero-hop
        from mcmpy.messaging import Messenger
        self.assertEqual(Messenger.parse_advert(pkt.payload)["adv_type"], 2)

        dev.run_for(10000, step_ms=100)
        new_tx = dev.transmissions[1:]
        routes = [(mesh.Packet(frame).route) for _, src, frame, _ in new_tx if src is rpt]
        self.assertIn(mesh.ROUTE_FLOOD, routes)
        self.assertIn(mesh.ROUTE_DIRECT, routes)
        self.assertTrue(all(src is rpt for _, src, _frame, _ in dev.transmissions))
        # Companion never auto-advertises.
        self.assertFalse(any(src is comp for _, src, _frame, _ in dev.transmissions))

        # Disabling intervals cancels active timers (no more transmissions).
        rpt.advert_interval(0)
        rpt.flood_advert_interval(0)
        before = len(dev.transmissions)
        dev.run_for(30000, step_ms=100)
        self.assertEqual(len(dev.transmissions), before)
        rpt.advert_interval(10)
        rpt.flood_advert_interval(20)

        # Intervals persist in the repeater config state and reload.
        rpt.save()
        mesh.reset()
        rpt2 = mesh.Repeater("autoadv",
                             lib_path=LIB)
        self.assertEqual(rpt2.advert_interval(), 10)
        self.assertEqual(rpt2.flood_advert_interval(), 20)
        with self.assertRaises(ValueError):
            rpt2.advert_interval(-1)
        with self.assertRaises(TypeError):
            rpt2.flood_advert_interval(1.5)

    def test_repeater_manual_and_custom_timer_adverts(self):
        rpt = mesh.Repeater("customadv", lib_path=LIB)
        rpt.private_key(SEED)
        rpt.advert_interval(0)
        rpt.flood_advert_interval(0)

        dev = mesh.get_device()
        dev.simulate_air = False
        dev.start(0)
        self.assertEqual(dev.transmissions, [])

        # Manual advert still works when the core timers are disabled.
        res = rpt.send_advert(flood=False, timestamp=500)
        self.assertTrue(res.success)
        dev.run_for(100, step_ms=50)
        self.assertEqual(len(dev.transmissions), 1)
        dev.run_for(6000, step_ms=100)
        self.assertEqual(len(dev.transmissions), 1)

        # User code can also register its own advert timer with @mesh.every.
        hits = []

        def custom_tick():
            hits.append(dev.now_ms)
            rpt.send_advert(flood=False, timestamp=600 + len(hits))

        mesh.every(seconds=5, fn=custom_tick)
        dev.run_for(11000, step_ms=100)
        self.assertGreaterEqual(len(hits), 2)
        self.assertEqual(len(dev.transmissions), 1 + len(hits))

    def test_repeater_advert_type(self):
        r = mesh.Repeater("advtype", lib_path=LIB)
        r.private_key(SEED)
        res = r.send_advert(flood=False, timestamp=10)
        self.assertTrue(res.success)
        # Parse the advert appdata flags from the signed advert payload:
        # pubkey(32) + timestamp(4) + signature(64) + appdata
        from mcmpy.messaging import Messenger
        adv = Messenger.parse_advert(res.payload)
        self.assertEqual(adv["adv_type"], 2)  # ADV_TYPE_REPEATER
        comp = mesh.Companion("advtype-c",
                              port=None, ble=False, lib_path=LIB)
        res2 = comp.send_advert(flood=False, timestamp=11)
        adv2 = Messenger.parse_advert(res2.payload)
        self.assertEqual(adv2["adv_type"], 1)  # ADV_TYPE_CHAT
        room = mesh.Companion(
            "advtype-room",
            port=None, ble=False, lib_path=LIB, adv_type=mesh.ADV_TYPE_ROOM,
        )
        res3 = room.send_advert(flood=False, timestamp=12)
        adv3 = Messenger.parse_advert(res3.payload)
        self.assertEqual(adv3["adv_type"], 3)  # ADV_TYPE_ROOM
        self.assertEqual(room.runtime.adv_type, 3)

    def test_repeater_forward_gate_and_private_ops_companion(self):
        tmp = self.tmp
        r = mesh.Repeater("edge", lib_path=LIB)
        r.private_key(SEED)
        r.add_channel("#public", psk=b"public-secret")
        ops_psk = b"private-ops-key!"
        ops = mesh.Companion("ops", port=None, ble=False, lib_path=LIB)
        ops.private_key(SEED2)
        ops.add_channel("ops", psk=ops_psk)
        ops_hash = ops.channel("ops").hash

        state = {"maintenance": False}
        gate_seen = []
        messages = []

        r.set_policy(
            flt.Stages.RELAY,
            flt.RelayPolicy(
                operator=("user", flt.FilterPolicy(rules=[
                    flt.Rule(
                        "drop-ops",
                        flt.Predicate(
                            lambda facts: _record_gate(gate_seen, facts)
                            and facts.get(flt.Field.CHANNEL_HASH) == ops_hash
                        ),
                        flt.Action(flt.ActionKind.DROP),
                    ),
                    flt.Rule(
                        "maintenance",
                        flt.Predicate(
                            lambda facts: _record_gate(gate_seen, facts)
                            and state["maintenance"]
                        ),
                        flt.Action(flt.ActionKind.DROP),
                    ),
                ]))
            ),
        )

        @ops.listen(
            flt.Events.MESSAGE,
            when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "ops"),
        )
        def ops_cmd(ctx):
            msg = ctx.source
            messages.append((msg.sender, msg.text))
            if msg.text == "maintenance on":
                state["maintenance"] = True
                ctx.reply("maintenance on")

        mesh.get_device().simulate_air = True
        mesh.get_device().start(0)
        # Ops channel traffic: repeater refuses to relay, companion handles it.
        ops_psk_sender = mesh.Companion(
            "remote", port=None, ble=False, lib_path=LIB
        )
        ops_psk_sender.private_key(bytes(range(64, 96)))
        ops_psk_sender.add_channel("ops", psk=ops_psk)
        ops_psk_sender.send_channel_message("ops", "maintenance on")
        mesh.get_device().run_for(2500, step_ms=50)
        self.assertIn(("remote", "maintenance on"), messages)
        self.assertTrue(state["maintenance"])
        # A public flood during maintenance is not forwarded by the repeater.
        before_tx = len(mesh.get_device().transmissions)
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"public")
        mesh.get_device().inject_rx(raw, -5, -60)
        mesh.get_device().run_for(2500, step_ms=50)
        # Only ops reply TX happened before; after maintenance injection no relay.
        self.assertEqual(len(mesh.get_device().transmissions), before_tx)
        self.assertTrue(any(h == ops_hash for h in gate_seen))

    def test_relay_policy_first_match(self):
        r = mesh.Repeater("fg", lib_path=LIB)
        calls = []

        def allow(facts):
            calls.append(("allow", facts.get(flt.Field.PACKET_PAYLOAD)))
            return True

        def deny(facts):
            calls.append(("deny", facts.get(flt.Field.PACKET_PAYLOAD)))
            return True

        r.set_policy(
            flt.Stages.RELAY,
            flt.RelayPolicy(
                operator=("user", flt.FilterPolicy(rules=[
                    flt.Rule("allow", flt.Predicate(allow),
                             flt.Action(flt.ActionKind.FORWARD)),
                    flt.Rule("deny", flt.Predicate(deny),
                             flt.Action(flt.ActionKind.DROP)),
                ]))
            ),
        )
        mesh.get_device().start(0)
        mesh.get_device().inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x"), 0, -50)
        mesh.get_device().run_for(3000, step_ms=100)
        self.assertEqual(calls, [("allow", b"x")])
        self.assertEqual(len(mesh.get_device().transmissions), 1)

    def test_device_boot_every_after_timers(self):
        c = mesh.Companion("timers",
                           port=None, ble=False, lib_path=LIB)
        hits = []

        @mesh.boot
        def on_boot():
            hits.append("boot")

        @mesh.every(seconds=1)
        def tick():
            hits.append("tick")

        @mesh.after(seconds=2.5)
        def once():
            hits.append("once")

        mesh.get_device().start(0)
        mesh.get_device().run_for(3500, step_ms=250)
        self.assertEqual(hits.count("boot"), 1)
        self.assertGreaterEqual(hits.count("tick"), 3)
        self.assertEqual(hits.count("once"), 1)

    def test_packet_helpers_and_immutability(self):
        raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x2b11223344data", path=b"\x01\x02\x03", path_hash_size=1)
        p = mesh.Packet(raw, -20, -80, 5)
        self.assertEqual(p.hops, 3)
        self.assertTrue(p.is_flood)
        self.assertTrue(p.is_group)
        self.assertEqual(p.route_char, "F")
        self.assertEqual(p.payload_type_name, "GRP_TXT")
        self.assertEqual(p.payload_len, len(p.payload))
        self.assertEqual(p.channel_hash, 0x2B)
        self.assertEqual(p.path_text(), "01 02 03")
        self.assertEqual(p.path_text(max_chars=6), "01 ...")
        self.assertEqual(mesh.format_path(b"\x01\x02\x03\x04", 2), "0102 0304")
        self.assertEqual(p.path_tokens()[1], b"\x02")
        with self.assertRaises(AttributeError):
            p.raw = b"new"
        plain = mesh.Packet(build_packet(mesh.Route.DIRECT, mesh.PacketType.TXT, b"\xaa\x11hello"))
        self.assertTrue(plain.is_direct)
        self.assertEqual(plain.route_char, "D")
        self.assertEqual(plain.src_hash, 0x11)
        self.assertIsNone(plain.channel_hash)

    def test_battery_adc_configuration(self):
        class FakePin:
            def __init__(self, num):
                self.num = num

        class FakeADC:
            ATTN_11DB = object()

            def __init__(self, pin):
                self.pin = pin
                self.attened = False

            def atten(self, val):
                self.attened = True

            def read_u16(self):
                return 32768

        class FakeMachine:
            Pin = FakePin
            ADC = FakeADC

        battery.set_voltage_mv(None)
        battery.configure(None)
        battery.configure(1, multiplier=2.0, offset_mv=25, machine=FakeMachine)
        mv = battery.voltage_mv()
        self.assertTrue(3300 <= mv <= 3330, mv)
        battery.configure(None)
        self.assertIsNone(battery.voltage_mv())

    def test_clock_and_battery_services(self):
        clock.set_unix(1700000000)
        self.assertGreaterEqual(clock.now_seconds(), 1700000000)
        clock.adjust(10)
        self.assertGreaterEqual(clock.now_seconds(), 1700000010)
        # Uptime is monotonic: wall-clock steps (NTP) must not inflate it.
        before = clock.uptime_seconds()
        clock.set_unix(2000000000)
        after = clock.uptime_seconds()
        self.assertLess(abs(after - before), 5)
        self.assertLess(after, 7 * 86400)
        # Simulated device-loop time: uptime tracks the override deltas.
        old_override = clock._now_ms_override
        try:
            clock._set_now_ms(10000)
            first = clock.uptime_seconds()
            clock._set_now_ms(16000)
            self.assertEqual(clock.uptime_seconds() - first, 6)
        finally:
            clock._set_now_ms(old_override)
        self.assertIn("T", clock.iso())
        self.assertEqual(len(clock.hms().split(":")), 3)
        self.assertEqual(len(clock.dmy().split("/")), 3)
        battery.set_voltage_mv(3456)
        self.assertEqual(battery.voltage_mv(), 3456)
        battery.set_voltage_provider(lambda: 4000)
        self.assertEqual(battery.voltage_mv(), 4000)

    def test_uptime_seconds_handles_tick_wrap(self):
        period = 1 << 30
        base = period - 1000
        wrapped = (base + 3000) & (period - 1)

        class WrapTime:
            @classmethod
            def ticks_ms(cls):
                return wrapped

            @staticmethod
            def ticks_diff(end, start):
                half = period // 2
                return ((int(end) - int(start) + half) % period) - half

        old_time = clock.time
        old_override = clock._now_ms_override
        old_boot_now = clock._boot_now_ms
        old_boot_mono = clock._boot_mono_ms
        try:
            clock.time = WrapTime
            clock._now_ms_override = base
            clock._boot_now_ms = base
            clock._set_now_ms(wrapped)
            self.assertEqual(clock.uptime_seconds(), 3)
            clock._now_ms_override = None
            clock._boot_mono_ms = base
            self.assertEqual(clock.uptime_seconds(), 3)
        finally:
            clock.time = old_time
            clock._now_ms_override = old_override
            clock._boot_now_ms = old_boot_now
            clock._boot_mono_ms = old_boot_mono


class CompanionServeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-simple-serve-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_companion_starts_tcp_automatically_on_device_boot(self):
        comp = mesh.Companion(
            "auto-start", port=0, ble=False, lib_path=LIB
        )
        comp.private_key(SEED)
        dev = mesh.get_device()
        task = asyncio.create_task(dev._main_forever(5))
        try:
            for _ in range(40):
                if comp._server is not None:
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(comp._server)
            self.assertIn("listening", comp.status())
        finally:
            dev._running = False
            await asyncio.wait_for(task, 2)
            comp.stop()

    async def test_companion_serves_tcp(self):
        comp = mesh.Companion(
            "serve-me", port=0, ble=False, lib_path=LIB
        )
        comp.private_key(SEED)
        comp.add_channel("home", psk=b"secret")
        await comp._start_companion()
        try:
            self.assertIsNotNone(comp._server)
            port = comp._server.sockets[0].getsockname()[1]
            self.assertIn("listening", comp.status())
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            try:
                writer.write(frame(bytes((1, 3)) + b"\x00" * 6))  # APP_START v3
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


if __name__ == "__main__":
    unittest.main()
