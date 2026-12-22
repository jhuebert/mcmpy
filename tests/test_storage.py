import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy import storage  # noqa: E402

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

    def test_json_helpers_exists_and_bak_fallback(self):
        path = os.path.join(self.tmp, "state", "doc.json")
        self.assertFalse(storage.exists(path))
        self.assertIsNone(storage.load_json(path))
        self.assertEqual(storage.load_json(path, []), [])
        self.assertTrue(storage.save_json(path, {"a": [1, 2]}))
        self.assertTrue(storage.exists(path))
        self.assertEqual(storage.load_json(path), {"a": [1, 2]})
        with open(path, "rb") as f:
            self.assertTrue(f.read().endswith(b"\n"))
        os.rename(path, path + ".bak")
        self.assertEqual(storage.load_json(path, {}), {"a": [1, 2]})
        with open(path, "wb") as f:
            f.write(b"not json")
        self.assertEqual(storage.load_json(path, {"fallback": True}), {"a": [1, 2]})

    def test_snapshot_save_load_and_bak_fallback(self):
        rt = Runtime(name="persist", lib_path=LIB)
        rt.add_channel("home", psk=b"secret")
        rt.kv_set("x", b"1")
        path = os.path.join(self.tmp, "state.bin")
        self.assertTrue(rt.save(path))
        self.assertEqual(rt.storage_used_kb > 0, True)
        self.assertEqual(rt.storage_total_kb > 0, True)
        self.assertFalse(rt.is_dirty())

        # Primary missing, .bak present -> fallback succeeds.
        os.rename(path, path + ".bak")
        rt2 = Runtime(name="persist2", lib_path=LIB)
        self.assertTrue(rt2.load(path))
        self.assertEqual(rt2.kv_get("x"), b"1")
        self.assertEqual(rt2.channel("home").hash, rt.channel("home").hash)

        # Corrupt primary with valid .bak -> falls back to .bak.
        with open(path, "wb") as f:
            f.write(b"garbage")
        rt3 = Runtime(name="persist3", lib_path=LIB)
        self.assertTrue(rt3.load(path))
        self.assertEqual(rt3.kv_get("x"), b"1")

        # Missing both -> False.
        os.remove(path)
        os.remove(path + ".bak")
        rt4 = Runtime(name="persist4", lib_path=LIB)
        self.assertFalse(rt4.load(path))



if __name__ == "__main__":
    unittest.main()
