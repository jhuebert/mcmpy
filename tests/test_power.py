import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import power  # noqa: E402
from mcmpy import util  # noqa: E402


class FakeMachine:
    def __init__(self, hz=240000000):
        self.hz = hz
        self.calls = []
        self.sleeps = []

    def freq(self, value=None):
        if value is None:
            return self.hz
        self.calls.append(int(value))
        self.hz = int(value)

    def lightsleep(self, ms):
        self.sleeps.append(int(ms))


class FakeEsp32:
    WAKEUP_ANY_HIGH = True

    def __init__(self):
        self.pins = []

    def wake_on_gpio(self, pins, level):
        self.pins.append((list(pins), level))


class FakePin:
    def __init__(self, value=0):
        self.val = value

    def value(self):
        return self.val


class FakeDevice:
    def __init__(self, nodes=None, due=None):
        self.nodes = nodes or []
        self.due = due

    def _next_due_ms(self, now):
        return self.due


class PowerConfigTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-power-")
        config_mod._CONFIG_ROOT = self.tmp
        power._power_config = None
        power._reset_runtime()

    def tearDown(self):
        mesh.reset()
        power._power_config = None
        power._reset_runtime()
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_global_config_path_and_persistence(self):
        cfg = power.config()
        self.assertEqual(cfg.path, os.path.join(self.tmp, "power") + "/")
        self.assertFalse(cfg.powersaving.get())
        cfg.powersaving.set(True)
        saved = os.path.join(self.tmp, "power", "config.json")
        self.assertTrue(os.path.exists(saved))
        power._power_config = None
        self.assertTrue(power.powersaving())

    def test_cpu_cap_and_restore(self):
        fake = FakeMachine(240000000)
        power._machine_override = fake
        power.config().powersaving.set(True)
        power.boot(manager=False)
        self.assertEqual(fake.hz, 80000000)
        self.assertEqual(fake.calls, [80000000])
        st = power.status()
        self.assertTrue(st["cpu_limited"])
        self.assertEqual(st["cpu_freq_hz"], 80000000)
        self.assertEqual(st["default_cpu_freq_hz"], 240000000)
        power.set_enabled(False)
        self.assertEqual(fake.hz, 240000000)
        self.assertFalse(power.status()["cpu_limited"])
        # Enabling again caps the CPU live.
        power.set_enabled(True)
        self.assertEqual(fake.hz, 80000000)

    def test_manager_boot_keeps_default_cpu(self):
        fake = FakeMachine(160000000)
        power._machine_override = fake
        power.config().powersaving.set(True)
        power.boot(manager=True)
        self.assertEqual(fake.hz, 160000000)
        self.assertEqual(fake.calls, [])
        self.assertFalse(power.status()["cpu_limited"])

    def test_powersaving_refuses_network_required_app(self):
        power._machine_override = FakeMachine()
        with mock.patch.object(
            _apps, "network_required_apps", return_value=["observer"]
        ):
            with self.assertRaises(ValueError):
                power.set_enabled(True)
        self.assertFalse(power.powersaving())

    def test_usb_hold_off_debounces_unplug(self):
        present = [True]
        power._usb_probe_override = lambda: present[0]
        self.assertTrue(power.usb_hold(1000))
        self.assertTrue(power.usb_hold(1999))
        # Attached host continuously restamps the hold-off deadline.
        self.assertTrue(power.usb_hold(2000))
        present[0] = False
        self.assertTrue(power.usb_hold(6999))
        self.assertFalse(power.usb_hold(7000))

    def test_idle_sleep_gating(self):
        fake_machine = FakeMachine()
        fake_esp32 = FakeEsp32()
        pin = FakePin(0)
        power._machine_override = fake_machine
        power._usb_probe_override = lambda: False
        power.config().powersaving.set(True)
        power.boot(manager=False)
        power._boot_ms = util._mono_ms() - power.POWERSAVING_FIRST_SLEEP_MS - 1
        device = FakeDevice(due=5000)
        with mock.patch.object(power, "_radio_pending", return_value=False), \
                mock.patch.object(power, "_dio1_pin", return_value=pin), \
                mock.patch.object(power, "_wifi_active", return_value=False), \
                mock.patch.object(
                    power, "_sleep_api", return_value=(fake_machine, fake_esp32)
                ):
            slept = power.idle_sleep(device)
            self.assertGreater(slept, 0)
            self.assertEqual(fake_machine.sleeps, [power.SLEEP_CHUNK_MS])
            self.assertEqual(fake_esp32.pins[-1], ([pin], True))
            # Due sooner shortens the timer.
            device.due = 150
            power.idle_sleep(device)
            self.assertEqual(fake_machine.sleeps[-1], 150)
            # Pending immediate work blocks sleep.
            device.due = 0
            self.assertEqual(power.idle_sleep(device), 0)
            # Boot grace window blocks sleep.
            device.due = 5000
            power._boot_ms = util._mono_ms()
            self.assertEqual(power.idle_sleep(device), 0)
            power._boot_ms = util._mono_ms() - power.POWERSAVING_FIRST_SLEEP_MS - 1
            # WiFi active, pending radio work, BLE, and DIO1 high block sleep.
            with mock.patch.object(power, "_wifi_active", return_value=True):
                self.assertEqual(power.idle_sleep(device), 0)
            with mock.patch.object(power, "_radio_pending", return_value=True):
                self.assertEqual(power.idle_sleep(device), 0)
            ble_node = types.SimpleNamespace(ble=True)
            self.assertEqual(power.idle_sleep(FakeDevice(nodes=[ble_node])), 0)
            pin.val = 1
            self.assertEqual(power.idle_sleep(device), 0)
            pin.val = 0
            with mock.patch.object(power, "_dio1_pin", return_value=None):
                self.assertEqual(power.idle_sleep(device), 0)
            # USB host attached holds sleep off.
            power._usb_probe_override = lambda: True
            self.assertEqual(power.idle_sleep(device), 0)
            # powersaving off blocks sleep.
            power._usb_probe_override = lambda: False
            power.config().powersaving.set(False)
            self.assertEqual(power.idle_sleep(device), 0)

    def test_idle_sleep_disabled_in_manager_or_without_radio(self):
        fake_machine = FakeMachine()
        fake_esp32 = FakeEsp32()
        power._machine_override = fake_machine
        power._usb_probe_override = lambda: False
        power.config().powersaving.set(True)
        power.boot(manager=True)
        power._boot_ms = util._mono_ms() - power.POWERSAVING_FIRST_SLEEP_MS - 1
        with mock.patch.object(power, "_radio_pending", return_value=False), \
                mock.patch.object(power, "_dio1_pin", return_value=FakePin(0)), \
                mock.patch.object(power, "_wifi_active", return_value=False), \
                mock.patch.object(
                    power, "_sleep_api", return_value=(fake_machine, fake_esp32)
                ):
            self.assertEqual(power.idle_sleep(FakeDevice()), 0)


if __name__ == "__main__":
    unittest.main()