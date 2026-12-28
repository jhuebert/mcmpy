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
        self.assertEqual(manager["apps"]["enabled"], ["webui"])
        self.assertTrue(manager["firmware"]["supported"])
        self.assertEqual(manager["firmware"]["previous"]["slot"], "ota_1")
        root_paths = [e["path"] for e in manager["files"]["/"]["entries"]]
        self.assertEqual(root_paths, ["/apps", "/config"])

        webui = shots.load_fixture("webui")
        self.assertEqual(
            [n["id"] for n in webui["state"]["nodes"]],
            ["repeater", "c1", "c2"],
        )
        self.assertEqual(webui["state"]["ble_id"], "c1")
        self.assertFalse(webui["state"]["device"]["reboot_required"])
        self.assertGreater(len(webui["messages"]), 0)
        self.assertGreater(len(webui["packets"]), 0)

        with shots.FixtureServer("manager", manager) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy Manager", html)
            self.assertIn("mcmpy_manager_password", html)
            state = self._get_json(server.url + "api/state")
            self.assertEqual(state["enabled_apps"], ["webui"])
            apps = self._get_json(server.url + "api/apps")
            self.assertEqual(apps["apps"][0]["id"], "webui")
            firmware = self._get_json(server.url + "api/firmware")
            self.assertEqual(firmware["board"], "xiao_s3_wio")
            listing = self._get_json(server.url + "api/files/list?path=%2F")
            self.assertEqual(
                [e["name"] for e in listing["entries"]], ["apps", "config"]
            )
            style = self._get_text(server.url + "style.css")
            self.assertIn(".file-shell", style)

        with shots.FixtureServer("webui", webui) as server:
            html = self._get_text(server.url)
            self.assertIn("mcmpy WebUI", html)
            self.assertIn("Sign in to continue", html)
            session = self._get_json(server.url + "api/session")
            self.assertTrue(session["auth_required"])
            self.assertTrue(session["authenticated"])
            state = self._get_json(server.url + "api/state")
            self.assertEqual(state["device"]["board"], "xiao_s3_wio")
            messages = self._get_json(server.url + "api/messages?limit=128")
            self.assertGreater(len(messages["messages"]), 0)
            packets = self._get_json(server.url + "api/packets?limit=128")
            self.assertGreater(len(packets["packets"]), 0)
            with urllib.request.urlopen(server.url + "fonts/instrument-sans.woff2", timeout=5) as resp:
                self.assertEqual(resp.headers.get_content_type(), "font/woff2")
                self.assertTrue(resp.read().startswith(b"wOF2"))

    def test_doc_image_references_and_generated_files_exist(self):
        rel_pages = ("README.md", "docs/user-guide.md", "apps/webui/README.md")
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
