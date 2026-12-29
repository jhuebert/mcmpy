import asyncio
import hashlib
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
from mcmpy import _app, _config as config_mod, auth, clock, http  # noqa: E402
from mcmpy.messaging import Message  # noqa: E402

BRIDGE_DIR = os.path.join(ROOT, "apps", "bridge")


def _load_app():
    if os.path.join(ROOT, "apps") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "apps"))
    from bridge import main as module

    return module


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


class BridgeAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-bridge-")
        config_mod._CONFIG_ROOT = self.tmp
        self.mod = _load_app()
        self.dev = mesh.get_device()
        self.dev.simulate_air = True
        self.node = mesh.Companion("bridge", port=None, ble=False)
        self.mgr = self.new_manager()
        self.dev.start(0)
        self.posts = []

        async def fake_post(url, body, headers, verify_tls, timeout_ms):
            self.posts.append({
                "url": url,
                "body": body,
                "headers": headers,
                "verify_tls": verify_tls,
                "timeout_ms": timeout_ms,
            })
            return 200

        self.mgr.post_json = fake_post

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def new_manager(self):
        return self.mod.make_bridge(
            state_path=os.path.join(self.tmp, "bridge", "state.json"),
            node=self.node,
            reset_fn=lambda: None,
            asset_dir=BRIDGE_DIR,
        )

    def call(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.call(method, path, doc, headers)
        self.assertEqual(result[0], expect, result[2])
        return json.loads(result[2])

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, payload = result[0], result[1], result[2]
        extra = result[3] if len(result) > 3 else {}
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        return status, ctype, payload, extra

    def pairing_token(self, name="Home Assistant", scopes=None):
        if scopes is None:
            scopes = ["read", "send", "manage"]
        code = self.mgr.create_pairing_code({"name": name, "scopes": scopes})
        paired = self.json_call("POST", "/api/v1/pair", {"code": code["code"]})
        return paired["token"]

    def bearer(self, token):
        return {"authorization": "Bearer " + token}

    def add_channel(self, name="#local"):
        return self.mgr.add_channel({"name": name})

    def add_contact(self, name, pubkey):
        return self.mgr.add_contact({"name": name, "pubkey": pubkey.hex()})

    def record(self, kind="channel", channel="#local", sender="Alice", text="hello", **extra):
        msg = Message(
            kind,
            pubkey=extra.get("pubkey", b"\x02" * 32),
            contact_name=extra.get("contact_name", ""),
            channel_name=channel if kind == "channel" else "",
            sender=sender,
            text=text,
            timestamp=1800000000,
            path=extra.get("path", b"\xaa\xbb"),
            path_hash_size=1,
            snr=extra.get("snr", 6.5),
            rssi=extra.get("rssi", -72),
            raw=extra.get("raw", b"raw-" + text.encode()),
            is_flood=extra.get("is_flood", True),
        )
        return self.mgr.record_message(msg)

    # -- assets, manifest and shared web auth ------------------------------

    def test_assets_manifest_and_shared_auth(self):
        status, ctype, body, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy <b>Bridge</b>", body)
        self.assertIn(b"/style.css", body)
        self.assertIn(b"/app.js", body)
        self.assertIn(b"Return to manager", body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        status, _ctype, body = self.static("/style.css")[:3]
        self.assertEqual(status, 200)
        self.assertIn(b".token-output", body)
        status, _ctype, body = self.static("/app.js")[:3]
        self.assertEqual(status, 200)
        self.assertIn(b'credentials: "same-origin"', body)
        self.assertNotIn(b"sessionStorage", body)
        status, _ctype, body = self.static("/favicon.svg")[:3]
        self.assertEqual(status, 200)
        for path in ("/index.html", "/style.css", "/app.js"):
            payload = self.static(path)[2].lower()
            for marker in (b"http://", b"https://", b"googleapis", b"cdn"):
                self.assertNotIn(marker, payload)

        with open(os.path.join(BRIDGE_DIR, "app.json")) as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "bridge")
        self.assertEqual(manifest["entry"], "main")
        self.assertEqual(manifest["version"], "1.0.0")
        paths = [item["path"] for item in manifest["files"]]
        for required in (
            "__init__.py", "main.py", "openapi.py", "index.html",
            "style.css", "app.js", "favicon.svg",
            "fonts/instrument-sans.woff2",
        ):
            self.assertIn(required, paths)

        self.assertEqual(self.json_call("GET", "/api/session")["authenticated"], True)
        auth.set_password("bridge-secret")
        self.assertEqual(self.call("GET", "/api/state")[0], 401)
        self.json_call("POST", "/api/session", {"password": "bad"}, expect=401)
        login = self.call("POST", "/api/session", {"password": "bridge-secret"})
        self.assertEqual(login[0], 200)
        token = json.loads(login[2])["token"]
        headers = {"x-mcmpy-session": token}
        session = self.json_call("GET", "/api/session", headers=headers)
        self.assertTrue(session["authenticated"])
        state = self.json_call("GET", "/api/state", headers=headers)
        self.assertEqual(state["app"]["id"], "bridge")
        self.assertEqual(state["app"]["port"], 8600)
        self.assertTrue(state["webui_auth"])

    # -- pairing, tokens and scopes ---------------------------------------

    def test_pairing_tokens_scopes_and_revocation(self):
        auth.set_password("bridge-secret")
        login = self.call("POST", "/api/session", {"password": "bridge-secret"})
        web_headers = {"x-mcmpy-session": json.loads(login[2])["token"]}
        code = self.json_call(
            "POST", "/api/pairing", {"name": "Home Assistant", "scopes": ["read", "send", "manage"]},
            headers=web_headers,
        )
        self.assertEqual(len(code["code"]), 8)
        self.assertEqual(code["expires_in_s"], 300)
        self.assertNotIn("pair_codes", json.dumps(code))
        paired = self.json_call("POST", "/api/v1/pair", {"code": code["code"].lower()})
        self.assertEqual(paired["scopes"], ["read", "send", "manage"])
        self.assertTrue(paired["token"].startswith("mcb_"))
        self.assertEqual(paired["token_id"], "t1")
        raw_token = paired["token"]
        headers = {"authorization": "Bearer " + raw_token}
        self.assertEqual(self.call("GET", "/api/v1/status", headers=headers)[0], 200)
        # Reusing a consumed pairing code fails.
        self.assertEqual(
            self.call("POST", "/api/v1/pair", {"code": code["code"]})[0], 401
        )

        state = self.json_call("GET", "/api/state", headers=web_headers)
        self.assertNotIn(raw_token, json.dumps(state))
        with open(os.path.join(self.tmp, "bridge", "state.json")) as fh:
            stored = fh.read()
        self.assertNotIn(raw_token, stored)
        self.assertIn(hashlib.sha256(raw_token.encode()).hexdigest(), stored)
        self.assertEqual(len(state["tokens"]), 1)

        # Pair a read-only token; it cannot send or manage.
        code = self.json_call(
            "POST", "/api/pairing", {"name": "Reader", "scopes": ["read"]},
            headers=web_headers,
        )
        reader = self.json_call("POST", "/api/v1/pair", {"code": code["code"]})
        reader_headers = {"authorization": "Bearer " + reader["token"]}
        self.assertEqual(self.call("GET", "/api/v1/channels", headers=reader_headers)[0], 200)
        self.assertEqual(
            self.call("POST", "/api/v1/channels", {"name": "#reader"}, headers=reader_headers)[0],
            403,
        )
        self.assertEqual(
            self.call(
                "POST", "/api/v1/messages",
                {"kind": "channel", "channel": "#local", "text": "x"},
                headers=reader_headers,
            )[0],
            403,
        )
        self.assertEqual(self.call("GET", "/api/v1/status", headers={})[0], 401)
        self.assertEqual(
            self.call("GET", "/api/v1/status", headers={"authorization": "Bearer bad"})[0],
            401,
        )

        # Web-created API token works too and is shown once.
        created = self.json_call(
            "POST", "/api/tokens", {"name": "Script", "scopes": ["read"]},
            headers=web_headers,
        )
        self.assertTrue(created["token"].startswith("mcb_"))
        self.assertEqual(created["secret_once"], created["token"])
        self.assertEqual(
            self.call("GET", "/api/v1/status", headers={"authorization": "Bearer " + created["token"]})[0],
            200,
        )
        self.json_call("DELETE", "/api/tokens/t1", headers=web_headers)
        self.assertEqual(self.call("GET", "/api/v1/status", headers=headers)[0], 401)
        self.assertEqual(self.call("GET", "/api/v1/status", headers=reader_headers)[0], 200)

    def test_pairing_rate_limit_and_expiry(self):
        code = self.mgr.create_pairing_code({"name": "Expiry", "scopes": ["read"]})
        clock.set_unix(1800000000 + 301)
        self.assertEqual(
            self.call("POST", "/api/v1/pair", {"code": code["code"]})[0], 401
        )
        clock.set_unix(1800000000)
        for _ in range(5):
            self.assertEqual(self.call("POST", "/api/v1/pair", {"code": "DEADBEEF"})[0], 401)
        blocked = self.json_call("POST", "/api/v1/pair", {"code": "DEADBEEF"}, expect=401)
        self.assertIn("too many", blocked["error"])

    # -- channels, contacts and preferences --------------------------------

    def test_channels_contacts_preferences_and_secret_masking(self):
        token = self.pairing_token()
        headers = self.bearer(token)
        self.assertEqual(self.json_call("GET", "/api/v1/channels", headers=headers)["channels"], [])
        created = self.json_call(
            "POST", "/api/v1/channels", {"name": "#local"}, headers=headers, expect=201
        )
        self.assertEqual(created["channel"]["name"], "#local")
        self.assertEqual(created["channel"]["kind"], "hashtag")
        self.assertEqual(len(created["channel"]["hash"]), 2)
        self.json_call(
            "POST", "/api/v1/channels", {"name": "#local"}, headers=headers, expect=409
        )
        private_key = "00" * 16
        created = self.json_call(
            "POST", "/api/v1/channels",
            {"name": "team", "psk": private_key}, headers=headers, expect=201,
        )
        self.assertEqual(created["channel"]["kind"], "private")
        state = self.json_call("GET", "/api/state")
        self.assertNotIn(private_key, json.dumps(state))
        self.assertEqual(
            self.json_call(
                "POST", "/api/v1/channels", {"name": "bad", "psk": "00"},
                headers=headers, expect=400,
            )["error"],
            "channel key must be 16 or 32 bytes (32 or 64 hex characters)",
        )
        self.json_call(
            "DELETE", "/api/v1/channels/" + "%23local", headers=headers
        )
        names = [c["name"] for c in self.json_call("GET", "/api/v1/channels", headers=headers)["channels"]]
        self.assertEqual(names, ["team"])
        self.json_call("DELETE", "/api/v1/channels/missing", headers=headers, expect=404)

        pubkey = bytes(range(1, 33)).hex()
        added = self.json_call(
            "POST", "/api/v1/contacts",
            {"name": "Alice", "pubkey": pubkey, "type": 1}, headers=headers, expect=201,
        )
        self.assertEqual(added["contact"]["pubkey"], pubkey.upper())
        self.assertEqual(added["contact"]["name"], "Alice")
        self.json_call(
            "POST", "/api/v1/contacts",
            {"name": "Again", "pubkey": pubkey}, headers=headers, expect=409,
        )
        self.json_call(
            "POST", "/api/v1/contacts", {"name": "Bad", "pubkey": "00"},
            headers=headers, expect=400,
        )
        contacts = self.json_call("GET", "/api/v1/contacts", headers=headers)["contacts"]
        self.assertEqual([c["name"] for c in contacts], ["Alice"])
        self.json_call("DELETE", "/api/v1/contacts/" + pubkey.upper(), headers=headers)
        self.assertEqual(self.json_call("GET", "/api/v1/contacts", headers=headers)["contacts"], [])
        self.json_call("DELETE", "/api/v1/contacts/" + pubkey, headers=headers, expect=404)

        self.add_channel("#local")
        self.add_channel("#other")
        prefs = self.json_call(
            "PUT", "/api/v1/preferences",
            {"channels": ["#local"], "allow_dms": True}, headers=headers,
        )
        self.assertEqual(prefs, {"channels": ["#local"], "allow_dms": True})
        self.json_call(
            "PUT", "/api/v1/preferences", {"channels": ["#missing"]},
            headers=headers, expect=400,
        )
        self.json_call(
            "PUT", "/api/v1/preferences", {"channels": ["#local"]},
            headers=self.bearer(self.pairing_token(scopes=["read"])), expect=403,
        )
        # Removing an exposed channel clears the preference.
        self.json_call("DELETE", "/api/v1/channels/" + "%23local", headers=headers)
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["expose_channels"], [])
        self.assertTrue(state["settings"]["allow_dms"])

    # -- inbound messages, exposure and event cursor -----------------------

    def test_message_exposure_and_event_metadata(self):
        self.add_channel("#local")
        self.add_channel("#other")
        self.assertIsNone(self.record(text="hidden"))
        self.assertEqual([e for e in self.mgr.events if e["type"] == "message"], [])
        self.mgr.set_preferences({"channels": ["#local"], "allow_dms": False})
        baseline = self.mgr.event_seq
        event = self.record(text="hello", raw=b"abc")
        self.assertIsNotNone(event)
        self.assertEqual(event["type"], "message")
        data = event["data"]
        self.assertEqual(data["kind"], "channel")
        self.assertEqual(data["channel"], "#local")
        self.assertEqual(data["sender"], "Alice")
        self.assertEqual(data["text"], "hello")
        self.assertEqual(data["hops"], 2)
        self.assertEqual(data["path"], "AA BB")
        self.assertEqual(data["snr"], 6.5)
        self.assertEqual(data["rssi"], -72)
        self.assertEqual(data["message_id"], hashlib.sha256(b"abc").hexdigest()[:24])
        self.assertEqual(data["origin"], "mesh")
        self.assertIsNone(self.record(channel="#other", text="still hidden"))
        self.assertEqual(len([e for e in self.mgr.events if e["type"] == "message"]), 1)

        self.assertIsNone(self.record(kind="contact", channel="", contact_name="Alice", text="dm"))
        self.mgr.set_preferences({"allow_dms": True})
        dm = self.record(
            kind="contact", channel="", contact_name="Alice", text="dm",
            pubkey=bytes(range(1, 33)),
        )
        self.assertEqual(dm["data"]["kind"], "dm")
        self.assertEqual(dm["data"]["text"], "dm")
        self.assertEqual(dm["data"]["contact"], "Alice")

        batch = self.json_call(
            "GET", "/api/v1/events?since=%d&limit=64" % baseline,
            headers=self.bearer(self.pairing_token()),
        )
        self.assertEqual(batch["generation"], self.mgr.generation)
        self.assertEqual(len(batch["events"]), 2)
        self.assertEqual(batch["next"], baseline + 2)
        self.assertFalse(batch["gap"])
        second = self.json_call(
            "GET", "/api/v1/events?since=%d&limit=1" % baseline,
            headers=self.bearer(self.pairing_token()),
        )
        self.assertEqual(len(second["events"]), 1)
        self.assertEqual(second["events"][0]["seq"], baseline + 1)
        self.assertEqual(second["next"], baseline + 1)
        self.assertFalse(second["gap"])

    def test_event_ring_gap_detection(self):
        for index in range(300):
            self.mgr._emit_event("contact", {"action": "added", "contact": {"pubkey": str(index)}})
        self.assertEqual(self.mgr.event_seq, 300)
        self.assertEqual(len(self.mgr.events), self.mod.MAX_EVENTS)
        batch = self.mgr.events_batch(1, 10)
        self.assertTrue(batch["gap"])
        self.assertGreater(batch["events"][0]["seq"], 2)
        self.assertEqual(batch["next"], batch["events"][-1]["seq"])

    def test_live_node_listener_receives_channel_and_dm(self):
        self.add_channel("#local")
        self.mgr.set_preferences({"channels": ["#local"], "allow_dms": True})
        client = mesh.Companion("alice", port=None, ble=False)
        client.add_channel("#local")
        client.add_contact("bridge", self.node.pubkey)
        self.add_contact("alice", client.pubkey)
        client.send_channel_message("#local", "live hello")
        for _ in range(80):
            self.dev.run_for(25, step_ms=5)
        events = [e for e in self.mgr.events if e["type"] == "message"]
        self.assertTrue(any(e["data"]["text"] == "live hello" and e["data"]["sender"] == "alice" for e in events))
        client.send_dm("bridge", "live dm")
        for _ in range(80):
            self.dev.run_for(25, step_ms=5)
        events = [e for e in self.mgr.events if e["type"] == "message"]
        self.assertTrue(any(e["data"]["kind"] == "dm" and e["data"]["text"] == "live dm" for e in events))

    def test_advert_event_fields(self):
        adv = {
            "pubkey": b"\x03" * 32,
            "timestamp": 1800000000,
            "name": "Hilltop",
            "adv_type": 2,
            "verified": True,
            "has_location": True,
            "lat": 45500000,
            "lon": -122500000,
            "feature1": 1,
            "feature2": 2,
        }
        event = self.mgr.record_advert(adv)
        self.assertEqual(event["type"], "advert")
        data = event["data"]
        self.assertEqual(data["pubkey"], "03" * 32)
        self.assertEqual(data["name"], "Hilltop")
        self.assertEqual(data["latitude"], 45.5)
        self.assertEqual(data["longitude"], -122.5)
        self.assertTrue(data["verified"])

    # -- message sending ---------------------------------------------------

    def test_send_channel_dm_idempotency_and_validation(self):
        token = self.pairing_token(scopes=["read", "send"])
        headers = self.bearer(token)
        self.add_channel("#local")
        self.mgr.set_preferences({"channels": ["#local"], "allow_dms": True})
        contact_pubkey = bytes(range(1, 33))
        self.add_contact("Alice", contact_pubkey)
        sent = []

        def fake_channel(channel, text, **kwargs):
            sent.append(("channel", channel, text, kwargs))
            return OkResult(True)

        def fake_dm(peer, text, **kwargs):
            sent.append(("dm", bytes(peer).hex(), text, kwargs))
            return OkResult(True)

        self.mgr.node.send_channel_message = fake_channel
        self.mgr.node.send_dm = fake_dm
        result = self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "channel", "channel": "#local", "text": "hi", "idempotency_key": "k1"},
            headers=headers,
        )
        self.assertTrue(result["accepted"])
        self.assertFalse(result["duplicate"])
        self.assertEqual(sent[0][0], "channel")
        self.assertEqual(sent[0][2], "hi")
        self.assertEqual(sent[0][3]["sender_name"], "Bridge")
        duplicate = self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "channel", "channel": "#local", "text": "hi", "idempotency_key": "k1"},
            headers=headers,
        )
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["message_id"], result["message_id"])
        self.assertEqual(len(sent), 1)
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "dm", "contact": contact_pubkey.hex(), "text": "direct"},
            headers=headers,
        )
        self.assertEqual(sent[1][0], "dm")
        self.assertEqual(sent[1][1], contact_pubkey.hex())
        # Exposed messages generate message_sent events; unexposed ones do not.
        sent_events = [e for e in self.mgr.events if e["type"] == "message_sent"]
        self.assertEqual(len(sent_events), 2)
        self.assertEqual(sent_events[0]["data"]["channel"], "#local")
        self.assertEqual(sent_events[1]["data"]["kind"], "dm")
        self.push_exposed = None

        # Validation failures.
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "channel", "channel": "#missing", "text": "x"}, headers=headers, expect=404,
        )
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "dm", "contact": "nobody", "text": "x"}, headers=headers, expect=404,
        )
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "channel", "channel": "#local", "text": "x" * 161}, headers=headers, expect=400,
        )
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "other", "text": "x"}, headers=headers, expect=400,
        )
        # msg_sent for unexposed channel is not recorded.
        before = len([e for e in self.mgr.events if e["type"] == "message_sent"])
        self.mgr.set_preferences({"channels": [], "allow_dms": False})
        self.json_call(
            "POST", "/api/v1/messages",
            {"kind": "channel", "channel": "#local", "text": "quiet"}, headers=headers,
        )
        after = len([e for e in self.mgr.events if e["type"] == "message_sent"])
        self.assertEqual(before, after)

    # -- webhooks ----------------------------------------------------------

    def test_webhooks_signing_delivery_retry_and_masking(self):
        self.add_channel("#local")
        self.mgr.set_preferences({"channels": ["#local"]})
        created = self.json_call(
            "POST", "/api/webhooks",
            {
                "name": "Receiver",
                "url": "http://192.0.2.10/hook",
                "events": ["message"],
                "secret": "top-secret-hook-key",
                "verify_tls": False,
            },
        )
        hook = created["webhook"]
        self.assertEqual(hook["id"], "w1")
        self.assertTrue(hook["secret_set"])
        self.assertNotIn("top-secret-hook-key", json.dumps(created))
        state = self.json_call("GET", "/api/state")
        self.assertNotIn("top-secret-hook-key", json.dumps(state))
        self.assertNotIn("secret_once", json.dumps(state))
        self.record(text="hooked")
        self.assertEqual(len(self.mgr._webhook_queue), 1)
        asyncio.run(self.mgr.flush_webhooks())
        self.assertEqual(len(self.posts), 1)
        posted = self.posts[0]
        self.assertEqual(posted["url"], "http://192.0.2.10/hook")
        self.assertFalse(posted["verify_tls"])
        body = json.loads(posted["body"].decode())
        self.assertEqual(body["type"], "message")
        self.assertEqual(body["data"]["text"], "hooked")
        self.assertEqual(body["device"]["pubkey"], bytes(self.node.pubkey).hex().upper())
        timestamp = posted["headers"]["X-mcmpy-Timestamp"]
        expected = "sha256=" + self.mod._hmac_sha256(
            b"top-secret-hook-key", timestamp.encode() + b"." + posted["body"]
        ).hex()
        self.assertEqual(posted["headers"]["X-mcmpy-Signature"], expected)
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["webhooks"][0]["runtime"]["delivered"], 1)
        self.assertEqual(state["webhook_log"][-1]["status"], "delivered")

        # Failure retries and succeeds on the next attempt.
        self.mgr.post_json = self.failing_post
        self.record(text="retry me")
        asyncio.run(self.mgr.flush_webhooks())
        self.assertEqual(len(self.mgr._webhook_queue), 1)
        self.assertEqual(self.mgr._webhook_queue[0]["attempts"], 1)
        self.mgr.post_json = self.fake_post_ok
        self.mgr._webhook_queue[0]["next_at"] = 0
        asyncio.run(self.mgr.flush_webhooks())
        self.assertEqual(len(self.mgr._webhook_queue), 0)
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["webhooks"][0]["runtime"]["delivered"], 2)

        # A generated secret is shown once on creation only.
        generated = self.json_call(
            "POST", "/api/webhooks",
            {"name": "Generated", "url": "http://192.0.2.11/hook", "events": ["*"]},
        )
        self.assertEqual(len(generated["secret_once"]), 32)
        self.assertNotIn(generated["secret_once"], json.dumps(self.json_call("GET", "/api/state")))
        self.json_call(
            "POST", "/api/webhooks/w1", {"enabled": False}, expect=200,
        )
        state = self.json_call("GET", "/api/state")
        self.assertFalse([w for w in state["webhooks"] if w["id"] == "w1"][0]["enabled"])
        self.json_call("DELETE", "/api/webhooks/w2")
        self.json_call("DELETE", "/api/webhooks/missing", expect=404)
        bad = self.json_call(
            "POST", "/api/webhooks",
            {"name": "Bad", "url": "ftp://example", "events": ["message"]}, expect=400,
        )
        self.assertIn("http", bad["error"])

        # Drop accounting when the bounded queue is full.
        self.mgr._webhook_queue = [{"x": i} for i in range(self.mod.MAX_WEBHOOK_QUEUE)]
        self.mgr.post_json = self.fake_post_ok
        self.mgr.state["webhooks"][0]["enabled"] = True
        self.record(text="overflow")
        self.assertGreaterEqual(self.mgr._webhook_drops, 1)
        state = self.json_call("GET", "/api/state")
        self.assertGreaterEqual(state["webhooks"][0]["runtime"]["dropped"], 1)

    async def failing_post(self, url, body, headers, verify_tls, timeout_ms):
        raise OSError("connection refused")

    async def fake_post_ok(self, url, body, headers, verify_tls, timeout_ms):
        return 204

    def test_post_json_http_client_sends_headers_and_body(self):
        import asyncio

        received = {}

        async def server(reader, writer):
            data = await reader.read(8192)
            received["data"] = data
            writer.write(
                b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            writer.close()

        async def main():
            srv = await asyncio.start_server(server, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                status = await self.mod._post_json(
                    "http://127.0.0.1:%d/hook?x=1" % port,
                    b'{"a":1}',
                    {"X-mcmpy-Test": "yes"},
                    True,
                    2000,
                )
            finally:
                srv.close()
                await srv.wait_closed()
            return status

        self.assertEqual(asyncio.run(main()), 204)
        raw = received["data"]
        self.assertIn(b"POST /hook?x=1 HTTP/1.1\r\n", raw)
        self.assertIn(b"X-mcmpy-Test: yes\r\n", raw)
        self.assertTrue(raw.endswith(b'{"a":1}'))

    # -- OpenAPI, web UI helpers and persistence ---------------------------

    def test_openapi_document_and_spec_paths(self):
        status, ctype, payload = self.call("GET", "/api/v1/openapi.json")[:3]
        self.assertEqual(status, 200)
        doc = json.loads(payload)
        self.assertEqual(doc["openapi"], "3.1.0")
        self.assertEqual(doc["info"]["version"], "1.0.0")
        paths = doc["paths"]
        for path in (
            "/api/v1/status", "/api/v1/pair", "/api/v1/preferences",
            "/api/v1/channels", "/api/v1/channels/{name}",
            "/api/v1/contacts", "/api/v1/contacts/{pubkey}",
            "/api/v1/messages", "/api/v1/events",
            "/api/v1/events/stream", "/api/v1/openapi.json",
        ):
            self.assertIn(path, paths)
        self.assertEqual(paths["/api/v1/status"]["get"]["security"], [{"bearerAuth": []}])
        self.assertEqual(paths["/api/v1/pair"]["post"]["security"], [])
        self.assertEqual(paths["/api/v1/openapi.json"]["get"]["security"], [])
        self.assertIn("bearerAuth", doc["components"]["securitySchemes"])

    def test_web_ui_settings_radio_pairing_and_persistence(self):
        self.json_call(
            "POST", "/api/settings",
            {"name": "Home Bridge", "channels": [], "allow_dms": False},
        )
        self.assertEqual(self.node.name(), "Home Bridge")
        self.add_channel("#local")
        self.json_call(
            "POST", "/api/settings",
            {"channels": ["#local"], "allow_dms": True},
        )
        radio = self.json_call(
            "POST", "/api/radio",
            {"freq_mhz": 915.0, "bw_hz": 125000, "sf": 9, "cr": 5, "tx_power": 14},
        )
        self.assertEqual(radio["radio"]["freq_khz"], 915000)
        self.assertEqual(radio["radio"]["sf"], 9)
        self.json_call("POST", "/api/radio", {"sf": 99}, expect=400)

        code = self.json_call(
            "POST", "/api/pairing", {"name": "Persisted", "scopes": ["read"]}
        )
        token = self.json_call("POST", "/api/v1/pair", {"code": code["code"]})["token"]
        self.json_call(
            "POST", "/api/webhooks",
            {"name": "Persisted", "url": "http://192.0.2.12/hook", "events": ["advert"], "secret": "secret-123"},
        )
        # Reload a fresh manager from the persisted state and node.
        self.mgr = self.new_manager()
        state = self.json_call("GET", "/api/state")
        self.assertEqual(state["settings"]["name"], "Home Bridge")
        self.assertEqual(state["settings"]["expose_channels"], ["#local"])
        self.assertTrue(state["settings"]["allow_dms"])
        self.assertEqual(len(state["tokens"]), 1)
        self.assertEqual(len(state["webhooks"]), 1)
        self.assertEqual(state["webhooks"][0]["name"], "Persisted")
        self.assertNotIn("secret-123", json.dumps(state))
        self.assertEqual(
            self.call("GET", "/api/v1/status", headers=self.bearer(token))[0], 200
        )
        # Webhook runtime state is RAM-only and resets on reload.
        self.assertEqual(state["webhooks"][0]["runtime"]["delivered"], 0)

    def test_setup_creates_headless_node_and_no_default_public_channel(self):
        mesh.reset()
        context = _app.AppContext("bridge", BRIDGE_DIR, "Bridge", "1.0.0")
        try:
            manager = self.mod.setup(context)
            self.assertEqual(manager.port, 8600)
            self.assertEqual(len(mesh.get_device().nodes), 1)
            node = mesh.get_device().nodes[0]
            self.assertIsNone(node.port)
            self.assertFalse(node.ble)
            self.assertEqual([c.name for c in node.channels()], [])
            self.assertEqual(manager.snapshot()["identity"]["role"], "companion")
            self.assertIs(manager.snapshot()["identity"]["repeat"], False)
            self.assertEqual(len(node.runtime._subscriptions), 2)
        finally:
            context._shutdown_hooks = []
            context.dispose()

    def test_return_to_manager(self):
        result = self.json_call("POST", "/api/manager")
        self.assertTrue(result["ok"])
        self.assertTrue(self.mgr.pending_manager)
        with mock.patch("mcmpy._apps.request_manager_boot") as boot:
            self.mgr.reboot_now()
        boot.assert_called_once_with(reset=False)
        self.assertFalse(self.mgr.pending_manager)


if __name__ == "__main__":
    unittest.main()
