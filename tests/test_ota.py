import hashlib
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
from mcmpy._backend import ed25519_public, ed25519_sign  # noqa: E402
from mcmpy.bundle import (  # noqa: E402
    BUNDLE_MAGIC,
    ZERO_SIG,
    create_bundle,
    has_rollback,
    install_bundle,
    parse_bundle,
    rollback_app,
    verify_bundle,
)
from mcmpy.supervisor import Supervisor  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))

SEED = bytes(range(32))
SEED2 = bytes(range(32, 64))
PUB = ed25519_public(SEED)
PUB2 = ed25519_public(SEED2)


def write_app(root, version="1.0.0", body="return 'v1'", name="demo"):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "main.py"), "w") as f:
        f.write(
            "import mcmpy as mesh\n\n"
            "@mesh.command('version')\n"
            "def version(args):\n"
            "    %s\n" % body
        )
    with open(os.path.join(root, "helper.py"), "w") as f:
        f.write("VALUE = %r\n" % version)
    return {
        "name": name,
        "version": version,
        "api_version": 1,
        "entry": "main.py",
        "enabled": True,
        "capabilities": [],
        "channels": [],
        "description": "ota test app",
    }


def make_raw_bundle(manifest, files, sign_seed=SEED):
    meta = {}
    for rel in sorted(files):
        data = files[rel]
        meta[rel] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest = dict(manifest)
    manifest["files"] = meta
    mbytes = json.dumps(manifest).encode()
    payload = b"".join(files[rel] for rel in sorted(files))
    body = BUNDLE_MAGIC + struct.pack("<H", len(mbytes)) + mbytes + struct.pack("<I", len(payload)) + payload
    sig = ZERO_SIG if sign_seed is None else ed25519_sign(sign_seed, body)
    return body + sig


class BundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-ota-")
        self.src = os.path.join(self.tmp, "src")
        self.manifest = write_app(self.src)
        self.rt = mesh.Runtime(name="bundle-node", lib_path=LIB)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_verify_and_tamper(self):
        data = create_bundle(self.src, self.manifest, seed=SEED)
        self.assertTrue(data.startswith(b"MCB1"))
        verified = verify_bundle(data, [PUB])
        self.assertEqual(verified["manifest"]["name"], "demo")
        self.assertEqual(verified["manifest"]["version"], "1.0.0")
        self.assertEqual(verified["signer"], PUB)
        self.assertFalse(verified["unsigned"])
        self.assertEqual(
            verified["files"]["helper.py"], open(os.path.join(self.src, "helper.py"), "rb").read()
        )
        # Wrong signer rejected.
        with self.assertRaises(ValueError):
            verify_bundle(data, [PUB2])
        with self.assertRaises(ValueError):
            verify_bundle(data, [])
        # Tampered payload/manifest/signature rejected.
        bad = bytearray(data)
        bad[10] ^= 1
        with self.assertRaises(ValueError):
            verify_bundle(bytes(bad), [PUB])
        bad = bytearray(data)
        bad[-1] ^= 1
        with self.assertRaises(ValueError):
            verify_bundle(bytes(bad), [PUB])
        with self.assertRaises(ValueError):
            parse_bundle(data[:-1])
        with self.assertRaises(ValueError):
            parse_bundle(b"XXXX" + data[4:])
        # Unsigned bundle is rejected unless explicitly allowed.
        unsigned = create_bundle(self.src, self.manifest)
        with self.assertRaises(ValueError):
            verify_bundle(unsigned, [PUB])
        verified = verify_bundle(unsigned, [PUB], allow_unsigned=True)
        self.assertTrue(verified["unsigned"])
        self.assertIsNone(verified["signer"])

    def test_path_traversal_and_entry_validation(self):
        manifest = dict(self.manifest)
        bad = make_raw_bundle(
            manifest, {"main.py": b"x = 1\n", "../evil.py": b"pwned = True\n"}
        )
        with self.assertRaises(ValueError):
            parse_bundle(bad)
        with self.assertRaises(ValueError):
            install_bundle(self.rt, os.path.join(self.tmp, "apps"), bad, allowed_signers=[PUB])
        # Hidden files / absolute paths also rejected.
        for path in ("/abs.py", "a\\b.py", ".hidden.py", "dir/../x.py", "C:evil.py"):
            bad = make_raw_bundle(manifest, {"main.py": b"x = 1\n", path: b"x"})
            with self.assertRaises(ValueError):
                parse_bundle(bad)
        # Manifest entry must be present in files.
        m2 = dict(manifest)
        m2["entry"] = "missing.py"
        bad = make_raw_bundle(m2, {"main.py": b"x = 1\n"})
        with self.assertRaises(ValueError):
            install_bundle(self.rt, os.path.join(self.tmp, "apps"), bad, allowed_signers=[PUB])
        # Manifest digest/size mismatch.
        m3 = dict(manifest)
        raw = bytearray(make_raw_bundle(m3, {"main.py": b"x = 1\n"}))
        idx = raw.find(b"x = 1")
        raw[idx] = ord("y")
        # Recompute nothing -> digest mismatch (signature also invalid but parse fails first).
        with self.assertRaises(ValueError):
            parse_bundle(bytes(raw))


class SupervisorBundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-ota-sup-")
        self.apps = os.path.join(self.tmp, "apps")
        os.mkdir(self.apps)
        self.src_v1 = os.path.join(self.tmp, "src_v1")
        self.src_v2 = os.path.join(self.tmp, "src_v2")
        self.m_v1 = write_app(self.src_v1, "1.0.0", "return 'v1'")
        self.m_v2 = write_app(self.src_v2, "2.0.0", "return 'v2'")
        self.bundle_v1 = create_bundle(self.src_v1, self.m_v1, seed=SEED)
        self.bundle_v2 = create_bundle(self.src_v2, self.m_v2, seed=SEED)
        self.rt = mesh.Runtime(name="ota-node", lib_path=LIB)
        self.sup = Supervisor(
            self.rt,
            apps_dir=self.apps,
            state_path=os.path.join(self.tmp, "state.bin"),
            settle_seconds=0,
            auto_save_seconds=0,
            trusted_signers=[PUB.hex()],
        )
        self.sup.load_all()
        self.rt.start(0)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_install_upgrade_rollback(self):
        res = self.sup.install_bundle(self.bundle_v1)
        self.assertEqual(res["name"], "demo")
        self.assertEqual(res["version"], "1.0.0")
        self.assertEqual(res["status"], "loaded")
        self.assertEqual(self.rt.run_command("version"), "v1")
        self.assertIn("demo", self.sup.records)
        self.assertEqual(self.sup.records["demo"].manifest["version"], "1.0.0")
        self.assertFalse(has_rollback(self.apps, "demo"))

        res = self.sup.install_bundle(self.bundle_v2)
        self.assertEqual(res["version"], "2.0.0")
        self.assertEqual(res["status"], "loaded")
        self.assertEqual(self.rt.run_command("version"), "v2")
        self.assertTrue(has_rollback(self.apps, "demo"))

        # Rollback restores v1 and reloads it (command swapped cleanly).
        self.assertEqual(self.sup.rollback_app("demo"), "rolled back demo")
        self.assertEqual(self.rt.run_command("version"), "v1")
        self.assertEqual(self.sup.records["demo"].manifest["version"], "1.0.0")
        self.assertFalse(has_rollback(self.apps, "demo"))
        self.assertIn("error:", self.sup.rollback_app("demo"))

        # Bad signature does not disturb the installed app.
        bad = bytearray(self.bundle_v2)
        bad[-1] ^= 1
        with self.assertRaises(ValueError):
            self.sup.install_bundle(bytes(bad))
        self.assertEqual(self.rt.run_command("version"), "v1")
        # Unknown signer / no signer configured rejected.
        self.assertEqual(self.sup.install_bundle.__self__.trusted_signers, [PUB])
        with self.assertRaises(ValueError):
            self.sup.install_bundle(self.bundle_v2, allowed_signers=[PUB2])
        with self.assertRaises(ValueError):
            self.sup.install_bundle(self.bundle_v2, allowed_signers=[])

    def test_install_failed_load_then_rollback(self):
        self.sup.install_bundle(self.bundle_v1)
        self.assertEqual(self.rt.run_command("version"), "v1")
        # v3 bundle has a syntax error: installs, load fails, rollback restores.
        src_bad = os.path.join(self.tmp, "src_bad")
        os.mkdir(src_bad)
        with open(os.path.join(src_bad, "main.py"), "w") as f:
            f.write("def broken(:\n")
        m_bad = {
            "name": "demo",
            "version": "3.0.0",
            "api_version": 1,
            "entry": "main.py",
            "enabled": True,
            "capabilities": [],
            "channels": [],
        }
        bad_bundle = create_bundle(src_bad, m_bad, seed=SEED)
        res = self.sup.install_bundle(bad_bundle)
        self.assertEqual(res["version"], "3.0.0")
        self.assertEqual(res["status"], "installed_load_failed")
        self.assertEqual(self.sup.records["demo"].status, "failed")
        self.assertEqual(self.sup.rollback_app("demo"), "rolled back demo")
        self.assertEqual(self.rt.run_command("version"), "v1")
        self.assertEqual(self.sup.records["demo"].status, "loaded")

    def test_cli_install_and_rollback(self):
        path = os.path.join(self.tmp, "v1.mcb")
        with open(path, "wb") as f:
            f.write(self.bundle_v1)
        out = self.rt.run_command("app install " + path)
        self.assertTrue(out.startswith("installed demo 1.0.0"), out)
        self.assertEqual(self.rt.run_command("version"), "v1")
        path2 = os.path.join(self.tmp, "v2.mcb")
        with open(path2, "wb") as f:
            f.write(self.bundle_v2)
        self.assertTrue(self.rt.run_command("app install " + path2).startswith("installed demo 2.0.0"))
        self.assertEqual(self.rt.run_command("version"), "v2")
        self.assertEqual(self.rt.run_command("app rollback demo"), "rolled back demo")
        self.assertEqual(self.rt.run_command("version"), "v1")
        self.assertTrue(self.rt.run_command("app install /missing.mcb").startswith("error:"))
        self.assertTrue(self.rt.run_command("app install " + path2, admin=True).startswith("installed"))

    def test_unsigned_bundle_when_allowed(self):
        unsigned = create_bundle(self.src_v1, self.m_v1)
        with self.assertRaises(ValueError):
            self.sup.install_bundle(unsigned)
        res = self.sup.install_bundle(unsigned, allow_unsigned=True)
        self.assertTrue(res["unsigned"])
        self.assertEqual(self.rt.run_command("version"), "v1")


if __name__ == "__main__":
    unittest.main()
