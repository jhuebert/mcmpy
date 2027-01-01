import asyncio
import gzip
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import _launcher  # noqa: E402
from mcmpy import _manager as manager_mod  # noqa: E402
from mcmpy import auth, web  # noqa: E402


class LauncherBase(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_root = config_mod._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-launcher-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        self.resets = []
        self.svc = _launcher.make_launcher(
            [
                {
                    "id": "companions",
                    "name": "Companions",
                    "version": "1.0.0",
                    "description": "Companion manager",
                    "port": 8100,
                },
                {
                    "id": "cli",
                    "name": "CLI",
                    "version": "2.0.0",
                    "description": "Headless helper",
                },
            ],
            reset_fn=lambda: self.resets.append(True),
        )

    def tearDown(self):
        auth.clear_password()
        config_mod._CONFIG_ROOT = self._old_root
        shutil.rmtree(self.root, ignore_errors=True)
        mesh.reset()

    def call(self, method, path, body=b"", headers=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        return self.svc.dispatch(method, path, body, headers or {})


class LauncherHttpTests(LauncherBase):
    def test_port_matches_manager_and_launcher_is_not_an_app(self):
        self.assertEqual(_launcher.LAUNCHER_PORT, 80)
        self.assertEqual(_launcher.LAUNCHER_PORT, manager_mod.MANAGER_PORT)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "apps", "launcher")))
        with open(os.path.join(ROOT, "manager", "app.js")) as f:
            manager_js = f.read()
        self.assertIn("showLauncher:false", manager_js)

    def test_static_ui_and_shared_assets(self):
        status, ctype, html, headers = self.call("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        self.assertIn(b'data-mcmpy-page="launcher"', html)
        self.assertIn(b"mcmpy Launcher", html)
        self.assertIn(b'id="mcTopbar"', html)
        self.assertIn(b'id="mcNav"', html)
        self.assertIn(b'href="/mcmpy-ui.css"', html)
        self.assertIn(b'src="/mcmpy-ui.js"', html)
        self.assertIn(b'href="style.css"', html)
        self.assertIn(b'src="app.js"', html)
        for removed in (b'id="loginForm"', b'id="boot"', b'data-mc-theme-choice', b'mc-mobile-nav'):
            self.assertNotIn(removed, html)
        status, ctype, css, css_headers = self.call("GET", "/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertIn(b".launcher-grid", css)
        status, _ctype, css304, headers304 = self.call(
            "GET", "/style.css", headers={"If-None-Match": css_headers["ETag"]}
        )
        self.assertEqual((status, css304), (304, b""))
        self.assertEqual(headers304["ETag"], css_headers["ETag"])
        status, ctype, js, _ = self.call("GET", "/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"McmpyUI.nav(", b"McmpyUI.topbar(", b"McmpyUI.authFlow(",
            b"showLauncher: false", b"/api/state", b"data-action='manager'",
            b'id: "apps", label: "Applications"',
            b'id: "station", label: "Station"',
            b'function showView(',
        ):
            self.assertIn(marker, js)
        self.assertIn(b'id="viewApps"', html)
        self.assertIn(b'id="viewStation"', html)
        self.assertIn(b"showView", js)
        for marker in (b"/api/security", b"EventSource", b"setInterval", b"/api/events"):
            self.assertNotIn(marker, js)
        self.assertNotIn(b"updatedAt", html)
        self.assertNotIn(b'McmpyUI.icon("external")', js)
        for path, ctype in (
            ("/favicon.svg", "image/svg+xml"),
            ("/mcmpy-ui.css", "text/css"),
            ("/mcmpy-ui.js", "application/javascript"),
            ("/mcmpy-icons.svg", "image/svg+xml"),
        ):
            result = self.call("GET", path)
            self.assertEqual(result[0], 200, path)
            self.assertEqual(result[1], ctype, path)
        for name in ("index.html", "style.css"):
            with open(os.path.join(ROOT, "launcher", name)) as f:
                text = f.read()
            self.assertNotIn("http://", text)
            self.assertNotIn("https://", text)
            self.assertNotIn("cdn", text.lower())
        self.assertNotIn("@font-face", css.decode())

    def test_frozen_launcher_assets_are_gzip_and_cacheable(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_manager_page

        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "mcmpy")
            os.makedirs(pkg)
            path = build_manager_page.write_launcher_assets_module(pkg)
            spec = importlib.util.spec_from_file_location(
                "mcmpy._launcher_assets", path
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            old_module = sys.modules.get("mcmpy._launcher_assets")
            old_attr = getattr(mesh, "_launcher_assets", None)
            old_cache = _launcher._LAUNCHER_PAGE
            try:
                sys.modules["mcmpy._launcher_assets"] = mod
                mesh._launcher_assets = mod
                _launcher._LAUNCHER_PAGE = None
                self.svc._static = _launcher._page_assets()
                status, ctype, payload, headers = self.call("GET", "/style.css")
                self.assertEqual((status, ctype), (200, "text/css"))
                self.assertEqual(headers["Content-Encoding"], "gzip")
                with open(os.path.join(ROOT, "launcher", "style.css"), "rb") as f:
                    self.assertEqual(gzip.decompress(payload), f.read())
                status, ctype, payload, headers = self.call("GET", "/favicon.svg")
                self.assertEqual((status, ctype), (200, "image/svg+xml"))
                self.assertNotIn("Content-Encoding", headers)
                self.assertIn(b"<svg", payload)
            finally:
                if old_module is None:
                    sys.modules.pop("mcmpy._launcher_assets", None)
                else:
                    sys.modules["mcmpy._launcher_assets"] = old_module
                if old_attr is None:
                    try:
                        delattr(mesh, "_launcher_assets")
                    except AttributeError:
                        pass
                else:
                    mesh._launcher_assets = old_attr
                _launcher._LAUNCHER_PAGE = old_cache

    def test_state_lists_only_started_apps_read_only(self):
        status, ctype, payload = self.call("GET", "/api/state")
        self.assertEqual((status, ctype), (200, "application/json"))
        doc = json.loads(payload)
        self.assertTrue(doc["ok"])
        self.assertEqual(doc["app"]["id"], "launcher")
        self.assertEqual(doc["app"]["port"], 80)
        self.assertFalse(doc["webui_auth"])
        self.assertTrue(doc["manager_managed_auth"])
        self.assertEqual(
            doc["apps"],
            [
                {
                    "id": "companions",
                    "name": "Companions",
                    "version": "1.0.0",
                    "description": "Companion manager",
                    "port": 8100,
                },
                {
                    "id": "cli",
                    "name": "CLI",
                    "version": "2.0.0",
                    "description": "Headless helper",
                    "port": None,
                },
            ],
        )
        self.assertIn("board", doc["device"])
        self.assertIn("version", doc["device"])
        self.assertIn("uptime_s", doc["device"])
        self.assertIn("boot_id", doc["device"])
        self.assertIn("wifi", doc)
        for method, path in (
            ("POST", "/api/apps/enable"),
            ("POST", "/api/apps/install"),
            ("POST", "/api/files/write"),
            ("POST", "/api/radio"),
            ("POST", "/api/security"),
        ):
            result = self.call(method, path, {})
            self.assertIn(result[0], (400, 404), path)

    def test_shared_auth_session_and_logout(self):
        auth.set_password("launcher-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        self.assertEqual(self.call("GET", "/mcmpy-ui.js")[0], 200)
        status, _ctype, payload = self.call(
            "POST", "/api/session", {"password": "wrong"}
        )
        self.assertEqual(status, 401)
        self.assertIn(b"Incorrect password", payload)
        status, _ctype, payload, headers = self.call(
            "POST", "/api/session", {"password": "launcher-secret"}
        )
        self.assertEqual(status, 200)
        token = json.loads(payload)["token"]
        self.assertIn("Set-Cookie", headers)
        cookie = {"cookie": "mcmpy_session=" + token}
        status, _ctype, payload = self.call("GET", "/api/state", headers=cookie)
        self.assertEqual(status, 200)
        doc = json.loads(payload)
        self.assertTrue(doc["webui_auth"])
        self.assertTrue(doc["manager_managed_auth"])
        refused = self.call("POST", "/api/security", {}, headers=cookie)
        self.assertEqual(refused[0], 400)
        self.assertIn(b"managed in manager mode", refused[2])
        status, _ctype, payload, headers = self.call(
            "DELETE", "/api/session", headers=cookie
        )
        self.assertEqual(status, 200)
        self.assertIn("Set-Cookie", headers)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_return_to_manager_and_restart_lifecycle(self):
        status, _ctype, payload = self.call("POST", "/api/manager", {})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {"ok": True, "reboot": True, "manager": True})
        self.assertTrue(self.svc.pending_manager)
        with mock.patch.object(_apps, "request_manager_boot") as boot:
            self.svc.reboot_now()
        boot.assert_called_once_with(reset=False)
        self.assertEqual(self.resets, [True])
        self.assertFalse(self.svc.pending_manager)

        status, _ctype, payload = self.call("POST", "/api/reboot", {})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload), {"ok": True, "reboot": True})
        self.assertTrue(self.svc.pending_reboot)
        with mock.patch.object(_apps, "request_manager_boot") as boot:
            self.svc.reboot_now()
        self.assertFalse(boot.called)
        self.assertEqual(self.resets, [True, True])


class LauncherServerTests(LauncherBase):
    def test_http_server_serves_launcher(self):
        async def run():
            self.svc.port = 0
            async def noop(**kwargs):
                return {}
            with mock.patch.object(web._net, "ensure_started", noop):
                server = await _launcher.start_launcher(self.svc)
            try:
                port = server.sockets[0].getsockname()[1]

                async def request(method, path, headers=None, body=b""):
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    hdrs = ["%s %s HTTP/1.1" % (method, path), "Host: localhost"]
                    if body:
                        hdrs.append("Content-Length: %d" % len(body))
                    for key, value in (headers or {}).items():
                        hdrs.append("%s: %s" % (key, value))
                    writer.write(("\r\n".join(hdrs) + "\r\n\r\n").encode() + body)
                    await writer.drain()
                    raw = await reader.read()
                    writer.close()
                    head, _, payload = raw.partition(b"\r\n\r\n")
                    status = int(head.split(b"\r\n")[0].decode().split(" ")[1])
                    return status, payload, head

                status, body, head = await request("GET", "/")
                self.assertEqual(status, 200)
                self.assertIn(b'data-mcmpy-page="launcher"', body)
                self.assertIn(b"mcmpy Launcher", body)
                status, body, head = await request("GET", "/api/state")
                self.assertEqual(status, 200)
                doc = json.loads(body)
                self.assertEqual([a["id"] for a in doc["apps"]], ["companions", "cli"])
                status, body, head = await request("GET", "/style.css")
                self.assertEqual(status, 200)
                self.assertIn(b"ETag: ", head)
                self.assertIn(b"Cache-Control: public, no-cache", head)
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
