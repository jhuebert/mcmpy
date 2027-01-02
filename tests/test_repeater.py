import asyncio
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import auth  # noqa: E402
from mcmpy import http  # noqa: E402
from _helpers import load_module  # noqa: E402

REPEATER_DIR = os.path.join(ROOT, "apps", "repeater")


class RepeaterAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-repeater-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mod = load_module(os.path.join(REPEATER_DIR, "main.py"), "repeater_app_main")
        mesh.reset()
        self.mgr = self.new_manager()

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        return self.mod.make_repeater(
            state_path=os.path.join(self.tmp, "config", "apps", "repeater", "state.json"),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=REPEATER_DIR,
        )

    def reload_manager(self):
        mesh.reset()
        self.mgr = self.new_manager()
        return self.mgr

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers)

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.dispatch(method, path, doc, headers)
        status, ctype, payload = result[0], result[1], result[2]
        self.assertEqual(status, expect, payload)
        self.assertEqual(ctype, "application/json")
        return json.loads(payload)

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, payload = result[0], result[1], result[2]
        resp_headers = result[3] if len(result) > 3 else {}
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        if resp_headers.get("Content-Encoding") == "gzip" and payload:
            payload = gzip.decompress(payload)
        return status, ctype, payload, resp_headers

    def state(self):
        return self.json_call("GET", "/api/state")

    def login(self, password="repeater-secret"):
        result = self.dispatch("POST", "/api/session", {"password": password})
        self.assertEqual(result[0], 200, result[2])
        self.assertIn("Set-Cookie", result[3])
        token = json.loads(result[2])["token"]
        return {"cookie": "mcmpy_session=" + token}

    def test_assets_initial_state_and_shared_auth(self):
        status, ctype, html, headers = self.static("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertIn(b"<title>mcmpy Repeater", html)
        self.assertIn(b'id="mcTopbar"', html)
        self.assertIn(b'id="mcNav"', html)
        self.assertIn(b'href="/mcmpy-ui.css"', html)
        self.assertIn(b'src="/mcmpy-ui.js"', html)
        self.assertIn(b'href="/style.css"', html)
        self.assertIn(b'src="/app.js"', html)
        self.assertNotIn(b'data-nav="messages"', html)
        self.assertNotIn(b'data-nav="traffic" hidden', html)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")

        status, ctype, css, _headers = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        status, ctype, js, _headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"McmpyUI",
            b"/api/filters",
            b"McmpyUI.authFlow",
            b'credentials: "same-origin"',
            b"filters",
        ):
            self.assertIn(marker, js)
        self.assertNotIn(b"/api/radio", js)
        self.assertNotIn(b"X-Mcmpy-Session", js)
        self.assertNotIn(b"sessionStorage", js)
        self.assertNotIn(b"X-Mcmpy-Password", js)
        self.assertNotIn(b"Access and sign-in", js)
        self.assertNotIn(b"Power and manager", js)
        self.assertNotIn(b"#/configure/security", html)
        self.assertNotIn(b"#/configure/power", html)
        self.assertNotIn(b"#/configure/backup", html)
        self.assertNotIn(b"/api/backup", js)
        self.assertNotIn(b"download-backup", js)
        self.assertNotIn(b"backupFile", js)

        shared_status, shared_ctype, shared, shared_headers = self.static("/mcmpy-ui.css")
        self.assertEqual((shared_status, shared_ctype), (200, "text/css"))
        self.assertEqual(shared_headers.get("Content-Encoding"), "gzip")
        shared_js = self.static("/mcmpy-ui.js")
        self.assertEqual(shared_js[0], 200)
        shared_body = gzip.decompress(shared_js[2]) if shared_js[2][:2] == b"\x1f\x8b" else shared_js[2]
        self.assertIn(b"McmpyUI", shared_body)
        self.assertIn(b"/api/manager", shared_body)

        doc = self.state()
        self.assertEqual(doc["app"]["id"], "repeater")
        self.assertEqual(doc["device"]["port"], 8000)
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater"])
        self.assertTrue(doc["nodes"][0]["live"])
        self.assertTrue(doc["device"]["needs_setup"])
        self.assertFalse(doc["device"]["reboot_required"])
        self.assertNotIn("radio", doc)
        self.assertTrue(doc["features"]["sse"])
        compact = self.json_call("GET", "/api/state?compact=1")
        self.assertTrue(compact["compact"])
        self.assertNotIn("contacts", compact["nodes"][0])

        auth.set_password("repeater-secret")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/events")[0], 401)
        status, _ctype, payload = self.dispatch("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["expires_in_s"], 43200)
        self.assertIn("Incorrect password", json.loads(self.dispatch("POST", "/api/session", {"password": "bad"})[2])["error"])
        headers = self.login()
        doc = self.json_call("GET", "/api/state", headers=headers)
        self.assertTrue(doc["device"]["webui_auth"])
        auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    def test_repeater_radio_policies_network_and_setup(self):
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/repeater",
            {
                "name": "Hilltop",
                "latitude": 47.6,
                "longitude": -122.3,
                "owner_info": "test repeater",
                "advert_interval_s": 60,
                "repeat": True,
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.mgr.repeater.name(), "Hilltop")
        self.assertEqual(self.mgr.repeater.advert_interval(), 60)

        # Radio settings are owned by manager mode, not the app API.
        self.json_call("POST", "/api/radio", {"sf": 7}, expect=404)
        self.assertEqual(mesh.radio.config().sf.get(), 8)

        # Regions, contacts, neighbours, ACL, trace and command routes.
        self.json_call("POST", "/api/nodes/repeater/regions", {"action": "add", "name": "#ridge"})
        peer_pub = "11" * 32
        self.json_call("POST", "/api/nodes/repeater/contacts", {"action": "add", "name": "Peer", "pubkey": peer_pub, "type": 2})
        fake_pub = bytes(range(32))
        self.mgr.repeater.runtime.neighbors[fake_pub] = {
            "pubkey": fake_pub,
            "advert_timestamp": 100,
            "heard_timestamp": 200,
            "snr_q4": -20,
        }
        doc = self.state()
        rep = doc["nodes"][0]
        self.assertIn("#ridge", [r["name"] for r in rep["regions"]])
        self.assertIn(peer_pub.upper(), [c["pubkey"] for c in rep["contacts"]])
        self.assertEqual(
            [n for n in rep["neighbors"] if n["pubkey"] == fake_pub.hex().upper()][0]["snr"],
            -5.0,
        )
        self.json_call("POST", "/api/nodes/repeater/neighbors/remove", {"pubkey": fake_pub.hex()})
        self.assertEqual(self.mgr.repeater.neighbors(), [])
        out = self.json_call("POST", "/api/nodes/repeater/command", {"line": "help"})
        self.assertIn("commands:", out["output"])
        trace = self.json_call("POST", "/api/nodes/repeater/trace", {"hops": [peer_pub[:2]], "hash_size": 1})
        self.assertIn("tag", trace)
        self.json_call("POST", "/api/nodes/repeater/advert", {"mode": "zero"})

        # Filters compile and persist; invalid/stale revisions are rejected.
        doc_filter = {
            "relay": {
                "enabled": True,
                "default": "forward",
                "mode": "enforce",
                "rules": [{
                    "id": "drop-raw",
                    "enabled": True,
                    "when": {"field": "packet.payload_type", "operator": "is", "value": "raw_custom"},
                    "then": {"kind": "drop", "reason": "repeater test"},
                }],
            },
            "responders": [],
            "settings": {"advert_limiter": {"enabled": False}},
        }
        saved = self.json_call("POST", "/api/filters/nodes/repeater", {"revision": 0, "document": doc_filter})
        self.assertEqual(saved["revision"], 1)
        bad = dict(doc_filter)
        bad["relay"] = {"rules": [{"id": "bad", "when": {"field": "advert.verified", "operator": "is", "value": True}, "then": {"kind": "drop"}}]}
        self.json_call("POST", "/api/filters/nodes/repeater", {"revision": 1, "document": bad}, expect=400)
        updated = self.json_call("POST", "/api/filters/nodes/repeater", {"revision": 1, "document": doc_filter})
        self.assertEqual(updated["revision"], 2)
        self.json_call("POST", "/api/filters/nodes/repeater", {"revision": 1, "document": doc_filter}, expect=400)
        self.reload_manager()
        snap = json.loads(self.dispatch("GET", "/api/filters")[2])
        self.assertEqual(snap["nodes"][0]["revision"], 1)
        self.assertEqual(snap["nodes"][0]["document"]["relay"]["rules"][0]["id"], "drop-raw")
        self.json_call("DELETE", "/api/filters/nodes/repeater")
        self.assertEqual(json.loads(self.dispatch("GET", "/api/filters")[2])["nodes"][0]["document"]["relay"]["rules"], [])

        # Setup sets identity without requiring a reboot to enable.
        self.json_call("POST", "/api/setup", {"repeater": {"name": "Fresh Hill"}})
        self.assertEqual(self.mgr.repeater.name(), "Fresh Hill")
        self.assertFalse(self.state()["device"]["needs_setup"])

    def test_repeater_password_limits(self):
        self.json_call("POST", "/api/repeater", {"admin_password": "x" * 16}, expect=400)
        self.json_call("POST", "/api/repeater", {"admin_password": "é" * 8}, expect=400)
        self.assertFalse(self.mgr.repeater.check_admin_password("x" * 16))
        changed = self.json_call(
            "POST", "/api/repeater", {"admin_password": "x" * 15}
        )
        self.assertTrue(changed["ok"])
        self.assertTrue(self.mgr.repeater.check_admin_password("x" * 15))
        self.json_call("POST", "/api/repeater", {"guest_password": "é" * 8}, expect=400)
        self.json_call("POST", "/api/repeater", {"read_only_password": "é" * 8}, expect=400)

    def test_validation_reboot_and_http(self):
        # WiFi is device-global; there are no provisioning endpoints in this app.
        cfg = mesh.net.config()
        cfg.sta_ssid.set("TestNet")
        cfg.sta_password.set("secret123")
        cfg.save()
        self.assertEqual(self.dispatch("POST", "/api/wifi", {"ssid": "Other"})[0], 404)
        self.assertNotIn(b"secret123", self.dispatch("GET", "/api/state")[2])
        self.json_call("GET", "/api/backup", expect=404)
        self.json_call("POST", "/api/backup/import", {}, expect=404)
        self.json_call("POST", "/api/repeater", {"latitude": 999.0}, expect=400)
        self.json_call("POST", "/api/messages/send", {"text": "no"}, expect=404)
        self.json_call("POST", "/api/security", {"webui_password": "x"}, expect=400)
        self.json_call("POST", "/api/companions", {"name": "nope"}, expect=404)

        # Gzip packaged assets and offline markers.
        asset_dir = os.path.join(self.tmp, "packaged")
        os.makedirs(asset_dir)
        shutil.copy(os.path.join(REPEATER_DIR, "app.json"), asset_dir)
        for name in ("index.html", "style.css", "app.js"):
            with open(os.path.join(REPEATER_DIR, name), "rb") as f:
                raw = f.read()
            with open(os.path.join(asset_dir, name + ".gz"), "wb") as f:
                f.write(gzip.compress(raw, mtime=0))
        self.mgr._static = http.StaticFiles(asset_dir)
        status, ctype, payload, headers = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn(b".packet-row", payload)
        shared = self.mgr.dispatch("GET", "/mcmpy-ui.css")[2]
        shared = gzip.decompress(shared) if shared[:2] == b"\x1f\x8b" else shared
        self.assertIn(b".mc-login-screen", shared)
        self.assertEqual(self.static("/")[0], 200)

        self.json_call("POST", "/api/reboot")
        self.assertTrue(self.mgr.pending_reboot)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.json_call("POST", "/api/manager")
        self.assertTrue(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1, 1])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "manager", "manager.flag")))

    def test_http_server_and_sse(self):
        mgr = self.mgr
        auth.set_password("http-secret")
        headers = self.login("http-secret")

        async def run():
            server = await asyncio.start_server(
                lambda r, w: self.mod.handle_client(mgr, r, w), "127.0.0.1", 0
            )
            port = server.sockets[0].getsockname()[1]

            async def request(raw):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(raw)
                await writer.drain()
                data = await reader.read()
                writer.close()
                return data

            try:
                data = await request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertIn(b'<script src="/app.js"></script>', data)
                self.assertIn(b"401 Unauthorized", await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n"))
                cookie = headers["cookie"]
                authed = ("GET /api/state HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n").encode()
                data = await request(authed)
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"webui_auth": true', data)

                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                mgr._emit_event("packet", {"seq": 999, "direction": "rx"})
                req = ("GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n").encode()
                writer.write(req)
                await writer.drain()
                first = await asyncio.wait_for(reader.readline(), 3)
                self.assertIn(b"200 OK", first)
                while True:
                    hline = await asyncio.wait_for(reader.readline(), 3)
                    if hline in (b"\r\n", b"\n", b""):
                        break
                saw = False
                for _ in range(12):
                    line = await asyncio.wait_for(reader.readline(), 3)
                    if line.startswith(b"event: packet"):
                        saw = True
                        break
                self.assertTrue(saw)
                writer.close()
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
