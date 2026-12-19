import asyncio
import json
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402
from mcmpy.companion import CompanionSession, MemoryTransport, start_tcp_server  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name="companion"):
    return mesh.Runtime(name=name, lib_path=LIB)


class CompanionSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rt = make_rt("companion-node")
        self.rt.add_channel("home", psk=b"secret")
        self.rt.add_contact(b"\x03" * 32, "dave", 1, 0)
        with self.rt:
            self.cfg = mesh.Config(
                "demo", topic=mesh.Str("meshcore/demo"), interval=mesh.Int(30, min=1)
            )
        self.rt.start(0)

        @self.rt.command("secret", admin=True)
        def secret(args):
            return "ok"

        server_t, self.client = MemoryTransport.pair()
        self.session = CompanionSession(self.rt, server_t, admin=True)
        self.task = asyncio.create_task(self.session.run())
        self.next_id = 1
        self.events = []

    async def asyncTearDown(self):
        self.client.close()
        try:
            await asyncio.wait_for(self.task, timeout=1)
        except Exception:
            self.task.cancel()

    async def request(self, cmd, args=None):
        req_id = self.next_id
        self.next_id += 1
        req = {"id": req_id, "cmd": cmd}
        if args is not None:
            req["args"] = args
        await self.client.write_line(json.dumps(req).encode())
        while True:
            line = await asyncio.wait_for(self.client.read_line(), timeout=1)
            self.assertIsNotNone(line)
            msg = json.loads(line.decode())
            if "event" in msg:
                self.events.append(msg)
                continue
            self.assertEqual(msg.get("id"), req_id)
            return msg

    async def next_event(self):
        if not self.events:
            line = await asyncio.wait_for(self.client.read_line(), timeout=1)
            self.assertIsNotNone(line)
            self.events.append(json.loads(line.decode()))
        return self.events.pop(0)

    async def test_basic_requests(self):
        hello = await self.request("hello")
        self.assertTrue(hello["ok"])
        self.assertEqual(hello["result"]["name"], "companion-node")
        self.assertEqual(hello["result"]["pubkey"], self.rt.pubkey.hex())
        self.assertTrue(hello["result"]["admin"])
        self.assertIn("secret", hello["result"]["commands"])

        self.assertEqual((await self.request("ping"))["result"], {"pong": True})
        stats = await self.request("stats")
        self.assertIn("rx_total", stats["result"])

        schema = await self.request("config.schema")
        apps = {a["app"]: a for a in schema["result"]}
        self.assertIn("demo", apps)
        fields = {f["key"]: f for f in apps["demo"]["fields"]}
        self.assertEqual(fields["topic"]["value"], "meshcore/demo")

        self.assertEqual((await self.request("config.get", {"app": "demo", "key": "topic"}))["result"], "meshcore/demo")
        self.assertEqual(
            (await self.request("config.set", {"app": "demo", "key": "topic", "value": "home/mesh"}))["result"],
            "home/mesh",
        )
        self.assertEqual(self.rt.kv_get("demo.topic"), b"home/mesh")

        self.assertEqual((await self.request("command", {"line": "get demo.topic"}))["result"], "home/mesh")
        self.assertEqual((await self.request("command", {"line": "secret"}))["result"], "ok")

    async def test_contacts_channels(self):
        contacts = await self.request("contacts.list")
        self.assertEqual(contacts["result"][0]["name"], "dave")
        added = await self.request(
            "contacts.add", {"pubkey": "04" * 32, "name": "erin", "type": 2, "flags": 0}
        )
        self.assertEqual(added["result"], 1)
        self.assertEqual(len((await self.request("contacts.list"))["result"]), 2)
        removed = await self.request("contacts.remove", {"prefix": "0404"})
        self.assertTrue(removed["result"])

        channels = await self.request("channels.list")
        self.assertEqual(channels["result"], [{"name": "home", "hash": 0x2B}])
        added = await self.request("channels.add", {"name": "test", "psk": "010203"})
        self.assertEqual(added["result"]["name"], "test")
        self.assertEqual(len((await self.request("channels.list"))["result"]), 2)
        self.assertTrue((await self.request("channels.remove", {"name": "test"}))["result"])

    async def test_events_send_and_reply(self):
        sub = await self.request("subscribe", {"events": ["rx", "tx"]})
        self.assertEqual(sub["result"], ["rx", "tx"])

        sent = await self.request("send", {"payload": "aabb", "type": mesh.RAW_CUSTOM})
        self.assertEqual(sent["result"], 0)
        self.rt.step(0)
        ev = await self.next_event()
        self.assertEqual(ev["event"], "packet")
        self.assertEqual(ev["kind"], "tx")
        self.assertEqual(ev["data"]["payload"], "aabb")

        # Inject an RX frame and receive the event.
        raw = build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"hello")
        self.rt.backend.inject_rx(raw, -20, -55, 10)
        self.rt.step(10)
        ev = await self.next_event()
        self.assertEqual(ev["kind"], "rx")
        self.assertEqual(ev["data"]["payload"], "hello".encode().hex())
        self.assertEqual(ev["data"]["snr"], -5.0)
        self.assertEqual(ev["data"]["rssi"], -55)

        # reply to a direct packet
        direct = build_packet(mesh.DIRECT, mesh.RAW_CUSTOM, b"ping", path=b"\x01\x02")
        reply = await self.request("reply", {"packet": direct.hex(), "payload": "706f6e67"})
        self.assertEqual(reply["result"], 0)
        self.rt.step(10)
        # tx events may include the forwarded hello and the reply; drain until reply payload
        for _ in range(5):
            ev = await self.next_event()
            if ev["kind"] == "tx" and ev["data"]["payload"] == b"pong".hex():
                break
        else:
            self.fail("reply TX event not received")

    async def test_snapshot_and_admin_errors(self):
        snap = await self.request("snapshot")
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["result"].startswith(b"MCMP".hex()))
        restored = await self.request("restore", {"data": snap["result"]})
        self.assertTrue(restored["result"])

        # Non-admin session must not run admin commands or snapshot.
        server_t, client_t = MemoryTransport.pair()
        session = CompanionSession(self.rt, server_t, admin=False)
        task = asyncio.create_task(session.run())

        async def req(cmd, args=None):
            payload = {"id": 99, "cmd": cmd}
            if args is not None:
                payload["args"] = args
            await client_t.write_line(json.dumps(payload).encode())
            line = await asyncio.wait_for(client_t.read_line(), timeout=1)
            return json.loads(line.decode())

        try:
            self.assertFalse((await req("hello"))["result"]["admin"])
            self.assertEqual((await req("command", {"line": "secret"}))["result"], "error: admin required")
            denied = await req("snapshot")
            self.assertFalse(denied["ok"])
            self.assertIn("admin", denied["error"])
        finally:
            client_t.close()
            try:
                await asyncio.wait_for(task, timeout=1)
            except Exception:
                task.cancel()

    async def test_invalid_requests(self):
        await self.client.write_line(b"not json")
        line = await asyncio.wait_for(self.client.read_line(), timeout=1)
        msg = json.loads(line.decode())
        self.assertFalse(msg["ok"])
        msg = await self.request("nope")
        self.assertFalse(msg["ok"])
        self.assertIn("unknown command", msg["error"])


class CompanionTcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_loopback(self):
        rt = make_rt("tcp-node")
        rt.add_channel("home", psk=b"secret")
        rt.start(0)
        server = await start_tcp_server(rt, "127.0.0.1", 0, admin=False)
        port = server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(json.dumps({"id": 1, "cmd": "hello"}).encode() + b"\n")
            await writer.drain()
            msg = json.loads((await asyncio.wait_for(reader.readline(), timeout=2)).decode())
            self.assertTrue(msg["ok"])
            self.assertEqual(msg["result"]["name"], "tcp-node")
            self.assertFalse(msg["result"]["admin"])

            writer.write(
                json.dumps({"id": 2, "cmd": "channels.list"}).encode() + b"\n"
            )
            await writer.drain()
            msg = json.loads((await asyncio.wait_for(reader.readline(), timeout=2)).decode())
            self.assertEqual(msg["result"], [{"name": "home", "hash": 0x2B}])

            # subscribe and inject RX
            writer.write(
                json.dumps({"id": 3, "cmd": "subscribe", "args": {"events": ["rx"]}}).encode() + b"\n"
            )
            await writer.drain()
            msg = json.loads((await asyncio.wait_for(reader.readline(), timeout=2)).decode())
            self.assertEqual(msg["result"], ["rx"])

            rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"tcp"), 0, -60, 0)
            rt.step(0)
            event = json.loads((await asyncio.wait_for(reader.readline(), timeout=2)).decode())
            self.assertEqual(event["event"], "packet")
            self.assertEqual(event["kind"], "rx")
            self.assertEqual(event["data"]["payload"], b"tcp".hex())
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
