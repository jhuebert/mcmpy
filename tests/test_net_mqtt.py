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
            ip = await net.connect_wifi("test-ssid", "pw", hostname="mcmpy-test", timeout_ms=1000)
            self.assertEqual(ip, "192.0.2.10")
            self.assertEqual(hostnames, ["mcmpy-test"])
        finally:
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
        try:
            old_base = clock.now_seconds
            epoch = await net.sync_time("127.0.0.1", port=state["port"], timeout_s=1.0)
            self.assertEqual(epoch, 1700000000)
            self.assertGreaterEqual(clock.now_seconds(), 1700000000)
        finally:
            stop.set()
            t.join(2)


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
