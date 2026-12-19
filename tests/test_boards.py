import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy.boards import (  # noqa: E402
    find_profile,
    init_radio,
    load_profile,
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
    def test_load_example_profiles(self):
        p = load_profile(os.path.join(BOARDS, "heltec_v3.json"))
        self.assertEqual(p["id"], "heltec_v3")
        self.assertEqual(p["image"], "connected")
        cfg = radio_config(p)
        self.assertEqual(cfg["freq_hz"], 869525000)
        self.assertEqual(cfg["bw_hz"], 62500)
        self.assertEqual(cfg["sf"], 8)
        self.assertEqual(cfg["cr"], 5)
        self.assertEqual(cfg["tx_power"], 22)
        self.assertEqual(cfg["tcxo_mv"], 1800)
        self.assertEqual(cfg["dio2_rf_switch"], 1)
        self.assertEqual(cfg["rx_boost"], 1)

        w = find_profile("waveshare_rp2040_lora", BOARDS)
        self.assertEqual(w["mcu"], "rp2040")
        self.assertEqual(w["image"], "kernel")
        cfg = radio_config(w)
        self.assertEqual(cfg["tx_power"], 22)
        self.assertEqual(cfg["tcxo_mv"], 1800)

    def test_validation_errors(self):
        base = load_profile(os.path.join(BOARDS, "heltec_v3.json"))
        import copy

        def bad(mutate):
            p = copy.deepcopy(base)
            mutate(p)
            with self.assertRaises(ValueError):
                validate_profile(p)

        bad(lambda p: p.pop("id"))
        bad(lambda p: p.__setitem__("image", "weird"))
        bad(lambda p: p["radio"]["spi"].__setitem__("sck", "nine"))
        bad(lambda p: p["radio"]["pins"].__setitem__("busy", "x"))
        bad(lambda p: p["defaults"].__setitem__("sf", 13))
        bad(lambda p: p["defaults"].__setitem__("bw_khz", 123))
        bad(lambda p: p["defaults"].__setitem__("cr", 4))
        bad(lambda p: p["radio"].__setitem__("tcxo_voltage", 5.0))
        with self.assertRaises(ValueError):
            find_profile("does_not_exist", BOARDS)

    def test_init_radio_with_fakes(self):
        profile = {
            "id": "fake",
            "name": "Fake",
            "mcu": "esp32s3",
            "image": "connected",
            "radio": {
                "chip": "sx1262",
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


if __name__ == "__main__":
    unittest.main()
