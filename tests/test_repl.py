import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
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
        mesh.reset()

    def tearDown(self):
        mesh.reset()
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)
        sys.modules.pop("webrepl", None)

    def test_background_device_keeps_main_thread_free(self):
        seen = []

        @mesh.listen(
            flt.Events.DEVICE_RX,
            when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.RAW_CUSTOM),
        )
        def on_raw(ctx):
            seen.append(ctx.source.payload)

        mesh.run_background(step_ms=2)
        dev = mesh.get_device()
        self.assertTrue(wait_for(lambda: dev._started and dev.is_running()))
        raw = build_packet(mesh.DIRECT, mesh.RAW_CUSTOM, b"background")
        dev.inject_rx(raw, -20, -50)
        self.assertTrue(wait_for(lambda: seen == [b"background"]))
        mesh.stop()
        self.assertTrue(wait_for(lambda: not dev.is_running()))

        mesh.reset()
        before = len(mesh.get_device().transmissions)
        self.assertTrue(repl.run_with_repl(mesh.get_device(), step_ms=2))
        dev = mesh.get_device()
        self.assertTrue(wait_for(lambda: dev._started and dev.is_running()))
        mesh.stop()
        self.assertTrue(wait_for(lambda: not dev.is_running()))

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
        repl.start_webrepl(None, port=8268, cfg_path="other_cfg.py")
        self.assertEqual(calls, [8267, 8268])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "other_cfg.py")))
        with self.assertRaises(ValueError):
            repl.write_webrepl_config("")
        with self.assertRaises(ValueError):
            repl.write_webrepl_config(None)


if __name__ == "__main__":
    unittest.main()
