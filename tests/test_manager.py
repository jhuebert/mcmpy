import asyncio
import base64
import gzip
import hashlib
import importlib.util
import json
import os
import re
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
from mcmpy import _manager as manager_mod  # noqa: E402
from mcmpy import boards as boards_mod  # noqa: E402


def b64(data):
    return base64.b64encode(data).decode()


def read_text(path):
    with open(path) as f:
        return f.read()


def make_manifest(app_id="demo", **overrides):
    doc = {
        "id": app_id,
        "name": "Demo App",
        "version": "1.0.0",
        "description": "Test app",
        "api_version": 1,
        "entry": "main",
        "files": [{"path": "__init__.py"}, {"path": "main.py"}],
    }
    doc.update(overrides)
    return json.dumps(doc).encode()


class ManagerBase(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.root = tempfile.mkdtemp(prefix="mcmpy-manager-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        self.reset_calls = []
        self.svc = manager_mod.ManagerService(
            root=self.root,
            reset_fn=lambda: self.reset_calls.append(1),
            manager_port=8080,
        )
        self.headers = {}
        self.session_token = ""

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.root, ignore_errors=True)

    def call(self, method, path, body=None, auth=True, headers=None):
        payload = b""
        if body is not None:
            payload = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
        hdrs = dict(self.headers)
        if headers:
            hdrs.update(headers)
        if auth and self.svc.initialized() and self.session_token:
            hdrs["cookie"] = "mcmpy_session=" + self.session_token
        return self.svc.dispatch(method, path, payload, hdrs)

    def json_call(self, method, path, body=None, auth=True, expect=200):
        result = self.call(method, path, body, auth=auth)
        status, ctype, payload = result[0], result[1], result[2]
        self.assertEqual(status, expect, payload)
        self.assertEqual(ctype, "application/json")
        doc = json.loads(payload)
        if expect == 200 and isinstance(doc, dict) and doc.get("token") and not (
            method == "POST" and path == "/api/session"
        ):
            self.session_token = doc["token"]
        return doc

    def setup_password(self, password="secret123"):
        self.password = password
        doc = self.json_call("POST", "/api/setup", {"password": password}, auth=False)
        self.session_token = doc["token"]
        return doc

    def write_chunk(self, path, data, offset=0, total=None, expect=200):
        if total is None:
            total = len(data)
        doc = self.json_call("POST", "/api/files/write", {
            "path": path,
            "offset": offset,
            "total_size": total,
            "data_b64": b64(data),
        }, expect=expect)
        return doc

    def install_app(self, app_id="demo", manifest=None, files=None):
        self.json_call("POST", "/api/apps/stage", {"id": app_id})
        if manifest is None:
            manifest = make_manifest(app_id)
        self.write_chunk("/apps/.staging/%s/app.json" % app_id, manifest)
        data = dict(files or {"main.py": b"def setup(app):\n    pass\n"})
        if "__init__.py" not in data and "__init__.mpy" not in data:
            data["__init__.py"] = b""
        for path, content in data.items():
            self.write_chunk("/apps/.staging/%s/%s" % (app_id, path), content)
        return self.json_call("POST", "/api/apps/install", {"id": app_id})


class ConfigScopingTests(ManagerBase):
    def test_app_scoped_and_global_config_paths(self):
        ctx = mesh.AppContext("webui", os.path.join(self.root, "apps", "webui"))
        self.assertEqual(
            ctx.config("hilltop").path,
            os.path.join(self.root, "config", "apps", "webui", "hilltop") + "/",
        )
        self.assertEqual(
            ctx.config_dir(),
            os.path.join(self.root, "config", "apps", "webui") + "/",
        )
        self.assertEqual(
            ctx.config_dir("hilltop"),
            os.path.join(self.root, "config", "apps", "webui", "hilltop") + "/",
        )
        self.assertEqual(
            mesh.radio.config().path,
            os.path.join(self.root, "config", "radio") + "/",
        )
        from mcmpy import net

        self.assertEqual(
            net.config().path,
            os.path.join(self.root, "config", "network") + "/",
        )
        self.assertEqual(
            self.svc.config().path,
            os.path.join(self.root, "config", "manager") + "/",
        )
        cfg = ctx.config("settings", label=mesh.Str("a"))
        cfg.label.set("b")
        saved = os.path.join(self.root, "config", "apps", "webui", "settings", "config.json")
        self.assertTrue(os.path.exists(saved))
        other = mesh.AppContext("other", os.path.join(self.root, "apps", "other"))
        self.assertEqual(other.config("settings", label=mesh.Str("")).label.get(), "")
        self.assertEqual(
            mesh.Config("settings").path,
            os.path.join(self.root, "config", "settings") + "/",
        )
        with open(saved) as f:
            self.assertEqual(json.load(f)["label"], "b")

    def test_radio_and_network_configs_stay_global_with_app_context(self):
        ctx = mesh.AppContext("webui", os.path.join(self.root, "apps", "webui"))
        self.assertEqual(
            ctx.config("local").path,
            os.path.join(self.root, "config", "apps", "webui", "local") + "/",
        )
        mesh.radio.config().sf.set(9)
        from mcmpy import net

        net.config().ap_ssid.set("my-ap")
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "radio", "config.json")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "network", "config.json")))
        self.assertEqual(mesh.radio.config().sf.get(), 9)
        self.assertEqual(net.config().ap_ssid.get(), "my-ap")


class ManagerAuthAndFileTests(ManagerBase):
    def test_static_ui_and_public_info(self):
        status, ctype, html, headers = self.call("GET", "/", auth=False)
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        self.assertNotIn("Content-Encoding", headers)
        self.assertIn(b'<link rel="stylesheet" href="style.css">', html)
        self.assertIn(b'<script src="app.js"></script>', html)
        self.assertIn(b'<link rel="icon" type="image/svg+xml" href="/favicon.svg">', html)
        for marker in (b"Apps", b"Files", b"Device", b"mcmpy Manager",
                       b"Restore backup", b"Extract zip",
                       b'id="mcTopbar"', b'id="mcNav"', b'id="viewTitle"', b'id="viewSubtitle"',
                       b'id="deviceMemoryBar"',
                       b"Storage and memory", b'id="newFileBtn"',
                       b'id="i-rename"', b'id="i-file-plus"',
                       b'id="i-wrap"', b'id="i-format"',
                       b'id="wifiMode"', b"STA only (fallback AP)",
                       b'id="viewWifi"', b'id="viewLora"', b'id="viewPower"',
                       b'id="loraForm"', b'id="powerForm"', b'id="powerWifiAutoStop"',
                       b'id="powerPreset"',
                       b'id="loraRxps"', b'id="loraCad"',
                       b'class="mc-check"', b"mc-check-field", b'class="mc-divider"'):
            self.assertIn(marker, html)
        self.assertNotIn(b'data-nav="configs"', html)
        self.assertNotIn(b"<style>", html)
        for removed in (
            b'id="sideConn"', b'id="pillConn"', b'id="connText"',
            b'id="loraIntThresh"', b'id="loraAgcReset"',
            b"appsActiveBadge", b"logoutBtn", b"pillDevice",
            b"pillStorage", b"pillMemory", b"data-mc-theme-choice",
            b'id="mobileNav"', b'class="mc-mobile-nav"', b'id="sideVersion"',
            b'id="rebootBar"', b'id="authScreen"', b'id="modalHost"',
        ):
            self.assertNotIn(removed, html)
        status, ctype, css, css_headers = self.call("GET", "/style.css", auth=False)
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertEqual(css_headers["Cache-Control"], "public, no-cache")
        status, _ctype, css304, css304_headers = self.call(
            "GET", "/style.css", auth=False,
            headers={"If-None-Match": css_headers["ETag"]},
        )
        self.assertEqual((status, css304), (304, b""))
        self.assertEqual(css304_headers["ETag"], css_headers["ETag"])
        self.assertIn(b".file-shell", css)
        self.assertIn(b"#powerNotice", css)
        self.assertIn(b"margin-top:12px", css)
        self.assertIn(b"progress-item.busy", css)
        self.assertIn(b"/mcmpy-ui.css", html)
        self.assertIn(b"/mcmpy-ui.js", html)
        self.assertIn(b'class="mc-app"', html)
        self.assertNotIn(b"mcmpy_manager_theme", html)
        status, _ctype, icon_svg, _ = self.call("GET", "/mcmpy-icons.svg", auth=False)
        self.assertEqual(status, 200)
        self.assertIn(b"mc-close", icon_svg)
        status, _ctype, shared_css, _ = self.call("GET", "/mcmpy-ui.css", auth=False)
        self.assertEqual(status, 200)
        shared_css = gzip.decompress(shared_css) if shared_css[:2] == b"\x1f\x8b" else shared_css
        self.assertIn(b"input:not([type=\"checkbox\"])", shared_css)
        self.assertIn(b'[data-mc-theme="dark"]', shared_css)
        self.assertIn(b".mc-dialog", shared_css)
        self.assertIn(b".editor-body:focus-within::after", css)
        self.assertIn(b".editor-body.wrap textarea", css)
        self.assertIn(b".file-row:hover .name-rename", css)
        self.assertIn(b".editor textarea:focus", css)
        editor_z = int(re.search(rb"\.editor\{[^}]*z-index:(\d+)", css).group(1))
        self.assertGreater(editor_z, 0)
        status, ctype, js, _js_headers = self.call("GET", "/app.js", auth=False)
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (b"HttpTransport", b"readZipFile", b"backupApp", b"rebootDevice",
                       b"fmtCapacityKb", b"heapUsage", b"sideVersion",
                       b"async function newFile", b"name-rename", b'icon("rename")',
                       b"isJsonPath", b"editorWrap", b"editorFormat",
                       b"mcmpy_manager_wrap", b"Invalid JSON: ",
                       b'value=state.files.path||"/"',
                       b"McmpyUI.topbar(", b"showManager:false",
                       b"showLauncher:false", b"data-mcmpy-page=\"launcher\"",
                       b"McmpyUI.nav(", b"McmpyUI.authFlow(",
                       b"McmpyUI.dialog(", b"McmpyUI.restartNotice(",
                       b"McmpyUI.unsaved("):
            self.assertIn(marker, js)
        self.assertNotIn(b"Manager port", js)
        self.assertNotIn(b"Web Bluetooth", js)
        self.assertNotIn(b"BleTransport", js)
        self.assertNotIn(b"rollbackApp", js)
        self.assertNotIn(b"/api/apps/rollback", js)
        self.assertNotIn(b"Rollback available", js)
        self.assertIn(b"/api/firmware/rollback", js)
        lowered = (html + css + js).lower()
        for marker in (b"cdn.", b"googleapis", b"unpkg", b"jsdelivr", b"https://"):
            self.assertNotIn(marker, lowered)
        info = self.json_call("GET", "/api/info", auth=False)
        self.assertFalse(info["initialized"])
        self.assertNotIn("features", info)
        self.assertEqual(info["device"]["api_version"], mesh.API_VERSION)
        self.assertIn("flash_mb", info["device"])
        self.assertIn("ram_kb", info["device"])
        self.assertIn("psram_mb", info["device"])
        self.assertIn("free_bytes", info["memory"])
        self.assertNotIn("sta_ssid", info["network"])
        self.assertNotIn("ap_ssid", info["network"])
        self.assertNotIn("sta_password_set", info["network"])
        status, ctype, payload, _headers = self.call("GET", "/favicon.svg", auth=False)
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertIn(b"<svg", payload)
        status, ctype, payload, _headers = self.call("GET", "/favicon.ico", auth=False)
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertIn(b"<svg", payload)

    def test_device_specs_and_memory_info(self):
        profile = {"id": "xiao_s3_wio", "flash_mb": 8, "ram_kb": 512, "psram_mb": 8}

        class FakeGc:
            @staticmethod
            def mem_free():
                return 120000

            @staticmethod
            def mem_alloc():
                return 30000

        with mock.patch.object(boards_mod, "embedded_profile", return_value=profile), \
                mock.patch.dict(sys.modules, {"gc": FakeGc}):
            info = self.json_call("GET", "/api/info", auth=False)
        self.assertEqual(info["device"]["flash_mb"], 8)
        self.assertEqual(info["device"]["ram_kb"], 512)
        self.assertEqual(info["device"]["psram_mb"], 8)
        self.assertEqual(
            info["memory"],
            {"free_bytes": 120000, "used_bytes": 30000, "total_bytes": 150000},
        )

    def test_setup_auth_and_password_change(self):
        doc = self.json_call("GET", "/api/files/list?path=/", auth=False, expect=401)
        self.assertEqual(doc["error"], "setup required")
        self.json_call("POST", "/api/setup", {"password": "short"}, auth=False, expect=400)
        self.setup_password()
        self.assertTrue(self.svc.initialized())
        self.json_call("POST", "/api/setup", {"password": "another1"}, auth=False, expect=400)
        self.json_call("GET", "/api/state", auth=False, expect=401)
        status, _ct, _p = self.svc.dispatch(
            "GET", "/api/state", b"", {"cookie": "mcmpy_session=wrong"}
        )
        self.assertEqual(status, 401)
        status, _ct, payload = self.svc.dispatch(
            "GET", "/api/state", b"", {"cookie": "mcmpy_session=" + self.session_token}
        )
        self.assertEqual(status, 200, payload)
        state = json.loads(payload)
        self.assertTrue(state["authenticated"])
        self.assertEqual(state["enabled_apps"], [])
        self.assertIn("sta_ssid", state["network"])
        info_public = self.json_call("GET", "/api/info", auth=False)
        self.assertFalse(info_public["authenticated"])
        self.assertNotIn("sta_ssid", info_public["network"])
        info_auth = self.json_call("GET", "/api/info")
        self.assertTrue(info_auth["authenticated"])
        self.assertIn("sta_ssid", info_auth["network"])
        self.assertEqual(info_auth["enabled_apps"], [])
        self.json_call("POST", "/api/security", {"current": "no", "new_password": "newsecret"}, expect=400)
        old_token = self.session_token
        changed = self.json_call("POST", "/api/security", {"current": self.password, "new_password": "newsecret"})
        self.session_token = changed["token"]
        status, _ct, _p = self.svc.dispatch(
            "GET", "/api/state", b"", {"cookie": "mcmpy_session=" + old_token}
        )
        self.assertEqual(status, 401)
        self.password = "newsecret"
        self.json_call("GET", "/api/state")
        saved = os.path.join(self.root, "config", "manager", "config.json")
        with open(saved) as f:
            doc = json.load(f)
        self.assertNotIn("password", doc)
        self.assertEqual(len(doc["password_salt"]), 32)
        self.assertEqual(len(doc["password_hash"]), 64)
        self.assertNotIn("newsecret", json.dumps(doc))

    def test_file_operations_chunks_checksums_and_traversal(self):
        self.setup_password()
        self.json_call("POST", "/api/files/mkdir", {"path": "/notes"})
        self.json_call("POST", "/api/files/mkdir", {"path": "/notes"}, expect=400)
        self.json_call("POST", "/api/files/mkdir", {"path": "/../../etc"}, expect=400)
        data = b"hello world\n" * 1000
        digest = hashlib.sha256(data).hexdigest()
        first = self.write_chunk("/notes/a.txt", data[:4096], offset=0, total=len(data))
        self.assertFalse(first["final"])
        self.json_call("POST", "/api/files/write", {
            "path": "/notes/a.txt",
            "offset": 4095,
            "total_size": len(data),
            "data_b64": b64(data[4095:8192]),
        }, expect=400)
        self.json_call("POST", "/api/files/write", {
            "path": "/notes/a.txt",
            "offset": 4096,
            "total_size": len(data),
            "data_b64": b64(data[4096:]),
            "sha256": "0" * 64,
        }, expect=400)
        # A failed checksum removes the upload temp.
        self.assertFalse(os.path.exists(os.path.join(self.root, "notes", "a.txt")))
        self.write_chunk("/notes/a.txt", data[:4096], offset=0, total=len(data))
        last = self.write_chunk("/notes/a.txt", data[4096:], offset=4096, total=len(data))
        self.assertTrue(last["final"])
        self.assertEqual(last["sha256"], digest)
        doc = self.json_call("GET", "/api/files/list?path=/notes")
        self.assertEqual([e["name"] for e in doc["entries"]], ["a.txt"])
        self.assertEqual(doc["entries"][0]["size"], len(data))
        self.assertEqual(doc["entries"][0]["type"], "file")
        doc = self.json_call("GET", "/api/files/read?path=/notes/a.txt&offset=500&length=100")
        self.assertEqual(base64.b64decode(doc["data_b64"]), data[500:600])
        self.assertFalse(doc["eof"])
        self.assertEqual(doc["size"], len(data))
        # Empty file.
        empty = self.write_chunk("/notes/empty.txt", b"", offset=0, total=0)
        self.assertTrue(empty["final"])
        self.assertEqual(empty["sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(self.json_call("GET", "/api/files/stat?path=/notes/empty.txt")["entry"]["size"], 0)
        # Rename, copy, recursive delete.
        self.json_call("POST", "/api/files/rename", {"from": "/notes", "to": "/docs"})
        self.json_call("POST", "/api/files/rename", {"from": "/missing", "to": "/nope"}, expect=404)
        self.json_call("POST", "/api/files/copy", {"from": "/docs", "to": "/docs2"})
        self.assertTrue(os.path.exists(os.path.join(self.root, "docs2", "a.txt")))
        self.json_call("POST", "/api/files/copy", {"from": "/docs", "to": "/docs/inside"}, expect=400)
        self.json_call("POST", "/api/files/delete", {"paths": ["/docs2"]})
        self.assertFalse(os.path.exists(os.path.join(self.root, "docs2")))
        self.json_call("POST", "/api/files/delete", {"paths": ["/"]}, expect=400)
        # Writing over a directory is rejected rather than replacing the tree.
        self.json_call("POST", "/api/files/mkdir", {"path": "/docs/sub"})
        self.json_call("POST", "/api/files/write", {
            "path": "/docs/sub",
            "offset": 0,
            "total_size": 1,
            "data_b64": b64(b"x"),
        }, expect=400)
        self.json_call("GET", "/api/files/read?path=/../../etc/passwd", expect=400)
        self.json_call("GET", "/api/files/list?path=/missing", expect=404)
        self.assertEqual(self.call("GET", "/api/files/read?path=/notes/a.txt")[0], 404)

    def test_reboot_flag(self):
        self.setup_password()
        self.json_call("POST", "/api/reboot", {})
        self.assertTrue(self.svc.pending_reboot)
        self.svc.reboot_now()
        self.assertEqual(self.reset_calls, [1])

    def test_manager_tick_boosts_after_activity(self):
        from mcmpy import power

        power.config().idle_tick_ms.set(500)
        with mock.patch.object(manager_mod, "_mono_ms", return_value=1000):
            self.assertEqual(self.svc.loop_tick_ms(), 200)
            self.svc.dispatch("GET", "/api/info")
            self.assertEqual(self.svc._activity_ms, 1000)
            self.assertEqual(self.svc.loop_tick_ms(), 10)
        with mock.patch.object(manager_mod, "_mono_ms", return_value=3500):
            self.assertEqual(self.svc.loop_tick_ms(), 200)


class ManagerPowerTests(ManagerBase):
    def test_power_toggle_and_tuning_settings(self):
        self.setup_password()
        state = self.json_call("GET", "/api/state")
        self.assertFalse(state["power"]["wifi_auto_stop"])
        self.assertEqual(state["power"]["network_required"], [])
        self.assertEqual(state["power"]["wifi_boot_window_ms"], 120000)
        self.assertEqual(state["power"]["wifi_idle_ms"], 120000)
        self.assertEqual(state["power"]["cpu_max_mhz"], 240)
        self.assertEqual(state["power"]["idle_tick_ms"], 5)
        self.assertEqual(state["power"]["preset"], "custom")
        presets = {item["id"]: item for item in state["power"]["presets"]}
        self.assertEqual(
            list(presets),
            ["plugged_in", "battery", "min_power", "fast", "max_performance"],
        )
        res = self.json_call("POST", "/api/power", presets["battery"]["values"])
        self.assertEqual(res["power"]["preset"], "battery")
        self.assertTrue(res["power"]["wifi_auto_stop"])
        self.assertEqual(res["power"]["idle_tick_ms"], 500)
        res = self.json_call("POST", "/api/power", {"ble_lat": 3})
        self.assertEqual(res["power"]["preset"], "custom")
        info = self.json_call("GET", "/api/info", auth=False)
        self.assertNotIn("power", info)
        # Network-required app installs, shows its manifest flag, and can run
        # alongside power saving (the app keeps WiFi up).
        res = self.install_app(
            "netapp", manifest=make_manifest("netapp", api_version=2, network="required")
        )
        self.assertTrue(res["ok"])
        app = self.json_call("GET", "/api/apps")["apps"][0]
        self.assertEqual(app["manifest"]["network"], "required")
        self.json_call("POST", "/api/apps/enable", {"id": "netapp"})
        res = self.json_call("POST", "/api/power", {"wifi_auto_stop": True})
        self.assertTrue(res["power"]["wifi_auto_stop"])
        self.assertEqual(res["power"]["network_required"], ["netapp"])
        saved = os.path.join(self.root, "config", "power", "config.json")
        with open(saved) as f:
            self.assertTrue(json.load(f)["wifi_auto_stop"])
        self.json_call("POST", "/api/power", {"wifi_auto_stop": False})
        with open(saved) as f:
            self.assertFalse(json.load(f)["wifi_auto_stop"])
        self.json_call("POST", "/api/power", {"wifi_auto_stop": "bogus"}, expect=400)
        self.json_call("POST", "/api/power", {"cpu_max_mhz": 80}, expect=200)
        # Tuning fields persist together; max auto-clamps min.
        res = self.json_call("POST", "/api/power", {
            "cpu_max_mhz": 80,
            "cpu_min_mhz": 80,
            "idle_tick_ms": 50,
            "cpu_light_sleep": True,
            "ble_adv_ms": 1000,
            "ble_conn_ms": 200,
            "ble_lat": 4,
            "ble_sync_ms": 30,
            "ble_quiet_s": 5,
            "ble_sleep": True,
        })
        power = res["power"]
        self.assertEqual(power["cpu_max_mhz"], 80)
        self.assertEqual(power["cpu_min_mhz"], 80)
        self.assertEqual(power["idle_tick_ms"], 50)
        self.assertTrue(power["cpu_light_sleep"])
        self.assertEqual(power["ble_adv_ms"], 1000)
        self.assertEqual(power["ble_conn_ms"], 200)
        self.assertEqual(power["ble_lat"], 4)
        self.assertEqual(power["ble_sync_ms"], 30)
        self.assertEqual(power["ble_quiet_s"], 5)
        self.assertTrue(power["ble_sleep"])
        with open(saved) as f:
            doc = json.load(f)
        self.assertEqual(doc["cpu_max_mhz"], 80)
        self.assertEqual(doc["ble_adv_ms"], 1000)
        self.json_call("POST", "/api/power", {"cpu_min_mhz": 240}, expect=400)
        self.json_call("POST", "/api/power", {"cpu_max_mhz": 241}, expect=400)
        self.json_call("POST", "/api/power", {"idle_tick_ms": 0}, expect=400)
        self.json_call("POST", "/api/power", {"ble_adv_ms": 10}, expect=400)

    def test_boot_runs_network_required_app_with_wifi_auto_stop(self):
        self.setup_password()
        self.install_app(
            "netapp", manifest=make_manifest("netapp", api_version=2, network="required")
        )
        self.json_call("POST", "/api/apps/enable", {"id": "netapp"})
        from mcmpy import power as power_mod

        power_mod.save_wifi_auto_stop(True)
        dec = _apps.boot_decision(
            apps_dir=self.svc._apps_dir(), check_button=False
        )
        self.assertEqual(dec["mode"], "apps")
        self.assertEqual([a["app"] for a in dec["apps"]], ["netapp"])
        self.assertEqual(_apps.app_boot_state("netapp")["failures"], 1)
        power_mod.save_wifi_auto_stop(False)

    def test_wifi_pm_and_tx_power_settings(self):
        self.setup_password()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["network"]["wifi_pm"], "min_modem")
        self.assertEqual(state["network"]["wifi_tx_power"], 0.0)
        res = self.json_call("POST", "/api/wifi", {"wifi_pm": "max_modem", "wifi_tx_power": 12.5})
        self.assertTrue(res["ok"])
        self.assertFalse(res["reboot_required"])
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["network"]["wifi_pm"], "max_modem")
        self.assertEqual(state["network"]["wifi_tx_power"], 12.5)
        self.json_call("POST", "/api/wifi", {"wifi_pm": "bogus"}, expect=400)
        self.json_call("POST", "/api/wifi", {"wifi_tx_power": 21}, expect=400)

    def test_radio_rx_gain_setting(self):
        self.setup_password()
        res = self.json_call("POST", "/api/radio", {"rx_boosted_gain": False})
        self.assertIn("rx_boosted_gain", res["radio"])
        self.assertFalse(res["radio"]["rx_boosted_gain"])
        state = self.json_call("GET", "/api/state")
        self.assertFalse(state["radio"]["rx_boosted_gain"])

    def test_save_radio_reinitializes_sleeping_radio(self):
        self.setup_password()
        from mcmpy import radio as radio_mod

        old_init = radio_mod.init
        old_initialized = radio_mod._initialized
        old_profile = radio_mod._profile
        calls = []
        radio_mod._initialized = True
        radio_mod._profile = {"id": "test-board"}
        radio_mod.init = lambda *args, **kwargs: calls.append((args, kwargs))
        try:
            res = self.json_call("POST", "/api/radio", {"rx_boosted_gain": False})
            self.assertTrue(res["ok"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1], {"profile": {"id": "test-board"}})
        finally:
            radio_mod.init = old_init
            radio_mod._initialized = old_initialized
            radio_mod._profile = old_profile

    def test_manifest_port_metadata_and_validation(self):
        self.setup_password()
        self.install_app("web", manifest=make_manifest("web", port=8123))
        doc = self.json_call("GET", "/api/apps")
        app = doc["apps"][0]
        self.assertEqual(app["port"], 8123)
        self.assertEqual(app["manifest"]["port"], 8123)
        self.json_call("POST", "/api/apps/stage", {"id": "bad"})
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", port=80))
        self.write_chunk("/apps/.staging/bad/__init__.py", b"")
        self.write_chunk("/apps/.staging/bad/main.py", b"def setup(app):\n    pass\n")
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", port="8100"))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)

    def test_manifest_network_validation(self):
        from mcmpy import _apps as apps_mod

        manifest = {
            "id": "badnet",
            "name": "Bad net",
            "version": "1.0.0",
            "api_version": 2,
            "entry": "main",
            "files": [{"path": "__init__.py"}, {"path": "main.py"}],
            "network": "bogus",
        }
        with self.assertRaises(ValueError):
            apps_mod.validate_manifest(manifest, "badnet")
        manifest["network"] = "required"
        self.assertEqual(apps_mod.validate_manifest(manifest, "badnet")["network"], "required")

class ManagerAppTests(ManagerBase):
    def test_install_enable_disable_uninstall_and_configs(self):
        self.setup_password()
        res = self.install_app("demo")
        self.assertTrue(res["ok"])
        self.assertEqual(res["enabled"], [])
        self.assertFalse(res["reboot_required"])
        doc = self.json_call("GET", "/api/apps")
        self.assertEqual([a["id"] for a in doc["apps"]], ["demo"])
        app = doc["apps"][0]
        self.assertTrue(app["valid"])
        self.assertEqual(app["manifest"]["entry"], "main")
        self.assertFalse(app["enabled"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", ".staging", "demo")))
        self.write_chunk("/config/apps/demo/node1/config.json", b'{"x": 1}\n')
        res = self.json_call("POST", "/api/apps/enable", {"id": "demo"})
        self.assertTrue(res["reboot_required"])
        self.assertEqual(res["enabled_apps"], ["demo"])
        self.assertTrue(res["enabled"])
        registry = json.loads(read_text(os.path.join(self.root, "config", "manager", "apps.json")))
        self.assertEqual(registry["enabled"], ["demo"])
        # Upgrade with a second version, keep config and drop the old app files.
        self.json_call("POST", "/api/apps/stage", {"id": "demo"})
        self.write_chunk("/apps/.staging/demo/app.json", make_manifest(version="2.0.0"))
        self.write_chunk("/apps/.staging/demo/__init__.py", b"")
        self.write_chunk("/apps/.staging/demo/main.py", b"def setup(app):\n    pass\n")
        res = self.json_call("POST", "/api/apps/install", {"id": "demo"})
        self.assertTrue(res["reboot_required"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", ".previous")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", ".staging", "demo.old")))
        self.assertEqual(read_text(os.path.join(self.root, "apps", "demo", "main.py")), "def setup(app):\n    pass\n")
        self.assertEqual(read_text(os.path.join(self.root, "config", "apps", "demo", "node1", "config.json")), '{"x": 1}\n')
        doc = self.json_call("GET", "/api/apps")
        self.assertNotIn("has_previous", doc["apps"][0])
        self.json_call("POST", "/api/apps/rollback", {"id": "demo"}, expect=404)
        # A second app can be enabled independently.
        other = self.install_app("other")
        self.assertTrue(other["ok"])
        res = self.json_call("POST", "/api/apps/enable", {"id": "other"})
        self.assertEqual(res["enabled_apps"], ["demo", "other"])
        res = self.json_call("POST", "/api/apps/disable", {"id": "demo"})
        self.assertEqual(res["enabled_apps"], ["other"])
        # Uninstall without configs keeps data.
        self.json_call("POST", "/api/apps/uninstall", {"id": "demo", "delete_configs": False})
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", "demo")))
        self.assertEqual(self.json_call("GET", "/api/apps")["enabled"], ["other"])
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "apps", "demo", "node1", "config.json")))
        # Reinstall and uninstall with configs.
        self.install_app("demo")
        self.json_call("POST", "/api/apps/uninstall", {"id": "demo", "delete_configs": True})
        self.assertFalse(os.path.exists(os.path.join(self.root, "config", "apps", "demo")))

    def test_app_metadata_cache_and_invalidation(self):
        self.setup_password()
        self.install_app("demo")
        with mock.patch.object(
            _apps, "list_apps", wraps=_apps.list_apps
        ) as list_apps:
            first = self.json_call("GET", "/api/apps")
            self.assertEqual(len(first["apps"]), 1)
            size = first["apps"][0]["size"]
            self.assertGreater(size, 0)
            self.assertEqual(list_apps.call_count, 1)
            self.json_call("GET", "/api/apps")
            self.assertEqual(list_apps.call_count, 1)

            enabled = self.json_call("POST", "/api/apps/enable", {"id": "demo"})
            self.assertEqual(enabled["enabled_apps"], ["demo"])
            self.json_call("GET", "/api/apps")
            state = self.json_call("GET", "/api/state")
            self.assertEqual(state["enabled_apps"], ["demo"])
            # Enabling changes registry state but does not rescan app files.
            self.assertEqual(list_apps.call_count, 1)

            self.write_chunk("/apps/demo/extra.txt", b"1234")
            updated = self.json_call("GET", "/api/apps")
            self.assertEqual(updated["apps"][0]["size"], size + 4)
            self.assertEqual(list_apps.call_count, 2)

            self.write_chunk("/notes/x.txt", b"1")
            self.json_call("GET", "/api/apps")
            self.assertEqual(list_apps.call_count, 2)

    def test_app_manifest_and_registry_file_edits_invalidate_caches(self):
        self.setup_password()
        self.install_app("demo")
        self.json_call("POST", "/api/apps/enable", {"id": "demo"})
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["power"]["network_required"], [])

        self.write_chunk(
            "/apps/demo/app.json", make_manifest("demo", network="required")
        )
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["power"]["network_required"], ["demo"])

        self.write_chunk("/apps/demo/app.json", make_manifest("demo"))
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["power"]["network_required"], [])

        self.write_chunk(
            "/config/manager/apps.json",
            json.dumps({"version": 1, "enabled": [], "apps": {}}).encode(),
        )
        apps = self.json_call("GET", "/api/apps")
        self.assertEqual(apps["enabled"], [])
        self.assertFalse(apps["apps"][0]["enabled"])

    def test_backup_restore_and_manifest_validation(self):
        self.setup_password()
        # Missing API version field.
        self.json_call("POST", "/api/apps/stage", {"id": "bad"})
        self.write_chunk("/apps/.staging/bad/app.json", json.dumps({"id": "bad", "name": "Bad", "version": "1"}).encode())
        self.write_chunk("/apps/.staging/bad/__init__.py", b"")
        self.write_chunk("/apps/.staging/bad/main.py", b"x=1\n")
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Too new API.
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", api_version=mesh.API_VERSION + 1))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Legacy feature field is no longer part of the manifest schema.
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", features=["wifi"]))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Wrong manifest id.
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("other"))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Entry must omit the source/compiled extension.
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", entry="main.py"))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Missing entry file.
        self.write_chunk("/apps/.staging/bad/app.json", make_manifest("bad", entry="missing"))
        self.json_call("POST", "/api/apps/install", {"id": "bad"}, expect=400)
        # Greedy/hyphenated app ids are invalid package names.
        self.json_call("POST", "/api/apps/enable", {"id": "../x"}, expect=400)
        self.json_call("POST", "/api/apps/disable", {"id": "bad-id"}, expect=400)
        # Valid install + config, stage a backup as the UI would.
        self.install_app("demo")
        self.write_chunk("/config/apps/demo/settings/config.json", b'{"keep": true}\n')
        self.json_call("POST", "/api/apps/stage", {"id": "demo", "restore_configs": True})
        self.write_chunk("/apps/.staging/demo/app.json", make_manifest(version="9.0.0"))
        self.write_chunk("/apps/.staging/demo/__init__.py", b"")
        self.write_chunk("/apps/.staging/demo/main.py", b"def setup(app):\n    pass\n")
        self.write_chunk("/config/apps/.staging/demo/settings/config.json", b'{"keep": false}\n')
        res = self.json_call("POST", "/api/apps/install", {"id": "demo", "restore_configs": True})
        self.assertEqual(res["manifest"]["version"], "9.0.0")
        self.assertEqual(read_text(os.path.join(self.root, "apps", "demo", "main.py")), "def setup(app):\n    pass\n")
        self.assertEqual(
            read_text(os.path.join(self.root, "config", "apps", "demo", "settings", "config.json")),
            '{"keep": false}\n',
        )

    def test_install_accepts_compiled_package(self):
        self.setup_password()
        res = self.install_app("demo", files={"__init__.mpy": b"", "main.mpy": b"compiled"})
        self.assertTrue(res["ok"])
        self.assertEqual(res["manifest"]["entry"], "main")
        doc = self.json_call("GET", "/api/apps")
        app = doc["apps"][0]
        self.assertTrue(app["valid"])
        self.assertEqual(app["manifest"]["entry"], "main")
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps", "demo", "main.mpy")))

    def test_entry_resolution_prefers_source(self):
        apps_dir = os.path.join(self.root, "apps")
        app_dir = os.path.join(apps_dir, "demo")
        os.makedirs(app_dir)
        with open(os.path.join(app_dir, "main.py"), "w") as f:
            f.write("print('source')\n")
        with open(os.path.join(app_dir, "main.mpy"), "wb") as f:
            f.write(b"compiled")
        self.assertEqual(
            _apps.resolve_entry_path(app_dir, "main"),
            os.path.join(app_dir, "main.py"),
        )
        os.remove(os.path.join(app_dir, "main.py"))
        self.assertEqual(
            _apps.resolve_entry_path(app_dir, "main"),
            os.path.join(app_dir, "main.mpy"),
        )

    def test_wifi_config(self):
        self.setup_password()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["network"]["ap_ssid"], "mcmpy-manager")
        self.assertEqual(state["network"]["mode"], "sta_ap")
        self.assertTrue(state["network"]["ap_password_set"])
        self.assertEqual(state["network"]["sta_hostname"], "mcmpy-manager")
        res = self.json_call("POST", "/api/wifi", {
            "mode": "sta",
            "sta_ssid": "TestNet",
            "sta_password": "wifi-secret",
            "sta_hostname": "mcmpy-test",
            "ap_ssid": "my-ap",
            "ap_password": "my-ap-secret",
        })
        self.assertTrue(res["reboot_required"])
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["network"]["mode"], "sta")
        self.assertEqual(state["network"]["sta_ssid"], "TestNet")
        self.assertTrue(state["network"]["sta_password_set"])
        self.assertEqual(state["network"]["ap_ssid"], "my-ap")
        saved = os.path.join(self.root, "config", "network", "config.json")
        with open(saved) as f:
            doc = json.load(f)
        self.assertEqual(doc["mode"], "sta")
        self.assertEqual(doc["sta_password"], "wifi-secret")
        self.assertEqual(doc["ap_password"], "my-ap-secret")
        # Mode validation and STA-only SSID requirement.
        self.json_call("POST", "/api/wifi", {"mode": "bogus"}, expect=400)
        self.json_call("POST", "/api/wifi", {"mode": "sta", "sta_ssid": ""}, expect=400)
        res = self.json_call("POST", "/api/wifi", {"mode": "ap"})
        self.assertTrue(res["reboot_required"])
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["network"]["mode"], "ap")
        with open(saved) as f:
            doc = json.load(f)
        self.assertEqual(doc["mode"], "ap")
        self.assertEqual(doc["sta_ssid"], "TestNet")
        self.assertEqual(doc["sta_password"], "wifi-secret")
        self.assertEqual(doc["ap_password"], "my-ap-secret")
        # Omitted or masked password keeps the saved value.
        self.json_call("POST", "/api/wifi", {"sta_ssid": "Other", "sta_password": "***", "mode": "sta_ap"})
        with open(saved) as f:
            doc = json.load(f)
        self.assertEqual(doc["sta_password"], "wifi-secret")
        self.assertEqual(doc["mode"], "sta_ap")
        self.json_call("POST", "/api/wifi", {"ap_ssid": "my-ap", "ap_password": "short"}, expect=400)
        self.json_call("POST", "/api/wifi", {"ap_ssid": "my-ap", "ap_password": ""}, expect=400)
        # WiFi scan reports unavailable cleanly on CPython.
        status, _ct, _p = self.call("GET", "/api/wifi/scan")
        self.assertEqual(status, 400)


    def test_radio_config(self):
        self.setup_password()
        state = self.json_call("GET", "/api/state")
        radio = state["radio"]
        self.assertEqual(radio["freq_mhz"], 869.618)
        self.assertEqual(radio["freq_khz"], 869618)
        self.assertEqual(radio["bw_khz"], 62.5)
        self.assertEqual(radio["sf"], 8)
        self.assertEqual(radio["cr"], 5)
        self.assertEqual(radio["tx_power"], 22)
        self.assertEqual(radio["preamble"], 0)
        self.assertEqual(radio["preamble_effective"], 32)
        self.assertTrue(radio["preamble_auto"])
        self.assertEqual(radio["tx_duty_cycle"], 50.0)
        self.assertTrue(radio["cad_enabled"])
        self.assertEqual(radio["rx_power_saving"], "off")
        self.assertEqual(radio["rx_power_saving_rx_us"], 0)
        self.assertEqual(radio["rx_power_saving_sleep_us"], 0)
        self.assertFalse(radio["initialized"])
        res = self.json_call("POST", "/api/radio", {
            "freq_mhz": 915.0,
            "bw_khz": 125.0,
            "sf": 9,
            "cr": 6,
            "tx_power": 17,
            "preamble": 16,
            "tx_duty_cycle": 10.0,
            "cad_enabled": False,
            "rx_power_saving": "conservative",
        })
        self.assertTrue(res["ok"])
        self.assertFalse(res["applied"])
        self.assertIn("radio", res)
        state = self.json_call("GET", "/api/state")
        radio = state["radio"]
        self.assertEqual(radio["freq_khz"], 915000)
        self.assertEqual(radio["bw_khz"], 125.0)
        self.assertEqual(radio["sf"], 9)
        self.assertEqual(radio["cr"], 6)
        self.assertEqual(radio["tx_power"], 17)
        self.assertEqual(radio["preamble"], 16)
        self.assertEqual(radio["preamble_effective"], 16)
        self.assertFalse(radio["preamble_auto"])
        self.assertEqual(radio["tx_duty_cycle"], 10.0)
        self.assertFalse(radio["cad_enabled"])
        self.assertEqual(radio["rx_power_saving"], "conservative")
        self.assertGreater(radio["rx_power_saving_rx_us"], 0)
        self.assertGreater(radio["rx_power_saving_sleep_us"], 0)
        saved = os.path.join(self.root, "config", "radio", "config.json")
        with open(saved) as f:
            doc = json.load(f)
        self.assertEqual(doc["freq_khz"], 915000)
        self.assertEqual(doc["bw_hz"], 125000)
        self.assertEqual(doc["sf"], 9)
        self.assertEqual(doc["cr"], 6)
        self.assertEqual(doc["tx_power"], 17)
        self.assertEqual(doc["preamble"], 16)
        self.assertEqual(doc["tx_duty_cycle"], 10.0)
        self.assertFalse(doc["cad_enabled"])
        self.assertEqual(doc["rx_power_saving"], "conservative")
        # Validation rejects bad values and invalid RXPS geometry unchanged.
        self.json_call("POST", "/api/radio", {"sf": 99}, expect=400)
        self.json_call("POST", "/api/radio", {"bw_khz": 63.0}, expect=400)
        self.json_call("POST", "/api/radio", {"bw_hz": 12345}, expect=400)
        self.json_call("POST", "/api/radio", {"tx_duty_cycle": 0}, expect=400)
        self.json_call("POST", "/api/radio", {"rx_power_saving": "bogus"}, expect=400)
        self.json_call(
            "POST", "/api/radio", {"preamble": 8, "rx_power_saving": "balanced"}, expect=400
        )
        radio = self.json_call("GET", "/api/state")["radio"]
        self.assertEqual(radio["sf"], 9)
        self.assertEqual(radio["preamble"], 16)
        self.assertEqual(radio["rx_power_saving"], "conservative")


class AppLauncherTests(ManagerBase):
    def _write_app(self, app_id, source, version="1.0.0"):
        apps_dir = os.path.join(self.root, "apps")
        app_dir = os.path.join(apps_dir, app_id)
        os.makedirs(app_dir, exist_ok=True)
        manifest = {
            "id": app_id, "name": app_id, "version": version,
            "api_version": 1, "entry": "main",
            "files": [{"path": "__init__.py"}, {"path": "main.py"}],
        }
        with open(os.path.join(app_dir, "app.json"), "w") as f:
            json.dump(manifest, f)
        with open(os.path.join(app_dir, "__init__.py"), "w") as f:
            f.write("")
        with open(os.path.join(app_dir, "main.py"), "w") as f:
            f.write(source)
        return apps_dir

    def test_boot_decision_flag_failures_and_quarantine(self):
        apps_dir = self._write_app("demo", "def setup(app):\n    pass\n")
        _apps.set_app_enabled("demo", True, apps_dir)
        dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
        self.assertEqual(dec["mode"], "apps")
        self.assertEqual([a["app"] for a in dec["apps"]], ["demo"])
        self.assertEqual(dec["apps"][0]["manifest"]["id"], "demo")
        self.assertEqual(_apps.app_boot_state("demo")["failures"], 1)
        _apps.mark_app_healthy("demo")
        self.assertEqual(_apps.app_boot_state("demo")["failures"], 0)
        # Three failed starts quarantine only that app.
        for _ in range(3):
            dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
            self.assertEqual(dec["mode"], "apps")
            _apps.record_app_failure("demo", "boom")
        state = _apps.app_boot_state("demo")
        self.assertTrue(state["faulted"])
        self.assertEqual(state["failures"], _apps.MAX_BOOT_FAILURES)
        self.assertEqual(state["error"], "boom")
        dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
        self.assertEqual(dec["mode"], "manager")
        self.assertEqual(dec["reason"], "boot_failures")
        # Re-enabling clears quarantine.
        _apps.set_app_enabled("demo", True, apps_dir)
        self.assertFalse(_apps.app_boot_state("demo")["faulted"])
        # Flag wins and is consumed.
        self.assertTrue(_apps.request_manager_boot(reset=False))
        dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
        self.assertEqual(dec["mode"], "manager")
        self.assertEqual(dec["reason"], "flag")
        dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
        self.assertEqual(dec["mode"], "apps")

    def test_load_app_scopes_config_and_rolls_back_failed_setup(self):
        apps_dir = self._write_app(
            "demo",
            "import mcmpy as mesh\n"
            "def setup(app):\n"
            "    cfg = app.config('probe', label=mesh.Str('x'))\n"
            "    cfg.label.set('ok')\n"
            "    app.Companion('bot')\n",
        )
        ctx, manifest = _apps.load_app("demo", apps_dir)
        self.assertEqual(ctx.id, "demo")
        self.assertEqual(manifest["id"], "demo")
        self.assertEqual(
            ctx.config("probe").path,
            os.path.join(self.root, "config", "apps", "demo", "probe") + "/",
        )
        self.assertEqual(ctx.config("probe", label=mesh.Str("x")).label.get(), "ok")
        self.assertEqual(len(mesh.get_device().nodes), 1)
        ctx.dispose()
        self.assertEqual(len(mesh.get_device().nodes), 0)
        # Failed setup removes partial nodes and listeners.
        bad_dir = self._write_app(
            "bad",
            "import mcmpy as mesh\n"
            "def setup(app):\n"
            "    app.Companion('partial')\n"
            "    raise RuntimeError('broken setup')\n",
        )
        with self.assertRaises(RuntimeError):
            _apps.load_app("bad", bad_dir)
        self.assertEqual(len(mesh.get_device().nodes), 0)


class ManagerHttpTests(ManagerBase):
    def test_http_transport_returns_response_bytes(self):
        with open(os.path.join(ROOT, "manager", "app.js")) as f:
            js = f.read()
        start = js.index("class HttpTransport")
        end = js.index("async function api")
        block = js[start:end]
        self.assertIn("return {status:res.status,bytes:bytes};", block)
        self.assertNotIn("body_b64", block)
        self.assertNotIn("res.json()", block)

    def test_frozen_manager_assets_are_gzip_and_cacheable(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_manager_page

        with tempfile.TemporaryDirectory() as tmp:
            pkg = os.path.join(tmp, "mcmpy")
            os.makedirs(pkg)
            path = build_manager_page.write_assets_module(pkg)
            spec = importlib.util.spec_from_file_location("mcmpy._manager_assets", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            old_module = sys.modules.get("mcmpy._manager_assets")
            old_attr = getattr(mesh, "_manager_assets", None)
            old_cache = manager_mod._MANAGER_PAGE
            try:
                sys.modules["mcmpy._manager_assets"] = mod
                mesh._manager_assets = mod
                manager_mod._MANAGER_PAGE = None
                status, ctype, payload, headers = self.call(
                    "GET", "/style.css", auth=False
                )
                self.assertEqual((status, ctype), (200, "text/css"))
                self.assertEqual(headers["Content-Encoding"], "gzip")
                self.assertEqual(headers["Cache-Control"], "public, no-cache")
                with open(os.path.join(ROOT, "manager", "style.css"), "rb") as f:
                    source_css = f.read()
                self.assertEqual(gzip.decompress(payload), source_css)
                status, _ctype, payload, headers304 = self.call(
                    "GET", "/style.css", auth=False,
                    headers={"If-None-Match": headers["ETag"]},
                )
                self.assertEqual((status, payload), (304, b""))
                self.assertEqual(headers304["ETag"], headers["ETag"])
                status, ctype, payload, headers = self.call(
                    "GET", "/favicon.svg", auth=False
                )
                self.assertEqual((status, ctype), (200, "image/svg+xml"))
                self.assertNotIn("Content-Encoding", headers)
                self.assertIn(b"<svg", payload)
            finally:
                if old_module is None:
                    sys.modules.pop("mcmpy._manager_assets", None)
                else:
                    sys.modules["mcmpy._manager_assets"] = old_module
                if old_attr is None:
                    try:
                        delattr(mesh, "_manager_assets")
                    except AttributeError:
                        pass
                else:
                    mesh._manager_assets = old_attr
                manager_mod._MANAGER_PAGE = old_cache

    def test_upload_preflight_validates_manifest_shape(self):
        with open(os.path.join(ROOT, "manager", "app.js"), "r") as f:
            js = f.read()
        self.assertIn("function updateStorageReadouts()", js)
        self.assertIn('prog.busy(item,"Deleting...")', js)
        self.assertIn("function validateAppManifest(manifest)", js)
        self.assertIn("app.json files must be a non-empty list", js)
        self.assertIn("app.json files must include entry source", js)
        self.assertIn("Unknown app manifest field", js)
        self.assertIn("app.json port must be an integer 1..65535", js)
        self.assertIn("app.json port 80 is reserved for manager mode and the launcher", js)

    def test_http_server_serves_ui_and_api(self):
        async def exchange():
            server = await manager_mod.start_manager_http(
                self.svc, host="127.0.0.1", port=0
            )
            sock = server.sockets[0]
            port = sock.getsockname()[1]

            async def request(method, path, body=b"", headers=None):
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
                status_line = head.split(b"\r\n")[0].decode()
                status = int(status_line.split(" ")[1])
                return status, payload, head

            try:
                status, body, head = await request("GET", "/")
                self.assertEqual(status, 200)
                self.assertIn(b"mcmpy Manager", body)
                self.assertIn(b'id="appsRebootBtn"', body)
                status, body, head = await request("GET", "/style.css")
                self.assertEqual(status, 200)
                self.assertIn(b".file-shell", body)
                self.assertIn(b"ETag: ", head)
                self.assertIn(b"Cache-Control: public, no-cache", head)
                etag = [
                    line.split(b": ", 1)[1].decode()
                    for line in head.split(b"\r\n")
                    if line.startswith(b"ETag: ")
                ][0]
                status, body, head = await request(
                    "GET", "/style.css", headers={"If-None-Match": etag}
                )
                self.assertEqual(status, 304)
                self.assertEqual(body, b"")
                self.assertNotIn(b"Content-Length", head)
                status, body, head = await request("GET", "/app.js")
                self.assertEqual(status, 200)
                self.assertNotIn(b"Web Bluetooth", body)
                self.assertIn(b'$("#appsRebootBtn").onclick', body)
                status, body, head = await request("GET", "/api/info")
                self.assertEqual(status, 200)
                self.assertFalse(json.loads(body)["initialized"])
                body_doc = json.dumps({"password": "secret123"}).encode()
                status, body, head = await request("POST", "/api/setup", body_doc)
                self.assertEqual(status, 200, body)
                token = json.loads(body)["token"]
                cookie = [
                    line.split(b": ", 1)[1].decode().split(";", 1)[0]
                    for line in head.split(b"\r\n")
                    if line.lower().startswith(b"set-cookie:")
                ][0]
                status, body, head = await request("GET", "/api/state")
                self.assertEqual(status, 401)
                status, body, head = await request(
                    "GET", "/api/state",
                    headers={"Cookie": cookie},
                )
                self.assertEqual(status, 200, body)
                self.assertTrue(json.loads(body)["authenticated"])
                status, body, head = await request(
                    "GET", "/api/state",
                    headers={"Authorization": "Bearer " + token},
                )
                self.assertEqual(status, 200, body)
                self.assertTrue(json.loads(body)["authenticated"])
                status, body, head = await request(
                    "GET", "/api/state",
                    headers={"X-Mcmpy-Password": "secret123"},
                )
                self.assertEqual(status, 401)
            finally:
                server.close()
                try:
                    await server.wait_closed()
                except Exception:
                    pass

        asyncio.run(exchange())


if __name__ == "__main__":
    unittest.main()
