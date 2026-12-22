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

WEBUI_DIR = os.path.join(ROOT, "apps", "webui")


def load_webui():
    path = os.path.join(WEBUI_DIR, "main.py")
    spec = importlib.util.spec_from_file_location("example_webui_main", path)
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
        self.mod = load_webui()
        mesh.reset()
        self.mgr = self.mod.make_webui(
            state_path=os.path.join(self.tmp, "webui", "state.json"),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=WEBUI_DIR,
        )

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers)

    def state(self):
        status, _ctype, payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 200)
        return json.loads(payload)

    def node(self, doc, node_id):
        for item in doc["nodes"]:
            if item["id"] == node_id:
                return item
        raise KeyError(node_id)

    def companions(self, doc):
        return [n for n in doc["nodes"] if n["kind"] == "companion"]

    def test_page_assets_and_initial_state(self):
        status, ctype, payload = self.dispatch("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"<title>mcmpy WebUI", payload)
        self.assertIn(b'href="/style.css"', payload)
        self.assertIn(b'src="/app.js"', payload)
        self.assertIn(b'<link rel="icon" type="image/svg+xml" href="/favicon.svg">', payload)
        self.assertIn(b"Conversations", payload)
        self.assertIn(b"Return to manager", payload)
        self.assertIn(b"WiFi status", payload)
        self.assertNotIn(b'id="wifiForm"', payload)
        self.assertIn(b"BLE companion", payload)
        self.assertIn(b"TX duty cycle", payload)
        self.assertIn(b"Zero-hop advert (hours", payload)
        self.assertIn(b"Flood advert (hours", payload)
        self.assertNotIn(b"Radio preset", payload)
        self.assertNotIn(b"radioPreset", payload)
        self.assertNotIn(b"topologySvg", payload)
        self.assertNotIn(b"RX duty cycle", payload)

        status, ctype, payload = self.dispatch("GET", "/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertIn(b".conv-layout", payload)
        self.assertIn(b".conv-section-title", payload)
        self.assertNotIn(b".topology", payload)

        status, ctype, payload = self.dispatch("GET", "/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        self.assertIn(b"EventSource", payload)
        self.assertIn(b"localStorage", payload)
        self.assertIn(b"/api/manager", payload)
        self.assertIn(b"doManagerReboot", payload)
        self.assertNotIn(b"/api/wifi", payload)
        self.assertNotIn(b"wifiForm", payload)
        self.assertNotIn(b"topologySvg", payload)
        self.assertNotIn(b"PRESETS", payload)
        self.assertNotIn(b"radioPreset", payload)
        self.assertNotIn(b"radio-duty", payload)
        self.assertNotIn(b"duty_rx", payload)
        self.assertIn(b"Channels", payload)
        self.assertIn(b"Contacts", payload)
        lowered = payload.lower()
        self.assertNotIn(b"cdn", lowered)
        self.assertNotIn(b"googleapis", lowered)
        self.assertNotIn(b"unpkg", lowered)

        status, ctype, favicon = self.dispatch("GET", "/favicon.svg")
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertIn(b"<svg", favicon)

        # Static serving is a whitelist: traversal and unknown files are 404/500-safe.
        status, _ctype, _payload = self.dispatch("GET", "/../main.py")
        self.assertIn(status, (404, 500))

        doc = self.state()
        repeater = self.node(doc, "repeater")
        self.assertTrue(repeater["enabled"])
        self.assertEqual(len(repeater["pubkey"]), 64)
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater", "c1", "c2"])
        self.assertNotIn("repeater", doc)
        self.assertNotIn("companions", doc)
        self.assertFalse(doc["compact"])
        companions = {c["id"]: c for c in self.companions(doc)}
        self.assertEqual(companions["c1"]["port"], 5000)
        self.assertTrue(companions["c1"]["ble"])
        self.assertIsNone(companions["c2"]["port"])
        self.assertEqual(doc["ble_id"], "c1")
        self.assertEqual(doc["radio"]["sf"], 8)
        self.assertEqual(doc["radio"]["freq_khz"], 869618)
        self.assertEqual(doc["radio"]["tx_duty_cycle"], 50.0)
        self.assertNotIn("rx_duty", doc["radio"])
        self.assertEqual(repeater["advert_interval_s"], 0)
        self.assertEqual(repeater["flood_advert_interval_s"], 47 * 3600)
        self.assertTrue(doc["features"]["sse"])

        # Compact state omits the large per-node collections used by the
        # periodic poll; the full endpoint still carries them.
        status, _ctype, compact_payload = self.dispatch("GET", "/api/state?compact=1")
        self.assertEqual(status, 200)
        compact = json.loads(compact_payload)
        self.assertTrue(compact["compact"])
        self.assertEqual([n["id"] for n in compact["nodes"]], ["repeater", "c1", "c2"])
        for item in compact["nodes"]:
            for key in ("contacts", "channels", "regions", "neighbors", "acl_clients"):
                self.assertNotIn(key, item)
        self.assertLess(len(compact_payload), len(payload))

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
            {
                "freq_mhz": 926.0,
                "bw_hz": 500000,
                "sf": 7,
                "cr": 5,
                "tx_power": 22,
                "tx_duty_cycle": 10,
            },
        )
        self.assertEqual(status, 200, payload)
        cfg = mesh.radio.config()
        self.assertEqual(cfg.freq_khz.get(), 926000)
        self.assertEqual(cfg.sf.get(), 7)
        doc = self.state()
        self.assertEqual(doc["radio"]["freq_khz"], 926000)
        self.assertEqual(doc["radio"]["tx_duty_cycle"], 10.0)
        for _nid, node, _kind, _entry in self.mgr._all_nodes():
            self.assertAlmostEqual(node.runtime.airtime_factor, 9.0, places=3)
            self.assertAlmostEqual(node.config().airtime_factor.get(), 9.0, places=3)

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/radio-duty", {"rx_ms": 1000, "sleep_ms": 200}
        )
        self.assertEqual(status, 404)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/radio", {"tx_duty_cycle": 0}
        )
        self.assertEqual(status, 400)

    def test_mesh_channels_regions_contacts_neighbors_acl_terminal(self):
        # Channels: hashtag derivation, private PSK, duplicate rejection, remove.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/channels", {"action": "add", "name": "#testchan"}
        )
        self.assertEqual(status, 200, payload)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/nodes/c1/channels", {"action": "add", "name": "#testchan"}
        )
        self.assertEqual(status, 400)
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/nodes/c1/channels",
            {"action": "add", "name": "home", "psk_hex": b"0123456789abcdef".hex()},
        )
        self.assertEqual(status, 200, payload)
        node = self.state()["nodes"][1]
        self.assertIn("#testchan", [c["name"] for c in node["channels"]])
        self.assertIn("home", [c["name"] for c in node["channels"]])

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/nodes/c1/regions", {"action": "add", "name": "#oma"}
        )
        self.assertEqual(status, 200)
        self.assertIn("#oma", [r["name"] for r in self.state()["nodes"][1]["regions"]])

        peer_pub = self.mgr.repeater.pubkey.hex()
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/nodes/c1/contacts",
            {"action": "add", "name": "Tester", "pubkey": peer_pub, "type": 2},
        )
        self.assertEqual(status, 200, payload)
        contacts = {c["pubkey"]: c for c in self.state()["nodes"][1]["contacts"]}
        self.assertIn(peer_pub.upper(), contacts)
        self.assertIsNone(contacts[peer_pub.upper()]["out_hops"])  # flood until a path is learned

        # Neighbour + ACL public helpers (seeded through the runtime/server seams).
        fake_pub = bytes(range(32))
        self.mgr.repeater.runtime.neighbors[fake_pub] = {
            "pubkey": fake_pub,
            "advert_timestamp": 100,
            "heard_timestamp": 200,
            "snr_q4": -20,
        }
        status, _ctype, payload = self.dispatch("GET", "/api/state")
        doc = json.loads(payload)
        heard = [n for n in self.node(doc, "repeater")["neighbors"] if n["pubkey"] == fake_pub.hex().upper()]
        self.assertEqual(len(heard), 1)
        self.assertEqual(heard[0]["snr"], -5.0)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/nodes/repeater/neighbors/remove", {"pubkey": fake_pub.hex()}
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.mgr.repeater.neighbors(), [])

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/nodes/c1/channels", {"action": "remove", "name": "home"}
        )
        self.assertEqual(status, 200)
        self.assertNotIn("home", [c["name"] for c in self.state()["nodes"][1]["channels"]])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/command", {"line": "help"}
        )
        self.assertEqual(status, 200, payload)
        self.assertIn("commands:", json.loads(payload)["output"])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/path-discovery", {"pubkey": peer_pub}
        )
        self.assertEqual(status, 200, payload)
        self.assertIn("tag", json.loads(payload))

        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/repeater/trace", {"hops": [peer_pub[:2]], "hash_size": 1}
        )
        self.assertEqual(status, 200, payload)
        self.assertIn("tag", json.loads(payload))

    def test_messages_observed_without_draining_companion_inbox(self):
        psk_hex = b"0123456789abcdef".hex()
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/channels", {"action": "add", "name": "home", "psk_hex": psk_hex}
        )
        self.assertEqual(status, 200, payload)
        peer = mesh.Companion("peer-webui", port=None, ble=False)
        peer.add_channel("home", psk=b"0123456789abcdef")
        peer.add_contact("c1", self.mgr.nodes["c1"].pubkey)
        self.mgr.nodes["c1"].add_contact("peer", peer.pubkey)
        dev = mesh.get_device()
        dev.simulate_air = True

        result = peer.send_channel_message("home", "hello webui", timestamp=1234)
        self.assertTrue(result.success)
        dev.run_for(1500, step_ms=20)

        status, _ctype, payload = self.dispatch("GET", "/api/messages?node=c1")
        self.assertEqual(status, 200, payload)
        doc = json.loads(payload)
        texts = [m["text"] for m in doc["messages"]]
        self.assertIn("hello webui", texts)
        # Observer did not consume the companion inbox.
        self.assertGreaterEqual(doc["pending_inbox"]["c1"], 1)
        self.assertEqual(self.mgr.nodes["c1"].pending_messages(), doc["pending_inbox"]["c1"])

        status, _ctype, payload = self.dispatch("GET", "/api/packets")
        self.assertEqual(status, 200)
        self.assertGreater(len(json.loads(payload)["packets"]), 0)

        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/messages/send",
            {"node_id": "c1", "kind": "channel", "channel": "home", "text": "reply webui"},
        )
        self.assertEqual(status, 200, payload)
        sent = json.loads(payload)
        self.assertTrue(sent["success"])
        dev.run_for(1000, step_ms=20)
        received = peer.runtime.next_message()
        self.assertIsNotNone(received)
        self.assertEqual(received.text, "reply webui")

        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/messages/send",
            {"node_id": "c1", "kind": "contact", "pubkey": peer.pubkey.hex(), "text": "dm reply"},
        )
        self.assertEqual(status, 200, payload)
        dev.run_for(1500, step_ms=20)
        dm = peer.runtime.next_message()
        self.assertIsNotNone(dm)
        self.assertEqual(dm.text, "dm reply")
        # The WebUI DM is recorded as outgoing and its ACK is tracked.
        status, _ctype, payload = self.dispatch("GET", "/api/messages?node=c1")
        doc = json.loads(payload)
        outgoing = [m for m in doc["messages"] if m["direction"] == "out"]
        self.assertEqual([m["text"] for m in outgoing], ["reply webui", "dm reply"])
        self.assertEqual(outgoing[-1]["status"], "acked")

        # channel_data does not require a text field.
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/messages/send",
            {
                "node_id": "c1",
                "kind": "channel_data",
                "channel": "home",
                "data_type": 7,
                "data_hex": "0102A0",
            },
        )
        self.assertEqual(status, 200, payload)
        item = json.loads(payload)["message"]
        self.assertEqual(item["kind"], "channel_data")
        self.assertEqual(item["text"], "")
        self.assertEqual(item["data_type"], 7)
        self.assertEqual(item["data_hex"], "0102A0")
        dev.run_for(1000, step_ms=20)
        data_msg = peer.runtime.next_message()
        self.assertIsNotNone(data_msg)
        self.assertEqual(data_msg.kind, "channel_data")
        self.assertEqual(data_msg.data_type, 7)
        self.assertEqual(data_msg.data, b"\x01\x02\xa0")

    def test_companion_add_ble_edit_remove_persist_for_reboot(self):
        status, _ctype, payload = self.dispatch(
            "POST", "/api/companions", {"name": "Bot 1", "port": 5001, "admin": True}
        )
        self.assertEqual(status, 200, payload)
        added = json.loads(payload)
        self.assertTrue(added["reboot_required"])
        self.assertEqual(added["companion"]["id"], "c3")
        self.assertEqual(added["companion"]["config_name"], "companion3")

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

        # BLE PIN applies live to a running companion.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/ble-pin", {"pin": 654321}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(int(self.mgr.nodes["c1"].runtime.ble_pin), 654321)

        with open(os.path.join(self.tmp, "webui", "state.json"), "r") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["ble_id"], "c3")
        self.assertEqual([c["id"] for c in on_disk["companions"]], ["c1", "c2", "c3"])

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions/c3", {"name": "Renamed Bot"}
        )
        self.assertEqual(status, 200)

        status, _ctype, payload = self.dispatch("POST", "/api/companions/c3/delete", {})
        self.assertEqual(status, 200, payload)
        doc = self.state()
        self.assertEqual([c["id"] for c in self.companions(doc)], ["c1", "c2"])
        self.assertIsNone(doc["ble_id"])

    def test_shared_wifi_backup_setup_and_auth(self):
        # WiFi credentials live in the shared NetworkConfig (manager mode),
        # not in WebUI state, and WebUI has no provisioning endpoints.
        cfg = mesh.net.config()
        cfg.sta_ssid.set("TestNet")
        cfg.sta_password.set("secret123")
        cfg.save()
        for path in ("/api/wifi", "/api/wifi/scan"):
            status, _ctype, _payload = self.dispatch("POST", path, {"ssid": "Other"})
            self.assertEqual(status, 404)
        self.assertEqual(cfg.sta_ssid.get(), "TestNet")
        self.assertEqual(cfg.sta_password.get(), "secret123")
        status, _ctype, payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertNotIn(b"secret123", payload)
        self.assertEqual(json.loads(payload)["wifi_configured_ssid"], "TestNet")

        status, _ctype, payload = self.dispatch("GET", "/api/backup")
        self.assertEqual(status, 200)
        backup = json.loads(payload)
        self.assertNotIn("wifi", backup["state"])
        status, _ctype, payload = self.dispatch("POST", "/api/backup/import", backup)
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        status, _ctype, payload = self.dispatch("GET", "/api/backup?include_secrets=1")
        full = json.loads(payload)
        self.assertNotIn("wifi", full["state"])

        # Setup completes without a reboot unless topology changed.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/setup", {"name": "Setup Hill", "latitude": 1.5, "longitude": 2.5}
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(self.state()["device"]["needs_setup"])

        # Nested repeater setup updates the live node without touching WiFi.
        status, _ctype, payload = self.dispatch(
            "POST",
            "/api/setup",
            {
                "repeater": {"name": "Nested Hill"},
                "wifi": {"ssid": "Ignored", "password": "nope"},
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(json.loads(payload)["reboot_required"])
        self.assertEqual(self.mgr.repeater.name(), "Nested Hill")
        self.assertEqual(self.state()["wifi_configured_ssid"], "TestNet")
        self.assertEqual(cfg.sta_ssid.get(), "TestNet")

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

        # An empty companion list is a valid state and is not replaced by defaults.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/backup/import", {"companions": []}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual([n["id"] for n in self.state()["nodes"]], ["repeater"])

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
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/messages/send", {"node_id": "c1", "kind": "contact", "text": "x"}
        )
        self.assertEqual(status, 400)
        for path, body in (
            ("/api/nodes/c1/channels", {"action": "add"}),
            ("/api/nodes/c1/channels", {"action": "add", "name": None}),
            ("/api/nodes/c1/channels", {"action": "remove"}),
            ("/api/nodes/c1/contacts", {"action": "add", "pubkey": "00" * 32}),
            ("/api/nodes/c1/contacts", {"action": "add", "name": "x"}),
            ("/api/nodes/c1/command", {}),
            ("/api/nodes/c1/command", {"line": None}),
            ("/api/backup/import", {"companions": "nope"}),
            ("/api/messages/send", {"node_id": "c1", "kind": "channel_data", "channel": "x"}),
        ):
            status, _ctype, payload = self.dispatch("POST", path, body)
            self.assertEqual(status, 400, (path, body, payload))

        # A rejected companion edit must not mutate the stored entry.
        before = [n["name"] for n in self.state()["nodes"] if n["id"] == "c1"][0]
        status, _ctype, _payload = self.dispatch("POST", "/api/companions/c1", {"name": None})
        self.assertEqual(status, 400)
        self.assertEqual(
            [n["name"] for n in self.state()["nodes"] if n["id"] == "c1"][0], before
        )

        status, _ctype, payload = self.dispatch("POST", "/api/reboot", {})
        self.assertEqual(status, 200, payload)
        self.assertTrue(self.mgr.pending_reboot)
        self.assertFalse(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.assertFalse(self.mgr.pending_reboot)
        status, _ctype, payload = self.dispatch("POST", "/api/manager", {})
        self.assertEqual(status, 200, payload)
        self.assertTrue(self.mgr.pending_reboot)
        self.assertTrue(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1, 1])
        self.assertFalse(self.mgr.pending_reboot)
        self.assertFalse(self.mgr.pending_manager)
        self.assertTrue(
            os.path.exists(os.path.join(self.tmp, "manager", "manager.flag"))
        )

    def test_http_server_end_to_end_and_sse(self):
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
                self.assertIn(b'"compact": false', data)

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

                # SSE stream opens and delivers a synthetic buffered event type header.
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                mgr._emit_event("packet", {"seq": 999, "direction": "rx"})
                writer.write(b"GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\n\r\n")
                await writer.drain()
                first = await asyncio.wait_for(reader.readline(), 3)
                self.assertIn(b"200 OK", first)
                headers = b""
                while True:
                    hline = await asyncio.wait_for(reader.readline(), 3)
                    if hline in (b"\r\n", b"\n", b""):
                        break
                    headers += hline
                self.assertIn(b"text/event-stream", headers)
                # Read SSE framing line by line: read(n) would block waiting
                # to fill n bytes on a stream that intentionally stays open.
                saw_event = False
                for _ in range(12):
                    line = await asyncio.wait_for(reader.readline(), 3)
                    if line.startswith(b"event: packet"):
                        saw_event = True
                        break
                self.assertTrue(saw_event)
                writer.close()
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    # The SSE handler may still notice the disconnect on its
                    # next loop; asyncio.run() cancels it at shutdown.
                    pass

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
