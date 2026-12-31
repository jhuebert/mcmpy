import asyncio
import base64
import hashlib
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import types
import unittest

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy import clock, mqtt, net


class NetTests(unittest.IsolatedAsyncioTestCase):
    async def test_wifi_helper_with_fake_network(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False
                self.calls = []

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = value
                return True

            def connect(self, *args):
                self.calls.append(args)
                self._connected = True

            def isconnected(self):
                return self._connected

            def ifconfig(self):
                return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")

        hostnames = []
        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.hostname = lambda name: hostnames.append(name)
        fake.WLAN = FakeWLAN
        old = sys.modules.get("network")
        sys.modules["network"] = fake
        try:
            ip = await net.start_sta(
                "test-ssid", "pw", hostname="mcmpy-test", timeout_ms=1000, sync_ntp=False
            )
            self.assertEqual(ip, "192.0.2.10")
            self.assertEqual(hostnames, ["mcmpy-test"])
        finally:
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old

    async def test_saved_wifi_helpers_with_fake_config(self):
        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        cfg = types.SimpleNamespace(
            mode=Field("sta_ap"),
            sta_ssid=Field("home-ssid"),
            sta_password=Field("homepass"),
            sta_hostname=Field("mcmpy-node"),
            ap_ssid=Field(""),
            ap_password=Field(""),
        )
        calls = []
        old_config = net.config
        old_start_sta = net.start_sta
        old_start_ap = net.start_ap

        async def fake_start_sta(ssid, password=None, hostname=None, timeout_ms=15000, sync_ntp=True):
            calls.append(("sta", ssid, password, hostname, timeout_ms, sync_ntp))
            return "192.0.2.20"

        def fake_start_ap(ssid, password=None, channel=None):
            calls.append(("ap", ssid, password, channel))
            return "192.168.4.1"

        net.config = lambda: cfg
        net.start_sta = fake_start_sta
        net.start_ap = fake_start_ap
        try:
            ip = await net.connect_saved(timeout_ms=1234, sync_ntp=False)
            self.assertEqual(ip, "192.0.2.20")
            self.assertEqual(calls[-1], ("sta", "home-ssid", "homepass", "mcmpy-node", 1234, False))
            await net.connect_saved(hostname="override-host")
            self.assertEqual(calls[-1][3], "override-host")
            cfg.sta_ssid = Field("")
            self.assertEqual(await net.connect_saved(), "")
            self.assertEqual(net.start_saved_ap(), "192.168.4.1")
            self.assertEqual(calls[-1], ("ap", net.DEFAULT_AP_SSID, net.DEFAULT_AP_PASSWORD, None))
            cfg.ap_ssid = Field("custom-ap")
            cfg.ap_password = Field("secret123")
            net.start_saved_ap(channel=6)
            self.assertEqual(calls[-1], ("ap", "custom-ap", "secret123", 6))
        finally:
            net.config = old_config
            net.start_sta = old_start_sta
            net.start_ap = old_start_ap

    def test_wifi_scan_with_fake_network(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = value
                return True

            def scan(self):
                return [
                    (b"weak-net", b"\xaa\xbb\xcc\xdd\xee\xff", 6, -80, 3),
                    ("strong-net", b"\x11\x22\x33\x44\x55\x66", 1, -35, 4),
                ]

        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.WLAN = FakeWLAN
        old = sys.modules.get("network")
        old_iface = net._sta_iface
        sys.modules["network"] = fake
        net._sta_iface = None
        try:
            found = net.scan_wifi()
            self.assertEqual([n["ssid"] for n in found], ["strong-net", "weak-net"])
            self.assertEqual(found[0]["bssid"], "11:22:33:44:55:66")
            self.assertEqual(found[1]["rssi"], -80)
        finally:
            net._sta_iface = old_iface
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old

    async def test_start_sta_prefers_strongest_matching_bssid(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False
                self.connect_calls = []

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def scan(self):
                return [
                    ("other", b"\x01" * 6, 1, -20, 3),
                    ("home", b"\xaa" * 6, 1, -70, 3),
                    ("home", b"\xbb" * 6, 6, -35, 3),
                    ("home", b"\xcc" * 6, 11, -55, 3),
                ]

            def connect(self, ssid, password=None, bssid=None):
                self.connect_calls.append((ssid, password, bssid))
                self._connected = True

            def isconnected(self):
                return self._connected

            def ifconfig(self):
                return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")

        class OldWLAN(FakeWLAN):
            def connect(self, *args):
                self.connect_calls.append(args)
                self._connected = True

        old = sys.modules.get("network")
        old_iface = net._sta_iface
        try:
            fake = types.SimpleNamespace(STA_IF=0, WLAN=FakeWLAN)
            sys.modules["network"] = fake
            net._sta_iface = None
            ip = await net.start_sta("home", "pw", timeout_ms=1000, sync_ntp=False)
            self.assertEqual(ip, "192.0.2.10")
            iface = net._sta_iface
            self.assertEqual(iface.connect_calls, [("home", "pw", b"\xbb" * 6)])

            # Port without bssid keyword support falls back to plain connect.
            fake.WLAN = OldWLAN
            net._sta_iface = None
            await net.start_sta("home", "pw", timeout_ms=1000, sync_ntp=False)
            self.assertEqual(net._sta_iface.connect_calls, [("home", "pw")])
        finally:
            net._sta_iface = old_iface
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old

    async def test_wifi_sta_ap_individually_and_simultaneously(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False
                self.configs = []
                self.connect_calls = []

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def connect(self, *args):
                self.connect_calls.append(args)
                self._connected = True

            def disconnect(self):
                self._connected = False

            def isconnected(self):
                return self._connected

            def config(self, **kwargs):
                if self.iface == 0:
                    raise TypeError("config not for STA")
                self.configs.append(kwargs)

            def ifconfig(self):
                if self.iface == 0:
                    return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")
                return ("192.168.4.1", "255.255.255.0", "192.168.4.1", "8.8.8.8")

        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.AP_IF = 1
        fake.AUTH_WPA_WPA2_PSK = 4
        fake.AUTH_OPEN = 0
        fake.hostname = lambda name: None
        fake.WLAN = FakeWLAN
        old = sys.modules.get("network")
        sys.modules["network"] = fake
        net._sta_iface = None
        net._ap_iface = None
        net._configured = None
        net._auto_registered = False
        try:
            # AP only (open)
            ip = net.start_ap("mcmpy-ap")
            self.assertEqual(ip, "192.168.4.1")
            st = net.wifi_status()
            self.assertEqual(st["mode"], "ap")
            self.assertTrue(st["ap"]["active"])
            self.assertFalse(st["sta"]["active"])
            self.assertEqual(net._ap_iface.configs[-1]["essid"], "mcmpy-ap")
            self.assertEqual(net._ap_iface.configs[-1]["authmode"], 0)

            # AP with password + channel, then STA added while AP stays up
            ip = net.start_ap("mcmpy-ap", "secretpass", channel=6)
            self.assertEqual(net._ap_iface.configs[-1]["authmode"], 4)
            self.assertEqual(net._ap_iface.configs[-1]["channel"], 6)
            sta_ip = await net.start_sta("home-ssid", "homepass", hostname="mcmpy", sync_ntp=False)
            self.assertEqual(sta_ip, "192.0.2.10")
            st = net.wifi_status()
            self.assertEqual(st["mode"], "sta+ap")
            self.assertTrue(st["sta"]["active"] and st["ap"]["active"])
            self.assertEqual(net._sta_iface.connect_calls[-1], ("home-ssid", "homepass"))

            # Stopping STA leaves AP up; stopping AP leaves STA alone.
            net.stop_sta()
            st = net.wifi_status()
            self.assertEqual(st["mode"], "ap")
            self.assertFalse(st["sta"]["active"])
            self.assertTrue(st["ap"]["active"])
            net.stop_ap()
            self.assertEqual(net.wifi_status()["mode"], "off")

            # Declarative configure with both STA and AP applied via the auto hook.
            mesh.reset()
            net._sta_iface = None
            net._ap_iface = None
            net._auto_registered = False
            net.configure(
                sta_ssid="home-ssid",
                sta_password="homepass",
                sta_hostname="mcmpy",
                ap_ssid="mcmpy-ap",
                ap_password="secretpass",
                ntp=False,
            )
            await net.apply_configured()
            st = net.wifi_status()
            self.assertEqual(st["mode"], "sta+ap")
            self.assertEqual(st["sta"]["ip"], "192.0.2.10")
            self.assertEqual(st["ap"]["ip"], "192.168.4.1")
            self.assertEqual(st["configured_mode"], "sta_ap")
            self.assertFalse(st["fallback"])
            net.stop_sta()
            net.stop_ap()

            # configure() also runs automatically on mesh.run()/device boot.
            mesh.reset()
            net._sta_iface = None
            net._ap_iface = None
            net._auto_registered = False
            net.configure(
                sta_ssid="auto-sta",
                sta_password="pw",
                ap_ssid="auto-ap",
                ap_password="ap-secret",
                ntp=False,
            )
            dev = mesh.get_device()
            task = asyncio.create_task(dev._main_forever(5))
            try:
                for _ in range(40):
                    if net.wifi_status()["mode"] == "sta+ap":
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual(net.wifi_status()["mode"], "sta+ap")
            finally:
                dev._running = False
                await asyncio.wait_for(task, 2)
                net.stop_wifi()
        finally:
            net.stop_wifi()
            net._sta_iface = None
            net._ap_iface = None
            net._configured = None
            net._auto_registered = False
            net._ntp_task = None
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old
            await asyncio.sleep(0)

    async def test_wifi_modes_supervisor_fallback_and_rejoin(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False
                self.configs = []
                self.connect_calls = []

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def connect(self, *args):
                self.connect_calls.append(args)
                self._connected = bool(fake.allow_connect)

            def disconnect(self):
                self._connected = False

            def isconnected(self):
                return self._connected

            def config(self, **kwargs):
                if self.iface == 0:
                    raise TypeError("config not for STA")
                self.configs.append(kwargs)

            def ifconfig(self):
                if self.iface == 0:
                    return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")
                return ("192.168.4.1", "255.255.255.0", "192.168.4.1", "8.8.8.8")

        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        cfg = types.SimpleNamespace(
            mode=Field("ap"),
            sta_ssid=Field("home-ssid"),
            sta_password=Field("homepass"),
            sta_hostname=Field("node"),
            ap_ssid=Field("mcmpy-ap"),
            ap_password=Field("secretpass"),
        )
        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.AP_IF = 1
        fake.AUTH_WPA_WPA2_PSK = 4
        fake.AUTH_OPEN = 0
        fake.hostname = lambda name: None
        fake.WLAN = FakeWLAN
        fake.allow_connect = False
        old_network = sys.modules.get("network")
        old_config = net.config
        old_poll = net._LINK_POLL_MS
        old_retry = net._RECONNECT_MS
        sys.modules["network"] = fake
        net.config = lambda: cfg
        net._sta_iface = None
        net._ap_iface = None
        net._configured = None
        net._supervisor_task = None
        net._LINK_POLL_MS = 10
        net._RECONNECT_MS = 20
        try:
            # AP only: AP runs and STA is never connected.
            await net.start_saved(sync_ntp=False)
            await asyncio.sleep(0.05)
            st = net.wifi_status()
            self.assertEqual(st["mode"], "ap")
            self.assertEqual(st["configured_mode"], "ap")
            self.assertFalse(st["fallback"])
            self.assertTrue(st["ap"]["active"])
            self.assertFalse(st["sta"]["active"])
            if net._sta_iface is not None:
                self.assertEqual(net._sta_iface.connect_calls, [])
            net.stop_wifi()
            await asyncio.sleep(0)

            # STA only: fallback AP stays up while the home network is down.
            net._sta_iface = None
            net._ap_iface = None
            cfg.mode = Field("sta")
            fake.allow_connect = False
            await net.start_saved(timeout_ms=30, sync_ntp=False)
            await asyncio.sleep(0.03)
            st = net.wifi_status()
            self.assertEqual(st["configured_mode"], "sta")
            self.assertTrue(st["ap"]["active"])
            self.assertTrue(st["fallback"])
            self.assertFalse(st["sta"]["connected"])
            for _ in range(50):
                if net._sta_iface is not None and net._sta_iface.connect_calls:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(net._sta_iface.connect_calls)

            # Home network returns: STA joins and fallback AP turns off.
            fake.allow_connect = True
            for _ in range(250):
                st = net.wifi_status()
                if st["mode"] == "sta" and st["sta"]["connected"] and not st["ap"]["active"]:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertEqual(st["mode"], "sta")
            self.assertEqual(st["configured_mode"], "sta")
            self.assertTrue(st["sta"]["connected"])
            self.assertFalse(st["ap"]["active"])
            self.assertFalse(st["fallback"])

            # Link loss with no network brings fallback AP back.
            fake.allow_connect = False
            net._sta_iface._connected = False
            for _ in range(250):
                st = net.wifi_status()
                if st["ap"]["active"] and not st["sta"]["connected"]:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertTrue(st["ap"]["active"])
            self.assertTrue(st["fallback"])
            self.assertFalse(st["sta"]["connected"])

            # Rejoining turns fallback AP off again.
            fake.allow_connect = True
            for _ in range(250):
                st = net.wifi_status()
                if st["sta"]["connected"] and not st["ap"]["active"]:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertTrue(st["sta"]["connected"])
            self.assertFalse(st["ap"]["active"])
            self.assertFalse(st["fallback"])
            net.stop_wifi()
            await asyncio.sleep(0)

            # AP + STA keeps AP up and retries STA after link loss.
            net._sta_iface = None
            net._ap_iface = None
            cfg.mode = Field("sta_ap")
            fake.allow_connect = True
            await net.start_saved(timeout_ms=30, sync_ntp=False)
            for _ in range(250):
                st = net.wifi_status()
                if st["mode"] == "sta+ap" and st["sta"]["connected"]:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertEqual(st["mode"], "sta+ap")
            self.assertEqual(st["configured_mode"], "sta_ap")
            self.assertTrue(st["ap"]["active"])
            self.assertFalse(st["fallback"])
            fake.allow_connect = False
            net._sta_iface._connected = False
            calls = len(net._sta_iface.connect_calls)
            for _ in range(250):
                if len(net._sta_iface.connect_calls) > calls:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertTrue(st["ap"]["active"])
            self.assertFalse(st["sta"]["connected"])
            fake.allow_connect = True
            for _ in range(250):
                if net.wifi_status()["sta"]["connected"]:
                    break
                await asyncio.sleep(0.01)
            st = net.wifi_status()
            self.assertTrue(st["ap"]["active"])
            self.assertTrue(st["sta"]["connected"])

            # Switching to AP-only turns STA off and leaves the AP running.
            cfg.mode = Field("ap")
            await net.start_saved(timeout_ms=30, sync_ntp=False)
            st = net.wifi_status()
            self.assertEqual(st["mode"], "ap")
            self.assertEqual(st["configured_mode"], "ap")
            self.assertTrue(st["ap"]["active"])
            self.assertFalse(st["sta"]["active"])
            self.assertFalse(st["fallback"])

            # stop_wifi cancels the supervisor and keeps both interfaces off.
            net.stop_wifi()
            calls = len(net._sta_iface.connect_calls)
            await asyncio.sleep(0.06)
            self.assertEqual(len(net._sta_iface.connect_calls), calls)
            self.assertEqual(net.wifi_status()["mode"], "off")
            with self.assertRaises(ValueError):
                net.normalize_mode("bogus")
        finally:
            net.stop_wifi()
            net._sta_iface = None
            net._ap_iface = None
            net._configured = None
            net._supervisor_task = None
            net.config = old_config
            net._LINK_POLL_MS = old_poll
            net._RECONNECT_MS = old_retry
            net._ntp_task = None
            if old_network is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old_network
            await asyncio.sleep(0)

    async def test_wifi_auto_stop_wifi_boot_window_session_and_idle(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = False
                self._connected = False
                self.connect_calls = []

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def connect(self, *args):
                self.connect_calls.append(args)

            def disconnect(self):
                self._connected = False

            def isconnected(self):
                return self._connected

            def config(self, **kwargs):
                pass

            def ifconfig(self):
                if self.iface == 0:
                    return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")
                return ("192.168.4.1", "255.255.255.0", "192.168.4.1", "8.8.8.8")

        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.AP_IF = 1
        fake.AUTH_WPA_WPA2_PSK = 4
        fake.AUTH_OPEN = 0
        fake.hostname = lambda name: None
        fake.WLAN = FakeWLAN
        old_network = sys.modules.get("network")
        old_config = net.config
        old_root = config_mod._CONFIG_ROOT
        old_idle = net._IDLE_MS
        old_poll = net._SESSION_POLL_MS
        tmp = tempfile.mkdtemp(prefix="mcmpy-net-power-")
        sys.modules["network"] = fake
        config_mod._CONFIG_ROOT = tmp
        from mcmpy import power as power_mod

        power_mod._power_config = None
        power_mod._reset_runtime()
        power_mod.config().wifi_auto_stop.set(True)
        cfg = types.SimpleNamespace(
            mode=Field("sta"),
            sta_ssid=Field("home-ssid"),
            sta_password=Field("homepass"),
            sta_hostname=Field("node"),
            ap_ssid=Field("mcmpy-ap"),
            ap_password=Field("secretpass"),
            _persisted=True,
        )
        net.config = lambda: cfg
        net._sta_iface = None
        net._ap_iface = None
        net._configured = None
        net._auto_registered = False
        net._ensure_state = "idle"
        net._ensure_error = ""
        net._session_active = False
        net._session_holds = 0
        net._session_gen = 0
        net._session_task = None
        net._app_power_mode = True
        net._IDLE_MS = 60
        net._SESSION_POLL_MS = 10
        try:
            # Boot window starts saved WiFi and holds it while requests arrive.
            await net.ensure_started(timeout_ms=20, sync_ntp=False)
            self.assertTrue(net._session_active)
            self.assertTrue(net.wifi_active())
            for _ in range(5):
                await asyncio.sleep(0.02)
                net.touch_activity()
            self.assertTrue(net.wifi_active())
            # No activity for the idle window stops WiFi and the supervisor.
            stopped = False
            for _ in range(40):
                await asyncio.sleep(0.01)
                if not net.wifi_active():
                    stopped = True
                    break
            self.assertTrue(stopped)
            self.assertFalse(net._session_active)
            # Later wifi on starts a fresh idle session; disable stops it.
            net.wifi_enable(sync_ntp=False)
            for _ in range(40):
                await asyncio.sleep(0.01)
                if net.wifi_active():
                    break
            self.assertTrue(net.wifi_active())
            net.schedule_disable(0)
            for _ in range(30):
                await asyncio.sleep(0.01)
                if not net.wifi_active():
                    break
            self.assertFalse(net.wifi_active())
            # A companion TCP session holds WiFi on while idle.
            net.wifi_enable(sync_ntp=False)
            for _ in range(30):
                await asyncio.sleep(0.01)
                if net.wifi_active():
                    break
            net.session_begin()
            net.touch_activity()
            await asyncio.sleep(0.12)
            self.assertTrue(net.wifi_active())
            net.session_end()
            for _ in range(40):
                await asyncio.sleep(0.01)
                if not net.wifi_active():
                    break
            self.assertFalse(net.wifi_active())
            # Unconfigured defaults do not start the setup AP in apps.
            fake2 = types.SimpleNamespace(**vars(fake))
            fake2.WLAN = FakeWLAN
            sys.modules["network"] = fake2
            net._sta_iface = None
            net._ap_iface = None
            net._ensure_state = "idle"
            net._session_active = False
            cfg2 = types.SimpleNamespace(
                mode=Field("sta_ap"),
                sta_ssid=Field(""),
                sta_password=Field(""),
                sta_hostname=Field("mcmpy-manager"),
                ap_ssid=Field(net.DEFAULT_AP_SSID),
                ap_password=Field(net.DEFAULT_AP_PASSWORD),
            )
            net.config = lambda: cfg2
            await net.ensure_started(timeout_ms=20, sync_ntp=False)
            self.assertFalse(net.wifi_active())
            self.assertFalse(net._session_active)
        finally:
            net.stop_wifi()
            net._sta_iface = None
            net._ap_iface = None
            net._configured = None
            net._supervisor_task = None
            net._ntp_task = None
            net._session_task = None
            net._session_active = False
            net._session_holds = 0
            net._IDLE_MS = old_idle
            net._SESSION_POLL_MS = old_poll
            net.config = old_config
            config_mod._CONFIG_ROOT = old_root
            power_mod._power_config = None
            power_mod._reset_runtime()
            if old_network is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old_network
            shutil.rmtree(tmp, ignore_errors=True)
            await asyncio.sleep(0)

    def test_update_config_persists_mode_and_ap_settings(self):
        old_root = config_mod._CONFIG_ROOT
        old_cfg = net._net_config
        tmp = tempfile.mkdtemp(prefix="mcmpy-net-config-")
        config_mod._CONFIG_ROOT = tmp
        net._net_config = None
        try:
            self.assertEqual(net.config().wifi_pm.get(), "min_modem")
            net.update_config({
                "mode": "sta",
                "sta_ssid": "FieldNet",
                "sta_password": "field-secret",
                "sta_hostname": "solar-repeater",
                "ap_ssid": "mcmpy-field",
                "ap_password": "field-ap-secret",
            })
            saved = os.path.join(tmp, "network", "config.json")
            with open(saved) as f:
                doc = json.load(f)
            self.assertEqual(doc["mode"], "sta")
            self.assertEqual(doc["sta_ssid"], "FieldNet")
            self.assertEqual(doc["sta_password"], "field-secret")
            self.assertEqual(doc["sta_hostname"], "solar-repeater")
            self.assertEqual(doc["ap_ssid"], "mcmpy-field")
            self.assertEqual(doc["ap_password"], "field-ap-secret")
            with self.assertRaises(ValueError):
                net.update_config({"mode": "bogus"})
            with self.assertRaises(ValueError):
                net.update_config({"mode": "sta", "sta_ssid": ""})
            with self.assertRaises(ValueError):
                net.update_config({"ap_password": "short"})
            # AP-only mode allows an empty station SSID after clearing it.
            net.update_config({"mode": "ap", "sta_ssid": ""})
            with open(saved) as f:
                self.assertEqual(json.load(f)["mode"], "ap")
        finally:
            net._net_config = old_cfg
            config_mod._CONFIG_ROOT = old_root
            shutil.rmtree(tmp, ignore_errors=True)

    async def test_ntp_sync_against_local_udp_server(self):
        ready = threading.Event()
        state = {}
        stop = threading.Event()

        def server():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(0.2)
            state["port"] = sock.getsockname()[1]
            ready.set()
            epoch = 1700000000
            ntp_secs = epoch + 2208988800
            resp = bytearray(48)
            resp[0] = 0x24
            resp[40:44] = ntp_secs.to_bytes(4, "big")
            while not stop.is_set():
                try:
                    data, addr = sock.recvfrom(64)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if len(data) >= 48:
                    sock.sendto(bytes(resp), addr)
            sock.close()

        t = threading.Thread(target=server, daemon=True)
        t.start()
        ready.wait(2)
        old_offset = clock._offset_s
        try:
            epoch = await net.sync_time("127.0.0.1", port=state["port"], timeout_s=1.0)
            self.assertEqual(epoch, 1700000000)
            self.assertGreaterEqual(clock.now_seconds(), 1700000000)
        finally:
            clock._offset_s = old_offset
            stop.set()
            t.join(2)


    async def test_ntp_auto_sync_on_sta_connect(self):
        class FakeWLAN:
            def __init__(self, iface):
                self._active = False
                self._connected = False

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def connect(self, *args):
                self._connected = True

            def isconnected(self):
                return self._connected

            def ifconfig(self):
                return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")

        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.WLAN = FakeWLAN
        old = sys.modules.get("network")
        sys.modules["network"] = fake
        net._sta_iface = None
        net._ntp_task = None
        calls = []
        real_sync = net.sync_time
        old_offset = clock._offset_s

        async def fake_sync(*args, **kwargs):
            calls.append(1)
            return clock.set_unix(1800000000)

        net.sync_time = fake_sync
        try:
            await net.start_sta("ssid", "pw", timeout_ms=1000)
            for _ in range(40):
                if calls:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(calls)
            self.assertGreaterEqual(clock.now_seconds(), 1800000000)
            # Opt-out: a later STA connect with sync_ntp=False must not
            # spawn another sync (cancel the loop first to observe it).
            task = net._ntp_task
            self.assertIsNotNone(task)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            net._ntp_task = None
            seen = len(calls)
            await net.start_sta("ssid", "pw", timeout_ms=1000, sync_ntp=False)
            await asyncio.sleep(0.1)
            self.assertEqual(len(calls), seen)
            self.assertIsNone(net._ntp_task)
        finally:
            net.sync_time = real_sync
            if net._ntp_task is not None:
                net._ntp_task.cancel()
                net._ntp_task = None
            clock._offset_s = old_offset
            net._sta_iface = None
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old


    async def test_ntp_starts_when_sta_already_connected(self):
        class FakeWLAN:
            def __init__(self, iface):
                self.iface = iface
                self._active = iface == 0

            def active(self, value=None):
                if value is None:
                    return self._active
                self._active = bool(value)
                return True

            def isconnected(self):
                return True

            def connect(self, *args):
                pass

            def disconnect(self):
                pass

            def config(self, **kwargs):
                pass

            def ifconfig(self):
                return ("192.0.2.10", "255.255.255.0", "192.0.2.1", "192.0.2.1")

        class Field:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        cfg = types.SimpleNamespace(
            mode=Field("sta"),
            sta_ssid=Field("home-ssid"),
            sta_password=Field("homepass"),
            sta_hostname=Field("node"),
            ap_ssid=Field("mcmpy-ap"),
            ap_password=Field("secretpass"),
        )
        fake = types.SimpleNamespace()
        fake.STA_IF = 0
        fake.AP_IF = 1
        fake.AUTH_WPA_WPA2_PSK = 4
        fake.AUTH_OPEN = 0
        fake.hostname = lambda name: None
        fake.WLAN = FakeWLAN
        old_network = sys.modules.get("network")
        old_config = net.config
        old_poll = net._LINK_POLL_MS
        old_retry = net._RECONNECT_MS
        calls = []
        real_sync = net.sync_time
        old_offset = clock._offset_s

        async def fake_sync(*args, **kwargs):
            calls.append(1)
            return clock.set_unix(1800000000)

        sys.modules["network"] = fake
        net.config = lambda: cfg
        net._sta_iface = None
        net._ap_iface = None
        net._configured = None
        net._supervisor_task = None
        net._ntp_task = None
        net._LINK_POLL_MS = 10
        net._RECONNECT_MS = 20
        net.sync_time = fake_sync
        try:
            await net.start_saved(hostname=None, sync_ntp=True)
            for _ in range(40):
                if calls:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(calls)
        finally:
            net.sync_time = real_sync
            net.stop_wifi()
            if net._ntp_task is not None:
                net._ntp_task.cancel()
                net._ntp_task = None
            net._supervisor_task = None
            net._configured = None
            net._sta_iface = None
            net._ap_iface = None
            net.config = old_config
            net._LINK_POLL_MS = old_poll
            net._RECONNECT_MS = old_retry
            clock._offset_s = old_offset
            if old_network is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old_network
            await asyncio.sleep(0)

    async def test_ntp_sync_tries_all_resolved_addresses(self):
        ready = threading.Event()
        state = {}
        stop = threading.Event()

        def server():
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            sock.settimeout(0.2)
            state["port"] = sock.getsockname()[1]
            ready.set()
            resp = bytearray(48)
            resp[0] = 0x24
            resp[40:44] = (1700000000 + 2208988800).to_bytes(4, "big")
            while not stop.is_set():
                try:
                    data, addr = sock.recvfrom(64)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if len(data) >= 48:
                    sock.sendto(bytes(resp), addr)
            sock.close()

        t = threading.Thread(target=server, daemon=True)
        t.start()
        ready.wait(2)
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        old_offset = clock._offset_s
        real_getaddrinfo = socket.getaddrinfo
        socket.getaddrinfo = lambda host, port: [
            (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("127.0.0.1", dead_port)),
            (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("127.0.0.1", state["port"])),
        ]
        try:
            epoch = await net.sync_time("pool.example", timeout_s=0.5, retries=1)
            self.assertEqual(epoch, 1700000000)
        finally:
            socket.getaddrinfo = real_getaddrinfo
            clock._offset_s = old_offset
            stop.set()
            t.join(2)

    def test_clock_iso_with_2000_epoch_gmtime(self):
        import time as time_mod
        from unittest import mock

        real_gmtime = time_mod.gmtime

        def fake_gmtime(secs=0):
            # Simulate a MicroPython port whose gmtime epoch is 2000-01-01.
            return real_gmtime(int(secs) + 946684800)

        with mock.patch.object(clock.time, "gmtime", fake_gmtime):
            self.assertTrue(clock.iso(1797878095).startswith("2026-12-21T18:34:55"))

    def test_clock_normalizes_2000_epoch_time(self):
        import time as time_mod
        from unittest import mock

        real_gmtime = time_mod.gmtime
        unix_epoch = 1797878095

        def fake_gmtime(secs=0):
            return real_gmtime(int(secs) + 946684800)

        def fake_time():
            return unix_epoch - 946684800

        old_offset = clock._offset_s
        try:
            with mock.patch.object(clock.time, "gmtime", fake_gmtime), mock.patch.object(
                clock.time, "time", fake_time
            ):
                clock._offset_s = 0
                self.assertEqual(clock.now_seconds(), unix_epoch)
                self.assertTrue(clock.iso().startswith("2026-12-21T18:34:55"))
                clock.set_unix(1800000000)
                self.assertEqual(clock.now_seconds(), 1800000000)
                self.assertTrue(clock.iso().startswith("2027-01-15"))
        finally:
            clock._offset_s = old_offset


class FakeBroker:
    """Tiny MQTT 3.1.1 broker used to exercise mcmpy.mqtt.Client."""

    def __init__(self):
        self.server = None
        self.port = 0
        self.packets = []
        self.subacks = []
        self.published = []
        self.connected = asyncio.Event()
        self.received = asyncio.Event()

    @staticmethod
    async def read_packet(reader):
        head = await reader.readexactly(1)
        remaining = 0
        mult = 1
        while True:
            b = (await reader.readexactly(1))[0]
            remaining += (b & 0x7F) * mult
            if not (b & 0x80):
                break
            mult <<= 7
        body = await reader.readexactly(remaining) if remaining else b""
        return head[0] >> 4, head[0] & 0x0F, body

    async def handle(self, reader, writer):
        try:
            while True:
                ptype, flags, body = await self.read_packet(reader)
                self.packets.append((ptype, flags, body))
                if ptype == 1:  # CONNECT
                    writer.write(b"\x20\x02\x00\x00")
                    await writer.drain()
                    self.connected.set()
                elif ptype == 8:  # SUBSCRIBE
                    pid = body[:2]
                    self.subacks.append(body)
                    writer.write(b"\x90\x03" + pid + b"\x00")
                    await writer.drain()
                elif ptype == 3:  # PUBLISH from client
                    tlen = int.from_bytes(body[:2], "big")
                    topic = body[2 : 2 + tlen].decode()
                    payload = body[2 + tlen :]
                    self.published.append((topic, payload))
                    self.received.set()
                elif ptype == 12:  # PINGREQ
                    writer.write(b"\xd0\x00")
                    await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def send_publish(self, writer, topic, payload, qos=0, packet_id=0):
        tb = topic.encode()
        body = len(tb).to_bytes(2, "big") + tb
        if qos:
            body += packet_id.to_bytes(2, "big")
        body += payload
        head = 0x30 | (qos << 1)
        n = len(body)
        rem = bytearray()
        while True:
            d = n & 0x7F
            n >>= 7
            if n:
                d |= 0x80
            rem.append(d)
            if not n:
                break
        writer.write(bytes((head,)) + bytes(rem) + body)
        await writer.drain()


class FakeWebSocketBroker:
    """MQTT broker that speaks the binary WebSocket transport used by wss
    analyzers. It records handshake headers, masking and WS ping/pong."""

    def __init__(self):
        self.server = None
        self.port = 0
        self.request = b""
        self.published = []
        self.received = asyncio.Event()
        self.pong = asyncio.Event()
        self.client_frames = []
        self.connected = asyncio.Event()
        self.ignore_ping = False

    @staticmethod
    def frame(opcode, payload=b""):
        n = len(payload)
        head = bytearray((0x80 | opcode,))
        if n < 126:
            head.append(n)
        else:
            head.append(126)
            head.extend(struct.pack(">H", n))
        return bytes(head) + payload

    @staticmethod
    async def read_frame(reader):
        head = await reader.readexactly(2)
        first, second = head[0], head[1]
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", await reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", await reader.readexactly(8))[0]
        mask = await reader.readexactly(4) if masked else b""
        payload = bytearray(await reader.readexactly(length)) if length else bytearray()
        if masked:
            for i in range(len(payload)):
                payload[i] ^= mask[i & 3]
        return opcode, masked, bytes(payload)

    async def handle(self, reader, writer):
        try:
            raw = bytearray()
            while b"\r\n\r\n" not in raw:
                raw.extend(await reader.readexactly(1))
            self.request = bytes(raw)
            lines = self.request.decode().split("\r\n")
            path = lines[0].split(" ")[1]
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    headers[key.strip().lower()] = value.strip()
            key = headers["sec-websocket-key"]
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
            ).decode()
            reply = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Accept: %s\r\n"
                "Sec-WebSocket-Protocol: mqtt\r\n\r\n" % accept
            )
            writer.write(reply.encode())
            await writer.drain()
            self.path = path
            while True:
                opcode, masked, payload = await self.read_frame(reader)
                self.client_frames.append((opcode, masked, payload))
                if opcode == 9:
                    writer.write(self.frame(0xA, payload))
                    await writer.drain()
                    continue
                if opcode == 0xA:
                    self.pong.set()
                    continue
                if opcode == 8:
                    writer.write(self.frame(8, payload[:2]))
                    await writer.drain()
                    return
                if opcode != 2:
                    continue
                if payload[0] >> 4 == 1:  # CONNECT
                    writer.write(self.frame(2, b"\x20\x02\x00\x00"))
                    await writer.drain()
                    self.connected.set()
                elif payload[0] >> 4 == 3:  # PUBLISH QoS 0
                    n = len(payload)
                    pos = 1
                    mult = 1
                    while True:
                        b = payload[pos]
                        pos += 1
                        if not (b & 0x80):
                            break
                        mult <<= 7
                    tlen = struct.unpack(">H", payload[pos:pos + 2])[0]
                    topic = payload[pos + 2:pos + 2 + tlen].decode()
                    body = payload[pos + 2 + tlen:]
                    self.published.append((topic, body))
                    self.received.set()
                elif payload[0] >> 4 == 12:  # PINGREQ
                    if self.ignore_ping:
                        continue
                    # Exercise both directions of WebSocket control traffic.
                    writer.write(self.frame(9, b"ws-probe"))
                    writer.write(self.frame(2, b"\xd0\x00"))
                    await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def start(self, ssl=None):
        self.server = await asyncio.start_server(
            self.handle, "127.0.0.1", 0, ssl=ssl
        )
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()


class MqttTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_endpoint_and_remaining_length(self):
        self.assertEqual(
            mqtt.parse_endpoint("mqtt://host"),
            {"host": "host", "port": 1883, "tls": False, "websocket": False, "path": "/"},
        )
        self.assertEqual(
            mqtt.parse_endpoint("mqtts://host:8883"),
            {"host": "host", "port": 8883, "tls": True, "websocket": False, "path": "/"},
        )
        self.assertEqual(mqtt.parse_endpoint("host:1884")["port"], 1884)
        self.assertEqual(mqtt.parse_endpoint("[::1]:1883")["host"], "::1")
        with self.assertRaises(ValueError):
            mqtt.parse_endpoint("http://host")
        self.assertEqual(mqtt._remaining_length(0), b"\x00")
        self.assertEqual(mqtt._remaining_length(127), b"\x7f")
        self.assertEqual(mqtt._remaining_length(128), b"\x80\x01")

    def test_websocket_endpoints_and_tls_verification(self):
        endpoint = mqtt.parse_endpoint("wss://broker.example/mqtt?x=1")
        self.assertEqual(endpoint["port"], 443)
        self.assertTrue(endpoint["tls"])
        self.assertTrue(endpoint["websocket"])
        self.assertEqual(endpoint["path"], "/mqtt?x=1")
        self.assertEqual(mqtt.parse_endpoint("ws://host:9002/")["port"], 9002)
        with self.assertRaises(ValueError):
            mqtt.parse_endpoint("mqtts://host:8883/mqtt")
        with self.assertRaises(ValueError):
            mqtt.parse_endpoint("https://host")
        verified = mqtt._ssl_argument(None, True)
        unverified = mqtt._ssl_argument(None, False)
        self.assertEqual(verified.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(verified.check_hostname)
        self.assertEqual(unverified.verify_mode, ssl.CERT_NONE)
        self.assertFalse(unverified.check_hostname)

    async def test_websocket_publish_and_ping(self):
        broker = FakeWebSocketBroker()
        await broker.start()
        client = mqtt.Client(
            "ws://127.0.0.1:%d/mqtt?space=1" % broker.port,
            client_id="ws-unit",
            username="v1_pubkey",
            password="token",
        )
        try:
            await client.connect(timeout_ms=2000)
            self.assertTrue(client.connected)
            await asyncio.wait_for(broker.connected.wait(), 2)
            text = broker.request.decode()
            self.assertTrue(text.startswith("GET /mqtt?space=1 HTTP/1.1\r\n"))
            self.assertIn("Sec-WebSocket-Protocol: mqtt", text)
            await client.publish_async("meshcore/SEA/DEV/packets", b'{"type":"PACKET"}')
            await asyncio.wait_for(broker.received.wait(), 2)
            self.assertEqual(
                broker.published,
                [("meshcore/SEA/DEV/packets", b'{"type":"PACKET"}')],
            )
            data_frames = [f for f in broker.client_frames if f[0] == 2]
            self.assertTrue(data_frames)
            self.assertTrue(all(masked for _op, masked, _payload in data_frames))
            await client.ping(timeout_ms=2000)
            await asyncio.wait_for(broker.pong.wait(), 2)
            self.assertTrue(any(op == 0xA and payload == b"ws-probe" for op, _m, payload in broker.client_frames))
        finally:
            await client.disconnect()
            await broker.stop()

    @unittest.skipUnless(shutil.which("openssl"), "openssl CLI not available")
    async def test_wss_unverified_tls_round_trip(self):
        tmp = tempfile.TemporaryDirectory(prefix="mcmpy-wss-")
        cert = os.path.join(tmp.name, "cert.pem")
        key = os.path.join(tmp.name, "key.pem")
        try:
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "1",
                    "-subj", "/CN=localhost",
                ],
                check=True,
                capture_output=True,
            )
            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(cert, key)
            broker = FakeWebSocketBroker()
            await broker.start(ssl=server_ctx)
            client = mqtt.Client(
                "wss://127.0.0.1:%d/mqtt" % broker.port,
                client_id="wss-unit",
                verify_tls=False,
            )
            try:
                await client.connect(timeout_ms=3000)
                await client.publish_async("mesh/state", b"secure?")
                await asyncio.wait_for(broker.received.wait(), 2)
                await client.ping(timeout_ms=2000)
                self.assertEqual(broker.published, [("mesh/state", b"secure?")])
                self.assertEqual(broker.path, "/mqtt")
            finally:
                await client.disconnect()
                await broker.stop()
        finally:
            tmp.cleanup()

    async def test_websocket_ping_timeout_closes_client(self):
        broker = FakeWebSocketBroker()
        broker.ignore_ping = True
        await broker.start()
        client = mqtt.Client("ws://127.0.0.1:%d/mqtt" % broker.port, client_id="ws-stall")
        try:
            await client.connect(timeout_ms=2000)
            with self.assertRaises(OSError):
                await client.ping(timeout_ms=100)
            self.assertFalse(client.connected)
        finally:
            await client.disconnect()
            await broker.stop()

    async def test_publish_subscribe_and_receive(self):
        broker = FakeBroker()
        await broker.start()
        client = mqtt.Client(
            "mqtt://127.0.0.1:%d" % broker.port,
            client_id="unit-test",
            username="mesh",
            password="secret",
        )
        writers = []
        orig_handle = broker.handle

        async def capture_handle(reader, writer):
            writers.append(writer)
            await orig_handle(reader, writer)

        broker.server.close()
        await broker.server.wait_closed()
        broker.server = await asyncio.start_server(capture_handle, "127.0.0.1", 0)
        broker.port = broker.server.sockets[0].getsockname()[1]
        client.port = broker.port
        try:
            await client.connect()
            self.assertTrue(client.connected)
            connect_body = broker.packets[0][2]
            self.assertIn(b"MQTT", connect_body)
            self.assertIn(b"unit-test", connect_body)
            self.assertIn(b"mesh", connect_body)
            self.assertIn(b"secret", connect_body)

            granted = await client.subscribe("mesh/outbox")
            self.assertEqual(granted, 0)
            self.assertIn(b"mesh/outbox", broker.subacks[0])

            # Broker -> client PUBLISH
            await broker.send_publish(writers[0], "mesh/outbox", b'{"x": 1}')
            msg = await client.next_message(timeout_ms=1000)
            self.assertIsNotNone(msg)
            self.assertEqual(msg.topic, "mesh/outbox")
            self.assertEqual(json.loads(msg.payload), {"x": 1})

            # Client -> broker PUBLISH
            await client.publish_async("mesh/state", b"online", retain=True)
            await asyncio.wait_for(broker.received.wait(), 2)
            self.assertEqual(broker.published, [("mesh/state", b"online")])

            # Timeout path returns None when no message arrives.
            self.assertIsNone(await client.next_message(timeout_ms=50))
        finally:
            await client.disconnect()
            await broker.stop()


if __name__ == "__main__":
    unittest.main()
