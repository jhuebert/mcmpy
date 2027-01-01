import glob
import gzip
import hashlib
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
        "python_cli",
    )
    PREMIER_APPS = ("aichat", "bbs", "bot", "companion_client", "companions", "observer", "repeater", "stats")

    def test_starter_apps_compile_and_validate(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _apps

        for app_id in self.STARTERS:
            app_dir = os.path.join(ROOT, "examples", app_id)
            path = os.path.join(app_dir, "main.py")
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)
            self.assertNotIn("__main__", source)
            manifest = _apps.validate_manifest(_apps.load_manifest(app_dir), app_id)
            self.assertEqual(manifest["entry"], "main")
            self.assertIsNotNone(_apps.resolve_entry_path(app_dir, manifest["entry"]))
            code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
            self.assertNotIn("radio.settings", code)
            self.assertNotIn("send_advert", code)
            self.assertNotIn("boot_advert", code)
            self.assertNotIn("@mesh.every", code)
            self.assertNotIn("@mesh.boot", code)

    def test_all_apps_validate_and_package(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _apps

        self.assertFalse(os.path.exists(os.path.join(ROOT, "templates")))
        manifest_paths = glob.glob(os.path.join(ROOT, "apps", "*", "app.json"))
        self.assertEqual(
            sorted(os.path.basename(os.path.dirname(p)) for p in manifest_paths),
            sorted(self.PREMIER_APPS),
        )
        for manifest_path in manifest_paths + glob.glob(os.path.join(ROOT, "examples", "*", "app.json")):
            app_dir = os.path.dirname(manifest_path)
            manifest = _apps.validate_manifest(
                _apps.load_manifest(app_dir), os.path.basename(app_dir)
            )
            self.assertIsNotNone(_apps.resolve_entry_path(app_dir, manifest["entry"]))

        with tempfile.TemporaryDirectory() as tmp:
            fake = fake_mpy_cross(tmp)
            env = dict(os.environ, MPY_CROSS=fake)
            bundle = os.path.join(tmp, "companions.zip")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 os.path.join(ROOT, "apps", "companions"), "--output", bundle],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with zipfile.ZipFile(bundle) as zf:
                names = set(zf.namelist())
                self.assertIn("app.json", names)
                self.assertIn("__init__.mpy", names)
                self.assertIn("main.mpy", names)
                self.assertNotIn("main.py", names)
                self.assertIn("index.html.gz", names)
                self.assertIn("style.css.gz", names)
                self.assertIn("app.js.gz", names)
                self.assertNotIn("index.html", names)
                self.assertNotIn("style.css", names)
                self.assertNotIn("app.js", names)
                self.assertIn("favicon.svg", names)
                self.assertNotIn("fonts/instrument-sans.woff2", names)
                self.assertNotIn("README.md", names)
                doc = json.loads(zf.read("app.json").decode())
                self.assertEqual(doc["entry"], "main")
                self.assertTrue(zf.read("main.mpy").startswith(b"FAKE-MPY\n"))
                with open(os.path.join(ROOT, "apps", "companions", "app.js"), "rb") as f:
                    source_js = f.read()
                self.assertEqual(gzip.decompress(zf.read("app.js.gz")), source_js)
            out_dir = os.path.join(tmp, "bundles")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "build_app_bundles.py"),
                 "--output-dir", out_dir],
                capture_output=True, text=True, env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            names = os.listdir(out_dir)
            self.assertNotIn("mcmpy-manager.html", names)
            for app_id in self.PREMIER_APPS:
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
            for name in ("index.html", "style.css", "app.js", "favicon.svg"):
                self.assertTrue(os.path.exists(os.path.join(ROOT, "manager", name)))
                self.assertTrue(os.path.exists(os.path.join(ROOT, "launcher", name)))

    def test_package_app_rejects_missing_listed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "demo")
            os.makedirs(app_dir)
            with open(os.path.join(app_dir, "app.json"), "w") as f:
                f.write(
                    '{"id":"demo","name":"Demo","version":"1.0","api_version":1,'
                    '"entry":"main","files":['
                    '{"path":"__init__.py"},{"path":"main.py"},{"path":"missing.js"}]}'
                )
            with open(os.path.join(app_dir, "__init__.py"), "w") as f:
                f.write("")
            with open(os.path.join(app_dir, "main.py"), "w") as f:
                f.write("def setup(app):\n    pass\n")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 app_dir, "--output", os.path.join(tmp, "out.zip"), "--no-mpy"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("listed file is missing: missing.js", res.stderr)

    def test_package_app_rejects_import_outside_app_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "demo")
            os.makedirs(app_dir)
            with open(os.path.join(app_dir, "app.json"), "w") as f:
                f.write(
                    '{"id":"demo","name":"Demo","version":"1.0","api_version":1,'
                    '"entry":"main","files":[{"path":"__init__.py"},'
                    '{"path":"main.py"}]}'
                )
            with open(os.path.join(app_dir, "__init__.py"), "w") as f:
                f.write("")
            with open(os.path.join(app_dir, "main.py"), "w") as f:
                f.write("import other_app\ndef setup(app):\n    pass\n")
            res = subprocess.run(
                [sys.executable, os.path.join(ROOT, "tools", "package_app.py"),
                 app_dir, "--output", os.path.join(tmp, "out.zip"), "--no-mpy"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("imports outside app package: other_app", res.stderr)

    def test_package_app_compiles_nested_modules_and_keeps_source_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "demo")
            os.makedirs(os.path.join(app_dir, "lib"))
            with open(os.path.join(app_dir, "app.json"), "w") as f:
                f.write(
                    '{"id":"demo","name":"Demo","version":"1.0","api_version":1,'
                    '"entry":"main","files":['
                    '{"path":"__init__.py"},{"path":"main.py"},'
                    '{"path":"lib/__init__.py"},'
                    '{"path":"lib/helper.py"},{"path":"index.html"},'
                    '{"path":"app.js","compress":true},{"path":"data.json"}]}'
                )
            with open(os.path.join(app_dir, "__init__.py"), "w") as f:
                f.write("")
            with open(os.path.join(app_dir, "main.py"), "w") as f:
                f.write("from demo.lib import helper\nprint(helper.VALUE)\n")
            with open(os.path.join(app_dir, "lib", "__init__.py"), "w") as f:
                f.write("")
            with open(os.path.join(app_dir, "lib", "helper.py"), "w") as f:
                f.write("VALUE = 42\n")
            with open(os.path.join(app_dir, "index.html"), "w") as f:
                f.write("<h1>demo</h1>")
            with open(os.path.join(app_dir, "app.js"), "w") as f:
                f.write("console.log('demo');\n" * 50)
            with open(os.path.join(app_dir, "data.json"), "w") as f:
                f.write('{"ok": true}\n')
            with open(os.path.join(app_dir, "unlisted.txt"), "w") as f:
                f.write("do not package\n")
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
                self.assertIn("__init__.mpy", names)
                self.assertIn("main.mpy", names)
                self.assertIn("lib/__init__.mpy", names)
                self.assertIn("lib/helper.mpy", names)
                self.assertIn("index.html", names)
                self.assertIn("app.js.gz", names)
                self.assertNotIn("app.js", names)
                self.assertIn("data.json", names)
                self.assertNotIn("unlisted.txt", names)
                self.assertNotIn("main.py", names)
                self.assertNotIn("lib/helper.py", names)
                self.assertTrue(zf.read("lib/helper.mpy").startswith(b"FAKE-MPY\n"))
                self.assertEqual(
                    gzip.decompress(zf.read("app.js.gz")),
                    (b"console.log('demo');\n" * 50),
                )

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
                self.assertIn("app.js.gz", names)
                self.assertNotIn("app.js", names)
                self.assertNotIn("unlisted.txt", names)
                self.assertNotIn("main.mpy", names)
                self.assertNotIn("lib/helper.mpy", names)


class ManifestValidationTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _apps

        self.apps = _apps

    def manifest(self, **overrides):
        doc = {
            "id": "demo",
            "name": "Demo",
            "version": "1.0",
            "api_version": 1,
            "entry": "main",
            "files": [{"path": "__init__.py"}, {"path": "main.py"}],
        }
        doc.update(overrides)
        return doc

    def test_manifest_normalizes_defaults(self):
        doc = self.apps.validate_manifest(
            self.manifest(
                files=[
                    {"path": "__init__.py"},
                    {"path": "main.py"},
                    {"path": "app.js", "compress": True},
                ]
            )
        )
        self.assertEqual(doc["description"], "")
        self.assertEqual(
            doc["files"],
            [
                {"path": "__init__.py", "compress": False},
                {"path": "main.py", "compress": False},
                {"path": "app.js", "compress": True},
            ],
        )

    def test_manifest_requires_entry_and_files(self):
        for field in ("entry", "files"):
            doc = self.manifest()
            del doc[field]
            with self.assertRaises(ValueError):
                self.apps.validate_manifest(doc)
        with self.assertRaises(ValueError):
            self.apps.validate_manifest(self.manifest(files=[]))
        with self.assertRaises(ValueError):
            self.apps.validate_manifest(
                self.manifest(files=[{"path": "helper.py"}])
            )
        with self.assertRaises(ValueError):
            self.apps.validate_manifest(
                self.manifest(
                    entry="app/main",
                    files=[{"path": "__init__.py"}, {"path": "main.py"}],
                )
            )
        nested = self.apps.validate_manifest(
            self.manifest(
                entry="app/main",
                files=[{"path": "__init__.py"}, {"path": "app/main.py"}],
            )
        )
        self.assertEqual(nested["entry"], "app/main")
        with self.assertRaises(ValueError):
            self.apps.validate_manifest(
                self.manifest(files=[{"path": "main.py"}])
            )
        with self.assertRaises(ValueError):
            self.apps.validate_manifest(
                self.manifest(entry="bad-name", files=[
                    {"path": "__init__.py"}, {"path": "bad-name.py"}
                ])
            )

    def test_manifest_port_is_optional_and_validated(self):
        self.assertIsNone(self.apps.validate_manifest(self.manifest())["port"])
        self.assertEqual(
            self.apps.validate_manifest(self.manifest(port=8100))["port"], 8100
        )
        for bad in (0, 65536, -1, True, "8100", None, 80, 80.0):
            with self.assertRaises(ValueError):
                self.apps.validate_manifest(self.manifest(port=bad))

    def test_manifest_rejects_unknown_and_bad_fields(self):
        cases = [
            self.manifest(extra=True),
            self.manifest(entry="main.py"),
            self.manifest(entry="/main"),
            self.manifest(entry="1bad"),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py", "extra": True}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "main.py"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "app.json"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "x.mpy"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "x.pyc"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "x.tmp"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "../x.js"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"compress": True}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py", "compress": True}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "app.js", "compress": "gzip"}]),
            self.manifest(files=[{"path": "__init__.py"}, {"path": "main.py"}, {"path": "app.js.gz", "compress": True}]),
            self.manifest(features=[]),
            self.manifest(features=["wifi"]),
        ]
        for doc in cases:
            with self.assertRaises(ValueError):
                self.apps.validate_manifest(doc)


class ToolTests(unittest.TestCase):
    def test_deploy_help_and_dry_run(self):
        script = os.path.join(ROOT, "tools", "deploy.sh")
        res = subprocess.run([script, "--help"], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0)
        self.assertIn("tools/deploy.sh", res.stdout)
        self.assertNotIn("set -euo", res.stdout)
        self.assertNotIn("--main", res.stdout)
        self.assertIn("apps/companions/main.py:apps/companions/main.py", res.stdout)
        self.assertNotIn("examples/repeater/main.py", res.stdout)
        res = subprocess.run(
            [script, "heltec_v3", "--file", "apps/companions/main.py:apps/companions/main.py",
             "--port", "/dev/ttyUSB0", "--no-flash", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("cp apps/companions/main.py :apps/companions/main.py", res.stdout)
        self.assertIn("mpremote connect /dev/ttyUSB0 reset", res.stdout)
        res = subprocess.run(
            [
                script, "xiao_s3_wio",
                "--file", "apps/companions/index.html:companions/index.html",
                "--file", "apps/companions/app.js:companions/app.js",
                "--port", "/dev/ttyACM0", "--no-flash", "--dry-run",
            ],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("os.mkdir", res.stdout)
        self.assertIn("cp apps/companions/index.html :companions/index.html", res.stdout)
        self.assertIn("cp apps/companions/app.js :companions/app.js", res.stdout)
        res = subprocess.run(
            [script, "xiao_s3_wio", "--firmware", "fw.bin", "--port", "/dev/ttyACM0",
             "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("write_flash 0x0 fw.bin", res.stdout)
        self.assertNotIn("mpremote", res.stdout)  # firmware-only update
        res = subprocess.run(
            [script, "t1000e", "--firmware", "fw.bin", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("unknown board profile", res.stderr)

    def test_firmware_manifest_includes_port_boot_modules(self):
        with open(os.path.join(ROOT, "micropython", "manifest.py"), "r") as f:
            manifest = f.read()
        self.assertIn('os.getenv("MCMPY_PORT")', manifest)
        self.assertIn('freeze("$(PORT_DIR)/modules")', manifest)
        self.assertNotIn("MCMPY_IMAGE", manifest)
        self.assertNotIn("MCMPY_NETWORK_MODULES", manifest)
        self.assertIn('freeze(SDK_DIR, ("boot.py",))', manifest)
        self.assertIn('if _PORT == "esp32":', manifest)
        self.assertNotIn('"nrf"', manifest)
        self.assertNotIn('"rp2"', manifest)
        self.assertIn('"_backend_ctypes.py"', manifest)
        self.assertNotIn('freeze(SDK_DIR, "mcmpy")', manifest)
        self.assertIn('require("ssl")', manifest)
        self.assertIn('require("requests")', manifest)
        self.assertIn('require("mip")', manifest)
        for stale in ("bundle-networking", "umqtt", "ntptime", "webrepl"):
            self.assertNotIn(stale, manifest)
        with open(os.path.join(ROOT, "tools", "package_app.py"), "r") as f:
            packer = f.read()
        for allowed in ('"ssl"', '"tls"', '"requests"', '"mip"'):
            self.assertIn(allowed, packer)
        for stale in ('"ntptime"', '"urequests"', '"websocket"', '"webreq"'):
            self.assertNotIn(stale, packer)
        self.assertIn("mcmpy/_launcher_assets.py", manifest)
        self.assertIn("write_launcher_assets_module", manifest)
        with open(os.path.join(ROOT, "tools", "build_image.sh"), "r") as f:
            build = f.read()
        self.assertIn('export MCMPY_PORT="$port"', build)
        self.assertIn("package_ota.py", build)
        self.assertIn(".ota", build)
        with open(os.path.join(ROOT, ".github", "workflows", "release.yml"), "r") as f:
            release = f.read()
        self.assertIn("dist/mcmpy-${{ matrix.board }}.ota", release)

    def test_package_ota_writes_header_and_payload(self):
        sys.path.insert(0, os.path.join(ROOT, "sdk"))
        from mcmpy import _ota_format

        with tempfile.TemporaryDirectory() as tmp:
            image = os.path.join(tmp, "micropython.bin")
            payload = b"\xe9" + bytes(range(256)) * 12
            with open(image, "wb") as f:
                f.write(payload)
            out = os.path.join(tmp, "mcmpy-xiao_s3_wio.ota")
            res = subprocess.run(
                [
                    sys.executable,
                    os.path.join(ROOT, "tools", "package_ota.py"),
                    "--board", "xiao_s3_wio",
                    "--version", "1.2.3",
                    "--image", image,
                    "--output", out,
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with open(out, "rb") as f:
                data = f.read()
            header_len = _ota_format.CORE_SIZE + data[9] + data[10]
            parsed = _ota_format.parse_header(data[:header_len])
            self.assertEqual(parsed["board"], "xiao_s3_wio")
            self.assertEqual(parsed["version"], "1.2.3")
            self.assertEqual(parsed["payload_size"], len(payload))
            self.assertEqual(parsed["sha256"], hashlib.sha256(payload).digest())
            self.assertEqual(data[parsed["header_size"]:], payload)

            default_out = os.path.join(tmp, "default.ota")
            res = subprocess.run(
                [
                    sys.executable,
                    os.path.join(ROOT, "tools", "package_ota.py"),
                    "--board", "heltec_v4",
                    "--image", image,
                    "--output", default_out,
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with open(default_out, "rb") as f:
                data = f.read()
            header_len = _ota_format.CORE_SIZE + data[9] + data[10]
            parsed = _ota_format.parse_header(data[:header_len])
            from mcmpy import _constants
            self.assertEqual(parsed["version"], _constants.VERSION)

            bad = os.path.join(tmp, "bad.bin")
            with open(bad, "wb") as f:
                f.write(b"not a firmware image")
            res = subprocess.run(
                [
                    sys.executable,
                    os.path.join(ROOT, "tools", "package_ota.py"),
                    "--board", "heltec_v4",
                    "--image", bad,
                    "--output", os.path.join(tmp, "bad.ota"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("not an ESP32 app image", res.stderr)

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
