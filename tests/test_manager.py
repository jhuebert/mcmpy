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
from mcmpy import log as log_mod  # noqa: E402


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
        "files": [{"path": "main.py"}],
    }
    doc.update(overrides)
    return json.dumps(doc).encode()


class ManagerBase(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self._old_app_id = config_mod._get_app_id()
        self.root = tempfile.mkdtemp(prefix="mcmpy-manager-")
        config_mod._CONFIG_ROOT = os.path.join(self.root, "config")
        config_mod._set_app_id(None)
        self.reset_calls = []
        self.svc = manager_mod.ManagerService(
            root=self.root,
            reset_fn=lambda: self.reset_calls.append(1),
            manager_port=8080,
        )
        self.headers = {}

    def tearDown(self):
        mesh.reset()
        config_mod._set_app_id(self._old_app_id)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.root, ignore_errors=True)

    def call(self, method, path, body=None, auth=True, headers=None):
        payload = b""
        if body is not None:
            payload = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
        hdrs = dict(self.headers)
        if headers:
            hdrs.update(headers)
        if auth and self.svc.initialized():
            hdrs["x-mcmpy-password"] = self.password
        return self.svc.dispatch(method, path, payload, hdrs)

    def json_call(self, method, path, body=None, auth=True, expect=200):
        status, ctype, payload = self.call(method, path, body, auth=auth)
        self.assertEqual(status, expect, payload)
        self.assertEqual(ctype, "application/json")
        return json.loads(payload)

    def setup_password(self, password="secret123"):
        self.password = password
        return self.json_call("POST", "/api/setup", {"password": password}, auth=False)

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
        for path, data in (files or {"main.py": b"import mcmpy as mesh\n"}).items():
            self.write_chunk("/apps/.staging/%s/%s" % (app_id, path), data)
        return self.json_call("POST", "/api/apps/install", {"id": app_id})


class ConfigScopingTests(ManagerBase):
    def test_app_scoped_and_global_config_paths(self):
        config_mod._set_app_id("webui")
        self.assertEqual(
            mesh.Config("hilltop").path,
            os.path.join(self.root, "config", "apps", "webui", "hilltop") + "/",
        )
        self.assertEqual(
            mesh.app_config_dir(),
            os.path.join(self.root, "config", "apps", "webui") + "/",
        )
        self.assertEqual(
            mesh.app_config_dir("hilltop"),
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
        cfg = mesh.Config("settings", label=mesh.Str("a"))
        cfg.label.set("b")
        saved = os.path.join(self.root, "config", "apps", "webui", "settings", "config.json")
        self.assertTrue(os.path.exists(saved))
        config_mod._set_app_id("other")
        self.assertEqual(mesh.Config("settings", label=mesh.Str("")).label.get(), "")
        config_mod._set_app_id(None)
        self.assertEqual(
            mesh.Config("settings").path,
            os.path.join(self.root, "config", "settings") + "/",
        )
        self.assertEqual(
            mesh.app_config_dir(),
            os.path.join(self.root, "config") + "/",
        )
        self.assertEqual(
            mesh.app_config_dir("settings"),
            os.path.join(self.root, "config", "settings") + "/",
        )
        with open(saved) as f:
            self.assertEqual(json.load(f)["label"], "b")

    def test_radio_and_network_configs_stay_global_with_app_context(self):
        config_mod._set_app_id("webui")
        mesh.radio.config().sf.set(9)
        from mcmpy import net

        net.config().ap_ssid.set("my-ap")
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "radio", "config.json")))
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "network", "config.json")))
        config_mod._set_app_id(None)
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
        for marker in (b"Apps", b"Files", b"Developer", b"Device", b"mcmpy Manager",
                       b'data-nav="developer"', b'id="newAppBtn"',
                       b'id="createAppForm"', b'id="loggingForm"',
                       b'id="loggingEnabled"', b'id="devCreatedCard"',
                       b"Restore backup", b"Extract zip", b'id="sideVersion"',
                       b'id="memoryText"', b'id="sideMemoryBar"', b'id="deviceMemoryBar"',
                       b"Storage and memory", b'id="newFileBtn"',
                       b'id="i-rename"', b'id="i-file-plus"', b'id="i-code"',
                       b'id="wifiMode"', b"STA only (fallback AP)"):
            self.assertIn(marker, html)
        self.assertNotIn(b'data-nav="configs"', html)
        self.assertNotIn(b"<style>", html)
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
        self.assertIn(b".editor-body:focus-within::after", css)
        self.assertIn(b".file-row:hover .name-rename", css)
        self.assertIn(b".editor textarea:focus", css)
        backdrop_z = int(re.search(rb"\.backdrop\{[^}]*z-index:(\d+)", css).group(1))
        editor_z = int(re.search(rb"\.editor\{[^}]*z-index:(\d+)", css).group(1))
        self.assertGreater(backdrop_z, editor_z)
        status, ctype, js, _js_headers = self.call("GET", "/app.js", auth=False)
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (b"HttpTransport", b"readZipFile", b"backupApp", b"rebootDevice",
                       b"fmtCapacityKb", b"heapUsage", b"sideVersion",
                       b"async function newFile", b"name-rename", b'icon("rename")',
                       b"populateDeveloper", b"renderCreatedApp", b"openLogsInFiles",
                       b"createAppForm", b"loggingForm", b'$("#newAppBtn").onclick',
                       b'value=state.files.path||"/"'):
            self.assertIn(marker, js)
        self.assertNotIn(b"Manager port", js)
        self.assertNotIn(b"Web Bluetooth", js)
        self.assertNotIn(b"BleTransport", js)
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
            "GET", "/api/state", b"", {"x-mcmpy-password": "wrong"}
        )
        self.assertEqual(status, 401)
        basic = "Basic " + base64.b64encode(b"admin:" + self.password.encode()).decode()
        status, _ct, payload = self.svc.dispatch("GET", "/api/state", b"", {"Authorization": basic})
        self.assertEqual(status, 200, payload)
        state = json.loads(payload)
        self.assertTrue(state["authenticated"])
        self.assertEqual(state["active_app"], "")
        self.assertIn("sta_ssid", state["network"])
        info_public = self.json_call("GET", "/api/info", auth=False)
        self.assertFalse(info_public["authenticated"])
        self.assertNotIn("sta_ssid", info_public["network"])
        info_auth = self.json_call("GET", "/api/info")
        self.assertTrue(info_auth["authenticated"])
        self.assertIn("sta_ssid", info_auth["network"])
        self.assertEqual(info_auth["active_app"], "")
        self.json_call("POST", "/api/security", {"current": "no", "new_password": "newsecret"}, expect=400)
        self.json_call("POST", "/api/security", {"current": self.password, "new_password": "newsecret"})
        status, _ct, _p = self.svc.dispatch(
            "GET", "/api/state", b"", {"x-mcmpy-password": self.password}
        )
        self.assertEqual(status, 401)
        self.password = "newsecret"
        self.json_call("GET", "/api/state")
        saved = os.path.join(self.root, "config", "manager", "config.json")
        with open(saved) as f:
            self.assertEqual(json.load(f)["password"], "newsecret")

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


class ManagerAppTests(ManagerBase):
    def test_install_activate_rollback_uninstall_and_configs(self):
        self.setup_password()
        res = self.install_app("demo")
        self.assertTrue(res["ok"])
        self.assertEqual(res["active"], "")
        self.assertFalse(res["reboot_required"])
        doc = self.json_call("GET", "/api/apps")
        self.assertEqual([a["id"] for a in doc["apps"]], ["demo"])
        app = doc["apps"][0]
        self.assertTrue(app["valid"])
        self.assertEqual(app["manifest"]["entry"], "main")
        self.assertFalse(app["active"])
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", ".staging", "demo")))
        # Stage an app config file and activate.
        self.write_chunk("/config/apps/demo/node1/config.json", b'{"x": 1}\n')
        res = self.json_call("POST", "/api/apps/activate", {"id": "demo"})
        self.assertTrue(res["reboot_required"])
        self.assertEqual(res["active"], "demo")
        self.assertEqual(
            read_text(os.path.join(self.root, "apps", "active")).strip(), "demo"
        )
        # Upgrade with a second version, keep config and previous copy.
        self.json_call("POST", "/api/apps/stage", {"id": "demo"})
        self.write_chunk("/apps/.staging/demo/app.json", make_manifest(version="2.0.0"))
        self.write_chunk("/apps/.staging/demo/main.py", b"print('v2')\n")
        res = self.json_call("POST", "/api/apps/install", {"id": "demo"})
        self.assertTrue(res["reboot_required"])
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps", ".previous", "demo", "main.py")))
        self.assertEqual(read_text(os.path.join(self.root, "apps", "demo", "main.py")), "print('v2')\n")
        self.assertEqual(read_text(os.path.join(self.root, "config", "apps", "demo", "node1", "config.json")), '{"x": 1}\n')
        doc = self.json_call("GET", "/api/apps")
        self.assertTrue(doc["apps"][0]["has_previous"])
        res = self.json_call("POST", "/api/apps/rollback", {"id": "demo"})
        self.assertEqual(read_text(os.path.join(self.root, "apps", "demo", "main.py")), "import mcmpy as mesh\n")
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps", ".previous", "demo", "main.py")))
        # Uninstall without configs keeps data.
        self.json_call("POST", "/api/apps/uninstall", {"id": "demo", "delete_configs": False})
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", "demo")))
        self.assertEqual(self.json_call("GET", "/api/apps")["active"], "")
        self.assertTrue(os.path.exists(os.path.join(self.root, "config", "apps", "demo", "node1", "config.json")))
        # Reinstall and uninstall with configs.
        self.install_app("demo")
        self.json_call("POST", "/api/apps/uninstall", {"id": "demo", "delete_configs": True})
        self.assertFalse(os.path.exists(os.path.join(self.root, "config", "apps", "demo")))

    def test_backup_restore_and_manifest_validation(self):
        self.setup_password()
        # Missing API version field.
        self.json_call("POST", "/api/apps/stage", {"id": "bad"})
        self.write_chunk("/apps/.staging/bad/app.json", json.dumps({"id": "bad", "name": "Bad", "version": "1"}).encode())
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
        # Invalid active/uninstall ids.
        self.json_call("POST", "/api/apps/activate", {"id": "../x"}, expect=400)
        # Valid install + config, stage a backup as the UI would.
        self.install_app("demo")
        self.write_chunk("/config/apps/demo/settings/config.json", b'{"keep": true}\n')
        self.json_call("POST", "/api/apps/stage", {"id": "demo", "restore_configs": True})
        self.write_chunk("/apps/.staging/demo/app.json", make_manifest(version="9.0.0"))
        self.write_chunk("/apps/.staging/demo/main.py", b"print('restored')\n")
        self.write_chunk("/config/apps/.staging/demo/settings/config.json", b'{"keep": false}\n')
        res = self.json_call("POST", "/api/apps/install", {"id": "demo", "restore_configs": True})
        self.assertEqual(res["manifest"]["version"], "9.0.0")
        self.assertEqual(read_text(os.path.join(self.root, "apps", "demo", "main.py")), "print('restored')\n")
        self.assertEqual(
            read_text(os.path.join(self.root, "config", "apps", "demo", "settings", "config.json")),
            '{"keep": false}\n',
        )

    def test_install_accepts_compiled_entry(self):
        self.setup_password()
        res = self.install_app("demo", files={"main.mpy": b"compiled"})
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


class DeveloperTests(ManagerBase):
    def setUp(self):
        ManagerBase.setUp(self)
        self._old_log_root = log_mod._LOG_ROOT
        log_mod._LOG_ROOT = os.path.join(self.root, "logs")

    def tearDown(self):
        log_mod._reset()
        log_mod._LOG_ROOT = self._old_log_root
        ManagerBase.tearDown(self)

    def test_create_app_generates_manifest_and_starter(self):
        self.setup_password()
        res = self.json_call("POST", "/api/apps/create", {
            "id": "my_app",
            "name": "My App",
            "version": "0.1.0",
            "description": "Starter app",
            "entry": "main",
        })
        self.assertTrue(res["ok"])
        self.assertEqual(res["id"], "my_app")
        self.assertFalse(res["reboot_required"])
        manifest = res["manifest"]
        self.assertEqual(manifest["api_version"], mesh.API_VERSION)
        self.assertEqual(manifest["entry"], "main")
        self.assertEqual(manifest["files"], [{"path": "main.py", "compress": False}])
        app_dir = os.path.join(self.root, "apps", "my_app")
        with open(os.path.join(app_dir, "app.json")) as f:
            saved = json.load(f)
        self.assertEqual(saved["id"], "my_app")
        self.assertEqual(saved["name"], "My App")
        self.assertEqual(saved["files"], [{"path": "main.py", "compress": False}])
        source = read_text(os.path.join(app_dir, "main.py"))
        self.assertIn("@mesh.after(30)", source)
        self.assertIn("mesh.reboot_to_manager()", source)
        self.assertIn("log.info", source)
        self.assertNotIn('if __name__ == "__main__"', source)
        compile(source, "main.py", "exec")
        doc = self.json_call("GET", "/api/apps")
        self.assertEqual([a["id"] for a in doc["apps"]], ["my_app"])
        self.assertTrue(doc["apps"][0]["valid"])
        # Duplicate ids are refused without touching the installed app.
        self.json_call("POST", "/api/apps/create", {
            "id": "my_app", "name": "Other", "version": "1.0.0",
        }, expect=400)
        self.assertEqual(read_text(os.path.join(app_dir, "main.py")), source)
        # Nested entry paths are created under the app directory.
        res = self.json_call("POST", "/api/apps/create", {
            "id": "nested", "name": "Nested", "version": "1.0.0", "entry": "src/main",
        })
        self.assertEqual(res["manifest"]["entry"], "src/main")
        self.assertEqual(res["manifest"]["files"], [{"path": "src/main.py", "compress": False}])
        self.assertTrue(os.path.exists(os.path.join(self.root, "apps", "nested", "src", "main.py")))
        for body in (
            {"id": "Bad", "name": "Bad", "version": "1"},
            {"id": "bad", "name": "", "version": "1"},
            {"id": "bad", "name": "Bad", "version": ""},
            {"id": "bad", "name": "Bad", "version": "1", "entry": "main.py"},
            {"id": "bad", "name": "Bad", "version": "1", "entry": "../x"},
            {"name": "Bad", "version": "1"},
        ):
            self.json_call("POST", "/api/apps/create", body, expect=400)
        self.assertFalse(os.path.exists(os.path.join(self.root, "apps", "bad")))

    def test_logging_settings(self):
        self.setup_password()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["logging"], {
            "enabled": False,
            "level": "info",
            "levels": ["debug", "info", "warn", "error"],
        })
        doc = self.json_call("GET", "/api/logging")
        self.assertFalse(doc["logging"]["enabled"])
        res = self.json_call("POST", "/api/logging", {"enabled": True, "level": "debug"})
        self.assertTrue(res["logging"]["enabled"])
        self.assertEqual(res["logging"]["level"], "debug")
        state = self.json_call("GET", "/api/state")
        self.assertTrue(state["logging"]["enabled"])
        self.assertEqual(state["logging"]["level"], "debug")
        saved = os.path.join(self.root, "config", "manager", "config.json")
        with open(saved) as f:
            doc = json.load(f)
        self.assertTrue(doc["app_logging"])
        self.assertEqual(doc["app_log_level"], "debug")
        self.json_call("POST", "/api/logging", {"enabled": False, "level": "verbose"}, expect=400)
        self.json_call("POST", "/api/logging", {"enabled": "yes", "level": "info"}, expect=400)
        self.json_call("POST", "/api/logging", {"enabled": True}, expect=400)

    def test_app_logging_disabled_writes_nothing(self):
        self.setup_password()
        self.json_call("POST", "/api/apps/create", {
            "id": "demo", "name": "Demo", "version": "1.0.0",
        })
        self.write_chunk("/apps/demo/main.py", b"from mcmpy import log\nlog.error('hidden')\n")
        _apps.run_app_manifest("demo", os.path.join(self.root, "apps"))
        self.assertFalse(os.path.exists(os.path.join(self.root, "logs", "demo")))

    def test_app_logging_levels_rotation_and_errors(self):
        self.setup_password()
        self.json_call("POST", "/api/logging", {"enabled": True, "level": "info"})
        self.json_call("POST", "/api/apps/create", {
            "id": "demo", "name": "Demo", "version": "2.0.0",
        })
        source = (
            "from mcmpy import log\n"
            "from mcmpy.util import _record_error\n"
            "log.debug('debug-hidden')\n"
            "log.info('info-visible')\n"
            "log.warn('warn-visible')\n"
            "log.error('error-visible')\n"
            "_record_error([], 'handler', ValueError('handler-boom'))\n"
        )
        self.write_chunk("/apps/demo/main.py", source.encode())
        apps_dir = os.path.join(self.root, "apps")
        _apps.run_app_manifest("demo", apps_dir)
        current = os.path.join(self.root, "logs", "demo", "current.log")
        previous = os.path.join(self.root, "logs", "demo", "previous.log")
        text = read_text(current)
        self.assertIn("=== demo v2.0.0 start ===", text)
        self.assertNotIn("debug-hidden", text)
        self.assertIn("INFO info-visible", text)
        self.assertIn("WARN warn-visible", text)
        self.assertIn("ERROR error-visible", text)
        self.assertIn("ERROR handler: ValueError('handler-boom')", text)
        self.assertIn("ValueError", text)
        # A second run rotates the previous segment.
        self.write_chunk("/apps/demo/main.py", b"from mcmpy import log\nlog.info('second-run')\n")
        _apps.run_app_manifest("demo", apps_dir)
        self.assertIn("info-visible", read_text(previous))
        self.assertIn("second-run", read_text(current))
        # Long runs stay within two 16 KB segments.
        self.write_chunk("/apps/demo/main.py", (
            "from mcmpy import log\n"
            "for i in range(400):\n"
            "    log.info('%04d ' % i + 'x' * 80)\n"
        ).encode())
        _apps.run_app_manifest("demo", apps_dir)
        current_size = os.path.getsize(current)
        previous_size = os.path.getsize(previous)
        self.assertLessEqual(current_size, log_mod.SEGMENT_BYTES)
        self.assertLessEqual(previous_size, log_mod.SEGMENT_BYTES)
        self.assertGreater(current_size + previous_size, 0)
        self.assertIn("0399", read_text(current))

    def test_boot_exception_logged(self):
        self.setup_password()
        self.json_call("POST", "/api/logging", {"enabled": True, "level": "debug"})
        self.json_call("POST", "/api/apps/create", {
            "id": "broken", "name": "Broken", "version": "1.0.0",
        })
        self.write_chunk("/apps/broken/main.py", b"raise RuntimeError('boot-boom')\n")
        apps_dir = os.path.join(self.root, "apps")
        decision = {
            "mode": "app",
            "app": "broken",
            "manifest": {
                "id": "broken", "name": "Broken", "version": "1.0.0",
                "api_version": mesh.API_VERSION, "entry": "main",
                "files": [{"path": "main.py"}],
            },
            "app_dir": os.path.join(apps_dir, "broken"),
            "apps_dir": apps_dir,
        }
        with mock.patch.object(_apps, "boot_decision", return_value=decision), \
                mock.patch.object(_apps, "_run_manager_and_exit", side_effect=SystemExit(0)):
            with self.assertRaises(SystemExit):
                _apps.boot_entry()
        text = read_text(os.path.join(self.root, "logs", "broken", "current.log"))
        self.assertIn("ERROR boot: RuntimeError('boot-boom')", text)
        self.assertIn("RuntimeError", text)
        with open(os.path.join(self.root, "config", "manager", "boot.json")) as f:
            self.assertEqual(json.load(f)["failures"], _apps.MAX_BOOT_FAILURES)

    def test_logging_write_failure_never_raises(self):
        self.setup_password()
        self.json_call("POST", "/api/logging", {"enabled": True, "level": "debug"})
        self.assertTrue(log_mod._start_run("demo", "1.0.0"))
        with mock.patch.object(log_mod._storage, "ensure_parent", side_effect=OSError("disk full")):
            log_mod.info("first")
        self.assertTrue(log_mod._failed)
        log_mod.info("second")
        # A blocked log root disables logging without raising.
        log_mod._reset()
        blocked = os.path.join(self.root, "blocked")
        with open(blocked, "w") as f:
            f.write("x")
        log_mod._LOG_ROOT = blocked
        self.assertFalse(log_mod._start_run("demo", "1.0.0"))
        log_mod.info("still safe")

    def test_uninstall_removes_logs(self):
        self.setup_password()
        self.json_call("POST", "/api/logging", {"enabled": True, "level": "debug"})
        self.json_call("POST", "/api/apps/create", {
            "id": "demo", "name": "Demo", "version": "1.0.0",
        })
        self.write_chunk("/apps/demo/main.py", b"from mcmpy import log\nlog.info('bye')\n")
        _apps.run_app_manifest("demo", os.path.join(self.root, "apps"))
        logs_dir = os.path.join(self.root, "logs", "demo")
        self.assertTrue(os.path.exists(logs_dir))
        self.json_call("POST", "/api/apps/uninstall", {"id": "demo"})
        self.assertFalse(os.path.exists(logs_dir))


class AppLauncherTests(ManagerBase):
    def _app_files(self, app_id, main_source):
        return {"main.py": main_source.encode()}

    def test_boot_decision_legacy_active_failures_flag_and_run_app(self):
        apps_dir = os.path.join(self.root, "apps")
        legacy = os.path.join(self.root, "main.py")
        config_mod._set_app_id(None)
        os.makedirs(apps_dir)
        # No app and no legacy main: manager.
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "manager")
        self.assertEqual(dec["reason"], "no_app")
        with open(legacy, "w") as f:
            f.write("print('legacy')\n")
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "legacy")
        # Stage and install an app directly (as manager would).
        config_apps_dir = os.path.join(self.root, "config", "apps")
        _apps.stage_app("demo", apps_dir, config_apps_dir)
        manifest = make_manifest("demo")
        with open(os.path.join(apps_dir, ".staging", "demo", "app.json"), "wb") as f:
            f.write(manifest)
        with open(os.path.join(apps_dir, ".staging", "demo", "main.py"), "w") as f:
            f.write("print('hello from app')\n")
        _apps.install_staged("demo", apps_dir, config_apps_dir)
        _apps.set_active_app("demo", apps_dir)
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "app")
        self.assertEqual(dec["app"], "demo")
        self.assertEqual(dec["manifest"]["id"], "demo")
        # Increment failure record across attempts; healthy clears it.
        dec2 = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec2["mode"], "app")
        _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        dec4 = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec4["mode"], "manager")
        self.assertEqual(dec4["reason"], "boot_failures")
        _apps.clear_boot_record()
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "app")
        config_mod._set_app_id("demo")
        _apps.mark_app_healthy()
        config_mod._set_app_id(None)
        self.assertFalse(os.path.exists(os.path.join(self.root, "config", "manager", "boot.json")))
        # Explicit boot flag wins and is consumed.
        self.assertTrue(_apps.request_manager_boot(reset=False))
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "manager")
        self.assertEqual(dec["reason"], "flag")
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "app")
        # Broken active app goes to manager.
        active_path = os.path.join(apps_dir, "active")
        with open(active_path, "w") as f:
            f.write("missing-app")
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main=legacy, check_button=False)
        self.assertEqual(dec["mode"], "manager")
        self.assertEqual(dec["reason"], "invalid_active")

    def test_run_app_sets_scoped_config_and_healthy_record(self):
        apps_dir = os.path.join(self.root, "apps")
        config_apps_dir = os.path.join(self.root, "config", "apps")
        _apps.stage_app("demo", apps_dir, config_apps_dir)
        with open(os.path.join(apps_dir, ".staging", "demo", "app.json"), "wb") as f:
            f.write(make_manifest("demo"))
        with open(os.path.join(apps_dir, ".staging", "demo", "main.py"), "w") as f:
            f.write(
                "import mcmpy as mesh\n"
                "from mcmpy import _config\n"
                "out = _config._get_app_id() + '|' + mesh.Config('probe').path\n"
                "with open('/tmp/mcmpy-app-probe.txt', 'w') as fh:\n"
                "    fh.write(out)\n"
            )
        _apps.install_staged("demo", apps_dir, config_apps_dir)
        _apps.set_active_app("demo", apps_dir)
        dec = _apps.boot_decision(apps_dir=apps_dir, legacy_main="/nonexistent", check_button=False)
        self.assertEqual(dec["mode"], "app")
        _apps.run_app_manifest("demo", apps_dir)
        with open("/tmp/mcmpy-app-probe.txt") as f:
            text = f.read()
        os.remove("/tmp/mcmpy-app-probe.txt")
        self.assertIn("demo|", text)
        self.assertIn(os.path.join("config", "apps", "demo", "probe"), text)
        self.assertFalse(os.path.exists(os.path.join(self.root, "config", "manager", "boot.json")))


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
            old_cache = manager_mod._MANAGER_ASSETS
            try:
                sys.modules["mcmpy._manager_assets"] = mod
                mesh._manager_assets = mod
                manager_mod._MANAGER_ASSETS = None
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
                manager_mod._MANAGER_ASSETS = old_cache

    def test_upload_preflight_validates_manifest_shape(self):
        with open(os.path.join(ROOT, "manager", "app.js"), "r") as f:
            js = f.read()
        self.assertIn("function validateAppManifest(manifest)", js)
        self.assertIn("app.json files must be a non-empty list", js)
        self.assertIn("app.json files must include entry source", js)
        self.assertIn("Unknown app manifest field", js)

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
                status, body, head = await request("GET", "/api/state")
                self.assertEqual(status, 401)
                status, body, head = await request(
                    "GET", "/api/state",
                    headers={"X-Mcmpy-Password": "secret123"},
                )
                self.assertEqual(status, 200, body)
                self.assertTrue(json.loads(body)["authenticated"])
            finally:
                server.close()
                try:
                    await server.wait_closed()
                except Exception:
                    pass

        asyncio.run(exchange())


if __name__ == "__main__":
    unittest.main()
