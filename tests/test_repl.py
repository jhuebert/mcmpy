import importlib
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))
sys.path.insert(0, ROOT)

import mcmpy as mesh  # noqa: E402
from mcmpy import repl  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def wait_for(pred, timeout=2.0):
    deadline = time.time() + timeout
    while not pred():
        if time.time() >= deadline:
            return False
        time.sleep(0.005)
    return True


class ReplTests(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-repl-")
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        sys.modules.pop("webrepl", None)
        sys.modules.pop("apps.webrepl", None)

    def test_background_runtime_keeps_main_thread_free(self):
        rt = mesh.Runtime(name="bg-repl", lib_path=LIB)
        seen = []

        @rt.on("rx", types=mesh.RAW_CUSTOM)
        def on_raw(pkt):
            seen.append(pkt.payload)

        rt.run_background(step_ms=2)
        self.assertTrue(wait_for(lambda: rt.started and rt.is_running()))
        raw = build_packet(mesh.DIRECT, mesh.RAW_CUSTOM, b"background")
        rt.backend.inject_rx(raw, -20, -50, 0)
        self.assertTrue(wait_for(lambda: seen == [b"background"]))
        rt.stop()
        self.assertTrue(wait_for(lambda: not rt.is_running()))
        # run_with_repl also uses the background thread on threaded ports.
        rt2 = mesh.Runtime(name="bg-repl2", lib_path=LIB)
        self.assertTrue(repl.run_with_repl(rt2, step_ms=2))
        self.assertTrue(wait_for(lambda: rt2.started and rt2.is_running()))
        rt2.stop()
        self.assertTrue(wait_for(lambda: not rt2.is_running()))

    def test_webrepl_helpers_with_fake_module(self):
        calls = []

        class FakeWebRepl:
            @staticmethod
            def start(port=8266):
                calls.append(port)

        sys.modules["webrepl"] = FakeWebRepl
        repl.start_webrepl("s3cret", port=8267)
        self.assertEqual(calls, [8267])
        with open(os.path.join(self.tmp, "webrepl_cfg.py")) as f:
            content = f.read()
        self.assertIn("PASS = 's3cret'", content)
        # No password: do not touch config file.
        repl.start_webrepl(None, port=8268, cfg_path="other_cfg.py")
        self.assertEqual(calls, [8267, 8268])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "other_cfg.py")))
        with self.assertRaises(ValueError):
            repl.write_webrepl_config("")
        with self.assertRaises(ValueError):
            repl.write_webrepl_config(None)

    def test_webrepl_app_disabled_by_default_and_starts_when_enabled(self):
        calls = []

        class FakeWebRepl:
            @staticmethod
            def start(port=8266):
                calls.append(port)

        sys.modules["webrepl"] = FakeWebRepl
        rt = mesh.Runtime(name="webrepl-app", lib_path=LIB)
        with rt:
            sys.modules.pop("apps.webrepl", None)
            app = importlib.import_module("apps.webrepl")
        self.assertFalse(app.CONFIG.enabled)
        rt.start(0)
        self.assertEqual(calls, [])
        self.assertEqual(rt.run_command("webrepl"), "stopped")

        rt2 = mesh.Runtime(name="webrepl-app2", lib_path=LIB)
        with rt2:
            sys.modules.pop("apps.webrepl", None)
            app2 = importlib.import_module("apps.webrepl")
        rt2.run_command("set webrepl.enabled true")
        rt2.run_command("set webrepl.password hunter2")
        rt2.run_command("set webrepl.port 9999")
        rt2.start(0)
        self.assertEqual(calls, [9999])
        self.assertEqual(rt2.run_command("webrepl"), "webrepl listening on port 9999")
        self.assertIn("PASS = 'hunter2'", open("webrepl_cfg.py").read())


if __name__ == "__main__":
    unittest.main()
