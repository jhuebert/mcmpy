import glob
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
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_RUN_CLI_COMMAND,
    RESP_CODE_CLI_REPLY,
    MeshCoreCompanionSession,
)
from mcmpy.messaging import Messenger  # noqa: E402
from _helpers import load_module  # noqa: E402


class ExampleCompileTests(unittest.TestCase):
    def test_all_examples_compile(self):
        example_apps = sorted(glob.glob(os.path.join(ROOT, "examples", "*", "main.py")))
        self.assertGreaterEqual(len(example_apps), 4)
        for path in example_apps:
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)
        for path in sorted(glob.glob(os.path.join(ROOT, "apps", "*", "main.py"))):
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)

    def test_all_apps_have_offline_webui_assets_and_package_them(self):
        app_dirs = sorted(
            path
            for path in glob.glob(os.path.join(ROOT, "apps", "*"))
            if os.path.isdir(path)
        )
        self.assertGreaterEqual(len(app_dirs), 4)
        required_assets = (
            "main.py",
            "index.html",
            "style.css",
            "app.js",
            "favicon.svg",
        )
        for app_dir in app_dirs:
            app_id = os.path.basename(app_dir)
            for name in required_assets + ("app.json", "__init__.py"):
                self.assertTrue(os.path.exists(os.path.join(app_dir, name)), (app_id, name))
            with open(os.path.join(app_dir, "app.json")) as f:
                manifest = json.load(f)
            self.assertEqual(manifest["id"], app_id)
            files = {item["path"]: item for item in manifest["files"]}
            for name in required_assets:
                self.assertIn(name, files, (app_id, name))
            for name in ("index.html", "style.css", "app.js"):
                self.assertTrue(files[name].get("compress"), (app_id, name))
            with open(os.path.join(app_dir, "index.html")) as f:
                html = f.read()
            self.assertIn('href="/mcmpy-ui.css"', html)
            self.assertIn('src="/mcmpy-ui.js"', html)
            self.assertIn('href="/style.css"', html)
            self.assertIn('src="/app.js"', html)
            self.assertNotIn('/fonts/', html)
            self.assertIn('id="mcTopbar"', html)
            with open(os.path.join(app_dir, "app.js")) as f:
                app_js = f.read()
            self.assertIn("McmpyUI.topbar(", app_js)
            self.assertIn("McmpyUI.authFlow(", app_js)
            self.assertNotIn("confirmDialog(", app_js)
            self.assertNotIn("id=\"appDialog\"", html)
            self.assertNotIn("data-mc-theme-choice", html)
            self.assertNotIn("connection-pill", html)
            self.assertNotIn("mc-mobile-nav", html)
            self.assertNotIn("id=\"loginForm\"", html)
            self.assertNotIn("id=\"boot\"", html)
            if app_id == "stats":
                self.assertNotIn('id="mcNav"', html)
            else:
                self.assertIn('id="mcNav"', html)
                self.assertIn("McmpyUI.nav(", app_js)
            lowered = html.lower()
            for marker in ("cdn", "googleapis", "unpkg", "jsdelivr"):
                self.assertNotIn(marker, lowered)
            for name in ("index.html", "style.css"):
                with open(os.path.join(app_dir, name)) as f:
                    text = f.read()
                self.assertNotIn("http://", text)
                self.assertNotIn("https://", text)
            with open(os.path.join(app_dir, "style.css")) as f:
                css = f.read()
            self.assertNotIn("@font-face", css)
        with open(os.path.join(ROOT, "webui", "mcmpy-ui.css")) as f:
            shared_css = f.read()
        self.assertNotIn("@font-face", shared_css)
        self.assertIn("--mc-font-sans", shared_css)
        self.assertIn("--mc-bg", shared_css)
        with open(os.path.join(ROOT, "webui", "mcmpy-ui.js")) as f:
            shared_js = f.read()
        for marker in (
            "function topbar(", "function nav(", "function authFlow(",
            "function dialog(", "function restartNotice(", "function saveBar(",
            "function unsavedGuard(", "data-mc-theme-cycle", "data-mc-profile-action",
            "function launcherUrl(", 'data-mc-profile-action="launcher"',
        ):
            self.assertIn(marker, shared_js)
        self.assertIn("Return to manager", shared_js)
        self.assertIn("Restart station", shared_js)
        self.assertIn("Sign out", shared_js)
        self.assertIn("Open launcher", shared_js)
        expected_ports = {
            "companions": 8100, "repeater": 8000, "bot": 8200,
            "bbs": 8300, "observer": 8400, "stats": 8500, "aichat": 8600,
            "companion_client": 8700,
        }
        seen_ports = set()
        for app_id, port in expected_ports.items():
            with open(os.path.join(ROOT, "apps", app_id, "app.json")) as f:
                manifest = json.load(f)
            self.assertEqual(manifest.get("port"), port, app_id)
            self.assertNotIn(port, seen_ports)
            seen_ports.add(port)
        for app_id in ("repeater", "companion_ble", "companion_tcp", "python_cli"):
            with open(os.path.join(ROOT, "examples", app_id, "app.json")) as f:
                manifest = json.load(f)
            self.assertNotIn("port", manifest, app_id)

class ExampleBehaviourTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-examples-")
        config_mod._CONFIG_ROOT = self.tmp
        self.dev = mesh.get_device()
        self.dev.simulate_air = True

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_python_cli_example(self):
        mod = load_module("examples/python_cli/main.py", "example_python_cli")
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        node = mod.make_python_cli(port=None)
        self.assertEqual(node.run_command("py 1 + 2"), "3")
        self.assertEqual(node.run_command("py x = 5"), "ok")
        self.assertEqual(node.run_command("py x * 3"), "15")
        self.assertEqual(node.run_command('py print("hello", 1)'), "hello 1")
        out = node.run_command("py 1 / 0")
        self.assertTrue(out.startswith("error: ZeroDivisionError:"), out)
        self.assertEqual(node.run_command("py"), "usage: py <expression or statement>")
        self.assertEqual(
            node.runtime.run_command("py 1 + 1", role="client"),
            "error: admin required",
        )
        self.assertEqual(
            node.runtime.run_command("py 1 + 1", role="admin"),
            "2",
        )
        session = MeshCoreCompanionSession(node.runtime, None, admin=True)
        reply = session.handle_payload(
            bytes((CMD_RUN_CLI_COMMAND,)) + b"py 2 + 3"
        )[0]
        self.assertEqual(reply[0], RESP_CODE_CLI_REPLY)
        self.assertEqual(reply[1:], b"5")

if __name__ == "__main__":
    unittest.main()
