import asyncio
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy._backend import ed25519_public  # noqa: E402
from mcmpy.bundle import create_bundle  # noqa: E402
from mcmpy.distribution import (  # noqa: E402
    DEFAULT_CHUNK_SIZE,
    TYPE_ABORT,
    TYPE_ACK,
    TYPE_START,
    BundleReceiver,
    distribute_bundle,
    pack_frame,
    parse_frame,
)
from mcmpy.sim import VirtualMesh  # noqa: E402
from mcmpy.supervisor import Supervisor  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))
SEED = bytes(range(32))
SEED_BAD = bytes(range(32, 64))
PUB = ed25519_public(SEED)


def write_app(root, version, body):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "main.py"), "w") as f:
        f.write(
            "import mcmpy as mesh\n\n"
            "@mesh.command('version')\n"
            "def version(args):\n"
            "    %s\n" % body
        )
    return {
        "name": "demo",
        "version": version,
        "api_version": 1,
        "entry": "main.py",
        "enabled": True,
        "capabilities": [],
        "channels": [],
        "description": "mesh distributed app",
    }


def wait_task(sim, task, rounds=6000, step_ms=10):
    """Advance virtual time until task is done (bounded)."""
    for _ in range(rounds):
        if task.done():
            break
        sim.run_for(step_ms, step_ms=step_ms)
        # Yield to asyncio so the distributor can run.
        import time

        time.sleep(0)
        # In a sync test we cannot await; callers use async helpers instead.
    return task


class DistributionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-dist-")
        self.apps = os.path.join(self.tmp, "apps")
        os.mkdir(self.apps)
        self.src1 = os.path.join(self.tmp, "src1")
        self.src2 = os.path.join(self.tmp, "src2")
        self.m1 = write_app(self.src1, "1.0.0", "return 'v1'")
        self.m2 = write_app(self.src2, "2.0.0", "return 'v2'")
        self.b1 = create_bundle(self.src1, self.m1, seed=SEED)
        self.b2 = create_bundle(self.src2, self.m2, seed=SEED)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def _setup(self, allowed_signers=None):
        sim = VirtualMesh()
        manager = sim.add_node("manager", lib_path=LIB)
        repeater = sim.add_node("repeater", lib_path=LIB)
        manager.start(0)
        repeater.start(0)
        sup = Supervisor(
            repeater,
            apps_dir=self.apps,
            settle_seconds=0,
            auto_save_seconds=0,
            trusted_signers=[PUB],
        )
        sup.load_all()
        receiver = BundleReceiver(
            repeater,
            self.apps,
            allowed_signers=allowed_signers if allowed_signers is not None else [PUB],
            supervisor=sup,
        )
        return sim, manager, repeater, sup, receiver

    async def _distribute(self, sim, manager, bundle, **kwargs):
        task = asyncio.ensure_future(distribute_bundle(manager, bundle, **kwargs))
        for _ in range(4000):
            if task.done():
                break
            await sim.run_for_async(10, step_ms=10)
        if not task.done():
            task.cancel()
            self.fail("distribution timed out in virtual mesh")
        return await task

    async def test_distribute_upgrade_and_rollback(self):
        sim, manager, repeater, sup, receiver = await self._setup()
        res = await self._distribute(sim, manager, self.b1)
        self.assertTrue(res["success"], res)
        self.assertEqual(res["name"], "demo")
        self.assertEqual(res["version"], "1.0.0")
        self.assertEqual(res["status"], "loaded")
        self.assertEqual(repeater.run_command("version"), "v1")
        self.assertEqual(receiver.installed, 1)

        res = await self._distribute(sim, manager, self.b2)
        self.assertTrue(res["success"], res)
        self.assertEqual(res["version"], "2.0.0")
        self.assertEqual(repeater.run_command("version"), "v2")
        self.assertEqual(receiver.installed, 2)
        self.assertEqual(sup.rollback_app("demo"), "rolled back demo")
        self.assertEqual(repeater.run_command("version"), "v1")

    async def test_small_chunks_and_unknown_signer_rejected(self):
        sim, manager, repeater, sup, receiver = await self._setup()
        # Force many small chunks to exercise stop-and-wait ACK flow.
        res = await self._distribute(sim, manager, self.b1, chunk_size=48)
        self.assertTrue(res["success"], res)
        self.assertGreater(res["chunks"], 5)
        self.assertEqual(repeater.run_command("version"), "v1")

        # Bundle signed by an untrusted key is transferred but rejected at install.
        bad = create_bundle(self.src2, self.m2, seed=SEED_BAD)
        res = await self._distribute(sim, manager, bad)
        self.assertFalse(res["success"], res)
        self.assertIn("trusted signer", res.get("error", ""))
        self.assertEqual(repeater.run_command("version"), "v1")
        self.assertGreaterEqual(receiver.rejected, 1)

        # Corrupted bundle rejected locally before sending any frames.
        corrupt = bytearray(self.b2)
        corrupt[20] ^= 1
        res = await self._distribute(sim, manager, bytes(corrupt))
        self.assertFalse(res["success"])
        self.assertEqual(repeater.run_command("version"), "v1")

    async def test_invalid_chunk_size(self):
        sim, manager, repeater, sup, receiver = await self._setup()
        res = await self._distribute(sim, manager, self.b1, chunk_size=0)
        self.assertFalse(res["success"])
        res = await self._distribute(sim, manager, self.b1, chunk_size=200)
        self.assertFalse(res["success"])

    async def test_receiver_validation_and_duplicate_start(self):
        sim, manager, repeater, sup, receiver = await self._setup()
        sent = []
        receiver._reply = lambda pkt, frame: sent.append(frame)
        fake_pkt = types.SimpleNamespace(payload=b"", route=1, path=b"", path_hash_size=1, path_hash_count=0)
        # Bad total size -> ABORT.
        frame = pack_frame(TYPE_START, 7, 0, 2, 999999, b"\x00" * 8, 1)
        receiver._on_packet(types.SimpleNamespace(**dict(fake_pkt.__dict__, payload=frame)))
        abort = parse_frame(sent[-1])
        self.assertEqual(abort["type"], TYPE_ABORT)
        self.assertEqual(abort["xfer_id"], 7)

        # Valid START -> ACK 0; duplicate START -> ACK current expected.
        total = len(self.b1)
        count = (total + DEFAULT_CHUNK_SIZE - 1) // DEFAULT_CHUNK_SIZE
        import hashlib

        sha8 = hashlib.sha256(self.b1).digest()[:8]
        start = pack_frame(TYPE_START, 9, 0, count, total, sha8, 1)
        receiver._on_packet(types.SimpleNamespace(**dict(fake_pkt.__dict__, payload=start)))
        ack = parse_frame(sent[-1])
        self.assertEqual((ack["type"], ack["xfer_id"], ack["chunk_index"]), (TYPE_ACK, 9, 0))
        receiver._on_packet(types.SimpleNamespace(**dict(fake_pkt.__dict__, payload=start)))
        ack2 = parse_frame(sent[-1])
        self.assertEqual((ack2["type"], ack2["chunk_index"]), (TYPE_ACK, 0))
        # Non-distribution payloads are ignored.
        receiver._on_packet(types.SimpleNamespace(**dict(fake_pkt.__dict__, payload=b"not a frame")))
        self.assertEqual(len(sent), 3)
        receiver.stop()


if __name__ == "__main__":
    unittest.main()
