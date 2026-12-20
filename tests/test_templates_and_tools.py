import glob
import importlib.util
import os
import struct
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class TemplateTests(unittest.TestCase):
    def test_all_templates_compile(self):
        paths = sorted(glob.glob(os.path.join(ROOT, "templates", "*.py")))
        self.assertGreaterEqual(len(paths), 4)
        for path in paths:
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("mesh.run()", source)
            self.assertNotIn("__main__", source)
            if os.path.basename(path) in ("main_repeater.py", "main_companion.py"):
                self.assertIn("freq_khz=869618", source)
                self.assertIn("bw_hz=62500", source)
                self.assertIn("tx_power=22", source)
                self.assertIn("cr=5", source)
            code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
            if os.path.basename(path) != "main_repeater_remote_admin.py":
                self.assertNotIn("send_advert", code)
            self.assertNotIn("boot_advert", code)
            self.assertNotIn("@mesh.every", code)
            self.assertNotIn("@mesh.boot", code)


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
        with open(os.path.join(ROOT, "tools", "build_image.sh"), "r") as f:
            build = f.read()
        self.assertIn('export MCMPY_PORT="$port"', build)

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
