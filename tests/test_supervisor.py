import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402
from mcmpy.companion import CompanionSession  # noqa: E402
from mcmpy.supervisor import Supervisor, validate_manifest  # noqa: E402

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))

BOT_SOURCE = """
import mcmpy as mesh

CONFIG = mesh.Config("botapp", greeting=mesh.Str("hi"))

@mesh.on("rx", types=mesh.RAW_CUSTOM)
def on_raw(pkt):
    n = int((mesh.kv_get("bot.count") or b"0").decode()) + 1
    mesh.kv_set("bot.count", str(n).encode())

@mesh.command("botping")
def botping(args):
    return "pong " + args
"""


def write_app(base, dir_name, manifest, source=None):
    app_dir = os.path.join(base, dir_name)
    os.makedirs(app_dir)
    if manifest is not None:
        with open(os.path.join(app_dir, "app.json"), "w") as f:
            if isinstance(manifest, str):
                f.write(manifest)
            else:
                json.dump(manifest, f)
    if source is not None:
        with open(os.path.join(app_dir, "main.py"), "w") as f:
            f.write(source)
    return app_dir


class ManifestTests(unittest.TestCase):
    def test_validate(self):
        m = validate_manifest({"name": "a", "capabilities": ["radio"], "channels": ["home"]}, "dir")
        self.assertEqual(m["name"], "a")
        self.assertEqual(m["entry"], "main.py")
        self.assertEqual(m["api_version"], mesh.API_VERSION)
        self.assertEqual(validate_manifest({}, "dir")["name"], "dir")
        for bad in (
            {"name": ""},
            {"name": "a", "api_version": 99},
            {"name": "a", "entry": "../evil.py"},
            {"name": "a", "enabled": "yes"},
            {"name": "a", "capabilities": "radio"},
            {"name": "a", "channels": [1]},
            {"name": "a", "version": 1},
        ):
            with self.assertRaises(ValueError):
                validate_manifest(bad, "dir")


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="mcmpy_apps_")
        self.apps = os.path.join(self.tmp, "apps")
        os.makedirs(self.apps)
        self.rt = mesh.Runtime(name="sup-node", lib_path=LIB)
        self.rt.add_channel("home", psk=b"secret")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_load_validate_and_unload(self):
        write_app(
            self.apps,
            "bot",
            {
                "name": "bot",
                "version": "1.0.0",
                "capabilities": ["radio", "config", "commands"],
                "channels": ["home"],
            },
            BOT_SOURCE,
        )
        write_app(self.apps, "off", {"name": "off", "enabled": False}, "x = 1\n")
        write_app(self.apps, "nocap", {"name": "nocap", "capabilities": ["wifi"]}, "x = 1\n")
        write_app(self.apps, "nochan", {"name": "nochan", "channels": ["missing"]}, "x = 1\n")
        write_app(self.apps, "broken", {"name": "broken"}, "raise RuntimeError('boom')\n")
        write_app(
            self.apps,
            "partial",
            {"name": "partial"},
            "import mcmpy as mesh\n@mesh.command('partialcmd')\ndef f(args): return 'x'\nraise RuntimeError('late')\n",
        )
        write_app(self.apps, "badjson", "{not json", None)
        write_app(self.apps, "nomanifest", None, "x = 1\n")

        sup = Supervisor(self.rt, self.apps, settle_seconds=0)
        records = sup.load_all()
        by_name = {r.name: r for r in records}
        self.assertEqual(by_name["bot"].status, "loaded")
        self.assertEqual(by_name["off"].status, "disabled")
        self.assertEqual(by_name["nocap"].status, "failed")
        self.assertIn("missing capability", by_name["nocap"].error)
        self.assertEqual(by_name["nochan"].status, "failed")
        self.assertIn("missing channel", by_name["nochan"].error)
        self.assertEqual(by_name["broken"].status, "failed")
        self.assertIn("boom", by_name["broken"].error)
        self.assertEqual(by_name["partial"].status, "failed")
        self.assertNotIn("partialcmd", self.rt._commands)
        self.assertEqual(by_name["badjson"].status, "failed")
        self.assertEqual(by_name["nomanifest"].status, "failed")

        self.rt.start(0)
        # Config and command from the loaded app work.
        self.assertEqual(self.rt.run_command("get botapp.greeting"), "hi")
        self.assertEqual(self.rt.run_command("botping x"), "pong x")
        # Handler registered by app works.
        raw = build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"a")
        self.rt.backend.inject_rx(raw, 0, -50, 0)
        self.rt.step(0)
        self.assertEqual(self.rt.kv_get("bot.count"), b"1")

        # Supervisor and app commands.
        status = self.rt.run_command("supervisor")
        self.assertIn("safe_mode=False", status)
        self.assertIn("bot loaded", status)
        self.assertIn("bot loaded", self.rt.run_command("app list"))
        info = json.loads(self.rt.run_command("app info bot"))
        self.assertEqual(info["version"], "1.0.0")
        self.assertEqual(info["status"], "loaded")

        # Reload replaces handlers rather than duplicating them.
        self.assertEqual(self.rt.run_command("app reload bot"), "reloaded bot")
        self.rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"b"), 0, -50, 1)
        self.rt.step(1)
        self.assertEqual(self.rt.kv_get("bot.count"), b"2")

        # Disable removes handlers/commands/config from the runtime.
        self.assertEqual(self.rt.run_command("app disable bot"), "disabled bot")
        self.rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"c"), 0, -50, 2)
        self.rt.step(2)
        self.assertEqual(self.rt.kv_get("bot.count"), b"2")
        self.assertIn("unknown command", self.rt.run_command("botping x"))
        self.assertNotIn("botapp", self.rt._configs)

        # Enable loads it again.
        self.assertEqual(self.rt.run_command("app enable bot"), "enabled bot")
        self.rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"d"), 0, -50, 3)
        self.rt.step(3)
        self.assertEqual(self.rt.kv_get("bot.count"), b"3")
        self.assertEqual(self.rt.run_command("botping x"), "pong x")

        # Companion app commands (apps.list open, mutations admin only).
        session = CompanionSession(self.rt, None, admin=True)
        resp = session.handle_line(json.dumps({"id": 1, "cmd": "apps.list"}).encode())
        self.assertTrue(resp["ok"])
        self.assertFalse(resp["result"]["safe_mode"])
        self.assertTrue(any(a["name"] == "bot" and a["status"] == "loaded" for a in resp["result"]["apps"]))
        denied = CompanionSession(self.rt, None, admin=False).handle_line(
            json.dumps({"id": 2, "cmd": "apps.disable", "args": {"name": "bot"}}).encode()
        )
        self.assertFalse(denied["ok"])
        self.assertIn("admin", denied["error"])

    def test_safe_mode_and_state_persistence(self):
        write_app(
            self.apps,
            "echo",
            {"name": "echo"},
            "import mcmpy as mesh\n@mesh.command('echoapp')\ndef f(args): return 'echo'\n",
        )
        state = os.path.join(self.tmp, "state.bin")

        rt1 = mesh.Runtime(name="safe-node", lib_path=LIB)
        sup1 = Supervisor(rt1, self.apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
        recs = sup1.load_all()
        self.assertFalse(sup1.safe_mode)
        self.assertEqual(sup1.boot_count, 1)
        self.assertEqual({r.name: r.status for r in recs}["echo"], "loaded")
        self.assertTrue(os.path.exists(state))

        # Second boot without a healthy settle enters safe mode.
        rt2 = mesh.Runtime(name="safe-node", lib_path=LIB)
        sup2 = Supervisor(rt2, self.apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
        recs = sup2.load_all()
        self.assertTrue(sup2.safe_mode)
        self.assertEqual(sup2.boot_count, 2)
        self.assertEqual({r.name: r.status for r in recs}["echo"], "blocked")
        self.assertNotIn("echoapp", rt2._commands)
        self.assertIn("safe_mode=True", rt2.run_command("supervisor"))
        self.assertIn("error: safe mode", rt2.run_command("app reload echo"))

        # Reset clears safe mode and boot counter; next boot loads apps.
        self.assertIn("cleared", rt2.run_command("supervisor reset"))
        self.assertFalse(sup2.safe_mode)
        self.assertEqual(rt2.kv_get("sys.boot_count"), b"0")
        rt3 = mesh.Runtime(name="safe-node", lib_path=LIB)
        sup3 = Supervisor(rt3, self.apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
        recs = sup3.load_all()
        self.assertFalse(sup3.safe_mode)
        self.assertEqual(sup3.boot_count, 1)
        self.assertEqual({r.name: r.status for r in recs}["echo"], "loaded")

        # A healthy settle resets the boot counter before the next boot.
        sup3.mark_healthy()
        self.assertEqual(rt3.kv_get("sys.boot_count"), b"0")
        rt4 = mesh.Runtime(name="safe-node", lib_path=LIB)
        sup4 = Supervisor(rt4, self.apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
        sup4.load_all()
        self.assertFalse(sup4.safe_mode)
        self.assertEqual(sup4.boot_count, 1)

    def test_settle_timer_marks_healthy(self):
        write_app(self.apps, "tick", {"name": "tick"}, "x = 1\n")
        state = os.path.join(self.tmp, "state.bin")
        rt = mesh.Runtime(name="settle-node", lib_path=LIB)
        sup = Supervisor(rt, self.apps, state_path=state, safe_mode_threshold=3, settle_seconds=0.01)
        sup.load_all()
        self.assertEqual(rt.kv_get("sys.boot_count"), b"1")
        rt.start(0)
        rt.step(20)
        self.assertTrue(sup.healthy)
        self.assertEqual(rt.kv_get("sys.boot_count"), b"0")

    def test_force_safe_mode(self):
        write_app(self.apps, "echo", {"name": "echo"}, "x = 1\n")
        rt = mesh.Runtime(name="force-safe", lib_path=LIB)
        sup = Supervisor(rt, self.apps, safe_mode=True, settle_seconds=0)
        recs = sup.load_all()
        self.assertTrue(sup.safe_mode)
        self.assertEqual(recs[0].status, "blocked")


if __name__ == "__main__":
    unittest.main()
