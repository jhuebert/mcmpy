import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _app, _apps, _config as config_mod, auth, clock, filtering as flt, http  # noqa: E402
from mcmpy._model import build_packet  # noqa: E402

STATS_DIR = os.path.join(ROOT, "apps", "stats")


def _load_app():
    if os.path.join(ROOT, "apps") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "apps"))
    from stats import main as module

    return module


class StatsAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-stats-")
        config_mod._CONFIG_ROOT = self.tmp
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        self.mod = _load_app()
        self.resets = 0
        self.mgr = self.mod.make_stats(
            asset_dir=STATS_DIR,
            reset_fn=self._reset,
        )

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _reset(self):
        self.resets += 1

    def call(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.call(method, path, doc, headers)
        self.assertEqual(result[0], expect, result[2])
        return json.loads(result[2])

    def test_static_assets_and_shared_auth(self):
        status, ctype, payload = self.call("GET", "/")[:3]
        body = payload.read() if isinstance(payload, http.FileBody) else payload
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b'id="mcTopbar"', body)
        self.assertIn(b"/mcmpy-ui.css", body)
        self.assertIn(b"/mcmpy-ui.js", body)
        for path in ("/app.js", "/style.css", "/favicon.svg", "/mcmpy-ui.js", "/mcmpy-ui.css"):
            self.assertEqual(self.call("GET", path)[0], 200)
        for path in ("/app.js", "/style.css", "/index.html"):
            payload = self.call("GET", path)[2]
            if isinstance(payload, http.FileBody):
                payload = payload.read()
            lowered = bytes(payload).lower()
            for marker in (b"http://", b"https://", b"googleapis", b"cdn"):
                self.assertNotIn(marker, lowered)

        auth.set_password("stats-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        bad = self.json_call("POST", "/api/session", {"password": "bad"}, expect=401)
        self.assertIn("Incorrect", bad["error"])
        result = self.call("POST", "/api/session", {"password": "stats-secret"})
        self.assertEqual(result[0], 200)
        token = json.loads(result[2])["token"]
        session = self.json_call("GET", "/api/session", headers={"authorization": "Bearer " + token})
        self.assertTrue(session["authenticated"])
        state = self.json_call("GET", "/api/state", headers={"authorization": "Bearer " + token})
        self.assertEqual(state["app"]["id"], "stats")
        self.assertEqual(state["app"]["port"], 8500)
        self.assertTrue(state["webui_auth"])

    def test_snapshot_has_device_services_and_no_raw_node_identity(self):
        rpt = mesh.Repeater("rpt")
        comp = mesh.Companion("comp", port=None, ble=False)
        comp.add_channel("#local", psk=b"secret")
        rpt.add_contact("alice", b"\x02" * 32)
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["device"]["version"], mesh.VERSION)
        self.assertEqual(state["device"]["api_version"], mesh.API_VERSION)
        self.assertIn("board", state["device"])
        self.assertIn("free_bytes", state["memory"])
        self.assertIn("used_kb", state["storage"])
        self.assertEqual(state["radio"]["tx_queue_limit"], 0)
        self.assertIn("noise_floor_dbm", state["radio"])
        self.assertNotIn("int_thresh", state["radio"])
        self.assertNotIn("agc_reset_interval", state["radio"])
        self.assertIn("mode", state["wifi"])
        self.assertEqual(state["traffic"]["rx_frames"], 0)
        self.assertEqual(state["traffic"]["tx_frames"], 0)
        diag = state["diagnostics"]
        self.assertEqual(diag["active_nodes"], 2)
        self.assertNotIn("items", diag)
        self.assertNotIn("rpt", json.dumps(diag))
        self.assertNotIn("comp", json.dumps(diag))
        self.assertGreater(diag["memory"]["kernel_bytes"], 0)
        self.assertGreater(diag["memory"]["table_bytes"], 0)
        contacts = diag["resources"]["contacts"]
        self.assertEqual(contacts["used"], 1)
        self.assertEqual(contacts["limit_per_node"], 100)
        self.assertEqual(contacts["combined_limit"], 200)
        channels = diag["resources"]["channels"]
        self.assertGreaterEqual(channels["used"], 1)
        self.assertEqual(channels["limit_per_node"], 255)
        self.assertEqual(channels["combined_limit"], 510)
        self.assertEqual(diag["resources"]["kv"]["limit_per_node"], 48)
        self.assertEqual(diag["resources"]["timers"]["limit_per_node"], 32)
        self.assertEqual(diag["resources"]["events"]["limit_per_node"], 32)
        self.assertEqual(diag["resources"]["outbound"]["limit_per_node"], 16)
        self.assertEqual(diag["resources"]["dedup"]["limit_per_node"], 160)
        self.assertEqual(len(diag["stats"]), len(mesh.STAT_NAMES))
        self.assertEqual(diag["stats"]["tx_total"], rpt.stats()["tx_total"] + comp.stats()["tx_total"])

        comp._dispose()
        state = self.json_call("GET", "/api/state")
        diag = state["diagnostics"]
        self.assertEqual(diag["active_nodes"], 1)
        self.assertEqual(diag["resources"]["contacts"]["combined_limit"], 100)
        self.assertEqual(diag["resources"]["channels"]["combined_limit"], 255)

    def test_app_setup_observes_traffic_without_creating_a_node(self):
        context = _app.AppContext("stats", STATS_DIR, "Stats", "1.0.0", port=8599)
        manager = self.mod.setup(context)
        try:
            self.assertEqual(manager.port, 8599)
            self.assertEqual(mesh.get_device().nodes, [])
            self.assertTrue(mesh.get_device()._subscriptions)
            raw = build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"stats")
            device = mesh.get_device()
            device.inject_rx(raw, -5, -60)
            device.inject_rx(raw, -5, -60)
            state = manager.snapshot()
            self.assertEqual(state["traffic"]["rx_frames"], 2)
            self.assertEqual(state["traffic"]["rx_bytes"], 2 * len(raw))
            device._dispatch_event(
                flt.Events.DEVICE_TX,
                mesh.Packet(raw, -5, -60, 1),
            )
            state = manager.snapshot()
            self.assertEqual(state["traffic"]["tx_frames"], 1)
            self.assertEqual(state["traffic"]["tx_bytes"], len(raw))
            self.assertEqual(self.mgr.port, 8500)
        finally:
            context._shutdown_hooks = []
            context.dispose()

    def test_read_only_and_return_to_manager(self):
        self.assertEqual(self.call("POST", "/api/reset")[0], 404)
        self.assertEqual(self.call("DELETE", "/api/state")[0], 404)
        result = self.json_call("POST", "/api/manager")
        self.assertTrue(result["ok"])
        self.assertTrue(self.mgr.pending_manager)
        with mock.patch.object(_apps, "request_manager_boot") as boot:
            self.mgr.reboot_now()
        boot.assert_called_once_with(reset=False)
        self.assertEqual(self.resets, 1)
        self.assertFalse(self.mgr.pending_reboot)
        self.assertFalse(self.mgr.pending_manager)


class StatsCleanupTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-stats-clean-")
        config_mod._CONFIG_ROOT = self.tmp

    def tearDown(self):
        mesh.reset()
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_repeater_and_companions_only_keep_app_specific_stats(self):
        if os.path.join(ROOT, "apps") not in sys.path:
            sys.path.insert(0, os.path.join(ROOT, "apps"))
        from companions import main as comp_mod
        from repeater import main as rpt_mod

        rpt_mgr = rpt_mod.RepeaterManager(
            rpt_mod._default_state(),
            os.path.join(self.tmp, "repeater", "state.json"),
            reset_fn=lambda: None,
            asset_dir=os.path.join(ROOT, "apps", "repeater"),
        )
        rpt_mgr.build_nodes()
        comp_mgr = comp_mod.CompanionsManager(
            comp_mod._default_state(),
            os.path.join(self.tmp, "companions", "state.json"),
            reset_fn=lambda: None,
            asset_dir=os.path.join(ROOT, "apps", "companions"),
        )
        comp_mgr.build_nodes()
        removed_device = (
            "board", "machine", "version", "battery_mv", "now_iso",
            "storage_used_kb", "storage_total_kb", "mem_free",
        )
        for snap in (rpt_mgr.snapshot(), comp_mgr.snapshot()):
            for key in removed_device:
                self.assertNotIn(key, snap["device"])
            self.assertNotIn("wifi", snap)
            self.assertNotIn("wifi_configured_ssid", snap)
            self.assertNotIn("radio", snap)
            self.assertNotIn("noise_floor_dbm", snap)
            self.assertNotIn("cad_busy_count", snap)
            self.assertIn("uptime_s", snap["device"])
            self.assertIn("epoch", snap["device"])
            self.assertIn("webui_auth", snap["device"])


if __name__ == "__main__":
    unittest.main()