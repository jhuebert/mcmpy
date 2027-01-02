import json
import os
import re
import sys
import unittest
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import build_docs_screenshots as shots  # noqa: E402


class ScreenshotFixtureTests(unittest.TestCase):
    def _get_json(self, url):
        with urllib.request.urlopen(url, timeout=5) as resp:
            return json.loads(resp.read().decode())

    def _get_text(self, url):
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.read().decode()

    def test_fixture_data_and_servers(self):
        manager = shots.load_fixture("manager")
        self.assertEqual(manager["state"]["device"]["board"], "xiao_s3_wio")
        self.assertNotIn("features", manager["state"])
        self.assertEqual(manager["state"]["enabled_apps"], ["repeater", "companions"])
        self.assertEqual(manager["state"]["radio"]["freq_mhz"], 869.618)
        self.assertEqual(manager["state"]["radio"]["rx_power_saving"], "off")
        self.assertEqual(
            [a["id"] for a in manager["apps"]["apps"]],
            ["companions", "repeater", "bbs", "bot"],
        )
        self.assertTrue(manager["firmware"]["supported"])
        self.assertEqual(manager["firmware"]["previous"]["slot"], "ota_1")
        root_paths = [e["path"] for e in manager["files"]["/"]["entries"]]
        self.assertEqual(root_paths, ["/apps", "/config"])

        launcher = shots.load_fixture("launcher")
        self.assertEqual(launcher["state"]["app"]["port"], 80)
        self.assertEqual(
            [a["id"] for a in launcher["state"]["apps"]][:2],
            ["repeater", "companions"],
        )
        self.assertIsNone(launcher["state"]["apps"][-1]["port"])

        companions = shots.load_fixture("companions")
        self.assertEqual(companions["state"]["app"]["port"], 8100)
        self.assertEqual(
            [n["id"] for n in companions["state"]["nodes"]],
            ["c1", "c2"],
        )
        self.assertEqual(companions["state"]["ble_id"], "c1")
        self.assertEqual(companions["state"]["port_block"]["min"], 8101)
        self.assertFalse(companions["state"]["device"]["reboot_required"])
        self.assertNotIn("needs_setup", companions["state"]["device"])
        self.assertNotIn("messages", companions)
        self.assertNotIn("counts", companions["state"])
        self.assertNotIn("traces", companions["state"])
        self.assertNotIn("path_discoveries", companions["state"])

        repeater = shots.load_fixture("repeater")
        self.assertEqual(repeater["state"]["app"]["port"], 8000)
        self.assertTrue(repeater["state"]["repeater"]["live"])
        self.assertNotIn("nodes", repeater["state"])
        self.assertNotIn("needs_setup", repeater["state"]["device"])
        self.assertGreater(len(repeater["packets"]), 0)
        self.assertGreater(len(repeater["filters"]["document"]["rules"]), 0)
        self.assertGreater(len(repeater["filters"]["channels"]), 0)

        with shots.FixtureServer("launcher", launcher) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy Launcher", html)
            self.assertIn('data-mcmpy-page="launcher"', html)
            state = self._get_json(server.url + "api/state")
            self.assertEqual(state["apps"][0]["port"], 8000)
            session = self._get_json(server.url + "api/session")
            self.assertTrue(session["authenticated"])
            style = self._get_text(server.url + "style.css")
            self.assertIn(".launcher-grid", style)

        with shots.FixtureServer("manager", manager) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy Manager", html)
            self.assertNotIn("mcmpy_manager_password", html)
            state = self._get_json(server.url + "api/state")
            self.assertEqual(state["enabled_apps"], ["repeater", "companions"])
            apps = self._get_json(server.url + "api/apps")
            self.assertEqual(apps["apps"][0]["id"], "companions")
            session = self._get_json(server.url + "api/session")
            self.assertTrue(session["authenticated"])
            firmware = self._get_json(server.url + "api/firmware")
            self.assertEqual(firmware["board"], "xiao_s3_wio")
            listing = self._get_json(server.url + "api/files/list?path=%2F")
            self.assertEqual(
                [e["name"] for e in listing["entries"]], ["apps", "config"]
            )
            style = self._get_text(server.url + "style.css")
            self.assertIn(".file-shell", style)

        with shots.FixtureServer("companions", companions) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy Companions", html)
            self.assertIn('id="mcNav"', html)
            app_js = self._get_text(server.url + "app.js")
            self.assertIn("McmpyUI.authFlow", app_js)
            session = self._get_json(server.url + "api/session")
            self.assertTrue(session["auth_required"])
            self.assertTrue(session["authenticated"])
            state = self._get_json(server.url + "api/state")
            self.assertEqual(state["device"]["port"], 8100)
            self.assertNotIn("board", state["device"])
            self.assertNotIn("wifi", state)
            self.assertNotIn("radio", state)
            self.assertEqual(state["app"]["id"], "companions")
            self.assertNotIn("needs_setup", state["device"])
            with urllib.request.urlopen(server.url + "mcmpy-ui.css", timeout=5) as resp:
                self.assertEqual(resp.headers.get_content_type(), "text/css")
                self.assertIn(b"--mc-bg", resp.read())
            with urllib.request.urlopen(server.url + "mcmpy-icons.svg", timeout=5) as resp:
                self.assertEqual(resp.headers.get_content_type(), "image/svg+xml")
                self.assertIn(b"mc-close", resp.read())

        with shots.FixtureServer("repeater", repeater) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy Repeater", html)
            session = self._get_json(server.url + "api/session")
            self.assertTrue(session["auth_required"])
            packets = self._get_json(server.url + "api/packets")
            self.assertGreater(len(packets["packets"]), 0)
            filters = self._get_json(server.url + "api/filters")
            self.assertEqual(filters["document"]["rules"][0]["id"], "r1")
            incremental = self._get_json(server.url + "api/packets?after=6")
            self.assertGreater(len(incremental["packets"]), 0)
            state = self._get_json(server.url + "api/state")
            self.assertNotIn("radio", state)
            self.assertNotIn("nodes", state)

    def test_doc_image_references_and_generated_files_exist(self):
        rel_pages = (
            "README.md",
            "docs/user-guide.md",
            "apps/repeater/README.md",
            "apps/companions/README.md",
            "apps/bot/README.md",
        )
        src_re = re.compile(r'src="([^"]+)"')
        for rel in rel_pages:
            path = os.path.join(ROOT, rel)
            with open(path, "r") as f:
                text = f.read()
            for src in src_re.findall(text):
                if src.startswith(("http://", "https://")):
                    continue
                target = os.path.normpath(os.path.join(os.path.dirname(path), src))
                self.assertTrue(os.path.exists(target), (rel, src, target))
        for shot in shots.SHOTS:
            path = os.path.join(ROOT, "docs", "images", shot["name"] + ".png")
            self.assertTrue(os.path.exists(path), path)


if __name__ == "__main__":
    unittest.main()
