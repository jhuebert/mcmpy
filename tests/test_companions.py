import asyncio
import gzip
import json
import os
import shutil
import struct
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import auth  # noqa: E402
from mcmpy import http  # noqa: E402
from mcmpy._app import AppContext  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_DEVICE_QUERY,
    CMD_SET_ADVERT_NAME,
    CMD_SET_DEVICE_PIN,
    RESP_CODE_ERR,
    MeshCoreCompanionSession,
)
from _helpers import load_module  # noqa: E402

COMPANIONS_DIR = os.path.join(ROOT, "apps", "companions")


class CompanionsAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-companions-")
        config_mod._CONFIG_ROOT = os.path.join(self.tmp, "config")
        self.reset_calls = []
        self.mod = load_module(os.path.join(COMPANIONS_DIR, "main.py"), "companions_app_main")
        mesh.reset()
        self.mgr = self.new_manager()

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state_path(self):
        return os.path.join(self.tmp, "config", "apps", "companions", "state.json")

    def new_manager(self):
        self.app = AppContext("companions", COMPANIONS_DIR, "Companions", "1.0.0")
        return self.mod.make_companions(
            state_path=self.state_path(),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=COMPANIONS_DIR,
            app=self.app,
        )

    def boot_state(self, companions, ble_id=None, extra=None):
        path = self.state_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        state = {
            "version": self.mod.STATE_VERSION,
            "next_seq": len(companions) + 1,
            "companions": list(companions),
            "ble_id": ble_id,
        }
        if extra:
            state.update(extra)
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

    def test_state_normalizes_zero_port_and_drops_legacy_setup(self):
        doc = self.mod._normalize_state({
            "companions": [{"id": "c1", "name": "Zero", "port": 0}],
            "ble_id": "c1",
            "setup_done": True,
        })
        self.assertIsNone(doc["companions"][0]["port"])
        self.assertNotIn("setup_done", doc)
        self.assertEqual(doc["ble_id"], "c1")

    def test_assets_initial_state_and_shared_auth(self):
        status, ctype, html, headers = self.static("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertIn(b"<title>mcmpy Companions", html)
        self.assertIn(b'id="mcTopbar"', html)
        self.assertIn(b'id="mcNav"', html)
        self.assertNotIn(b"<dialog", html)
        self.assertIn(b'src="/mcmpy-ui.js"', html)
        self.assertIn(b'href="/mcmpy-ui.css"', html)
        self.assertNotIn(b'data-nav="backup"', html)
        for removed in (b'data-nav="messages"', b'data-nav="network"', b'data-nav="configure"', b'data-nav="traffic"'):
            self.assertNotIn(removed, html)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")

        status, ctype, js, _headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"McmpyUI",
            b"/api/companions",
            b"/api/nodes/",
            b"McmpyUI.authFlow",
            b"/ble-pin",
            b"/advert",
            b"McmpyUI.topbar",
            b"port_block",
            b"Remove and erase",
            b'class="ble-form"',
            b'<p class="mc-field-help">',
        ):
            self.assertIn(marker, js)
        for removed in (
            b"/api/messages",
            b"/api/events",
            b"/api/clock",
            b"/api/setup",
            b"/channels",
            b"/contacts",
            b"/command",
            b"/path-discovery",
            b"/trace",
            b"EventSource",
            b"/api/filters",
            b"/api/radio",
            b"X-Mcmpy-Session",
            b"sessionStorage",
            b"What is in this backup",
            b"What stays on the device",
            b"companion-meta",
            b"Status",
            b'n.id + " / "',
            b'Companion " + esc(d.id)',
            b'" (" + n.id + ")"',
            b"/api/backup",
            b"download-backup",
            b"backupFile",
        ):
            self.assertNotIn(removed, js)

        status, ctype, shared, headers = self.static("/mcmpy-ui.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertIn(b"McmpyUI", gzip.decompress(shared) if shared[:2] == b"\x1f\x8b" else shared)
        self.assertEqual(self.static("/mcmpy-ui.js", {"if-none-match": headers["ETag"]})[0], 304)

        doc = self.state()
        self.assertEqual(doc["app"]["id"], "companions")
        self.assertEqual(doc["device"]["port"], 8100)
        self.assertEqual(doc["nodes"], [])
        self.assertNotIn("needs_setup", doc["device"])
        self.assertNotIn("counts", doc)
        self.assertNotIn("traces", doc)
        self.assertNotIn("path_discoveries", doc)
        self.assertNotIn("compact", doc)
        self.assertEqual(doc["port_block"], {"min": 8101, "max": 8199, "next_free": 8101})
        self.assertNotIn("radio", doc)

        auth.set_password("companions-secret")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("POST", "/api/security", {"password": "x"})[0], 401)
        headers = self.login()
        doc = self.json_call("GET", "/api/state", headers=headers)
        self.assertTrue(doc["device"]["webui_auth"])
        self.json_call("POST", "/api/security", {"password": "x"}, headers=headers, expect=400)
        auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    def test_add_edit_advert_delete_ble_ports_and_capacity(self):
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
        self.assertEqual(companions["c1"]["role"], "admin")
        self.assertTrue(companions["c1"]["allow_secrets"])
        self.assertIn("tcp", companions["c1"]["status"])
        self.assertEqual(self.mgr.nodes["c1"]._adv_type, 1)
        self.assertEqual(self.mgr.nodes["c1"].heartbeat_s, 15)
        for key in ("contacts", "channels", "regions", "neighbors", "stats", "pending_inbox"):
            self.assertNotIn(key, companions["c1"])

        self.json_call("POST", "/api/nodes/c1/ble-pin", {"pin": 654321})
        self.assertEqual(int(self.mgr.nodes["c1"].ble_pin()), 654321)
        self.assertEqual(self.companions(self.state())[0]["ble_pin"], 654321)
        self.json_call("POST", "/api/nodes/c1/ble-pin", {"pin": 1000000}, expect=400)
        self.json_call("POST", "/api/nodes/nope/ble-pin", {"pin": 1}, expect=404)

        zero = self.json_call("POST", "/api/nodes/c1/advert", {"mode": "zero"})
        flood = self.json_call("POST", "/api/nodes/c1/advert", {"mode": "flood"})
        self.assertTrue(zero["ok"] and zero["success"])
        self.assertFalse(zero["flood"])
        self.assertTrue(flood["ok"] and flood["success"])
        self.assertTrue(flood["flood"])
        self.json_call("POST", "/api/nodes/c1/advert", {"mode": "bogus"}, expect=400)
        self.json_call("POST", "/api/nodes/nope/advert", {}, expect=404)

        renamed = self.json_call("POST", "/api/companions/c2", {"name": "Renamed"})
        self.assertFalse(renamed["reboot_required"])
        self.assertEqual(self.mgr.nodes["c2"].name(), "Renamed")
        self.json_call("POST", "/api/companions/c2", {"port": 8101}, expect=400)
        self.json_call("POST", "/api/companions/c2", {"port": 8107})
        self.assertTrue(self.state()["device"]["reboot_required"])

        # Deleting a live companion stops it immediately and erases its saved config directory.
        c1_dir = os.path.join(self.tmp, "config", "apps", "companions", "companion1")
        os.makedirs(c1_dir, exist_ok=True)
        with open(os.path.join(c1_dir, "config.json"), "w") as f:
            f.write("{}\n")
        with open(os.path.join(c1_dir, "adverts.json"), "w") as f:
            f.write("{}\n")
        c2_dir = os.path.join(self.tmp, "config", "apps", "companions", "companion2")
        os.makedirs(c2_dir, exist_ok=True)
        with open(os.path.join(c2_dir, "config.json"), "w") as f:
            f.write("{}\n")
        live_c1 = self.mgr.nodes["c1"]
        removed = self.json_call("DELETE", "/api/companions/c1", {})
        self.assertEqual(removed["removed"], "c1")
        self.assertTrue(removed["config_erased"])
        self.assertFalse(os.path.exists(c1_dir))
        self.assertTrue(os.path.exists(os.path.join(c2_dir, "config.json")))
        self.assertNotIn("c1", self.mgr.nodes)
        self.assertNotIn(live_c1, self.mgr.app._nodes)
        self.assertNotIn(live_c1, mesh.get_device().nodes)
        doc = self.state()
        self.assertIsNone(doc["ble_id"])
        self.assertNotIn("c1", [c["id"] for c in self.companions(doc)])
        mesh.get_device().run_for(100, step_ms=10)
        self.assertFalse(os.path.exists(c1_dir))

        # More than five companions are accepted by the app and port block.
        many = []
        for i in range(1, 8):
            many.append(self.companion_state("m%d" % i, "Many %d" % i, 8110 + i))
        self.boot_state(many)
        doc = self.state()
        self.assertEqual(len(self.companions(doc)), 7)
        self.assertTrue(all(n["live"] for n in self.companions(doc)))

        # Companion node creation failures are surfaced per node instead of
        # taking down the app.
        too_many = list(many) + [self.companion_state("m8", "Many 8", 8118), self.companion_state("m9", "Many 9", 8119)]
        self.boot_state(too_many)
        doc = self.state()
        self.assertEqual(len(self.companions(doc)), 9)
        self.mgr.nodes.pop("m9")
        self.mgr.node_errors["m9"] = "too many mcmpy kernels"
        dead = [n for n in self.companions(self.state()) if n["id"] == "m9"][0]
        self.assertFalse(dead["live"])
        self.assertEqual(dead["capacity_error"], "too many mcmpy kernels")
        self.assertIn("unavailable", dead["status"])
        self.assertIsInstance(dead["errors"], list)

    def test_client_rename_updates_app_state_and_survives_reboot(self):
        self.boot_state(
            [
                self.companion_state("c1", "Companion 1", 8101),
                self.companion_state("c2", "Companion 2", 8102),
            ],
            ble_id="c1",
        )
        by_id = {n["id"]: n for n in self.companions(self.state())}
        self.assertEqual(by_id["c1"]["name"], "Companion 1")
        self.assertEqual(by_id["c1"]["ble_name"], "MeshCore-Companion 1")
        node = self.mgr.nodes["c1"]
        session = MeshCoreCompanionSession(node.runtime, None, admin=True)
        self.assertEqual(
            session.handle_payload(bytes((CMD_SET_ADVERT_NAME,)) + b"Field Node\x00")[0],
            b"\x00",
        )
        self.assertEqual(node.name(), "Field Node")
        self.assertEqual(node.ble_name(), "MeshCore-Field Node")
        by_id = {n["id"]: n for n in self.companions(self.state())}
        self.assertEqual(by_id["c1"]["name"], "Field Node")
        self.assertEqual(by_id["c1"]["ble_name"], "MeshCore-Field Node")
        with open(self.state_path(), "rb") as fh:
            saved = json.loads(fh.read().decode())
        c1_entry = [c for c in saved["companions"] if c["id"] == "c1"][0]
        self.assertEqual(c1_entry["name"], "Field Node")
        # Later boots trust the persisted node config even if app state is stale.
        c1_entry["name"] = "Old App Name"
        self.mod._save_state(self.state_path(), saved)
        mesh.reset()
        self.mgr = self.new_manager()
        self.assertEqual(self.mgr.nodes["c1"].name(), "Field Node")
        self.assertEqual(self.mgr.nodes["c1"].ble_name(), "MeshCore-Field Node")
        by_id = {n["id"]: n for n in self.companions(self.state())}
        self.assertEqual(by_id["c1"]["name"], "Field Node")
        self.assertEqual(by_id["c1"]["ble_name"], "MeshCore-Field Node")
        with open(self.state_path(), "rb") as fh:
            saved2 = json.loads(fh.read().decode())
        self.assertEqual(
            [c for c in saved2["companions"] if c["id"] == "c1"][0]["name"],
            "Field Node",
        )

    def test_ble_pin_only_active_on_ble_companion(self):
        self.boot_state(
            [
                self.companion_state("c1", "Ble One", 8101),
                self.companion_state("c2", "No Ble", 8102),
            ],
            ble_id="c1",
        )
        c1 = self.mgr.nodes["c1"]
        c2 = self.mgr.nodes["c2"]
        self.json_call("POST", "/api/nodes/c1/ble-pin", {"pin": 654321})
        self.assertEqual(c1.ble_pin(), 654321)
        self.assertEqual(c2.ble_pin(), 0)
        self.json_call("POST", "/api/nodes/c2/ble-pin", {"pin": 111111}, expect=400)
        self.assertEqual(c2.ble_pin(), 0)
        self.assertEqual(c2.config().ble_pin.get(), 0)
        by_id = {n["id"]: n for n in self.companions(self.state())}
        self.assertEqual(by_id["c1"]["ble_name"], "MeshCore-Ble One")
        self.assertEqual(by_id["c1"]["ble_pin"], 654321)
        self.assertEqual(by_id["c2"]["ble_name"], "")
        self.assertEqual(by_id["c2"]["ble_pin"], 0)
        s1 = MeshCoreCompanionSession(c1.runtime, None, admin=True)
        f1 = s1.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
        self.assertEqual(struct.unpack_from("<I", f1, 4)[0], 654321)
        s2 = MeshCoreCompanionSession(c2.runtime, None, admin=True)
        f2 = s2.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
        self.assertEqual(struct.unpack_from("<I", f2, 4)[0], 0)
        self.assertEqual(
            s2.handle_payload(
                bytes((CMD_SET_DEVICE_PIN,)) + struct.pack("<I", 222222)
            )[0][0],
            RESP_CODE_ERR,
        )
        self.assertEqual(c2.run_command("get pin", role="admin"), "> 0")
        self.assertTrue(c2.run_command("set pin 222222", role="admin").startswith("Error"))
        self.assertEqual(c2.ble_pin(), 0)
        self.assertEqual(c1.run_command("get pin", role="admin"), "> 654321")
        # The BLE companion retains its configured PIN across reboot.
        mesh.reset()
        self.mgr = self.new_manager()
        self.assertEqual(self.mgr.nodes["c1"].ble_pin(), 654321)
        self.assertEqual(self.mgr.nodes["c2"].ble_pin(), 0)
        self.assertEqual(
            self.companions(self.state())[0]["ble_pin"], 654321
        )

    def test_delete_guard_rejects_unsafe_config_name(self):
        self.boot_state([
            dict(self.companion_state("c1", "Guard", 8101), config_name="../escape"),
        ])
        result = self.dispatch("DELETE", "/api/companions/c1", {})
        self.assertEqual(result[0], 400, result[2])
        self.assertIn(b"invalid companion config name", result[2])
        self.assertEqual(len(self.companions(self.state())), 1)

    def test_removed_usage_routes_return_404(self):
        self.boot_state([self.companion_state("c1", "Manager Only", 8101)], ble_id="c1")
        removed = [
            ("GET", "/api/messages?node=c1", None),
            ("GET", "/api/events?since=0", None),
            ("POST", "/api/messages/send", {"node_id": "c1", "kind": "channel", "text": "x"}),
            ("POST", "/api/clock/sync", {}),
            ("POST", "/api/setup", {}),
            ("POST", "/api/advert", {"target": "c1"}),
            ("POST", "/api/nodes/c1/channels", {"action": "add", "name": "#x"}),
            ("POST", "/api/nodes/c1/regions", {"action": "add", "name": "#x"}),
            ("POST", "/api/nodes/c1/contacts", {"action": "add", "name": "x", "pubkey": "00" * 32}),
            ("POST", "/api/nodes/c1/command", {"line": "help"}),
            ("POST", "/api/nodes/c1/path-discovery", {"pubkey": "00" * 32}),
            ("POST", "/api/nodes/c1/trace", {"hops": ["00"], "hash_size": 1}),
            ("POST", "/api/nodes/c1/neighbors/remove", {"pubkey": "00"}),
            ("GET", "/api/packets", None),
            ("GET", "/api/filters", None),
            ("POST", "/api/repeater", {"name": "no"}),
            ("POST", "/api/companions/c1/delete", {}),
            ("GET", "/api/backup", None),
            ("POST", "/api/backup/import", {}),
        ]
        for method, path, body in removed:
            self.json_call(method, path, body, expect=404)

    def test_validation_reboot_and_http(self):
        self.boot_state([self.companion_state("c1", "Only Bot", 8101)], ble_id="c1")
        self.json_call("POST", "/api/companions", {"name": ""}, expect=400)
        self.json_call("POST", "/api/companions", {"name": "x", "port": 8101}, expect=400)
        self.json_call("POST", "/api/companions/c1", {"name": None}, expect=400)
        self.json_call("POST", "/api/radio", {"sf": 7}, expect=404)
        self.json_call("GET", "/api/backup", expect=404)
        self.json_call("POST", "/api/backup/import", {}, expect=404)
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
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "config", "manager", "manager.flag")))

    def test_http_server_and_polling_endpoints(self):
        self.boot_state([self.companion_state("c1", "Http Bot", 8101)])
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
                events = ("GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n").encode()
                self.assertIn(b"404 Not Found", await request(events))
                too_big = (
                    "POST /api/companions HTTP/1.1\r\nHost: x\r\nCookie: " + cookie +
                    "\r\nContent-Length: %d\r\n\r\n" % (self.mod.MAX_BODY + 1)
                ).encode()
                self.assertIn(b"request body too large", await request(too_big))
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()