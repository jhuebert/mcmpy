import glob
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
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_RUN_CLI_COMMAND,
    RESP_CODE_CLI_REPLY,
    MeshCoreCompanionSession,
)
from mcmpy.messaging import Messenger  # noqa: E402
from _helpers import load_module  # noqa: E402


class ExampleCompileTests(unittest.TestCase):
    def test_all_examples_compile(self):
        example_apps = sorted(glob.glob(os.path.join(ROOT, "examples", "*", "main.py")))
        self.assertGreaterEqual(len(example_apps), 4)
        for path in example_apps:
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)
        for path in sorted(glob.glob(os.path.join(ROOT, "apps", "*", "main.py"))):
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)

    def test_premier_app_assets_exist_and_are_offline(self):
        for app_id in ("companions", "repeater", "bot"):
            app_dir = os.path.join(ROOT, "apps", app_id)
            for name in (
                "main.py",
                "index.html",
                "style.css",
                "app.js",
                "favicon.svg",
                "fonts/instrument-sans.woff2",
                "fonts/plex-mono-400.woff2",
                "fonts/plex-mono-500.woff2",
                "fonts/LICENSE-instrument-sans.txt",
                "fonts/LICENSE-ibm-plex-mono.txt",
            ):
                self.assertTrue(os.path.exists(os.path.join(app_dir, name)), (app_id, name))
            self.assertTrue(os.path.exists(os.path.join(app_dir, "app.json")))
            with open(os.path.join(app_dir, "index.html")) as f:
                html = f.read()
            self.assertIn('href="/style.css"', html)
            self.assertIn('src="/app.js"', html)
            self.assertIn('/fonts/instrument-sans.woff2', html)
            lowered = html.lower()
            for marker in ("cdn", "googleapis", "unpkg", "jsdelivr"):
                self.assertNotIn(marker, lowered)
            with open(os.path.join(app_dir, "style.css")) as f:
                css = f.read()
            self.assertIn('url("/fonts/instrument-sans.woff2")', css)
            self.assertIn('url("/fonts/plex-mono-400.woff2")', css)
            self.assertNotIn("http://", css)
            self.assertNotIn("https://", css)

class ExampleBehaviourTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-examples-")
        config_mod._CONFIG_ROOT = self.tmp
        self.dev = mesh.get_device()
        self.dev.simulate_air = True

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_python_cli_example(self):
        mod = load_module("examples/python_cli/main.py", "example_python_cli")
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        node = mod.make_python_cli(port=None)
        self.assertEqual(node.run_command("py 1 + 2"), "3")
        self.assertEqual(node.run_command("py x = 5"), "ok")
        self.assertEqual(node.run_command("py x * 3"), "15")
        self.assertEqual(node.run_command('py print("hello", 1)'), "hello 1")
        out = node.run_command("py 1 / 0")
        self.assertTrue(out.startswith("error: ZeroDivisionError:"), out)
        self.assertEqual(node.run_command("py"), "usage: py <expression or statement>")
        self.assertEqual(
            node.runtime.run_command("py 1 + 1", role="client"),
            "error: admin required",
        )
        self.assertEqual(
            node.runtime.run_command("py 1 + 1", role="admin"),
            "2",
        )
        session = MeshCoreCompanionSession(node.runtime, None, admin=True)
        reply = session.handle_payload(
            bytes((CMD_RUN_CLI_COMMAND,)) + b"py 2 + 3"
        )[0]
        self.assertEqual(reply[0], RESP_CODE_CLI_REPLY)
        self.assertEqual(reply[1:], b"5")

    def test_bbs_example_dm_commands_and_persistence(self):
        mod = load_module("apps/bbs/main.py", "example_bbs")
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        posts_path = os.path.join(self.tmp, "bbs", "posts.json")
        node = mod.make_bbs(posts_path=posts_path)
        other = mesh.Companion("alice", port=None, ble=False)
        node.add_contact("alice", other.pubkey)
        other.add_contact("bbs", node.pubkey)
        self.dev.start(0)

        def ask(text):
            other.runtime.messaging.clear_inbox()
            other.send_dm("bbs", text)
            self.dev.run_for(1500, step_ms=20)
            msg = other.runtime.next_message()
            return msg.text if msg is not None else None

        self.assertIn("post <text>", ask("help"))
        self.assertEqual(ask("post hello world"), "posted #1")
        self.assertEqual(ask("latest"), "#1 alice: hello world")
        self.assertEqual(ask("read"), "#1 alice: hello world")
        self.assertEqual(ask("post second post"), "posted #2")
        self.assertEqual(ask("read 1"), "#1 alice: hello world")
        self.assertEqual(ask("del 2"), "deleted #2")
        with open(posts_path, "r") as f:
            posts = json.load(f)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]["text"], "hello world")
        self.assertEqual(node.run_command("bbs.post admin post", role="admin"),
                         "posted #3")
        self.assertEqual(node.run_command("bbs.clear", role="admin"), "cleared")
        with open(posts_path, "r") as f:
            self.assertEqual(json.load(f), [])



if __name__ == "__main__":
    unittest.main()
