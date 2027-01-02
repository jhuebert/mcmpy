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
        self.config_root = os.path.join(self.tmp, "config", "apps", "repeater") + "/"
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
            config_root=self.config_root,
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

    def base_document(self):
        return {
            "version": 1,
            "rules_enabled": True,
            "monitor": False,
            "rules": [
                {
                    "id": "r1",
                    "name": "Drop raw",
                    "enabled": True,
                    "action": "drop",
                    "match": {"types": ["raw_custom"]},
                    "probability": 100,
                    "throttle_s": 0,
                }
            ],
            "services": {
                "advert_limiter": {"enabled": False, "hours": 0},
                "dead_pair": {"enabled": False},
            },
        }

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
        self.assertNotIn(b"scopeWrap", html)
        self.assertNotIn(b"context-bar", html)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")

        status, ctype, css, _headers = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        status, ctype, js, _headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"McmpyUI",
            b"/api/filters",
            b"/api/packets",
            b"/api/repeater",
            b"/api/advert",
            b"#/repeater",
            b"McmpyUI.authFlow",
            b"data-form",
            b"rule-dialog",
        ):
            self.assertIn(marker, js)
        for removed in (
            b"/api/nodes",
            b"/api/radio",
            b"/api/events",
            b"/api/setup",
            b"Advanced console",
            b"node selector",
            b"X-Mcmpy-Password",
            b"sessionStorage",
        ):
            self.assertNotIn(removed, js)

        shared = self.static("/mcmpy-ui.js")
        self.assertEqual(shared[0], 200)
        shared_body = gzip.decompress(shared[2]) if shared[2][:2] == b"\x1f\x8b" else shared[2]
        self.assertIn(b"McmpyUI", shared_body)

        doc = self.state()
        self.assertEqual(doc["app"]["id"], "repeater")
        self.assertEqual(doc["device"]["port"], 8000)
        self.assertTrue(doc["repeater"]["live"])
        self.assertEqual(doc["repeater"]["name"], "repeater")
        self.assertTrue(doc["repeater"]["admin_password_is_default"])
        self.assertNotIn("nodes", doc)
        self.assertNotIn("features", doc)
        self.assertNotIn("needs_setup", doc["device"])
        self.assertNotIn("radio", doc)
        self.assertNotIn("packets_count", doc)
        self.assertEqual(doc["packets"], {"seq": 0, "count": 0})
        self.assertIsNone(doc["filter_error"])

        filters = self.json_call("GET", "/api/filters")
        self.assertEqual(filters["revision"], 1)
        self.assertEqual(filters["document"]["rules"], [])
        self.assertEqual(filters["channels"], [])

        auth.set_password("repeater-secret")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/packets")[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/filters")[0], 401)
        status, _ctype, payload = self.dispatch("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["expires_in_s"], 43200)
        self.assertIn(
            "Incorrect password",
            json.loads(self.dispatch("POST", "/api/session", {"password": "bad"})[2])["error"],
        )
        headers = self.login()
        doc = self.json_call("GET", "/api/state", headers=headers)
        self.assertTrue(doc["device"]["webui_auth"])
        auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    def test_filter_document_channels_validation_and_reset(self):
        initial = self.json_call("GET", "/api/filters")
        self.assertEqual(initial["revision"], 1)
        doc = self.base_document()
        saved = self.json_call(
            "PUT", "/api/filters", {"revision": 1, "document": doc}
        )
        self.assertEqual(saved["revision"], 2)
        self.assertEqual(saved["document"]["rules"][0]["id"], "r1")
        # Stale revisions never replace the active document.
        self.json_call(
            "PUT", "/api/filters", {"revision": 1, "document": doc}, expect=400
        )
        # Invalid documents are rejected before writing or applying.
        bad = json.loads(json.dumps(doc))
        bad["rules"][0]["match"]["text"] = "(unclosed"
        self.json_call(
            "PUT", "/api/filters", {"revision": 2, "document": bad}, expect=400
        )
        self.json_call(
            "PUT",
            "/api/filters",
            {"revision": 2, "document": dict(doc, unknown=1)},
            expect=400,
        )
        self.assertEqual(self.json_call("GET", "/api/filters")["revision"], 2)
        self.assertEqual(len(self.mgr.document.rules), 1)

        # Filter-owned channel keys and hashtag derivation.
        added = self.json_call(
            "POST",
            "/api/filters/channels",
            {"revision": 2, "name": "Public", "key": "00" * 16},
        )
        self.assertEqual(added["revision"], 3)
        self.assertEqual(added["channels"][0]["name"], "Public")
        self.assertEqual(added["channels"][0]["hash"], 55)
        self.assertNotIn("key", added["channels"][0])
        derived = self.json_call(
            "POST",
            "/api/filters/channels",
            {"revision": 3, "name": "#test"},
        )
        self.assertEqual(derived["revision"], 4)
        self.assertTrue(derived["channels"][1]["derived"])
        self.json_call(
            "POST",
            "/api/filters/channels",
            {"revision": 3, "name": "#stale"},
            expect=400,
        )

        # A rule can reference a channel and blocks its removal until changed.
        channel_doc = self.base_document()
        channel_doc["rules"][0]["match"]["channels"] = ["Public"]
        self.json_call(
            "PUT", "/api/filters", {"revision": 4, "document": channel_doc}
        )
        self.json_call(
            "DELETE",
            "/api/filters/channels",
            {"revision": 5, "name": "Public"},
            expect=400,
        )
        removed = self.json_call(
            "DELETE",
            "/api/filters/channels",
            {"revision": 5, "name": "#test"},
        )
        self.assertEqual([c["name"] for c in removed["channels"]], ["Public"])

        # Service validation and compile-to-active state.
        services_doc = json.loads(json.dumps(channel_doc))
        services_doc["services"]["advert_limiter"] = {"enabled": True, "hours": 24}
        services_doc["services"]["dead_pair"] = {"enabled": True}
        saved_services = self.json_call(
            "PUT", "/api/filters", {"revision": removed["revision"], "document": services_doc}
        )
        self.assertTrue(saved_services["document"]["services"]["advert_limiter"]["enabled"])
        self.assertIsNotNone(self.mgr._advert_limiter)
        self.assertIsNotNone(self.mgr._dead_pair)
        bad_service = json.loads(json.dumps(services_doc))
        bad_service["services"]["advert_limiter"] = {"enabled": True, "hours": 0}
        self.json_call(
            "PUT",
            "/api/filters",
            {"revision": saved_services["revision"], "document": bad_service},
            expect=400,
        )

        # Persisted document reloads on the next boot with the same rules.
        self.reload_manager()
        reloaded = self.json_call("GET", "/api/filters")
        self.assertEqual(reloaded["revision"], 1)
        self.assertEqual(reloaded["document"]["rules"][0]["id"], "r1")
        self.assertEqual(reloaded["channels"][0]["name"], "Public")
        self.assertIsNotNone(self.mgr._relay_handle)
        reset = self.json_call(
            "POST", "/api/filters/reset", {"revision": reloaded["revision"]}
        )
        self.assertEqual(reset["document"]["rules"], [])
        self.assertEqual(reset["channels"], [])
        self.assertIsNone(self.mgr._relay_handle)
        self.assertFalse(os.path.exists(self.config_root + "state.json"))

    def test_packet_log_rule_counts_and_stats_reset(self):
        saved = self.json_call(
            "PUT", "/api/filters", {"revision": 1, "document": self.base_document()}
        )
        self.assertEqual(saved["revision"], 2)
        raw = mesh.build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"hello")
        status = self.mgr.repeater.runtime.backend.inject_rx(raw, -20, -70, 100)
        self.mgr.repeater.runtime.step(100)
        self.assertEqual(status, mesh.RX_LOCAL)
        packets = self.json_call("GET", "/api/packets")
        self.assertEqual(packets["seq"], 1)
        self.assertEqual(len(packets["packets"]), 1)
        item = packets["packets"][0]
        self.assertEqual(item["outcome"], "blocked")
        self.assertEqual(item["type_name"], "RAW_CUSTOM")
        self.assertEqual(item["decisions"][0]["name"], "Drop raw")
        self.assertTrue(item["decisions"][0]["enforce"])
        filters = self.json_call("GET", "/api/filters")
        self.assertEqual(filters["stats"]["rules"]["r1"], 1)
        # Incremental polling only returns newer rows.
        self.assertEqual(
            self.json_call("GET", "/api/packets?after=1")["packets"], []
        )
        # Monitor mode records a would-drop decision without blocking.
        monitor_doc = self.base_document()
        monitor_doc["monitor"] = True
        self.json_call(
            "PUT",
            "/api/filters",
            {"revision": filters["revision"], "document": monitor_doc},
        )
        raw2 = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"bye")
        self.mgr.repeater.runtime.backend.inject_rx(raw2, -20, -70, 200)
        self.mgr.repeater.runtime.step(200)
        packets = self.json_call("GET", "/api/packets?after=1")
        self.assertEqual(len(packets["packets"]), 1)
        monitor = packets["packets"][0]
        self.assertIn(monitor["outcome"], ("forwarded", "local"))
        self.assertFalse(monitor["decisions"][0]["enforce"])
        filters = self.json_call("GET", "/api/filters")
        self.assertEqual(filters["stats"]["rules"]["r1"], 2)
        reset = self.json_call(
            "POST", "/api/filters/stats/reset", {"revision": filters["revision"]}
        )
        self.assertEqual(reset["stats"]["rules"]["r1"], 0)
        # The packet ring is RAM only and survives a document save but not a restart.
        self.json_call(
            "PUT", "/api/filters", {"revision": reset["revision"], "document": self.base_document()}
        )
        self.assertEqual(len(self.json_call("GET", "/api/packets")["packets"]), 2)
        self.reload_manager()
        self.assertEqual(self.json_call("GET", "/api/packets")["packets"], [])

    def test_invalid_filter_file_reports_error_and_reset_repairs_it(self):
        path = self.config_root + "filters.json"
        os.makedirs(self.config_root, exist_ok=True)
        with open(path, "w") as f:
            f.write("{not json")
        self.reload_manager()
        state = self.state()
        self.assertIn("invalid filter file", state["filter_error"])
        filters = self.json_call("GET", "/api/filters")
        self.assertIsNotNone(filters["error"])
        self.assertEqual(filters["document"]["rules"], [])
        reset = self.json_call(
            "POST", "/api/filters/reset", {"revision": filters["revision"]}
        )
        self.assertIsNone(reset["error"])
        self.assertIsNone(self.state()["filter_error"])

    def test_basic_repeater_config_and_manual_adverts(self):
        result = self.json_call("POST", "/api/repeater", {"name": "Hilltop"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "Hilltop")
        self.assertTrue(result["admin_password_is_default"])
        state = self.state()
        self.assertEqual(state["repeater"]["name"], "Hilltop")
        pub = state["repeater"]["pubkey"]
        self.assertEqual(len(pub), 64)
        self.assertNotIn("admin_password", state["repeater"])
        self.assertNotIn("admin_password_hash", state["repeater"])
        self.json_call("POST", "/api/repeater", {"name": ""}, expect=400)
        self.json_call("POST", "/api/repeater", {"name": "x" * 32}, expect=400)
        self.json_call("POST", "/api/repeater", {"guest_password": "no"}, expect=400)
        self.json_call("POST", "/api/repeater", {}, expect=400)
        changed = self.json_call(
            "POST", "/api/repeater", {"admin_password": "new-secret"}
        )
        self.assertFalse(changed["admin_password_is_default"])
        self.assertTrue(self.mgr.repeater.check_admin_password("new-secret"))
        self.assertFalse(self.mgr.repeater.check_admin_password("password"))
        self.assertNotIn("admin_password", changed)
        self.assertNotIn(b"new-secret", self.dispatch("GET", "/api/state")[2])
        self.json_call("POST", "/api/repeater", {"admin_password": ""}, expect=400)
        self.json_call("POST", "/api/repeater", {"admin_password": 1}, expect=400)
        self.json_call(
            "POST", "/api/repeater", {"admin_password": "x" * 65}, expect=400
        )
        for mode in ("zero", "flood"):
            sent = self.json_call("POST", "/api/advert", {"mode": mode})
            self.assertTrue(sent["ok"])
            self.assertEqual(sent["flood"], mode == "flood")
            self.assertIn("success", sent)
        self.json_call("POST", "/api/advert", {"mode": "bad"}, expect=400)

    def test_removed_surfaces_and_http_lifecycle(self):
        for method, path in (
            ("POST", "/api/setup"),
            ("POST", "/api/clock/sync"),
            ("GET", "/api/events"),
            ("GET", "/api/filters/catalog"),
            ("GET", "/api/filters/nodes/repeater"),
            ("POST", "/api/nodes/repeater/regions"),
            ("POST", "/api/nodes/repeater/contacts"),
            ("POST", "/api/nodes/repeater/command"),
            ("POST", "/api/nodes/repeater/trace"),
            ("POST", "/api/nodes/repeater/discover"),
            ("POST", "/api/nodes/repeater/advert"),
            ("POST", "/api/nodes/repeater/neighbors/remove"),
            ("POST", "/api/nodes/repeater/acl/remove"),
            ("GET", "/api/backup"),
            ("POST", "/api/backup/import"),
            ("POST", "/api/messages/send"),
            ("POST", "/api/companions"),
            ("POST", "/api/wifi"),
            ("POST", "/api/radio"),
        ):
            self.json_call(method, path, {}, expect=404)
        self.json_call("POST", "/api/security", {"webui_password": "x"}, expect=400)

        # WiFi stays device-global and secrets never appear in the snapshot.
        cfg = mesh.net.config()
        cfg.sta_ssid.set("TestNet")
        cfg.sta_password.set("secret123")
        cfg.save()
        self.assertNotIn(b"secret123", self.dispatch("GET", "/api/state")[2])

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
        self.assertIn(b".rule-card", payload)
        self.assertEqual(self.static("/")[0], 200)
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

        self.json_call("POST", "/api/reboot")
        self.assertTrue(self.mgr.pending_reboot)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.json_call("POST", "/api/manager")
        self.assertTrue(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1, 1])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "manager", "manager.flag")))

    def test_http_server_without_sse(self):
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
                self.assertIn(
                    b"401 Unauthorized",
                    await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n"),
                )
                cookie = headers["cookie"]
                authed = (
                    "GET /api/state HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n"
                ).encode()
                data = await request(authed)
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"webui_auth": true', data)
                missing = (
                    "GET /api/events HTTP/1.1\r\nHost: x\r\nCookie: " + cookie + "\r\n\r\n"
                ).encode()
                data = await request(missing)
                self.assertIn(b"404 Not Found", data)
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
