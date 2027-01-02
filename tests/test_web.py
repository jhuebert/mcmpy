import gzip
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import auth, http, web  # noqa: E402


class SharedWebTests(unittest.TestCase):
    def test_shared_asset_response_and_etag(self):
        status, ctype, payload, headers = web.shared_asset_response(
            "GET", "/mcmpy-ui.js", {}
        )
        self.assertEqual((status, ctype), (200, "application/javascript"))
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertIn(b"McmpyUI", gzip.decompress(payload))
        status, ctype, css, headers = web.shared_asset_response(
            "GET", "/mcmpy-ui.css", {}
        )
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        css_text = gzip.decompress(css)
        js_text = gzip.decompress(payload)
        self.assertNotIn(b"@font-face", css_text)
        self.assertIn(b"--mc-bg", css_text)
        self.assertIn(b".mc-btn-primary", css_text)
        self.assertIn(b"dialog.mc-dialog", css_text)
        self.assertIn(b".mc-panel", css_text)
        self.assertIn(b".mc-panel-body { min-width: 0; display: grid; gap: 12px; align-content: start; }", css_text)
        self.assertIn(b".mc-field.mc-check-field::before", css_text)
        self.assertIn(b"function poll(", js_text)
        self.assertIn(b"function toast(", js_text)
        self.assertIn(b"themeControl", js_text)
        for marker in (
            b"function topbar(", b"function nav(", b"function authFlow(",
            b"function authScreen(", b"function dialog(", b"function restartNotice(",
            b"function saveBar(", b"function unsavedGuard(",
            b"function launcherUrl(", b'data-mc-profile-action="launcher"',
            b"Open launcher", b"launcherPort: 80",
        ):
            self.assertIn(marker, js_text)
        self.assertIn(b"data-mc-theme-cycle", js_text)
        self.assertIn(b"data-mc-profile-action", js_text)
        for marker in (b".mc-profile-dot", b".mc-reboot-overlay", b".mc-sidebar",
                       b".mc-save-bar", b".mc-restart-notice", b".mc-toolbar",
                       b".mc-status-row", b".mc-empty-state.inline"):
            self.assertIn(marker, css_text)
        # Nav-free apps such as Stats use the full-width single-column shell.
        self.assertIn(b".mc-shell {\n  display: grid;\n  grid-template-columns: minmax(0, 1fr);", css_text)
        self.assertIn(b".mc-shell[data-mc-nav] {\n  grid-template-columns: var(--mc-sidebar-w) minmax(0, 1fr);", css_text)
        self.assertIn(b".mc-shell[data-mc-nav] { grid-template-columns: 72px minmax(0, 1fr); }", css_text)
        self.assertNotIn(b".mc-mobile-nav", css_text)
        icons = web.shared_asset_response("GET", "/mcmpy-icons.svg", {})
        self.assertEqual(icons[1], "image/svg+xml")
        self.assertIn(b"mc-close", icons[2])
        for icon_id in (b"mc-user", b"mc-system", b"mc-exit", b"mc-home", b"mc-apps"):
            self.assertIn(icon_id, icons[2])
        etag = headers["ETag"]
        hit = web.shared_asset_response("GET", "/mcmpy-ui.css", {"if-none-match": etag})
        self.assertEqual(hit[0], 304)
        self.assertEqual(hit[2], b"")
        self.assertIsNone(web.shared_asset_response("GET", "/nope.js", {}))
        self.assertIsNone(web.shared_asset_response("POST", "/mcmpy-ui.js", {}))

    def test_shared_palette_meets_text_contrast(self):
        import re

        with open(os.path.join(ROOT, "webui", "mcmpy-ui.css")) as f:
            css = f.read()

        def tokens(selector):
            start = css.index(selector + "{")
            body = css[css.index("{", start) + 1:css.index("}", start)]
            return dict(re.findall(r"--mc-([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", body))

        def luminance(value):
            channels = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            linear = [
                c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                for c in channels
            ]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def contrast(a, b):
            high, low = sorted((luminance(a), luminance(b)), reverse=True)
            return (high + 0.05) / (low + 0.05)

        pairs = (
            ("ink", "bg"), ("ink", "surface"), ("ink", "surface-2"), ("ink", "surface-3"),
            ("ink-2", "bg"), ("ink-2", "surface"), ("ink-2", "surface-2"), ("ink-2", "surface-3"),
            ("ink-3", "bg"), ("ink-3", "surface"), ("ink-3", "surface-2"), ("ink-3", "surface-3"),
            ("ink-3", "input"), ("ink-3", "sidebar"), ("ink-3", "surface-raised"),
            ("signal-ink", "signal"), ("signal-ink", "signal-hover"),
            ("signal-text", "bg"), ("signal-text", "surface"), ("signal-text", "surface-2"),
            ("signal-text", "signal-soft"), ("signal-text", "signal-softer"),
            ("ok", "bg"), ("ok", "surface"), ("ok", "ok-soft"),
            ("warn", "bg"), ("warn", "surface"), ("warn", "warn-soft"),
            ("danger", "bg"), ("danger", "surface"), ("danger", "danger-soft"),
            ("info", "bg"), ("info", "surface"), ("info", "info-soft"),
            ("bg", "danger"), ("bg", "ok"), ("bg", "info"),
        )
        for selector in (":root ", ':root[data-mc-theme="dark"] '):
            palette = tokens(selector)
            for foreground, background in pairs:
                ratio = contrast(palette[foreground], palette[background])
                self.assertGreaterEqual(
                    ratio, 4.5,
                    "%s %s on %s contrast %.2f" % (selector.strip(), foreground, background, ratio),
                )

    def test_web_app_lifecycle_auth_and_reboot(self):
        resets = []

        class DemoManager(web.WebApp):
            def snapshot(self):
                return {"ok": True, "device": self.auth_snapshot(reboot_required=False)}

            def handle_api(self, method, path_only, query, body, headers):
                if path_only == "/api/ping":
                    return http.json_response(200, {"ok": True})
                return http.json_response(404, {"error": "not found"})

        mgr = DemoManager()
        mgr.init_web(reset_fn=lambda: resets.append(True), port=9123)
        self.assertEqual(mgr.port, 9123)
        self.assertEqual(mgr.webui_port, 9123)
        doc = json.loads(mgr.dispatch("GET", "/api/state")[2])
        self.assertTrue(doc["device"]["webui_auth"] is False)
        self.assertTrue(doc["device"]["manager_managed_auth"])
        self.assertEqual(mgr.dispatch("GET", "/api/ping")[0], 200)
        self.assertEqual(mgr.dispatch("POST", "/api/security", b"{}")[0], 400)
        result = json.loads(mgr.dispatch("POST", "/api/reboot", b"{}")[2])
        self.assertTrue(result["reboot"])
        self.assertTrue(mgr.pending_reboot)
        mgr.reboot_now()
        self.assertEqual(resets, [True])
        self.assertFalse(mgr.pending_reboot)

        old_root = config_mod._CONFIG_ROOT
        tmp = tempfile.TemporaryDirectory(prefix="mcmpy-web-")
        config_mod._CONFIG_ROOT = tmp.name
        mesh.reset()
        auth.set_password("web-test-secret")
        try:
            self.assertEqual(mgr.dispatch("GET", "/api/state")[0], 401)
            login = mgr.dispatch("POST", "/api/session", b'{"password": "bad"}')
            self.assertEqual(login[0], 401)
            login = mgr.dispatch("POST", "/api/session", b'{"password": "web-test-secret"}')
            self.assertEqual(login[0], 200)
            cookie = "mcmpy_session=" + json.loads(login[2])["token"]
            self.assertEqual(mgr.dispatch("GET", "/api/state", b"", {"cookie": cookie})[0], 200)
            # Shared assets stay public and reachable while auth is required.
            self.assertEqual(mgr.dispatch("GET", "/mcmpy-ui.js")[0], 200)
            with mock.patch.object(web._system, "request_manager_boot") as boot:
                self.assertEqual(mgr.dispatch(
                    "POST", "/api/manager", b"{}", {"cookie": cookie}
                )[2], b'{"ok": true, "reboot": true, "manager": true}')
                self.assertTrue(mgr.pending_manager)
                mgr.reboot_now()
                self.assertTrue(boot.called)
        finally:
            auth.clear_password()
            config_mod._CONFIG_ROOT = old_root
            tmp.cleanup()
            mesh.reset()

    def test_webui_assets_builder_generates_gzip_module(self):
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import build_webui_assets

        with tempfile.TemporaryDirectory() as tmp:
            path = build_webui_assets.write_assets_module(tmp)
            self.assertTrue(os.path.exists(path))
            spec = importlib.util.spec_from_file_location("test_webui_assets", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            with open(os.path.join(ROOT, "webui", "mcmpy-ui.js"), "rb") as f:
                source_js = f.read()
            with open(os.path.join(ROOT, "webui", "mcmpy-ui.css"), "rb") as f:
                source_css = f.read()
            self.assertEqual(gzip.decompress(mod.JS), source_js)
            self.assertEqual(gzip.decompress(mod.CSS), source_css)
            with open(os.path.join(ROOT, "webui", "icon-sprite.svg"), "rb") as f:
                self.assertEqual(mod.ICONS, f.read())


if __name__ == "__main__":
    unittest.main()
