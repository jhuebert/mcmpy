import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import storage  # noqa: E402
from mcmpy.supervisor import Supervisor  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-storage-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_atomic_write_and_read(self):
        path = os.path.join(self.tmp, "sub", "state.bin")
        self.assertTrue(storage.atomic_write(path, b"first"))
        self.assertEqual(storage.read_file(path), b"first")
        self.assertTrue(storage.atomic_write(path, b"second-longer"))
        self.assertEqual(storage.read_file(path), b"second-longer")
        self.assertFalse(os.path.exists(path + ".tmp"))
        self.assertFalse(os.path.exists(path + ".bak"))

    def test_snapshot_save_load_and_bak_fallback(self):
        rt = mesh.Runtime(name="persist", lib_path=LIB)
        rt.add_channel("home", psk=b"secret")
        rt.kv_set("x", b"1")
        path = os.path.join(self.tmp, "state.bin")
        self.assertTrue(rt.save(path))
        self.assertEqual(rt.storage_used_kb > 0, True)
        self.assertEqual(rt.storage_total_kb > 0, True)
        self.assertFalse(rt.is_dirty())

        # Primary missing, .bak present -> fallback succeeds.
        os.rename(path, path + ".bak")
        rt2 = mesh.Runtime(name="persist2", lib_path=LIB)
        self.assertTrue(rt2.load(path))
        self.assertEqual(rt2.kv_get("x"), b"1")
        self.assertEqual(rt2.channel("home").hash, rt.channel("home").hash)

        # Corrupt primary with valid .bak -> falls back to .bak.
        with open(path, "wb") as f:
            f.write(b"garbage")
        rt3 = mesh.Runtime(name="persist3", lib_path=LIB)
        self.assertTrue(rt3.load(path))
        self.assertEqual(rt3.kv_get("x"), b"1")

        # Missing both -> False.
        os.remove(path)
        os.remove(path + ".bak")
        rt4 = mesh.Runtime(name="persist4", lib_path=LIB)
        self.assertFalse(rt4.load(path))

    def test_supervisor_autosave_and_save_command(self):
        rt = mesh.Runtime(name="autosave", lib_path=LIB)
        apps = os.path.join(self.tmp, "apps")
        os.mkdir(apps)
        state = os.path.join(self.tmp, "state.bin")
        sup = Supervisor(
            rt,
            apps_dir=apps,
            state_path=state,
            settle_seconds=0,
            auto_save_seconds=0.1,
        )
        sup.load_all()
        self.assertTrue(os.path.exists(state))
        self.assertFalse(rt.is_dirty())
        rt.start(0)
        rt.kv_set("later", b"value")
        self.assertTrue(rt.is_dirty())
        for t in range(10, 221, 10):
            rt.step(t)
        self.assertFalse(rt.is_dirty())
        rt2 = mesh.Runtime(name="autosave2", lib_path=LIB)
        self.assertTrue(rt2.load(state))
        self.assertEqual(rt2.kv_get("later"), b"value")

        # Manual save command forces a save.
        rt.kv_set("manual", b"yes")
        self.assertEqual(rt.run_command("supervisor save"), "saved")
        self.assertFalse(rt.is_dirty())
        rt3 = mesh.Runtime(name="autosave3", lib_path=LIB)
        self.assertTrue(rt3.load(state))
        self.assertEqual(rt3.kv_get("manual"), b"yes")
        self.assertIn("dirty=False", rt.run_command("supervisor"))


if __name__ == "__main__":
    unittest.main()
