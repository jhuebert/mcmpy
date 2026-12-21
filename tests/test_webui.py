import asyncio
import base64
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _config as config_mod  # noqa: E402


def load_example(filename, module_name):
    path = os.path.join(ROOT, "examples", filename)
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    orig_run = mesh.run
    mesh.run = lambda *a, **k: None
    try:
        spec.loader.exec_module(mod)
    finally:
        mesh.run = orig_run
        mesh.reset()
    return mod


class WebUITests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-webui-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mod = load_example("webui.py", "example_webui")
        mesh.reset()
        self.mgr = self.mod.make_webui(
            state_path=os.path.join(self.tmp, "webui", "state.json"),
            reset_fn=lambda: self.reset_calls.append(1),
        )

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        status, ctype, payload = self.mgr.dispatch(method, path, body, headers)
        return status, ctype, payload

    def state(self):
        status, _ctype, payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 200)
        return json.loads(payload)

    def test_page_and_initial_state(self):
        status, ctype, payload = self.dispatch("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"<title>mcmpy WebUI", payload)
        self.assertIn(b"Companions", payload)
        self.assertIn(b"BLE companion", payload)

        doc = self.state()
        self.assertTrue(doc["repeater"]["enabled"])
        self.assertEqual(len(doc["repeater"]["pubkey"]), 64)
        companions = {c["id"]: c for c in doc["companions"]}
        self.assertEqual(companions["c1"]["port"], 5000)
        self.assertTrue(companions["c1"]["ble"])
        self.assertIsNone(companions["c2"]["port"])
        self.assertEqual(doc["ble_id"], "c1")
        self.assertEqual(doc["radio"]["sf"], 8)
        self.assertEqual(doc["radio"]["freq_khz"], 869618)

    def test_repeater_and_radio_apply_live(self):
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/repeater",
            {
                "name": "Hilltop",
                "latitude": 47.6,
                "longitude": -122.3,
                "owner_info": "test repeater",
                "advert_interval_s": 60,
                "repeat": True,
            },
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(payload)["reboot_required"])
        self.assertIsNotNone(self.mgr.repeater)
        self.assertEqual(self.mgr.repeater.name(), "Hilltop")
        self.assertEqual(self.mgr.repeater.advert_interval(), 60)

        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/radio",
            {"freq_mhz": 926.0, "bw_hz": 500000, "sf": 7, "cr": 5, "tx_power": 22},
        )
        self.assertEqual(status, 200, payload)
        cfg = mesh.radio.config()
        self.assertEqual(cfg.freq_khz.get(), 926000)
        self.assertEqual(cfg.sf.get(), 7)
        self.assertEqual(self.state()["radio"]["freq_khz"], 926000)

    def test_companion_add_ble_edit_remove_persist_for_reboot(self):
        status, _ctype, payload = self.dispatch(
            "POST", "/api/companions", {"name": "Bot 1", "port": 5001, "admin": True}
        )
        self.assertEqual(status, 200, payload)
        added = json.loads(payload)
        self.assertTrue(added["reboot_required"])
        self.assertEqual(added["companion"]["id"], "c3")
        self.assertEqual(added["companion"]["config_name"], "companion3")

        # Duplicate ports and the WebUI port itself are rejected.
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions", {"name": "Dup", "port": 5001}
        )
        self.assertEqual(status, 400)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions", {"name": "Clash", "port": 8080}
        )
        self.assertEqual(status, 400)

        status, _ctype, payload = self.dispatch("POST", "/api/ble", {"id": "c3"})
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])

        status, _ctype, _payload = self.dispatch("POST", "/api/ble", {"id": "nope"})
        self.assertEqual(status, 400)

        # Desired state is persisted for the next boot to apply.
        with open(os.path.join(self.tmp, "webui", "state.json"), "r") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["ble_id"], "c3")
        self.assertEqual(
            [c["id"] for c in on_disk["companions"]], ["c1", "c2", "c3"]
        )

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions/c3", {"name": "Renamed Bot"}
        )
        self.assertEqual(status, 200)

        status, _ctype, payload = self.dispatch("POST", "/api/companions/c3/delete", {})
        self.assertEqual(status, 200, payload)
        doc = self.state()
        self.assertEqual([c["id"] for c in doc["companions"]], ["c1", "c2"])
        # Removing the BLE companion clears the BLE pick.
        self.assertIsNone(doc["ble_id"])

    def test_wifi_password_hidden_and_webui_auth(self):
        status, _ctype, payload = self.dispatch(
            "POST", "/api/wifi", {"ssid": "TestNet", "password": "secret123"}
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        status, _ctype, payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertNotIn(b"secret123", payload)
        self.assertEqual(json.loads(payload)["wifi_configured_ssid"], "TestNet")

        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": "webui-test-pw"}
        )
        self.assertEqual(status, 200, payload)
        status, _ctype, _payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 401)
        token = base64.b64encode(b"admin:webui-test-pw").decode()
        status, _ctype, _payload = self.dispatch(
            "GET", "/api/state", headers={"authorization": "Basic " + token}
        )
        self.assertEqual(status, 200)
        status, _ctype, _payload = self.dispatch(
            "POST",
            "/api/security",
            {"webui_password": ""},
            headers={"authorization": "Basic " + token},
        )
        self.assertEqual(status, 200)
        status, _ctype, _payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 200)

    def test_validation_and_reboot_hook(self):
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/repeater", {"latitude": 999.0}
        )
        self.assertEqual(status, 400)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions", {"name": ""}
        )
        self.assertEqual(status, 400)
        status, _ctype, _payload = self.dispatch("GET", "/nope")
        self.assertEqual(status, 404)

        status, _ctype, payload = self.dispatch("POST", "/api/reboot", {})
        self.assertEqual(status, 200, payload)
        self.assertTrue(self.mgr.pending_reboot)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.assertFalse(self.mgr.pending_reboot)

    def test_http_server_end_to_end(self):
        mgr = self.mgr

        async def run():
            server = await asyncio.start_server(
                lambda r, w: self.mod.handle_client(mgr, r, w), "127.0.0.1", 0
            )
            port = server.sockets[0].getsockname()[1]
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n")
                await writer.drain()
                data = await reader.read()
                writer.close()
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"ble_id": "c1"', data)

                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                body = json.dumps({"id": "missing"}).encode()
                writer.write(
                    b"POST /api/ble HTTP/1.1\r\nHost: x\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
                )
                await writer.drain()
                data = await reader.read()
                writer.close()
                self.assertIn(b"400 Bad Request", data)
            finally:
                server.close()
                await server.wait_closed()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
