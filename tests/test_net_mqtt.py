import asyncio
import json
import socket
import sys
import threading
import types
import unittest

import mcmpy as mesh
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
            ip = await net.connect_wifi(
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
                net.stop_sta()
                net.stop_ap()
        finally:
            net._sta_iface = None
            net._ap_iface = None
            net._configured = None
            net._auto_registered = False
            net._ntp_task = None
            if old is None:
                sys.modules.pop("network", None)
            else:
                sys.modules["network"] = old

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


class MqttTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_url_and_remaining_length(self):
        self.assertEqual(mqtt.parse_url("mqtt://host"), ("host", 1883, False))
        self.assertEqual(mqtt.parse_url("mqtts://host:8883"), ("host", 8883, True))
        self.assertEqual(mqtt.parse_url("host:1884"), ("host", 1884, False))
        self.assertEqual(mqtt.parse_url("[::1]:1883"), ("::1", 1883, False))
        with self.assertRaises(ValueError):
            mqtt.parse_url("http://host")
        self.assertEqual(mqtt._remaining_length(0), b"\x00")
        self.assertEqual(mqtt._remaining_length(127), b"\x7f")
        self.assertEqual(mqtt._remaining_length(128), b"\x80\x01")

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
