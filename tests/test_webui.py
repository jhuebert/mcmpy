import asyncio
import base64
import gzip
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
from mcmpy import http  # noqa: E402
from _helpers import load_module  # noqa: E402

WEBUI_DIR = os.path.join(ROOT, "apps", "webui")


class WebUITests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-webui-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mod = load_module(
            os.path.join(WEBUI_DIR, "main.py"), "example_webui_main"
        )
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

    def boot_state(self, companions=None, enabled=True, ble_id=None, next_seq=None, setup_done=False):
        path = os.path.join(self.tmp, "webui", "state.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        state = {
            "version": self.mod.STATE_VERSION,
            "next_seq": next_seq if next_seq is not None else len(companions or []) + 1,
            "setup_done": setup_done,
            "repeater": {"enabled": enabled, "config_name": "repeater"},
            "companions": list(companions or []),
            "ble_id": ble_id,
            "webui_password": "",
        }
        self.mod._save_state(path, state)
        return self.reload_manager()

    def reload_manager(self):
        mesh.reset()
        self.mgr = self.mod.make_webui(
            state_path=os.path.join(self.tmp, "webui", "state.json"),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=WEBUI_DIR,
        )
        return self.mgr

    def companion_state(self, cid, name=None, port=None):
        return {
            "id": cid,
            "config_name": "companion" + cid[1:],
            "name": name or ("Companion " + cid[1:]),
            "port": port,
            "admin": True,
            "read_only": False,
        }

    def boot_with_default_companions(self):
        return self.boot_state(
            companions=[
                self.companion_state("c1", "Companion 1", 5000),
                self.companion_state("c2", "Companion 2", None),
            ],
            ble_id="c1",
            next_seq=3,
        )

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers)

    def static(self, path, headers=None):
        status, ctype, payload, resp_headers = self.mgr.dispatch(
            "GET", path, b"", headers or {}
        )
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        if resp_headers.get("Content-Encoding") == "gzip" and payload:
            payload = gzip.decompress(payload)
        return status, ctype, payload, resp_headers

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

    def test_filter_policy_api_persists_and_applies_atomically(self):
        mgr = self.boot_state(companions=[], enabled=True)
        status, ctype, payload = self.dispatch("GET", "/api/filters")
        self.assertEqual(status, 200)
        data = json.loads(payload)
        self.assertIn("catalog", data)
        self.assertEqual(len(data["nodes"]), 1)
        node = data["nodes"][0]
        self.assertEqual(node["id"], "repeater")
        self.assertEqual(node["revision"], 0)
        doc = {
            "relay": {
                "enabled": True,
                "default": "forward",
                "mode": "enforce",
                "rules": [{
                    "id": "drop-raw",
                    "enabled": True,
                    "when": {
                        "field": "packet.payload_type",
                        "operator": "is",
                        "value": "raw_custom",
                    },
                    "then": {"kind": "drop", "reason": "webui test"},
                }],
            },
            "responders": [],
            "settings": {"advert_limiter": {"enabled": False}},
        }
        status, ctype, payload = self.dispatch(
            "POST", "/api/filters/nodes/repeater",
            {"revision": 0, "document": doc},
        )
        self.assertEqual(status, 200, payload)
        saved = json.loads(payload)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["document"]["relay"]["rules"][0]["id"], "drop-raw")
        # Adaptive service settings compile and expose dead-pair state.
        with_service = dict(doc)
        with_service["settings"] = {
            "advert_limiter": {"enabled": True, "limit": 2, "window_ms": 60000},
            "spam": {"enabled": True, "threshold": 50, "window_ms": 60000,
                     "warmup_ms": 1000, "signals": [{"name": "repeat", "weight": 10, "cap": 50}]},
            "dead_pair": {"enabled": True, "ttl_ms": 10000, "probe_interval_ms": 1000},
        }
        status, _ctype, payload = self.dispatch(
            "POST", "/api/filters/nodes/repeater",
            {"revision": 1, "document": with_service},
        )
        self.assertEqual(status, 200, payload)
        status, _ctype, payload = self.dispatch("GET", "/api/filters")
        snap = json.loads(payload)
        self.assertEqual(snap["nodes"][0]["revision"], 2)
        self.assertIsNotNone(snap["nodes"][0]["dead_pair"])
        self.assertEqual(snap["nodes"][0]["dead_pair"]["dead"], 0)
        # Invalid document leaves the active revision unchanged.
        doc = with_service
        bad = dict(doc)
        bad["relay"] = {
            "rules": [{
                "id": "bad",
                "when": {"field": "advert.verified", "operator": "is", "value": True},
                "then": {"kind": "drop"},
            }]
        }
        status, _ctype, payload = self.dispatch(
            "POST", "/api/filters/nodes/repeater", {"revision": 2, "document": bad}
        )
        self.assertEqual(status, 400)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/filters/nodes/repeater",
            {"revision": 2, "document": doc},
        )
        self.assertEqual(status, 200)
        # Stale revision is rejected.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/filters/nodes/repeater",
            {"revision": 2, "document": doc},
        )
        self.assertEqual(status, 400)
        # Reloading the manager restores the policy from its filter file.
        mgr = self.reload_manager()
        snap = mgr.filter_snapshot()
        self.assertEqual(snap["nodes"][0]["revision"], 1)
        self.assertEqual(
            snap["nodes"][0]["document"]["relay"]["rules"][0]["id"], "drop-raw"
        )
        status, _ctype, payload = self.dispatch(
            "DELETE", "/api/filters/nodes/repeater", {}
        )
        self.assertEqual(status, 200)
        status, _ctype, payload = self.dispatch("GET", "/api/filters")
        data = json.loads(payload)
        self.assertEqual(data["nodes"][0]["document"]["relay"]["rules"], [])
        # The panel and catalog endpoints are served by the app.
        status, _ctype, payload, _headers = self.static("/app.js")
        self.assertIn(b"/api/filters", payload)

    def test_page_assets_and_initial_state(self):
        status, ctype, payload, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertIn("ETag", headers)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"<title>mcmpy WebUI", payload)
        self.assertIn(b'href="/style.css"', payload)
        self.assertIn(b'src="/app.js"', payload)
        self.assertIn(b'<link rel="icon" type="image/svg+xml" href="/favicon.svg">', payload)
        self.assertIn(b"/fonts/instrument-sans.woff2", payload)
        self.assertIn(b"Sign in to continue", payload)
        self.assertIn(b"Return to manager", payload)
        self.assertIn(b"Home", payload)
        self.assertIn(b"Network", payload)
        self.assertIn(b"Messages", payload)
        self.assertIn(b"Traffic", payload)
        self.assertIn(b"Configure", payload)
        self.assertNotIn(b'id="wifiForm"', payload)
        self.assertNotIn(b"Radio preset", payload)
        self.assertNotIn(b"radioPreset", payload)
        self.assertNotIn(b"topologySvg", payload)
        self.assertNotIn(b"RX duty cycle", payload)

        status, ctype, payload, headers = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        status304, _ctype, payload304, headers304 = self.static(
            "/style.css", {"if-none-match": headers["ETag"]}
        )
        self.assertEqual((status304, payload304), (304, b""))
        self.assertEqual(headers304["ETag"], headers["ETag"])
        for marker in (b"@font-face", b".login-screen", b".messenger", b".pulse-panel", b".settings-layout", b".change-bar"):
            self.assertIn(marker, payload)
        self.assertNotIn(b".conv-layout", payload)
        self.assertNotIn(b".topology", payload)

        status, ctype, payload, headers = self.static("/app.js")
        self.assertEqual((status, ctype), (200, "application/javascript"))
        for marker in (
            b"X-Mcmpy-Session",
            b"/api/session",
            b"localStorage",
            b"sessionStorage",
            b"fetch(\"/api/events",
            b"fetch(\"/api/state",
            b"/api/manager",
            b"doManagerReboot",
            b"Channels",
            b"Contacts",
            b"traceHops",
            b"traceResultHtml",
            b"pulse-bar-empty",
        ):
            self.assertIn(marker, payload)
        self.assertNotIn(b"EventSource", payload)
        self.assertNotIn(b"renderedConvKey", payload)
        self.assertNotIn(b"/api/wifi", payload)
        self.assertNotIn(b"wifiForm", payload)
        self.assertNotIn(b"topologySvg", payload)
        self.assertNotIn(b"PRESETS", payload)
        self.assertNotIn(b"radioPreset", payload)
        self.assertNotIn(b"radio-duty", payload)
        self.assertNotIn(b"duty_rx", payload)
        for removed in (b"Mesh settings", b"Advert type", b"Idle timeout (seconds)", b"Heartbeat (seconds)", b"0: share none", b"1 client"):
            self.assertNotIn(removed, payload)
        lowered = payload.lower()
        self.assertNotIn(b"cdn", lowered)
        self.assertNotIn(b"googleapis", lowered)
        self.assertNotIn(b"unpkg", lowered)

        status, ctype, favicon, _headers = self.static("/favicon.svg")
        self.assertEqual((status, ctype), (200, "image/svg+xml"))
        self.assertIn(b"<svg", favicon)

        for font in ("instrument-sans.woff2", "plex-mono-400.woff2", "plex-mono-500.woff2"):
            status, ctype, data, _headers = self.static("/fonts/" + font)
            self.assertEqual((status, ctype), (200, "font/woff2"))
            self.assertTrue(data.startswith(b"wOF2"), font)

        # Static serving is a whitelist: traversal and unknown files are 404/500-safe.
        for path in ("/../main.py", "/fonts/../main.py", "/fonts/unknown.woff2"):
            status, _ctype, _payload = self.dispatch("GET", path)
            self.assertIn(status, (404, 500))

        doc = self.state()
        repeater = self.node(doc, "repeater")
        self.assertFalse(repeater["enabled"])
        self.assertFalse(repeater["live"])
        self.assertFalse(repeater["pending"])
        self.assertEqual(repeater["status"], "disabled")
        self.assertTrue(doc["device"]["needs_setup"])
        self.assertFalse(doc["device"]["reboot_required"])
        self.assertEqual(repeater["pubkey"], "")
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater"])
        self.assertNotIn("repeater", doc)
        self.assertNotIn("companions", doc)
        self.assertFalse(doc["compact"])
        self.assertEqual(self.companions(doc), [])
        self.assertIsNone(doc["ble_id"])
        self.assertEqual(doc["radio"]["sf"], 8)
        self.assertEqual(doc["radio"]["freq_khz"], 869618)
        self.assertEqual(doc["radio"]["tx_duty_cycle"], 50.0)
        self.assertNotIn("rx_duty", doc["radio"])
        self.assertNotIn("channels", repeater)
        self.assertNotIn("contacts", repeater)
        self.assertTrue(doc["features"]["sse"])

        # Compact state omits the large per-node collections used by the
        # periodic poll; the full endpoint still carries them.
        status, _ctype, compact_payload = self.dispatch("GET", "/api/state?compact=1")
        self.assertEqual(status, 200)
        compact = json.loads(compact_payload)
        self.assertTrue(compact["compact"])
        self.assertEqual([n["id"] for n in compact["nodes"]], ["repeater"])
        for item in compact["nodes"]:
            for key in ("contacts", "channels", "regions", "neighbors", "acl_clients"):
                self.assertNotIn(key, item)
        self.assertLess(len(compact_payload), len(payload))

    def test_fresh_state_onboarding_enables_repeater_then_identity(self):
        self.assertTrue(self.state()["device"]["needs_setup"])
        status, _ctype, payload = self.dispatch("POST", "/api/repeater", {"enabled": True})
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        doc = self.state()
        self.assertTrue(self.node(doc, "repeater")["enabled"])
        self.assertFalse(self.node(doc, "repeater")["live"])
        self.assertTrue(doc["device"]["needs_setup"])

        self.reload_manager()
        doc = self.state()
        self.assertTrue(self.node(doc, "repeater")["live"])
        self.assertTrue(doc["device"]["needs_setup"])
        status, _ctype, payload = self.dispatch(
            "POST", "/api/setup", {"repeater": {"name": "Fresh Hill"}}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.mgr.repeater.name(), "Fresh Hill")
        self.assertFalse(self.state()["device"]["needs_setup"])

    def test_repeater_and_radio_apply_live(self):
        self.boot_state(enabled=True)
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

        # Disabling the repeater is a topology change: config flips, the
        # node keeps running until restart, and the snapshot tracks both.
        status, _ctype, payload = self.dispatch("POST", "/api/repeater", {"enabled": False})
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        doc = self.state()
        rep = self.node(doc, "repeater")
        self.assertFalse(rep["enabled"])
        self.assertTrue(rep["live"])
        self.assertTrue(doc["device"]["reboot_required"])
        status, _ctype, payload = self.dispatch("POST", "/api/repeater", {"enabled": True})
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        self.assertTrue(self.node(self.state(), "repeater")["enabled"])

    def test_mesh_channels_regions_contacts_neighbors_acl_terminal(self):
        self.boot_with_default_companions()
        # Repeaters have regions, neighbours, ACL and traces, but no channels,
        # contacts or messages.
        for path, body in (
            ("/api/nodes/repeater/channels", {"action": "add", "name": "#nope"}),
            ("/api/nodes/repeater/contacts", {"action": "add", "name": "No", "pubkey": "00" * 32}),
            ("/api/messages/send", {"node_id": "repeater", "kind": "channel", "channel": "#nope", "text": "no"}),
        ):
            status, _ctype, payload = self.dispatch("POST", path, body)
            self.assertEqual(status, 400, (path, payload))
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/repeater/regions", {"action": "add", "name": "#ridge"}
        )
        self.assertEqual(status, 200, payload)
        self.assertIn("#ridge", [r["name"] for r in self.node(self.state(), "repeater")["regions"]])
        self.assertNotIn("channels", self.node(self.state(), "repeater"))
        self.assertNotIn("contacts", self.node(self.state(), "repeater"))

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
        self.boot_with_default_companions()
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
        packets = json.loads(payload)["packets"]
        self.assertGreater(len(packets), 0)
        for pkt in packets:
            self.assertGreaterEqual(pkt["timestamp_ms"], 1699990000000)
            self.assertLess(pkt["timestamp_ms"], 1700001000000)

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
            "POST",
            "/api/companions",
            {"name": "Bot 1", "port": 5001, "admin": True, "adv_type": 4, "idle_timeout_s": 0, "heartbeat_s": 0},
        )
        self.assertEqual(status, 200, payload)
        added = json.loads(payload)
        self.assertTrue(added["reboot_required"])
        self.assertEqual(added["companion"]["id"], "c1")
        self.assertEqual(added["companion"]["config_name"], "companion1")
        self.assertEqual(added["companion"]["name"], "Bot 1")
        self.assertTrue(self.state()["device"]["reboot_required"])
        companion_snap = self.state()["nodes"][-1]
        self.assertEqual(companion_snap["role"], "admin")
        for key in ("adv_type", "idle_timeout_s", "heartbeat_s"):
            self.assertNotIn(key, companion_snap)
            self.assertNotIn(key, added["companion"])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/companions", {"name": "Bot 2", "port": 5002}
        )
        self.assertEqual(status, 200, payload)
        second = json.loads(payload)
        self.assertEqual(second["companion"]["id"], "c2")
        self.assertEqual(second["companion"]["config_name"], "companion2")

        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions", {"name": "Dup", "port": 5001}
        )
        self.assertEqual(status, 400)
        status, _ctype, _payload = self.dispatch(
            "POST", "/api/companions", {"name": "Clash", "port": 8080}
        )
        self.assertEqual(status, 400)

        status, _ctype, payload = self.dispatch("POST", "/api/ble", {"id": "c1"})
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])

        status, _ctype, _payload = self.dispatch("POST", "/api/ble", {"id": "nope"})
        self.assertEqual(status, 400)

        self.reload_manager()
        doc = self.state()
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater", "c1", "c2"])
        self.assertEqual(doc["ble_id"], "c1")
        companions = {c["id"]: c for c in self.companions(doc)}
        self.assertTrue(companions["c1"]["live"])
        self.assertTrue(companions["c1"]["ble"])
        self.assertEqual(companions["c1"]["port"], 5001)
        self.assertEqual(companions["c2"]["port"], 5002)
        self.assertFalse(companions["c2"]["ble"])
        self.assertEqual(self.mgr.nodes["c1"].idle_timeout_s, 28800)
        self.assertEqual(self.mgr.nodes["c1"].heartbeat_s, 15)
        self.assertEqual(self.mgr.nodes["c1"]._adv_type, 1)

        # BLE PIN applies live to a running companion.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/ble-pin", {"pin": 654321}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(int(self.mgr.nodes["c1"].runtime.ble_pin), 654321)

        with open(os.path.join(self.tmp, "webui", "state.json"), "r") as f:
            on_disk = json.load(f)
        self.assertEqual(on_disk["ble_id"], "c1")
        self.assertEqual([c["id"] for c in on_disk["companions"]], ["c1", "c2"])
        for key in ("adv_type", "idle_timeout_s", "heartbeat_s"):
            self.assertNotIn(key, on_disk["companions"][0])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/companions/c2", {"name": "Renamed Bot"}
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(json.loads(payload)["reboot_required"])
        self.assertEqual(self.mgr.nodes["c2"].name(), "Renamed Bot")

        status, _ctype, payload = self.dispatch("POST", "/api/companions/c1/delete", {})
        self.assertEqual(status, 200, payload)
        doc = self.state()
        self.assertEqual([c["id"] for c in self.companions(doc)], ["c2"])
        self.assertIsNone(doc["ble_id"])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/companions", {"name": "Bot 3"}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["companion"]["id"], "c3")
        self.assertEqual(json.loads(payload)["companion"]["config_name"], "companion3")

    def test_existing_saved_companions_are_preserved(self):
        self.boot_with_default_companions()
        doc = self.state()
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater", "c1", "c2"])
        self.assertEqual(doc["ble_id"], "c1")
        companions = {c["id"]: c for c in self.companions(doc)}
        self.assertEqual(companions["c1"]["name"], "Companion 1")
        self.assertEqual(companions["c1"]["port"], 5000)
        self.assertTrue(companions["c1"]["ble"])
        self.assertEqual(companions["c2"]["name"], "Companion 2")
        self.assertIsNone(companions["c2"]["port"])

    def test_companions_only_with_repeater_disabled(self):
        self.boot_state(
            companions=[self.companion_state("c1", "Only Bot", 5000)],
            enabled=False,
            ble_id="c1",
            setup_done=False,
        )
        doc = self.state()
        self.assertIsNone(self.mgr.repeater)
        self.assertEqual([n["id"] for n in doc["nodes"]], ["repeater", "c1"])
        repeater = self.node(doc, "repeater")
        self.assertFalse(repeater["enabled"])
        self.assertFalse(repeater["live"])
        self.assertFalse(repeater["pending"])
        self.assertEqual(repeater["status"], "disabled")
        companion = self.node(doc, "c1")
        self.assertTrue(companion["live"])
        self.assertTrue(companion["ble"])
        self.assertEqual(companion["port"], 5000)
        self.assertFalse(doc["device"]["needs_setup"])
        self.assertFalse(doc["device"]["reboot_required"])

        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/channels", {"action": "add", "name": "#only"}
        )
        self.assertEqual(status, 200, payload)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/nodes/c1/command", {"line": "help"}
        )
        self.assertEqual(status, 200, payload)
        self.assertIn("commands:", json.loads(payload)["output"])

    def test_shared_wifi_backup_setup_and_auth(self):
        self.boot_state(enabled=True)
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
        self.assertEqual(backup["state"]["companions"], [])
        status, _ctype, payload = self.dispatch("POST", "/api/backup/import", backup)
        self.assertEqual(status, 200, payload)
        self.assertTrue(json.loads(payload)["reboot_required"])
        self.assertTrue(self.state()["device"]["reboot_required"])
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

        # Setting a WebUI password returns a session token and locks the API.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": "webui-test-pw"}
        )
        self.assertEqual(status, 200, payload)
        first = json.loads(payload)
        self.assertTrue(first["password_set"])
        token = first["token"]
        self.assertTrue(token)
        status, _ctype, _payload = self.dispatch("GET", "/api/state")
        self.assertEqual(status, 401)
        status, _ctype, _payload = self.dispatch(
            "GET", "/api/state", headers={"authorization": "Basic " + base64.b64encode(b"admin:webui-test-pw").decode()}
        )
        self.assertEqual(status, 401)

        # Static assets and the session endpoint stay reachable without a token.
        status, _ctype, _payload, _headers = self.static("/")
        self.assertEqual(status, 200)
        status, _ctype, _payload = self.dispatch("GET", "/api/session")
        self.assertEqual(status, 200)
        doc = json.loads(_payload)
        self.assertTrue(doc["auth_required"])
        self.assertFalse(doc["authenticated"])
        self.assertEqual(doc["expires_in_s"], 12 * 60 * 60)
        doc = json.loads(self.dispatch("GET", "/api/state", headers={"x-mcmpy-session": token})[2])
        self.assertTrue(doc["device"]["webui_auth"])

        # Wrong password is rejected; correct password creates a new token.
        status, _ctype, payload = self.dispatch("POST", "/api/session", {"password": "wrong-password"})
        self.assertEqual(status, 401)
        self.assertIn("Incorrect password", json.loads(payload)["error"])
        status, _ctype, payload = self.dispatch("POST", "/api/session", {"password": "webui-test-pw"})
        self.assertEqual(status, 200, payload)
        login = json.loads(payload)
        self.assertEqual(login["expires_in_s"], 12 * 60 * 60)
        login_token = login["token"]
        status, _ctype, _payload = self.dispatch(
            "GET", "/api/state", headers={"X-Mcmpy-Session": login_token}
        )
        self.assertEqual(status, 200)

        # Authenticated SSE is enforced per token.
        status, _ctype, _payload = self.dispatch("GET", "/api/events?since=0")
        self.assertEqual(status, 401)
        status, ctype, _payload = self.dispatch(
            "GET", "/api/events?since=0", headers={"X-Mcmpy-Session": token}
        )
        self.assertEqual((status, ctype), (200, "text/event-stream"))

        # A redacted backup cannot restore secrets.
        redacted = json.loads(self.dispatch("GET", "/api/backup", headers={"X-Mcmpy-Session": token})[2])
        self.assertEqual(redacted["state"]["webui_password"], "***")
        status, _ctype, payload = self.dispatch("POST", "/api/backup/import", redacted, headers={"X-Mcmpy-Session": token})
        self.assertEqual(status, 400)
        self.assertIn("redacted", json.loads(payload)["error"])

        # Rotating the password invalidates every existing session and returns
        # a fresh token for the current browser.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": "webui-test-pw-2"}, headers={"X-Mcmpy-Session": token}
        )
        self.assertEqual(status, 200, payload)
        rotated = json.loads(payload)
        self.assertTrue(rotated["password_set"])
        new_token = rotated["token"]
        self.assertNotEqual(new_token, token)
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": token})[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": login_token})[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": new_token})[0], 200)

        # Logout invalidates only the presented token.
        status, _ctype, payload = self.dispatch("DELETE", "/api/session", headers={"X-Mcmpy-Session": new_token})
        self.assertEqual(status, 200)
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": new_token})[0], 401)
        status, _ctype, payload = self.dispatch("POST", "/api/session", {"password": "webui-test-pw-2"})
        self.assertEqual(status, 200)
        new_token = json.loads(payload)["token"]

        # Setup can set the WebUI password and returns the active session token.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/setup", {"webui_password": "setup-webui-pw"}, headers={"X-Mcmpy-Session": new_token}
        )
        self.assertEqual(status, 200, payload)
        setup = json.loads(payload)
        self.assertTrue(setup["password_set"])
        self.assertTrue(setup["token"])
        setup_token = setup["token"]
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": setup_token})[0], 200)

        # Clearing the password restores passwordless open access.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": ""}, headers={"X-Mcmpy-Session": setup_token}
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(json.loads(payload)["password_set"])
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)
        self.assertFalse(self.state()["device"]["webui_auth"])

        # An empty companion list is a valid state and is not replaced by defaults.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/backup/import", {"companions": []}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual([n["id"] for n in self.state()["nodes"]], ["repeater"])

    def test_session_rate_limit_and_expiry(self):
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": "session-secret"}
        )
        self.assertEqual(status, 200)
        token = json.loads(payload)["token"]
        for _ in range(5):
            status, _ctype, _payload = self.dispatch("POST", "/api/session", {"password": "bad"})
            self.assertEqual(status, 401)
        status, _ctype, payload = self.dispatch("POST", "/api/session", {"password": "session-secret"})
        self.assertEqual(status, 401)
        self.assertIn("Too many attempts", json.loads(payload)["error"])
        # The original token remains valid while login attempts are throttled.
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": token})[0], 200)
        mesh.clock._set_now_ms(30001)
        status, _ctype, payload = self.dispatch("POST", "/api/session", {"password": "session-secret"})
        self.assertEqual(status, 200)
        fresh = json.loads(payload)["token"]
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": fresh})[0], 200)
        # Using a session slides its expiry; exceeding the TTL expires it.
        mesh.clock._set_now_ms(30001 + self.mod.SESSION_TTL_MS + 1)
        self.assertEqual(self.dispatch("GET", "/api/state", headers={"X-Mcmpy-Session": fresh})[0], 401)
        status, _ctype, payload = self.dispatch("GET", "/api/session", headers={"X-Mcmpy-Session": fresh})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(payload)["authenticated"])

    def test_validation_and_reboot_hook(self):
        self.boot_with_default_companions()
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

    def test_default_asset_dir_detects_precompressed_index(self):
        asset_dir = os.path.join(self.tmp, "packaged-assets-default")
        os.makedirs(asset_dir)
        with open(os.path.join(asset_dir, "index.html.gz"), "wb") as f:
            f.write(gzip.compress(b"<h1>ok</h1>", mtime=0))
        old = self.mod.ASSET_DIR
        self.mod.ASSET_DIR = asset_dir
        try:
            self.assertEqual(self.mod._default_asset_dir(), asset_dir)
        finally:
            self.mod.ASSET_DIR = old

    def test_packaged_gzip_assets_served_with_etag(self):
        asset_dir = os.path.join(self.tmp, "packaged-assets")
        os.makedirs(asset_dir)
        for name in ("index.html", "style.css", "app.js"):
            with open(os.path.join(WEBUI_DIR, name), "rb") as f:
                raw = f.read()
            with open(os.path.join(asset_dir, name + ".gz"), "wb") as f:
                f.write(gzip.compress(raw, mtime=0))
        self.mgr._static = http.StaticFiles(asset_dir, self.mod.STATIC_FILES)
        status, ctype, payload, headers = self.static("/style.css")
        self.assertEqual((status, ctype), (200, "text/css"))
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn(b".login-screen", payload)
        status304, _ctype, payload304, headers304 = self.static(
            "/style.css", {"If-None-Match": headers["ETag"]}
        )
        self.assertEqual((status304, payload304), (304, b""))
        self.assertEqual(headers304["ETag"], headers["ETag"])
        status, ctype, html_payload, headers = self.static("/")
        self.assertEqual((status, ctype), (200, "text/html"))
        self.assertEqual(headers["Content-Encoding"], "gzip")
        self.assertIn(b"mcmpy WebUI", html_payload)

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
                self.assertIn(b'"ble_id": null', data)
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


    def test_http_server_session_auth_and_sse(self):
        mgr = self.mgr
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"webui_password": "http-secret"}
        )
        self.assertEqual(status, 200)
        token = json.loads(payload)["token"]

        async def run():
            server = await asyncio.start_server(
                lambda r, w: self.mod.handle_client(mgr, r, w), "127.0.0.1", 0
            )
            port = server.sockets[0].getsockname()[1]

            async def request(raw):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(raw)
                await writer.drain()
                data = await reader.read()
                writer.close()
                return data

            try:
                # Static page remains reachable while API calls require a token.
                data = await request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertIn(b"Sign in to continue", data)
                data = await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"401 Unauthorized", data)
                data = await request(
                    b"GET /api/state HTTP/1.1\r\nHost: x\r\nX-Mcmpy-Session: "
                    + token.encode() + b"\r\n\r\n"
                )
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"webui_auth": true', data)
                body = json.dumps({"password": "http-secret"}).encode()
                data = await request(
                    b"POST /api/session HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
                )
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"token":', data)

                # Authenticated SSE stream.
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                mgr._emit_event("packet", {"seq": 999, "direction": "rx"})
                writer.write(
                    b"GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\nX-Mcmpy-Session: "
                    + token.encode() + b"\r\n\r\n"
                )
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
                    pass

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
