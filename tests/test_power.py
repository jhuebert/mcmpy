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
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import power  # noqa: E402

try:
    import _mcmpy  # noqa: F401
    HAS_MPY = True
except ImportError:
    HAS_MPY = False


class PowerConfigTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-power-")
        config_mod._CONFIG_ROOT = self.tmp
        power._power_config = None
        power._reset_runtime()
        self.calls = []
        self._orig_configure = power._configure_pm
        power._configure_pm = lambda max_mhz, min_mhz, light: (
            self.calls.append((int(max_mhz), int(min_mhz), bool(light))) or 0
        )

    def tearDown(self):
        power._configure_pm = self._orig_configure
        mesh.reset()
        power._power_config = None
        power._reset_runtime()
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_global_config_path_and_defaults(self):
        cfg = power.config()
        self.assertEqual(cfg.path, os.path.join(self.tmp, "power") + "/")
        self.assertFalse(cfg.wifi_auto_stop.get())
        self.assertEqual(cfg.cpu_max_mhz.get(), 240)
        self.assertEqual(cfg.cpu_min_mhz.get(), 240)
        self.assertFalse(cfg.cpu_light_sleep.get())
        self.assertEqual(cfg.idle_tick_ms.get(), 5)
        self.assertEqual(cfg.ble_adv_ms.get(), 100)
        self.assertEqual(cfg.ble_conn_ms.get(), 0)
        self.assertFalse(cfg.ble_sleep.get())
        cfg.wifi_auto_stop.set(True)
        saved = os.path.join(self.tmp, "power", "config.json")
        self.assertTrue(os.path.exists(saved))
        power._power_config = None
        self.assertTrue(power.wifi_auto_stop())

    def test_pm_settings_apply_and_status(self):
        with mock.patch.object(power, "_read_cpu_freq", lambda: 240000000):
            power.save_config(
                {
                    "cpu_max_mhz": 160,
                    "cpu_min_mhz": 80,
                    "cpu_light_sleep": True,
                    "idle_tick_ms": 100,
                },
                apply=False,
            )
            power.boot(manager=False)
            self.assertEqual(self.calls[-1], (160, 80, True))
            st = power.status()
            self.assertTrue(st["cpu_limited"])
            self.assertTrue(st["pm_light_sleep"])
            self.assertEqual(st["pm_error"], "")
            self.assertEqual(st["idle_tick_ms"], 100)
            self.assertEqual(st["cpu_max_mhz"], 160)
            self.assertEqual(st["cpu_min_mhz"], 80)
        # Manager boot also applies the live PM policy.
        power._reset_runtime()
        self.calls[:] = []
        power.boot(manager=True)
        self.assertEqual(self.calls, [(160, 80, True)])
        # Changing live updates PM again.
        self.calls[:] = []
        power.set_wifi_auto_stop(False)
        self.assertEqual(self.calls, [(160, 80, True)])
        self.assertFalse(power.wifi_auto_stop())

    def test_pm_failure_and_light_sleep_unavailable(self):
        power._configure_pm = lambda max_mhz, min_mhz, light: -2
        power.boot(manager=False)
        st = power.status()
        self.assertFalse(st["pm_light_sleep"])
        self.assertIn("automatic light sleep unavailable", st["pm_error"])

    def test_save_power_validation_and_min_clamp(self):
        st = power.save_config({"cpu_max_mhz": 80}, apply=False)
        self.assertEqual(st["cpu_max_mhz"], 80)
        self.assertEqual(st["cpu_min_mhz"], 80)
        with self.assertRaises(ValueError):
            power.save_config({"cpu_max_mhz": 40}, apply=False)
        with self.assertRaises(ValueError):
            power.save_config({"cpu_min_mhz": 160}, apply=False)
        with self.assertRaises(ValueError):
            power.save_config({"cpu_max_mhz": 100}, apply=False)
        with self.assertRaises(KeyError):
            power.save_config({"bogus": 1}, apply=False)
        with self.assertRaises(ValueError):
            power.save_config({"idle_tick_ms": 0}, apply=False)

    def test_wifi_auto_stop_does_not_conflict_with_network_required_app(self):
        st = power.set_wifi_auto_stop(True, apply_live_now=False)
        self.assertTrue(st["wifi_auto_stop"])
        self.assertTrue(power.wifi_auto_stop())

    def test_usb_hold_off_debounces_unplug(self):
        present = [True]
        power._usb_probe_override = lambda: present[0]
        self.assertTrue(power.usb_hold(1000))
        self.assertTrue(power.usb_hold(1999))
        self.assertTrue(power.usb_hold(2000))
        present[0] = False
        self.assertTrue(power.usb_hold(6999))
        self.assertFalse(power.usb_hold(7000))

    def test_update_idle_guards_acquires_usb_pm_lock(self):
        calls = []

        class FakeModule:
            def pm_no_sleep(self, enabled):
                calls.append(bool(enabled))
                return 0

        now = [1000]
        present = [True]
        power._usb_probe_override = lambda: present[0]
        with mock.patch.object(power, "_mono_ms", lambda: now[0]), mock.patch.dict(
            sys.modules, {"_mcmpy": FakeModule()}
        ):
            power.update_idle_guards()
            power.update_idle_guards()
            self.assertEqual(calls, [True])
            present[0] = False
            now[0] += power.USB_HOLD_MS + 1
            power.update_idle_guards()
            self.assertEqual(calls, [True, False])

    def test_idle_tick_clamped(self):
        self.assertEqual(power.idle_tick_ms(), 5)
        power.config().idle_tick_ms.set(50)
        self.assertEqual(power.idle_tick_ms(), 50)
        self.assertEqual(power.manager_tick_ms(), 50)
        power.config().idle_tick_ms.set(500)
        self.assertEqual(power.manager_tick_ms(), 200)

    def test_presets_cover_all_power_fields_and_report_custom(self):
        presets = {item["id"]: item for item in power.presets()}
        self.assertEqual(
            list(presets),
            ["plugged_in", "battery", "min_power", "fast", "max_performance"],
        )
        expected_keys = set(power.config()._fields)
        for item in presets.values():
            self.assertEqual(set(item["values"]), expected_keys)
        self.assertEqual(power.preset_id(), "custom")
        for preset_id, item in presets.items():
            st = power.save_config(item["values"], apply=False)
            self.assertEqual(st["preset"], preset_id)
            st = power.save_config({"ble_lat": 9}, apply=False)
            self.assertEqual(st["preset"], "custom")
        for preset_id, conn, lat in (
            ("plugged_in", 60, 1),
            ("battery", 60, 1),
            ("min_power", 60, 3),
            ("fast", 30, 0),
            ("max_performance", 30, 0),
        ):
            values = presets[preset_id]["values"]
            self.assertEqual(values["ble_conn_ms"], conn)
            self.assertEqual(values["ble_lat"], lat)
            self.assertEqual(values["ble_sync_ms"], 15)
            self.assertEqual(values["ble_quiet_s"], 2)

    def test_activity_boosts_device_tick_then_expires(self):
        power.config().idle_tick_ms.set(500)
        with mock.patch.object(power, "_mono_ms", return_value=1000):
            self.assertEqual(power.device_tick_ms(), 500)
            power.touch_activity()
            self.assertEqual(power.device_tick_ms(), 10)
        with mock.patch.object(power, "_mono_ms", return_value=2999):
            self.assertEqual(power.device_tick_ms(), 10)
        with mock.patch.object(power, "_mono_ms", return_value=3000):
            self.assertEqual(power.device_tick_ms(), 500)
        power.config().idle_tick_ms.set(5)
        power.touch_activity(now_ms=4000)
        with mock.patch.object(power, "_mono_ms", return_value=4000):
            self.assertEqual(power.device_tick_ms(), 5)

    def test_device_tick_short_circuits_pending_radio_and_timers(self):
        from mcmpy import radio

        class FakeRadio:
            def __init__(self):
                self.status = [1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 16, 0, 0, 0, 0, 0]

            def radio_status(self):
                return tuple(self.status)

        old = (radio._mod, radio._initialized)
        fake = FakeRadio()
        radio._mod = fake
        radio._initialized = True
        power.config().idle_tick_ms.set(500)
        power._activity_ms = 0

        class Runtime:
            def __init__(self, delay):
                self.delay = delay

            def next_due_ms(self, now):
                return self.delay

        class Node:
            runtime = Runtime(800)

        device = types.SimpleNamespace(nodes=[Node()], now_ms=100)
        try:
            self.assertEqual(power.device_tick_ms(device), 500)
            fake.status[8] = 2  # queued TX short-circuits the idle tick
            self.assertEqual(power.device_tick_ms(device), 10)
            fake.status[8] = 0
            fake.status[13] = 1  # TX in flight needs fast polling
            self.assertEqual(power.device_tick_ms(device), 10)
            fake.status[13] = 0
            fake.status[2] = 1  # radio TX busy
            self.assertEqual(power.device_tick_ms(device), 10)
            fake.status[2] = 0
            Node.runtime = Runtime(50)  # due kernel timer caps the sleep
            self.assertEqual(power.device_tick_ms(device), 50)
            Node.runtime = Runtime(0)  # work due now uses the fast cadence
            self.assertEqual(power.device_tick_ms(device), 10)
        finally:
            radio._mod, radio._initialized = old
            power.config().idle_tick_ms.set(5)

    def test_task_watchdog_begin_and_feed(self):
        feeds = []

        class FakeWDT:
            def __init__(self, timeout=None):
                self.timeout = timeout

            def feed(self):
                feeds.append(self.timeout)

        class FakeMachine:
            WDT = FakeWDT

        class NoWdt:
            pass

        power._machine_override = FakeMachine()
        self.assertTrue(power.watchdog_begin())
        self.assertEqual(power._watchdog.timeout, power.WATCHDOG_TIMEOUT_MS)
        self.assertTrue(power.status()["watchdog_active"])
        self.assertEqual(power.status()["watchdog_timeout_ms"], power.WATCHDOG_TIMEOUT_MS)
        self.assertTrue(power.watchdog_begin())
        self.assertTrue(power.feed_watchdog())
        self.assertEqual(feeds, [power.WATCHDOG_TIMEOUT_MS])
        power._reset_runtime()
        power._machine_override = NoWdt()
        self.assertFalse(power.watchdog_begin())
        self.assertFalse(power.feed_watchdog())
        self.assertFalse(power.status()["watchdog_active"])
        power._reset_runtime()

    def test_tickless_poller_waits_only_when_idle(self):
        class FakePoller:
            def __init__(self, batches):
                self.batches = list(batches)
                self.calls = []

            def ipoll(self, timeout=-1, flags=0):
                self.calls.append(timeout)
                return self.batches.pop(0) if self.batches else []

            def register(self, obj, eventmask=None):
                self.registered = (obj, eventmask)

            def modify(self, obj, eventmask):
                self.modified = (obj, eventmask)

            def unregister(self, obj):
                self.unregistered = obj

        waits = []
        fake = FakePoller([[], [("sock", 1)]])
        poller = power._TicklessPoller(
            fake, lambda ms: waits.append(ms) or False
        )
        self.assertEqual(poller.ipoll(250), [("sock", 1)])
        self.assertEqual(fake.calls, [0, 0])
        self.assertEqual(waits, [250])

        # MicroPython's ipoll returns a truthy iterator even when empty.
        class PollIterator:
            def __bool__(self):
                return True

            def __iter__(self):
                return iter(())

        waits[:] = []
        fake = FakePoller([PollIterator(), [("sock", 1)]])
        poller = power._TicklessPoller(
            fake, lambda ms: waits.append(ms) or False
        )
        self.assertEqual(poller.ipoll(250), [("sock", 1)])
        self.assertEqual(fake.calls, [0, 0])
        self.assertEqual(waits, [250])

        # MicroPython reuses one tuple object while iterating poll results.
        class ReusedEvent:
            def __init__(self):
                self.value = ("sock", 1)

            def __getitem__(self, index):
                return self.value[index]

        class ReusedIterator:
            def __bool__(self):
                return True

            def __iter__(self):
                event = ReusedEvent()
                yield event
                event.value = ("sock", 2)
                yield event

        waits[:] = []
        fake = FakePoller([ReusedIterator()])
        poller = power._TicklessPoller(fake, lambda ms: waits.append(ms))
        self.assertEqual(poller.ipoll(250), [("sock", 1), ("sock", 2)])
        self.assertEqual(fake.calls, [0])
        self.assertEqual(waits, [])

        waits[:] = []
        fake = FakePoller([[("sock", 1)]])
        poller = power._TicklessPoller(fake, lambda ms: waits.append(ms))
        self.assertEqual(poller.ipoll(250), [("sock", 1)])
        self.assertEqual(fake.calls, [0])
        self.assertEqual(waits, [])
        poller.register("sock", 1)
        poller.modify("sock", 3)
        poller.unregister("sock")

        # Without a native wait helper the original timeout is preserved.
        waits[:] = []
        fake = FakePoller([[], []])
        poller = power._TicklessPoller(fake, lambda ms: waits.append(ms))
        self.assertEqual(poller.ipoll(250), [])
        self.assertEqual(fake.calls, [0, 250])
        self.assertEqual(waits, [250])


if __name__ == "__main__":
    unittest.main()
