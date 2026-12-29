import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy.boards import (  # noqa: E402
    find_profile,
    init_radio,
    load_profile,
    preamble_for_sf,
    radio_config,
    validate_profile,
)

BOARDS = os.path.join(ROOT, "boards")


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


class FakeRadio:
    def __init__(self):
        self.calls = []

    def radio_init(self, spi, cs, busy, **kwargs):
        self.calls.append((spi, cs, busy, kwargs))


class BoardTests(unittest.TestCase):
    def test_xiao_s3_wio_profile(self):
        p = load_profile(os.path.join(BOARDS, "xiao_s3_wio.json"))
        self.assertEqual(p["mcu"], "esp32s3")
        self.assertEqual(p["flash_mb"], 8)
        self.assertEqual(p["ram_kb"], 512)
        self.assertTrue(p["psram"])
        self.assertEqual(p["psram_mb"], 8)
        self.assertEqual(p["mpy_board"], "esp32/xiao_s3_wio")
        cfg = radio_config(p)
        self.assertEqual(cfg["freq_hz"], 869618000)
        self.assertEqual(cfg["bw_hz"], 62500)
        self.assertEqual((cfg["sf"], cfg["cr"], cfg["preamble"]), (8, 5, 32))
        self.assertEqual(cfg["tx_power"], 22)
        self.assertEqual(cfg["tcxo_mv"], 1800)
        self.assertEqual(cfg["dio2_rf_switch"], 1)
        self.assertEqual(cfg["rx_boost"], 1)
        radio = p["radio"]
        self.assertEqual(radio["spi"]["sck"], 7)
        self.assertEqual(radio["spi"]["mosi"], 9)
        self.assertEqual(radio["spi"]["miso"], 8)
        self.assertEqual(radio["spi"]["cs"], 41)
        self.assertEqual(radio["pins"]["reset"], 42)
        self.assertEqual(radio["pins"]["busy"], 40)
        self.assertEqual(radio["pins"]["dio1"], 39)
        self.assertEqual(radio["pins"]["rxen"], 38)

        fake_radio = FakeRadio()
        res = init_radio(p, machine=FakeMachine, radio=fake_radio)
        spi, cs, busy, kwargs = fake_radio.calls[0]
        self.assertEqual(spi.kwargs["sck"].num, 7)
        self.assertEqual(spi.kwargs["mosi"].num, 9)
        self.assertEqual(spi.kwargs["miso"].num, 8)
        self.assertEqual(cs.num, 41)
        self.assertEqual(busy.num, 40)
        self.assertEqual(res["reset"].num, 42)
        self.assertEqual(res["rxen"].num, 38)
        self.assertEqual(kwargs["preamble"], 32)
        self.assertEqual(kwargs["dio2_rf_switch"], 1)
        antenna = kwargs["antenna"]
        antenna(1)
        self.assertEqual(res["rxen"].val, 0)
        antenna(0)
        self.assertEqual(res["rxen"].val, 1)
        sdkconfig_board = os.path.join(
            ROOT, "boards", "micropython", p["mpy_board"], "sdkconfig.board"
        )
        with open(sdkconfig_board, "r") as f:
            self.assertIn("CONFIG_ESP_WIFI_ENABLE_WPA3_SAE=n", f.read())

    def test_heltec_v4_family_profiles(self):
        expected_fem = {
            "heltec_v4": ("gc1109", "cps"),
            "heltec_v42": ("gc1109", "cps"),
            "heltec_v43": ("kct8103l", "ctx"),
            "heltec_v4_r8": ("kct8103l", "ctx"),
        }
        for board_id, (fem_type, control) in expected_fem.items():
            p = load_profile(os.path.join(BOARDS, board_id + ".json"))
            self.assertEqual(p["mcu"], "esp32s3")
            self.assertEqual(p["flash_mb"], 16)
            self.assertEqual(p["ram_kb"], 512)
            self.assertTrue(p["psram"])
            self.assertEqual(p["psram_mb"], 8 if board_id == "heltec_v4_r8" else 2)
            self.assertEqual(p["fem"]["type"], fem_type)
            self.assertIn(control, p["fem"]["pins"])
            self.assertEqual(
                p["mpy_board"],
                "esp32/heltec_v4" if board_id != "heltec_v4_r8" else "esp32/heltec_v4_r8",
            )
            self.assertTrue(os.path.isdir(os.path.join(ROOT, "boards", "micropython", p["mpy_board"])))
            cfg = radio_config(p)
            self.assertEqual(cfg["freq_hz"], 869618000)
            self.assertEqual(cfg["bw_hz"], 62500)
            self.assertEqual((cfg["sf"], cfg["cr"], cfg["preamble"]), (8, 5, 32))
            self.assertEqual(cfg["tx_power"], 22)
            self.assertEqual(cfg["tcxo_mv"], 1800)
            self.assertEqual(cfg["dio2_rf_switch"], 1)
            self.assertEqual(cfg["rx_boost"], 1)

            fake_radio = FakeRadio()
            res = init_radio(p, machine=FakeMachine, radio=fake_radio)
            kwargs = fake_radio.calls[0][3]
            self.assertEqual(res["cs"].num, 8)
            self.assertEqual(res["busy"].num, 13)
            self.assertEqual(res["reset"].num, 12)
            self.assertEqual(set(res["fem_pins"]), set(p["fem"]["pins"]))
            antenna = kwargs["antenna"]
            self.assertIsNotNone(antenna)
            antenna(1)
            for name, want in p["fem"]["tx"].items():
                self.assertEqual(res["fem_pins"][name].val, want)
            antenna(0)
            for name, want in p["fem"]["rx"].items():
                self.assertEqual(res["fem_pins"][name].val, want)

    def test_partition_tables_use_ota_layout(self):
        expected = {
            "heltec_v3": ("0x10000", "0x280000", "0x290000", "0x280000"),
            "xiao_s3_wio": ("0x10000", "0x280000", "0x290000", "0x280000"),
            "heltec_v4": ("0x10000", "0x400000", "0x410000", "0x400000"),
            "heltec_v4_r8": ("0x10000", "0x400000", "0x410000", "0x400000"),
        }
        for board_dir, (a_off, a_size, b_off, b_size) in expected.items():
            path = os.path.join(
                ROOT, "boards", "micropython", "esp32", board_dir, "partitions.csv"
            )
            with open(path, "r") as f:
                lines = [
                    line.strip()
                    for line in f
                    if line.strip() and not line.strip().startswith("#")
                ]
            parts = {}
            for line in lines:
                name, typ, subtype, offset, size = [
                    item.strip() for item in line.split(",")[:5]
                ]
                parts[name] = (typ, subtype, offset, size)
            self.assertNotIn("factory", parts)
            self.assertEqual(parts["otadata"][:2], ("data", "ota"))
            self.assertEqual(parts["ota_0"], ("app", "ota_0", a_off, a_size))
            self.assertEqual(parts["ota_1"], ("app", "ota_1", b_off, b_size))
            board_id = "heltec_v4" if board_dir == "heltec_v4" else board_dir
            flash_mb = load_profile(
                os.path.join(BOARDS, board_id + ".json")
            )["flash_mb"]
            self.assertLess(
                int(b_off, 16) + int(b_size, 16), flash_mb * 1024 * 1024
            )
            sdkconfig = os.path.join(
                ROOT, "boards", "micropython", "esp32", board_dir, "sdkconfig.board"
            )
            with open(sdkconfig, "r") as f:
                text = f.read()
            self.assertIn(
                'CONFIG_ESPTOOLPY_FLASHSIZE="%dMB"' % flash_mb, text
            )

    def test_board_sdkconfig_allows_multiple_app_web_sockets(self):
        for board_dir in ("heltec_v3", "heltec_v4", "heltec_v4_r8", "xiao_s3_wio"):
            path = os.path.join(
                ROOT, "boards", "micropython", "esp32", board_dir, "sdkconfig.board"
            )
            with open(path, "r") as f:
                text = f.read()
            self.assertIn("CONFIG_LWIP_MAX_SOCKETS=32", text)
            self.assertIn("CONFIG_LWIP_MAX_ACTIVE_TCP=32", text)

    def test_preamble_defaults_follow_meshcore_sf_rule(self):
        self.assertEqual(preamble_for_sf(5), 32)
        self.assertEqual(preamble_for_sf(8), 32)
        self.assertEqual(preamble_for_sf(9), 16)
        self.assertEqual(preamble_for_sf(12), 16)

    def test_load_example_profiles(self):
        p = load_profile(os.path.join(BOARDS, "heltec_v3.json"))
        self.assertEqual(p["id"], "heltec_v3")
        cfg = radio_config(p)
        self.assertEqual(cfg["freq_hz"], 869525000)
        self.assertEqual(cfg["bw_hz"], 62500)
        self.assertEqual(cfg["sf"], 8)
        self.assertEqual(cfg["cr"], 5)
        self.assertEqual(cfg["tx_power"], 22)
        self.assertEqual(cfg["preamble"], 32)
        self.assertEqual(cfg["tcxo_mv"], 1800)
        self.assertEqual(cfg["dio2_rf_switch"], 1)
        self.assertEqual(cfg["rx_boost"], 1)

    def test_validation_errors(self):
        base = load_profile(os.path.join(BOARDS, "heltec_v3.json"))
        import copy

        def bad(mutate):
            p = copy.deepcopy(base)
            mutate(p)
            with self.assertRaises(ValueError):
                validate_profile(p)

        bad(lambda p: p.pop("id"))
        bad(lambda p: p.__setitem__("ram_kb", 0))
        bad(lambda p: p.__setitem__("psram_mb", -1))
        bad(lambda p: p["radio"]["spi"].__setitem__("sck", "nine"))
        bad(lambda p: p["radio"]["pins"].__setitem__("busy", "x"))
        bad(lambda p: p["defaults"].__setitem__("sf", 13))
        bad(lambda p: p["defaults"].__setitem__("bw_khz", 123))
        bad(lambda p: p["defaults"].__setitem__("cr", 4))
        bad(lambda p: p["radio"].__setitem__("tcxo_voltage", 5.0))
        bad(lambda p: p["radio"].__setitem__("tx_power_dbm", 40))
        bad(lambda p: p["radio"].__setitem__("sync_word", 70000))
        bad(lambda p: p["radio"].__setitem__("rx_boosted_gain", "yes"))
        bad(lambda p: p["defaults"].__setitem__("preamble", 0))
        bad(lambda p: p.__setitem__("fem", "bad"))
        bad(lambda p: p.__setitem__("fem", {"rx": {"rxen": 2}}))
        bad(lambda p: p.__setitem__("fem", {"settle_us": -1}))
        bad(lambda p: p.__setitem__("battery", {"multiplier": 0}))
        with self.assertRaises(ValueError):
            find_profile("does_not_exist", BOARDS)

    def test_fem_and_battery_profile_config(self):
        from mcmpy import battery

        profile = {
            "id": "femtest",
            "mcu": "esp32s3",
            "radio": {
                "spi": {"bus": 2, "sck": 9, "mosi": 10, "miso": 11, "cs": 8},
                "pins": {"busy": 13, "reset": None},
                "tx_power_dbm": 22,
                "sync_word": 0x3444,
                "crc_on": False,
                "invert_iq": True,
                "rx_boosted_gain": False,
                "rf_switch": "none",
            },
            "fem": {
                "type": "pa_lna",
                "pins": {"rxen": 17, "txen": 18, "lna_gain": 19},
                "rx": {"rxen": 1, "txen": 0, "lna_gain": 1},
                "tx": {"rxen": 0, "txen": 1, "lna_gain": 0},
                "pa_max_dbm": 18,
                "settle_us": 0,
            },
            "battery": {
                "adc_pin": 1,
                "multiplier": 2.0,
                "offset_mv": 25,
                "vref_mv": 3300,
            },
            "defaults": {
                "freq_mhz": 915.0,
                "bw_khz": 125,
                "sf": 9,
                "cr": 6,
                "preamble": 16,
            },
        }
        validate_profile(profile)
        cfg = radio_config(profile)
        self.assertEqual(cfg["preamble"], 16)
        self.assertEqual(cfg["tx_power"], 18)
        self.assertEqual(cfg["sync_word"], 0x3444)
        self.assertEqual(cfg["crc_on"], 0)
        self.assertEqual(cfg["invert_iq"], 1)
        self.assertEqual(cfg["rx_boost"], 0)
        self.assertEqual(cfg["dio2_rf_switch"], 0)

        class FakeADC:
            ATTN_11DB = object()

            def __init__(self, pin):
                self.pin = pin
                self.atten_val = None

            def atten(self, val):
                self.atten_val = val

            def read_u16(self):
                return 32768  # ~1.65 V at the pin

        class FakeMachine2(FakeMachine):
            @staticmethod
            def ADC(pin):
                return FakeADC(pin)

        fake_radio = FakeRadio()
        res = init_radio(profile, machine=FakeMachine2, radio=fake_radio)
        antenna = fake_radio.calls[0][3]["antenna"]
        self.assertIsNotNone(antenna)
        antenna(1)
        self.assertEqual(res["fem_pins"]["rxen"].val, 0)
        self.assertEqual(res["fem_pins"]["txen"].val, 1)
        self.assertEqual(res["fem_pins"]["lna_gain"].val, 0)
        antenna(0)
        self.assertEqual(res["fem_pins"]["rxen"].val, 1)
        self.assertEqual(res["fem_pins"]["txen"].val, 0)
        self.assertEqual(res["fem_pins"]["lna_gain"].val, 1)

        battery.set_voltage_mv(None)
        battery.configure(None)
        battery._configure_profile(profile, machine=FakeMachine2)
        mv = battery.voltage_mv()
        self.assertTrue(3300 <= mv <= 3330, mv)  # 1.65V * 2 + 25mV
        battery.configure(None)

    def test_init_radio_with_fakes(self):
        profile = {
            "id": "fake",
            "name": "Fake",
            "mcu": "esp32s3",
            "radio": {
                "spi": {"bus": 2, "sck": 9, "mosi": 10, "miso": 11, "cs": 8},
                "pins": {"busy": 13, "reset": 12, "rxen": 17, "txen": 18},
                "rf_switch": "dio2",
                "tcxo_voltage": 1.8,
                "tx_power_dbm": 20,
            },
            "defaults": {"freq_mhz": 915.0, "bw_khz": 125, "sf": 9, "cr": 6},
        }
        validate_profile(profile)
        fake_radio = FakeRadio()
        res = init_radio(profile, machine=FakeMachine, radio=fake_radio)
        self.assertEqual(len(fake_radio.calls), 1)
        spi, cs, busy, kwargs = fake_radio.calls[0]
        self.assertIs(spi, res["spi"])
        self.assertEqual(spi.bus, 2)
        self.assertEqual(spi.kwargs["sck"].num, 9)
        self.assertEqual(spi.kwargs["mosi"].num, 10)
        self.assertEqual(spi.kwargs["miso"].num, 11)
        self.assertEqual(cs.num, 8)
        self.assertEqual(cs.mode, "OUT")
        self.assertEqual(busy.num, 13)
        self.assertEqual(res["reset"].num, 12)
        self.assertEqual(kwargs["freq_hz"], 915000000)
        self.assertEqual(kwargs["bw_hz"], 125000)
        self.assertEqual(kwargs["sf"], 9)
        self.assertEqual(kwargs["cr"], 6)
        self.assertEqual(kwargs["preamble"], 16)
        self.assertEqual(kwargs["tx_power"], 20)
        self.assertEqual(kwargs["tcxo_mv"], 1800)
        self.assertEqual(kwargs["dio2_rf_switch"], 1)
        antenna = kwargs["antenna"]
        self.assertIsNotNone(antenna)
        antenna(1)
        self.assertEqual(res["rxen"].val, 0)
        self.assertEqual(res["txen"].val, 1)
        antenna(0)
        self.assertEqual(res["rxen"].val, 1)
        self.assertEqual(res["txen"].val, 0)

        # A board without rxen/txen uses DIO2 switching and passes antenna=None.
        p2 = dict(profile)
        p2["radio"] = dict(profile["radio"])
        p2["radio"]["pins"] = {"busy": 13, "reset": None}
        fake_radio2 = FakeRadio()
        res2 = init_radio(p2, machine=FakeMachine, radio=fake_radio2)
        self.assertIsNone(fake_radio2.calls[0][3]["antenna"])
        self.assertIsNone(res2["reset"])

    def test_embedded_profile_fallback_and_override(self):
        import json
        import shutil
        import tempfile
        import types
        from mcmpy import radio as radio_mod

        profile = load_profile(os.path.join(BOARDS, "heltec_v3.json"))
        tmp = tempfile.mkdtemp(prefix="mcmpy-boards-")
        sys.modules["_mcmpy_board"] = types.SimpleNamespace(PROFILE=profile)
        try:
            self.assertEqual(radio_mod._boards.embedded_profile()["id"], "heltec_v3")
            self.assertEqual(radio_mod._auto_profile(tmp)["id"], "heltec_v3")
            self.assertEqual(find_profile("heltec_v3", tmp)["id"], "heltec_v3")

            # A single /boards/*.json file still overrides the embedded profile.
            override = json.loads(json.dumps(profile))
            override["defaults"]["sf"] = 9
            with open(os.path.join(tmp, "heltec_v3.json"), "w") as f:
                json.dump(override, f)
            self.assertEqual(radio_mod._auto_profile(tmp)["defaults"]["sf"], 9)
            self.assertEqual(find_profile("heltec_v3", tmp)["defaults"]["sf"], 9)
        finally:
            sys.modules.pop("_mcmpy_board", None)
            shutil.rmtree(tmp, ignore_errors=True)

        # Without a /boards file or embedded module, the error still explains.
        tmp2 = tempfile.mkdtemp(prefix="mcmpy-boards-")
        try:
            with self.assertRaises(ValueError):
                radio_mod._auto_profile(tmp2)
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
