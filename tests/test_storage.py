import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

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

    def test_stat_helpers_list_entries_and_tree_size(self):
        nested = os.path.join(self.tmp, "nested")
        os.makedirs(os.path.join(nested, "fonts"))
        with open(os.path.join(nested, "a.txt"), "wb") as f:
            f.write(b"abcde")
        with open(os.path.join(nested, "fonts", "b.woff2"), "wb") as f:
            f.write(b"xyz")
        with open(os.path.join(nested, ".hidden"), "wb") as f:
            f.write(b"12")

        self.assertEqual(storage.stat_info(nested), (True, 0))
        self.assertEqual(storage.stat_info(os.path.join(nested, "a.txt")), (False, 5))
        self.assertTrue(storage.is_dir(nested))
        self.assertFalse(storage.is_dir(os.path.join(nested, "a.txt")))
        self.assertFalse(storage.is_dir(os.path.join(nested, "missing")))

        entries = {
            name: (is_dir_entry, size)
            for name, is_dir_entry, size in storage.list_entries(nested)
        }
        self.assertEqual(entries, {
            "a.txt": (False, 5),
            "fonts": (True, 0),
            ".hidden": (False, 2),
        })
        self.assertEqual(storage.tree_size(nested), 10)
        self.assertEqual(storage.tree_size(os.path.join(nested, "a.txt")), 5)
        self.assertEqual(storage.tree_size(os.path.join(nested, "missing")), 0)
        self.assertFalse(storage.remove_tree(""))
        self.assertFalse(storage.remove_tree("/"))
        self.assertFalse(storage.remove_tree(os.path.join(nested, "missing")))
        self.assertTrue(storage.remove_tree(os.path.join(nested, "a.txt")))
        self.assertFalse(os.path.exists(os.path.join(nested, "a.txt")))
        self.assertTrue(storage.remove_tree(nested))
        self.assertFalse(os.path.exists(nested))

    def test_list_entries_uses_micropython_ilistdir_type_and_size(self):
        def fake_ilistdir(path):
            self.assertEqual(path, "/apps/demo")
            return [
                ("fonts", 0x4000, 0, 4096),
                ("main.mpy", 0x8000, 0, 1234),
            ]

        with mock.patch.object(
            storage.os, "ilistdir", fake_ilistdir, create=True
        ), mock.patch.object(
            storage, "stat_info", side_effect=AssertionError("unexpected stat")
        ):
            entries = storage.list_entries("/apps/demo")
        self.assertEqual(
            entries,
            [("fonts", True, 0), ("main.mpy", False, 1234)],
        )

    def test_statvfs_cache_expiry_and_write_invalidation(self):
        storage.invalidate_statvfs()
        first = (4096, 4096, 100, 25, 25, 0, 0, 0, 0, 255)
        second = (4096, 4096, 100, 50, 50, 0, 0, 0, 0, 255)
        third = (4096, 4096, 100, 75, 75, 0, 0, 0, 0, 255)
        with mock.patch.object(
            storage.os, "statvfs", side_effect=[first, second, third]
        ) as statvfs:
            with mock.patch.object(
                storage, "_mono_ms", side_effect=[100, 500, 2500, 2600]
            ):
                self.assertEqual(
                    storage.statvfs_kb(self.tmp, cached=True), (300, 400)
                )
                self.assertEqual(
                    storage.statvfs_kb(self.tmp, cached=True), (300, 400)
                )
                self.assertEqual(
                    storage.statvfs_kb(self.tmp, cached=True), (200, 400)
                )
            self.assertEqual(statvfs.call_count, 2)
            path = os.path.join(self.tmp, "sub", "state.bin")
            storage.atomic_write(path, b"data")
            self.assertEqual(
                storage.statvfs_kb(self.tmp, cached=True), (100, 400)
            )
            self.assertEqual(statvfs.call_count, 3)
        storage.invalidate_statvfs()



if __name__ == "__main__":
    unittest.main()
