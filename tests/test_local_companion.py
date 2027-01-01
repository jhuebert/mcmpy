import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps  # noqa: E402
from mcmpy import _config  # noqa: E402
from mcmpy import auth  # noqa: E402
from mcmpy import http  # noqa: E402

from _helpers import load_module  # noqa: E402

APP_DIR = os.path.join(ROOT, "apps", "companion_client")


def hexkey(node):
    return "".join("%02x" % byte for byte in node.runtime.pubkey)


def start_payload():
    return bytes((1, 3, 0, 0, 0, 0, 0, 0))


class LocalCompanionSDKTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock._set_now_ms(0)
        self._old_root = _config._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-local-companion-")
        _config._CONFIG_ROOT = self.tmp
        self.chat = mesh.Companion(
            "chatlocal",
            port=51201,
            admin=False,
            read_only=True,
            allow_secrets=False,
        )
        self.ble = mesh.Companion("blelocal", ble=True)
        self.hidden = mesh.Companion("hiddenlocal")

    def tearDown(self):
        try:
            mesh.get_device().stop()
        except Exception:
            pass
        mesh.reset()
        mesh.clock._set_now_ms(None)
        _config._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def test_lists_only_externally_exposed_companions(self):
        listed = mesh.local_companions()
        keys = [entry["pubkey"] for entry in listed]
        self.assertIn(hexkey(self.chat), keys)
        self.assertIn(hexkey(self.ble), keys)
        self.assertNotIn(hexkey(self.hidden), keys)
        chat = next(e for e in listed if e["pubkey"] == hexkey(self.chat))
        self.assertEqual(chat["port"], 51201)
        self.assertFalse(chat["ble"])
        self.assertTrue(chat["read_only"])
        self.assertFalse(chat["allow_secrets"])
        self.assertFalse(chat["allow_cli"])
        ble = next(e for e in listed if e["pubkey"] == hexkey(self.ble))
        self.assertIsNone(ble["port"])
        self.assertTrue(ble["ble"])
        self.assertEqual(ble["ble_name"], "MeshCore-blelocal")
        self.ble.name("renamedble")
        renamed = next(
            e for e in mesh.local_companions() if e["pubkey"] == hexkey(self.ble)
        )
        self.assertEqual(renamed["name"], "renamedble")
        self.assertEqual(renamed["ble_name"], "MeshCore-renamedble")

    async def test_local_attachment_uses_endpoint_acl_and_framing(self):
        client = await mesh.open_local_companion(hexkey(self.chat))
        try:
            client.send(start_payload())
            frame = await asyncio.wait_for(client.read_frame(), timeout=2)
            self.assertEqual(frame[0], 5)  # SELF_INFO
            self.assertEqual(frame[4:36], self.chat.runtime.pubkey)

            client.send(bytes((8,)) + b"blocked")
            frame = await asyncio.wait_for(client.read_frame(), timeout=2)
            self.assertEqual(frame, b"\x01\x01")

            client.send(bytes((31, 0)))
            frame = await asyncio.wait_for(client.read_frame(), timeout=2)
            self.assertEqual(frame[0], 18)
            self.assertEqual(frame[34:50], b"\x00" * 16)
        finally:
            client.close()
        for _ in range(100):
            if not self.chat.runtime.has_companion():
                break
            await asyncio.sleep(0.01)
        self.assertFalse(self.chat.runtime.has_companion())

    async def test_new_local_client_replaces_previous_one(self):
        first = await mesh.open_local_companion(hexkey(self.chat))
        first_read = asyncio.create_task(first.read_frame())
        second = await mesh.open_local_companion(hexkey(self.chat))
        try:
            ended = await asyncio.wait_for(first_read, timeout=2)
            self.assertIsNone(ended)
            second.send(start_payload())
            frame = await asyncio.wait_for(second.read_frame(), timeout=2)
            self.assertEqual(frame[0], 5)
        finally:
            if not first_read.done():
                first_read.cancel()
            second.close()

    async def test_headless_companion_cannot_attach(self):
        with self.assertRaises(ValueError):
            await mesh.open_local_companion(hexkey(self.hidden))


class CompanionClientAppTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mod = load_module(
            os.path.join(APP_DIR, "main.py"), "companion_client_app_main"
        )
        mesh.reset()
        mesh.clock._set_now_ms(0)
        self._old_root = _config._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-companion-client-")
        _config._CONFIG_ROOT = self.tmp
        self.node = mesh.Companion("clienttarget", port=51202, admin=True)
        self.mgr = self.mod.make_companion_client(asset_dir=APP_DIR)

    def tearDown(self):
        self.mgr.close_all()
        try:
            mesh.get_device().stop()
        except Exception:
            pass
        mesh.reset()
        mesh.clock._set_now_ms(None)
        _config._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, body = result[0], result[1], result[2]
        headers = result[3] if len(result) > 3 else {}
        if isinstance(body, http.FileBody):
            body = body.read()
        if headers.get("Content-Encoding") == "gzip" and body:
            import gzip

            body = gzip.decompress(body)
        return status, ctype, body, headers

    async def http_call(self, port, method, path, doc=None):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        body = b"" if doc is None else json.dumps(doc).encode()
        headers = {"Host": "x", "Content-Length": str(len(body))}
        if doc is not None:
            headers["Content-Type"] = "application/json"
        head = "".join("%s: %s\r\n" % item for item in headers.items())
        writer.write(
            ("%s %s HTTP/1.1\r\n%s\r\n" % (method, path, head)).encode() + body
        )
        await writer.drain()
        raw = await reader.read()
        writer.close()
        head_raw, _, payload = raw.partition(b"\r\n\r\n")
        status = int(head_raw.split(b" ", 2)[1])
        return status, payload

    async def open_stream(self, port, token, since=0):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            (
                "GET /api/bridge/%s/events?since=%d HTTP/1.1\r\n"
                "Host: x\r\nAccept: text/event-stream\r\n\r\n" % (token, since)
            ).encode()
        )
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2)
        status = int(head.split(b" ", 2)[1])
        return reader, writer, status

    async def read_sse(self, reader):
        block = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2)
        event = ""
        data = {}
        for line in block.decode().splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        return event, data

    def test_assets_and_scope_markers(self):
        status, ctype, html, headers = self.static("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertIn(b"mcmpy Companion Client", html)
        self.assertIn(b"/mcmpy-ui.css", html)
        self.assertIn(b"/mcmpy-ui.js", html)
        self.assertIn(b'id="mcTopbar"', html)
        self.assertIn(b'id="mcNav"', html)
        self.assertIn(b"/client.js", html)
        self.assertIn(b"/app.js", html)
        self.assertNotIn(b"/fonts/", html)
        self.assertNotIn(b'id="boot"', html)
        self.assertNotIn(b'id="loginForm"', html)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        self.assertEqual(self.static("/", {"if-none-match": headers["ETag"]})[0], 304)

        status, ctype, css, _ = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertNotIn(b"@font-face", css)
        self.assertNotIn(b"http://", css)
        self.assertNotIn(b"https://", css)

        status, ctype, client, _ = self.static("/client.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (b"CompanionProtocol", b"SYNC_NEXT_MESSAGE", b"parseContact", b"RUN_CLI_COMMAND"):
            self.assertIn(marker, client)

        status, _ctype, js, _ = self.static("/app.js")
        self.assertEqual(status, 200)
        for marker in (
            b"McmpyUI.authFlow(",
            b"McmpyUI.topbar(",
            b"McmpyUI.nav(",
            b"McmpyUI.dialog(",
            b"McmpyUI.confirm(",
            b"McmpyUI.request(",
            b"/api/bridge",
            b"Companion session",
            b"Room servers are not supported",
            b"openstreetmap.org/export/embed.html",
        ):
            self.assertIn(marker, js)
        for forbidden in (b"localStorage", b"sessionStorage", b"indexedDB", b"window.confirm"):
            self.assertNotIn(forbidden, js)
        self.assertNotIn(b"room-login", js)
        self.assertNotIn(b'<option value="3">', js)

        shared = self.static("/mcmpy-ui.js")
        self.assertEqual(shared[0], 200)
        self.assertIn(b"McmpyUI", shared[2])
        self.assertEqual(self.static("/mcmpy-icons.svg")[0], 200)

        manifest = _apps.validate_manifest(_apps.load_manifest(APP_DIR), "companion_client")
        self.assertEqual(manifest["port"], 8700)
        self.assertEqual(manifest["api_version"], 2)
        listed = set(item["path"] for item in manifest["files"])
        for name in ("__init__.py", "main.py", "index.html", "style.css", "client.js", "app.js", "favicon.svg"):
            self.assertIn(name, listed)
        self.assertFalse(any(name.startswith("fonts/") for name in listed))

    def test_state_and_bridge_pending(self):
        status, _ctype, body = self.dispatch("GET", "/api/state")[:3]
        self.assertEqual(status, 200)
        doc = json.loads(body)
        self.assertEqual(doc["app"]["id"], "companion_client")
        self.assertEqual(doc["app"]["port"], 8700)
        self.assertFalse(doc["webui_auth"])
        self.assertTrue(doc["manager_managed_auth"])
        self.assertEqual(len(doc["companions"]), 1)
        self.assertEqual(doc["companions"][0]["name"], "clienttarget")

        result = self.dispatch("POST", "/api/bridge", {"pubkey": hexkey(self.node)})
        self.assertEqual(result[0], 200, result[2])
        created = json.loads(result[2])
        token = created["token"]
        self.assertTrue(token)
        result = self.dispatch(
            "POST", "/api/bridge/%s/send" % token, {"frames": ["AQ=="]}
        )
        self.assertEqual(result[0], 409)
        result = self.dispatch("DELETE", "/api/bridge/%s" % token)
        self.assertEqual(result[0], 200)
        self.assertEqual(self.dispatch("POST", "/api/bridge", {"pubkey": "00"})[0], 404)

    def test_shared_password(self):
        auth.set_password("client-secret")
        result = self.dispatch("GET", "/api/state")
        self.assertEqual(result[0], 401)
        result = self.dispatch("POST", "/api/session", {"password": "client-secret"})
        self.assertEqual(result[0], 200, result[2])
        cookie = "mcmpy_session=" + json.loads(result[2])["token"]
        result = self.dispatch("GET", "/api/state", headers={"cookie": cookie})
        self.assertEqual(result[0], 200)
        doc = json.loads(result[2])
        self.assertTrue(doc["webui_auth"])
        self.assertTrue(doc["manager_managed_auth"])
        self.assertEqual(
            self.dispatch("POST", "/api/security", {"password": "x"}, headers={"cookie": cookie})[0],
            400,
        )

    def test_bridge_buffer_overflow_closes_visibly(self):
        bridge = self.mgr.create_bridge(hexkey(self.node))
        for index in range(self.mod.BRIDGE_BUFFER):
            self.assertTrue(bridge.add_frame(bytes((0x20, index % 255))))
        self.assertFalse(bridge.closed)
        self.assertFalse(bridge.add_frame(b"\x20\x00"))
        self.assertTrue(bridge.closed)
        self.assertEqual(bridge.reason, "Client buffer overflow")

    async def test_return_to_manager_reboots_after_response(self):
        resets = []
        self.mgr.reset_fn = lambda: resets.append(1)
        server = await asyncio.start_server(
            lambda r, w: self.mod.handle_client(self.mgr, r, w),
            "127.0.0.1",
            0,
        )
        port = server.sockets[0].getsockname()[1]
        try:
            status, body = await self.http_call(port, "POST", "/api/manager", {})
            self.assertEqual(status, 200, body)
            for _ in range(100):
                if resets:
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(resets)
        finally:
            server.close()
            await server.wait_closed()

    async def test_bridge_roundtrip_over_http(self):
        server = await http.start_server(
            self.mgr.dispatch,
            "127.0.0.1",
            0,
            max_body=self.mod.MAX_BODY,
            stream=self.mgr.stream_request,
        )
        port = server.sockets[0].getsockname()[1]
        reader = writer = None
        try:
            status, body = await self.http_call(
                port, "POST", "/api/bridge", {"pubkey": hexkey(self.node)}
            )
            self.assertEqual(status, 200, body)
            token = json.loads(body)["token"]
            reader, writer, status = await self.open_stream(port, token)
            self.assertEqual(status, 200)
            event, info = await self.read_sse(reader)
            self.assertEqual(event, "ready")
            self.assertTrue(info["opened"])

            payload = start_payload()
            status, body = await self.http_call(
                port,
                "POST",
                "/api/bridge/%s/send" % token,
                {"frames": [base64.b64encode(payload).decode()]},
            )
            self.assertEqual(status, 200, body)
            event, info = await self.read_sse(reader)
            self.assertEqual(event, "frame")
            frame = base64.b64decode(info["data"])
            self.assertEqual(frame[0], 5)
            self.assertIn("clienttarget", frame.decode("utf-8", "ignore"))

            status, body = await self.http_call(
                port, "DELETE", "/api/bridge/%s" % token
            )
            self.assertEqual(status, 200, body)
            event, info = await self.read_sse(reader)
            self.assertEqual(event, "closed")
            self.assertTrue(info["reason"])
        finally:
            if writer is not None:
                writer.close()
            server.close()
            await server.wait_closed()
            await asyncio.sleep(0.05)
        for _ in range(100):
            if not self.node.runtime.has_companion():
                break
            await asyncio.sleep(0.01)
        self.assertFalse(self.node.runtime.has_companion())


if __name__ == "__main__":
    unittest.main()