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

COMPANIONS_DIR = os.path.join(ROOT, "apps", "companions")


class CompanionsAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-companions-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mod = load_module(os.path.join(COMPANIONS_DIR, "main.py"), "companions_app_main")
        mesh.reset()
        self.mgr = self.new_manager()

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        return self.mod.make_companions(
            state_path=os.path.join(self.tmp, "config", "apps", "companions", "state.json"),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=COMPANIONS_DIR,
        )

    def boot_state(self, companions, ble_id=None, setup_done=False):
        path = os.path.join(self.tmp, "config", "apps", "companions", "state.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        state = {
            "version": self.mod.STATE_VERSION,
            "next_seq": len(companions) + 1,
            "setup_done": setup_done,
            "companions": list(companions),
            "ble_id": ble_id,
        }
        self.mod._save_state(path, state)
        mesh.reset()
        self.mgr = self.new_manager()
        return self.mgr

    def companion_state(self, cid, name=None, port=None):
        return {
            "id": cid,
            "config_name": "companion" + cid[1:],
            "name": name or ("Companion " + cid[1:]),
            "port": port,
            "admin": True,
            "read_only": False,
            "allow_secrets": True,
        }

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

    def companions(self, doc):
        return [n for n in doc["nodes"] if n["kind"] == "companion"]

    def login(self, password="companions-secret"):
        result = self.dispatch("POST", "/api/session", {"password": password})
        self.assertEqual(result[0], 200, result[2])
        self.assertIn("Set-Cookie", result[3])
        return {"cookie": "mcmpy_session=" + json.loads(result[2])["token"]}

    def test_state_normalizes_zero_port_to_headless(self):
        doc = self.mod._normalize_state({
            "companions": [{"id": "c1", "name": "Zero", "port": 0}],
            "ble_id": "c1",
        })
        self.assertIsNone(doc["companions"][0]["port"])

    def test_assets_initial_state_and_shared_auth(self):
        status, ctype, html, headers = self.static("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertIn(b"<title>mcmpy Companions", html)
        self.assertIn(b"Sign in to continue", html)
        self.assertIn(b"Return to manager", html)
        self.assertIn(b'data-nav="messages"', html)
        self.assertNotIn(b'data-nav="traffic"', html)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")

        status, ctype, js, _headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"mcmpy-companions:v1:",
            b"/api/companions",
            b"/api/messages/send",
            b"/api/session",
            b'credentials: "same-origin"',
            b"port_block",
        ):
            self.assertIn(marker, js)
        self.assertNotIn(b"/api/filters", js)
        self.assertNotIn(b"/api/radio", js)
        self.assertNotIn(b"X-Mcmpy-Session", js)
        self.assertNotIn(b"sessionStorage", js)

        doc = self.state()
        self.assertEqual(doc["app"]["id"], "companions")
        self.assertEqual(doc["device"]["port"], 8100)
        self.assertEqual(doc["nodes"], [])
        self.assertTrue(doc["device"]["needs_setup"])
        self.assertEqual(doc["port_block"], {"min": 8101, "max": 8199, "next_free": 8101})
        self.assertNotIn("radio", doc)
        compact = self.json_call("GET", "/api/state?compact=1")
        self.assertTrue(compact["compact"])

        auth.set_password("companions-secret")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("POST", "/api/security", {"password": "x"})[0], 401)
        headers = self.login()
        doc = self.json_call("GET", "/api/state", headers=headers)
        self.assertTrue(doc["device"]["webui_auth"])
        auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    def test_add_edit_remove_ble_ports_cap_and_capacity(self):
        added = self.json_call("POST", "/api/companions", {"name": "Bot 1"})
        self.assertTrue(added["reboot_required"])
        self.assertEqual(added["companion"]["id"], "c1")
        self.assertEqual(added["companion"]["port"], 8101)
        self.assertNotIn("adv_type", added["companion"])
        self.assertNotIn("idle_timeout_s", added["companion"])
        second = self.json_call("POST", "/api/companions", {"name": "Bot 2", "port": 8105})
        self.assertEqual(second["companion"]["id"], "c2")
        self.assertEqual(second["companion"]["port"], 8105)
        self.json_call("POST", "/api/companions", {"name": "Dup", "port": 8105}, expect=400)
        self.json_call("POST", "/api/companions", {"name": "Out", "port": 5000}, expect=400)
        self.json_call("POST", "/api/companions", {"name": "UI", "port": 8100}, expect=400)
        headless = self.json_call("POST", "/api/companions", {"name": "Headless", "port": 0})
        self.assertIsNone(headless["companion"]["port"])

        self.json_call("POST", "/api/ble", {"id": "c1"})
        self.json_call("POST", "/api/ble", {"id": "nope"}, expect=400)
        mesh.reset()
        self.mgr = self.new_manager()
        doc = self.state()
        self.assertEqual([n["id"] for n in doc["nodes"]], ["c1", "c2", "c3"])
        self.assertEqual(doc["ble_id"], "c1")
        companions = {c["id"]: c for c in self.companions(doc)}
        self.assertTrue(companions["c1"]["live"])
        self.assertTrue(companions["c1"]["ble"])
        self.assertEqual(companions["c1"]["port"], 8101)
        self.assertFalse(companions["c2"]["ble"])
        self.assertEqual(self.mgr.nodes["c1"]._adv_type, 1)
        self.assertEqual(self.mgr.nodes["c1"].heartbeat_s, 15)

        self.json_call("POST", "/api/nodes/c1/ble-pin", {"pin": 654321})
        self.assertEqual(int(self.mgr.nodes["c1"].ble_pin()), 654321)

        renamed = self.json_call("POST", "/api/companions/c2", {"name": "Renamed"})
        self.assertFalse(renamed["reboot_required"])
        self.assertEqual(self.mgr.nodes["c2"].name(), "Renamed")
        self.json_call("POST", "/api/companions/c2", {"port": 8101}, expect=400)
        self.json_call("POST", "/api/companions/c2", {"port": 8107})
        self.assertEqual(self.json_call("POST", "/api/companions/c1/delete", {})["removed"], "c1")
        doc = self.state()
        self.assertIsNone(doc["ble_id"])
        self.assertNotIn("c1", [c["id"] for c in self.companions(doc)])

        # More than five companions are accepted by the app and port block.
        many = []
        for i in range(1, 8):
            many.append(self.companion_state("m%d" % i, "Many %d" % i, 8110 + i))
        self.boot_state(many, setup_done=True)
        doc = self.state()
        self.assertEqual(len(self.companions(doc)), 7)
        self.assertTrue(all(n["live"] for n in self.companions(doc)))

        # Companion node creation failures are surfaced per node instead of
        # taking down the app.
        too_many = list(many) + [self.companion_state("m8", "Many 8", 8118), self.companion_state("m9", "Many 9", 8119)]
        self.boot_state(too_many, setup_done=True)
        doc = self.state()
        self.assertEqual(len(self.companions(doc)), 9)
        # Simulate a runtime node-slot failure on the CPython backend and check
        # that snapshot marks only that companion unavailable.
        self.mgr.nodes.pop("m9")
        self.mgr.node_errors["m9"] = "too many mcmpy kernels"
        dead = [n for n in self.companions(self.state()) if n["id"] == "m9"][0]
        self.assertFalse(dead["live"])
        self.assertEqual(dead["capacity_error"], "too many mcmpy kernels")
        self.assertIn("unavailable", dead["status"])

    def test_channels_contacts_regions_routes_and_messages(self):
        self.boot_state([
            self.companion_state("c1", "Companion 1", 8101),
            self.companion_state("c2", "Companion 2", None),
        ], ble_id="c1")
        psk_hex = b"0123456789abcdef".hex()
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "add", "name": "#testchan"})
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "add", "name": "home", "psk_hex": psk_hex})
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "add", "name": "#testchan"}, expect=400)
        self.json_call("POST", "/api/nodes/c1/regions", {"action": "add", "name": "#oma"})
        peer = mesh.Companion("peer-companions", port=None, ble=False)
        self.json_call("POST", "/api/nodes/c1/contacts", {"action": "add", "name": "Peer", "pubkey": peer.pubkey.hex(), "type": 1})
        node = self.companions(self.state())[0]
        self.assertIn("#testchan", [c["name"] for c in node["channels"]])
        self.assertIn("home", [c["name"] for c in node["channels"]])
        self.assertIn("#oma", [r["name"] for r in node["regions"]])
        self.assertIn(peer.pubkey.hex().upper(), [c["pubkey"] for c in node["contacts"]])

        fake_pub = bytes(range(32))
        self.mgr.nodes["c1"].runtime.neighbors[fake_pub] = {
            "pubkey": fake_pub, "advert_timestamp": 100, "heard_timestamp": 200, "snr_q4": -20,
        }
        doc = self.state()
        heard = [n for n in self.companions(doc)[0]["neighbors"] if n["pubkey"] == fake_pub.hex().upper()]
        self.assertEqual(heard[0]["snr"], -5.0)
        self.json_call("POST", "/api/nodes/c1/neighbors/remove", {"pubkey": fake_pub.hex()})
        self.assertEqual(self.mgr.nodes["c1"].neighbors(), [])

        out = self.json_call("POST", "/api/nodes/c1/command", {"line": "help"})
        self.assertIn("commands:", out["output"])
        trace = self.json_call("POST", "/api/nodes/c1/trace", {"hops": [peer.pubkey.hex()[:2]], "hash_size": 1})
        self.assertIn("tag", trace)
        path = self.json_call("POST", "/api/nodes/c1/path-discovery", {"pubkey": peer.pubkey.hex()})
        self.assertIn("tag", path)
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "remove", "name": "home"})
        self.assertNotIn("home", [c["name"] for c in self.companions(self.state())[0]["channels"]])

        # Observe messages without draining the inbox; send channel and DM.
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "add", "name": "home", "psk_hex": psk_hex})
        peer_node = mesh.Companion("peer2", port=None, ble=False)
        peer_node.add_channel("home", psk=b"0123456789abcdef")
        peer_node.add_contact("c1", self.mgr.nodes["c1"].pubkey)
        self.mgr.nodes["c1"].add_contact("peer2", peer_node.pubkey)
        dev = mesh.get_device()
        dev.simulate_air = True
        self.assertTrue(peer_node.send_channel_message("home", "hello companions", timestamp=1234).success)
        dev.run_for(1500, step_ms=20)
        messages = self.json_call("GET", "/api/messages?node=c1")
        self.assertIn("hello companions", [m["text"] for m in messages["messages"]])
        self.assertGreaterEqual(messages["pending_inbox"]["c1"], 1)
        self.assertEqual(self.mgr.nodes["c1"].pending_messages(), messages["pending_inbox"]["c1"])

        sent = self.json_call("POST", "/api/messages/send", {
            "node_id": "c1", "kind": "channel", "channel": "home", "text": "reply companions",
        })
        self.assertTrue(sent["success"])
        dev.run_for(1000, step_ms=20)
        self.assertEqual(peer_node.runtime.next_message().text, "reply companions")
        self.json_call("POST", "/api/messages/send", {
            "node_id": "c1", "kind": "contact", "pubkey": peer_node.pubkey.hex(), "text": "dm reply",
        })
        dev.run_for(1500, step_ms=20)
        self.assertEqual(peer_node.runtime.next_message().text, "dm reply")
        outgoing = [m for m in self.json_call("GET", "/api/messages?node=c1")["messages"] if m["direction"] == "out"]
        self.assertEqual(outgoing[-1]["status"], "acked")
        data_msg = self.json_call("POST", "/api/messages/send", {
            "node_id": "c1", "kind": "channel_data", "channel": "home", "data_type": 7, "data_hex": "0102A0",
        })["message"]
        self.assertEqual(data_msg["kind"], "channel_data")
        self.assertEqual(data_msg["data_type"], 7)
        # No traffic/filters APIs in the companions app.
        self.json_call("GET", "/api/packets", expect=404)
        self.json_call("GET", "/api/filters", expect=404)
        self.json_call("POST", "/api/repeater", {"name": "no"}, expect=404)

    def test_backup_setup_validation_reboot_and_http(self):
        self.boot_state([self.companion_state("c1", "Only Bot", 8101)], ble_id="c1", setup_done=True)
        backup = self.json_call("GET", "/api/backup")
        self.assertEqual(backup["format"], "mcmpy-companions-state")
        self.assertNotIn("wifi", backup["state"])
        self.json_call("POST", "/api/backup/import", backup)
        self.assertTrue(self.state()["device"]["reboot_required"])
        self.json_call("POST", "/api/backup/import", {"companions": "nope"}, expect=400)
        self.json_call("POST", "/api/companions", {"name": ""}, expect=400)
        self.json_call("POST", "/api/companions", {"name": "x", "port": 8101}, expect=400)
        self.json_call("POST", "/api/companions/c1", {"name": None}, expect=400)
        self.json_call("POST", "/api/messages/send", {"node_id": "c1", "kind": "contact", "text": "x"}, expect=400)
        self.json_call("POST", "/api/messages/send", {"node_id": "c1", "kind": "channel_data", "channel": "x"}, expect=400)
        self.json_call("POST", "/api/nodes/c1/channels", {"action": "add"}, expect=400)
        self.json_call("POST", "/api/nodes/c1/contacts", {"action": "add", "pubkey": "00" * 32}, expect=400)
        self.json_call("POST", "/api/nodes/c1/command", {}, expect=400)
        self.json_call("POST", "/api/security", {"password": "x"}, expect=400)
        self.json_call("POST", "/api/radio", {"sf": 7}, expect=404)
        self.assertEqual(self.dispatch("GET", "/nope")[0], 404)

        asset_dir = os.path.join(self.tmp, "packaged")
        os.makedirs(asset_dir)
        shutil.copy(os.path.join(COMPANIONS_DIR, "app.json"), asset_dir)
        for name in ("index.html", "style.css", "app.js"):
            with open(os.path.join(COMPANIONS_DIR, name), "rb") as f:
                raw = f.read()
            with open(os.path.join(asset_dir, name + ".gz"), "wb") as f:
                f.write(gzip.compress(raw, mtime=0))
        self.mgr._static = http.StaticFiles(asset_dir)
        status, ctype, payload, headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn(b"/api/companions", payload)

        self.json_call("POST", "/api/reboot")
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.json_call("POST", "/api/manager")
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1, 1])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "manager", "manager.flag")))

    def test_http_server_and_sse(self):
        self.boot_state([self.companion_state("c1", "Http Bot", 8101)], setup_done=True)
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
                self.assertIn(b"Sign in to continue", data)
                self.assertIn(b"401 Unauthorized", await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n"))
                cookie = headers["cookie"]
                authed = ("GET /api/state HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n").encode()
                data = await request(authed)
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"webui_auth": true', data)

                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                mgr._emit_event("message", {"seq": 999, "text": "hi"})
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
                    if line.startswith(b"event: message"):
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
