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
        paths = sorted(glob.glob(os.path.join(ROOT, "examples", "*.py")))
        self.assertGreaterEqual(len(paths), 1)
        for path in paths:
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("mesh.run()", source)
        for path in sorted(glob.glob(os.path.join(ROOT, "apps", "*", "main.py"))):
            with open(path, "r") as f:
                source = f.read()
            compile(source, path, "exec")
            self.assertIn("def setup(app)", source)
            self.assertNotIn("mesh.run()", source)

    def test_webui_directory_assets_exist_and_are_offline(self):
        webui = os.path.join(ROOT, "apps", "webui")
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
            self.assertTrue(os.path.exists(os.path.join(webui, name)), name)
        self.assertTrue(os.path.exists(os.path.join(webui, "app.json")))
        with open(os.path.join(webui, "index.html")) as f:
            html = f.read()
        self.assertIn('href="/style.css"', html)
        self.assertIn('src="/app.js"', html)
        self.assertIn('/fonts/instrument-sans.woff2', html)
        lowered = html.lower()
        for marker in ("cdn", "googleapis", "unpkg", "jsdelivr"):
            self.assertNotIn(marker, lowered)
        with open(os.path.join(webui, "style.css")) as f:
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
        mod = load_module("examples/python_cli.py", "example_python_cli")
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

    def test_room_server_example_login_post_push_and_cli(self):
        mod = load_module("apps/room_server/main.py", "example_room_server")
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        room = mod.make_room()

        def make_client(name):
            node = mesh.Companion(name, port=None, ble=False)
            node.add_contact("room", room.pubkey, type=mesh.ADV_TYPE_ROOM)
            responses = []

            @node.listen(flt.Events.RESPONSE)
            def on_response(ctx):
                responses.append(ctx.source)

            return node, responses

        c1, responses1 = make_client("client1")
        c2, responses2 = make_client("client2")
        bad, bad_responses = make_client("bad")
        self.dev.start(0)

        # Invalid room password gets no response and does not create a client.
        bad.send_login(bad.contact("room"), "wrong")
        self.dev.run_for(800, step_ms=20)
        self.assertEqual(bad_responses, [])
        self.assertIsNone(room.contact_find(bad.pubkey))

        # Guest logins (MeshCore room guest password -> read/write).
        self.assertTrue(c1.send_login(c1.contact("room"), "hello", sync_since=7))
        self.assertTrue(c2.send_login(c2.contact("room"), "hello", sync_since=0))
        self.dev.run_for(1500, step_ms=20)
        self.assertEqual(len(responses1), 1)
        self.assertEqual(responses1[0]["kind"], "login")
        self.assertEqual(responses1[0]["data"][0], mesh.RESP_SERVER_LOGIN_OK)
        self.assertEqual(responses1[0]["data"][3] & 3, 2)  # read/write
        self.assertEqual(len(responses2), 1)
        self.assertIsNotNone(room.contact_find(c1.pubkey))
        self.assertIsNotNone(room.contact_find(c2.pubkey))

        # A plain client post is ACKed by the room and pushed to other clients.
        res = c1.send_message(c1.contact("room"), "hello room", timestamp=12345)
        self.assertTrue(res.success)
        self.dev.run_for(1000, step_ms=20)
        self.assertGreaterEqual(c1.runtime.messaging.acks_received, 1)
        self.dev.run_for(5000, step_ms=50)
        msg = c2.runtime.next_message()
        self.assertIsNotNone(msg)
        self.assertEqual(msg.kind, "contact")
        self.assertEqual(msg.pubkey, room.pubkey)
        self.assertEqual(msg.txt_type, mesh.TXT_TYPE_SIGNED_PLAIN)
        self.assertEqual(msg.text, "hello room")
        self.assertEqual(msg.data, c1.pubkey[:4])
        self.assertEqual(c1.runtime.next_message(), None)  # authors don't get pushes
        # Client ACK was processed: no duplicate push on later ticks.
        c2.runtime.messaging.clear_inbox()
        self.dev.run_for(3000, step_ms=50)
        self.assertIsNone(c2.runtime.next_message())

        # Admin login enables MeshCore-over-RF CLI commands and room.post.
        c1.send_login(c1.contact("room"), "password", sync_since=0)
        self.dev.run_for(1000, step_ms=20)
        c1.runtime.messaging.clear_inbox()
        res = c1.send_message(
            c1.contact("room"),
            "room.post from cli",
            txt_type=mesh.TXT_TYPE_CLI_COMMAND,
        )
        self.assertTrue(res.success)
        self.dev.run_for(1000, step_ms=20)
        reply = c1.runtime.next_message()
        self.assertIsNotNone(reply)
        self.assertEqual(reply.txt_type, mesh.TXT_TYPE_CLI_DATA)
        self.assertTrue(reply.text.startswith("OK #"), reply.text)

        # The built-in "advert" CLI command uses the node's room advert type.
        before = len(self.dev.transmissions)
        self.assertTrue(room.run_command("advert zero", role="admin").startswith("sent advert"))
        self.dev.run_for(100, step_ms=50)
        self.assertGreater(len(self.dev.transmissions), before)
        frame = self.dev.transmissions[-1][2]
        adv = Messenger.parse_advert(mesh.Packet(frame).payload)
        self.assertEqual(adv["adv_type"], mesh.ADV_TYPE_ROOM)


if __name__ == "__main__":
    unittest.main()
