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

    def test_background_device_keeps_main_thread_free(self):
        seen = []

        @mesh.listen(
            flt.Events.DEVICE_RX,
            when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
        )
        def on_raw(ctx):
            seen.append(ctx.source.payload)

        mesh.run_background(step_ms=2)
        dev = mesh.get_device()
        self.assertTrue(wait_for(lambda: dev._started and dev.is_running()))
        raw = build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"background")
        dev.inject_rx(raw, -20, -50)
        self.assertTrue(wait_for(lambda: seen == [b"background"]))
        mesh.stop()
        self.assertTrue(wait_for(lambda: not dev.is_running()))

        mesh.reset()
        before = len(mesh.get_device().transmissions)
        self.assertTrue(mesh.run_with_repl(step_ms=2))
        dev = mesh.get_device()
        self.assertTrue(wait_for(lambda: dev._started and dev.is_running()))
        mesh.stop()
        self.assertTrue(wait_for(lambda: not dev.is_running()))


if __name__ == "__main__":
    unittest.main()
