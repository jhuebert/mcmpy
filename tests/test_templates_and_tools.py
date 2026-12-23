import glob
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def fake_mpy_cross(directory):
    path = os.path.join(directory, "fake-mpy-cross")
    with open(path, "w") as f:
        f.write(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "args = sys.argv[1:]\n"
            "out = args[args.index('-o') + 1]\n"
            "src = args[-1]\n"
            "with open(src, 'rb') as fin:\n"
            "    data = fin.read()\n"
            "with open(out, 'wb') as fout:\n"
            "    fout.write(b'FAKE-MPY\\n' + data)\n"
        )
    os.chmod(path, 0o755)
    return path


class AppTemplateTests(unittest.TestCase):
    STARTERS = (
        "repeater",
        "companion_ble",
        "companion_tcp",
        "repeater_companion",
        "repeater_remote_admin",
    )

    def test_starter_apps_compile_and_validate(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _apps

        for app_id in self.STARTERS:
            app_dir = os.path.join(ROOT, "apps", app_id)
            path = os.path.join(app_dir, "main.py")
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("mesh.run()", source)
            self.assertNotIn("__main__", source)
            manifest = _apps.validate_manifest(_apps.load_manifest(app_dir), app_id)
            self.assertEqual(manifest["entry"], "main")
            self.assertIsNotNone(_apps.resolve_entry_path(app_dir, manifest["entry"]))
            code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
            self.assertNotIn("radio.settings", code)
            if app_id != "repeater_remote_admin":
                self.assertNotIn("send_advert", code)
            self.assertNotIn("boot_advert", code)
            self.assertNotIn("@mesh.every", code)
            self.assertNotIn("@mesh.boot", code)

    def test_all_apps_validate_and_package(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _apps

        self.assertFalse(os.path.exists(os.path.join(ROOT, "templates")))
        manifest_paths = glob.glob(os.path.join(ROOT, "apps", "*", "app.json"))
        self.assertGreaterEqual(len(manifest_paths), len(self.STARTERS) + 3)
        for manifest_path in manifest_paths:
            app_dir = os.path.dirname(manifest_path)
            manifest = _apps.validate_manifest(
                _apps.load_manifest(app_dir), os.path.basename(app_dir)
            )
            self.assertIsNotNone(_apps.resolve_entry_path(app_dir, manifest["entry"]))

        with tempfile.TemporaryDirectory() as tmp:
            fake = fake_mpy_cross(tmp)
            env = dict(os.environ, MPY_CROSS=fake)
            bundle = os.path.join(tmp, "webui.zip")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 os.path.join(ROOT, "apps", "webui"), "--output", bundle],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with zipfile.ZipFile(bundle) as zf:
                names = set(zf.namelist())
                self.assertIn("app.json", names)
                self.assertIn("main.mpy", names)
                self.assertNotIn("main.py", names)
                self.assertIn("index.html", names)
                self.assertNotIn("README.md", names)
                doc = json.loads(zf.read("app.json").decode())
                self.assertEqual(doc["entry"], "main")
                self.assertTrue(zf.read("main.mpy").startswith(b"FAKE-MPY\n"))
            out_dir = os.path.join(tmp, "bundles")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "build_app_bundles.py"),
                 "--output-dir", out_dir],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            names = os.listdir(out_dir)
            self.assertIn("mcmpy-manager.html", names)
            for app_id in self.STARTERS:
                matches = [
                    n for n in names
                    if n.startswith("mcmpy-app-%s-" % app_id) and n.endswith(".zip")
                ]
                self.assertTrue(matches, names)
                with zipfile.ZipFile(os.path.join(out_dir, matches[0])) as zf:
                    self.assertIn("main.mpy", zf.namelist())
                    self.assertNotIn("main.py", zf.namelist())
                    doc = json.loads(zf.read("app.json").decode())
                    self.assertEqual(doc["entry"], "main")
            with open(os.path.join(out_dir, "mcmpy-manager.html")) as f:
                single = f.read()
            self.assertIn("mcmpy Manager", single)
            self.assertIn("<style>", single)
            self.assertIn("<script>", single)
            self.assertNotIn('href="style.css"', single)
            self.assertNotIn('src="app.js"', single)
            self.assertNotIn('href="/favicon.svg"', single)
            self.assertIn("data:image/svg+xml;base64,", single)
            for name in ("index.html", "style.css", "app.js", "favicon.svg"):
                self.assertTrue(os.path.exists(os.path.join(ROOT, "manager", name)))

    def test_package_app_compiles_nested_modules_and_keeps_source_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "demo")
            os.makedirs(os.path.join(app_dir, "lib"))
            with open(os.path.join(app_dir, "app.json"), "w") as f:
                f.write(
                    '{"id":"demo","name":"Demo","version":"1.0","api_version":1,'
                    '"entry":"main","features":[]}'
                )
            with open(os.path.join(app_dir, "main.py"), "w") as f:
                f.write("from lib import helper\nprint(helper.VALUE)\n")
            with open(os.path.join(app_dir, "lib", "__init__.py"), "w") as f:
                f.write("")
            with open(os.path.join(app_dir, "lib", "helper.py"), "w") as f:
                f.write("VALUE = 42\n")
            with open(os.path.join(app_dir, "index.html"), "w") as f:
                f.write("<h1>demo</h1>")
            fake = fake_mpy_cross(tmp)

            compiled = os.path.join(tmp, "compiled.zip")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 app_dir, "--output", compiled, "--mpy-cross", fake],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with zipfile.ZipFile(compiled) as zf:
                names = set(zf.namelist())
                self.assertIn("main.mpy", names)
                self.assertIn("lib/__init__.mpy", names)
                self.assertIn("lib/helper.mpy", names)
                self.assertIn("index.html", names)
                self.assertNotIn("main.py", names)
                self.assertNotIn("lib/helper.py", names)
                self.assertTrue(zf.read("lib/helper.mpy").startswith(b"FAKE-MPY\n"))

            source = os.path.join(tmp, "source.zip")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 app_dir, "--output", source, "--no-mpy"],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with zipfile.ZipFile(source) as zf:
                names = set(zf.namelist())
                self.assertIn("main.py", names)
                self.assertIn("lib/helper.py", names)
                self.assertNotIn("main.mpy", names)
                self.assertNotIn("lib/helper.mpy", names)


class ToolTests(unittest.TestCase):
    def test_deploy_help_and_dry_run(self):
        script = os.path.join(ROOT, "tools", "deploy.sh")
        res = subprocess.run([script, "--help"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("tools/deploy.sh", res.stdout)
        self.assertNotIn("set -euo", res.stdout)
        res = subprocess.run(
            [script, "heltec_v3", "--main", "main.py", "--port", "/dev/ttyUSB0",
             "--no-flash", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("mpremote connect /dev/ttyUSB0 cp main.py :main.py", res.stdout)
        self.assertIn("mpremote connect /dev/ttyUSB0 reset", res.stdout)
        res = subprocess.run(
            [
                script, "xiao_s3_wio", "--main", "apps/webui/main.py",
                "--file", "apps/webui/index.html:webui/index.html",
                "--file", "apps/webui/app.js:webui/app.js",
                "--port", "/dev/ttyACM0", "--no-flash", "--dry-run",
            ],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("os.mkdir", res.stdout)
        self.assertIn("cp apps/webui/index.html :webui/index.html", res.stdout)
        self.assertIn("cp apps/webui/app.js :webui/app.js", res.stdout)
        res = subprocess.run(
            [script, "xiao_s3_wio", "--firmware", "fw.bin", "--port", "/dev/ttyACM0",
             "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("write_flash 0x0 fw.bin", res.stdout)
        self.assertNotIn("mpremote", res.stdout)  # firmware-only update
        res = subprocess.run(
            [script, "t1000e", "--firmware", "fw.uf2", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("T1000-E", res.stdout)
        self.assertIn("fw.uf2", res.stdout)
        self.assertNotIn("mpremote", res.stdout)

    def test_firmware_manifest_includes_port_boot_modules(self):
        with open(os.path.join(ROOT, "micropython", "manifest.py"), "r") as f:
            manifest = f.read()
        self.assertIn('os.getenv("MCMPY_PORT")', manifest)
        self.assertIn('freeze("$(PORT_DIR)/modules")', manifest)
        self.assertIn('module("_boot.py", base_path="$(PORT_DIR)/modules/scripts"', manifest)
        self.assertIn('if IMAGE == "connected":', manifest)
        self.assertIn('freeze(SDK_DIR, ("boot.py",))', manifest)
        self.assertIn('if _PORT == "nrf":', manifest)
        self.assertIn('"_backend_ctypes.py"', manifest)
        self.assertNotIn('freeze(SDK_DIR, "mcmpy")', manifest)
        with open(os.path.join(ROOT, "tools", "build_image.sh"), "r") as f:
            build = f.read()
        self.assertIn('export MCMPY_PORT="$port"', build)

    def test_bump_version_updates_constants_and_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tools"))
            os.makedirs(os.path.join(tmp, "include"))
            os.makedirs(os.path.join(tmp, "sdk", "mcmpy"))
            script = os.path.join(tmp, "tools", "bump_version.sh")
            shutil.copy2(os.path.join(ROOT, "tools", "bump_version.sh"), script)
            constants = os.path.join(tmp, "sdk", "mcmpy", "_constants.py")
            header = os.path.join(tmp, "include", "mcmpy.h")
            with open(constants, "w") as f:
                f.write('VERSION = "0.3.0"\nAPI_VERSION = 1\n')
            with open(header, "w") as f:
                f.write('#define MCMPY_VERSION "0.3.0"\n#define MCMPY_API_VERSION 1\n')

            res = subprocess.run([script, "1.2.3"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            with open(constants, "r") as f:
                self.assertEqual(f.read(), 'VERSION = "1.2.3"\nAPI_VERSION = 1\n')
            with open(header, "r") as f:
                self.assertEqual(
                    f.read(),
                    '#define MCMPY_VERSION "1.2.3"\n#define MCMPY_API_VERSION 1\n',
                )

            for args in (["v1.2.3"], []):
                res = subprocess.run([script] + args, capture_output=True, text=True)
                self.assertEqual(res.returncode, 2)

            with open(header, "w") as f:
                f.write("#define MCMPY_API_VERSION 1\n")
            res = subprocess.run([script, "1.2.4"], capture_output=True, text=True)
            self.assertEqual(res.returncode, 1)
            with open(constants, "r") as f:
                self.assertIn('VERSION = "1.2.3"', f.read())

    def test_companion_ping_parsers(self):
        path = os.path.join(ROOT, "tools", "companion_ping.py")
        spec = importlib.util.spec_from_file_location("companion_ping_tool", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        frame = bytearray((mod.RESP_SELF_INFO, 1, 20, 22))
        frame.extend(bytes(range(32)))
        frame.extend(struct.pack("<ii", 45000000, -122500000))
        frame.extend(b"\x00" * 4)
        frame.extend(struct.pack("<II", 869525, 62500))
        frame.extend(bytes((8, 5)))
        frame.extend(b"my-node")
        info = mod.parse_self_info(bytes(frame))
        self.assertEqual(info["name"], "my-node")
        self.assertEqual(info["pubkey"], bytes(range(32)).hex())
        self.assertEqual((info["freq_khz"], info["bw_hz"]), (869525, 62500))
        self.assertEqual(info["tx_power"], 20)
        self.assertAlmostEqual(info["lat"], 45.0)


if __name__ == "__main__":
    unittest.main()
