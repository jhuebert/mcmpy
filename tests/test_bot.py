import asyncio
import gzip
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
from mcmpy import _config as config_mod  # noqa: E402
from mcmpy import clock  # noqa: E402
from mcmpy import filtering as flt  # noqa: E402
from mcmpy import http  # noqa: E402
from mcmpy.messaging import Message  # noqa: E402
from _helpers import load_module  # noqa: E402

BOT_DIR = os.path.join(ROOT, "apps", "bot")


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


class BotAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-bot-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mod = load_module(os.path.join(BOT_DIR, "main.py"), "example_bot_main")
        mesh.reset()
        self.mgr = self.new_manager()
        self.sent = []
        self.install_sender(self.mgr)

    def tearDown(self):
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state_path(self):
        return os.path.join(self.tmp, "bot", "state.json")

    def new_manager(self):
        return self.mod.make_bots(
            state_path=self.state_path(),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=BOT_DIR,
        )

    def reload_manager(self):
        mesh.reset()
        self.mgr = self.new_manager()
        self.sent = []
        self.install_sender(self.mgr)
        return self.mgr

    def install_sender(self, mgr, success=True):
        sent = self.sent

        def fake_payload(channel_info, payload_type, plaintext, path, path_hash_size, delay_ms):
            # Capture the real channel plaintext built by send_channel_text so
            # tests see the exact on-air sender prefix.
            content = bytes(plaintext[5:]).decode("utf-8")
            prefix = bytes(plaintext[5:]).split(b": ", 1)[0].decode("utf-8")
            body = content[len(prefix) + 2:]
            sent.append({
                "channel": channel_info[1],
                "wire": content,
                "sender_name": prefix,
                "text": body,
                "payload_type": payload_type,
            })
            return OkResult(success)

        mgr.node.runtime.messaging._send_channel_payload = fake_payload

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers)

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, payload = result[0], result[1], result[2]
        resp_headers = result[3] if len(result) > 3 else {}
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        if resp_headers.get("Content-Encoding") == "gzip" and payload:
            payload = gzip.decompress(payload)
        return status, ctype, payload, resp_headers

    def snapshot(self, headers=None):
        status, _ctype, payload = self.dispatch("GET", "/api/state", headers=headers)
        self.assertEqual(status, 200, payload)
        return json.loads(payload)

    def add_channel(self, name, kind="hashtag", psk_hex=None):
        doc = {"kind": kind, "name": name}
        if psk_hex is not None:
            doc["psk_hex"] = psk_hex
        status, _ctype, payload = self.dispatch("POST", "/api/channels", doc)
        self.assertEqual(status, 200, payload)
        return json.loads(payload)

    def make_bot(self, name="WeatherBot", channels=None, rules=None, **extra):
        bot = {
            "name": name,
            "enabled": extra.pop("enabled", True),
            "channels": list(channels or ["#weather"]),
            "min_interval_s": extra.pop("min_interval_s", 0),
            "rules": list(rules or [self.rule()]),
        }
        bot.update(extra)
        status, _ctype, payload = self.dispatch("POST", "/api/bots", bot)
        self.assertEqual(status, 200, payload)
        data = json.loads(payload)
        self.mgr.state = data["state"]
        return data

    def rule(self, regex=r"^weather (.+)$", reply="Checked {1}", **extra):
        rule = {
            "name": "Rule",
            "enabled": True,
            "channel": "",
            "regex": regex,
            "sender_mode": "any",
            "senders": [],
            "reply": reply,
        }
        rule.update(extra)
        return rule

    def schedule(self, **extra):
        schedule = {
            "name": "Morning",
            "enabled": True,
            "channel": "#weather",
            "every_s": 3600,
            "text": "Good morning at {time}",
        }
        schedule.update(extra)
        return schedule

    def message(self, channel="#weather", sender="Alice", text="weather mars",
                hops=3, path=None, snr=7.25, rssi=-90,
                is_flood=True, kind="channel"):
        if path is None:
            path = bytes(range(1, int(hops) + 1))
        return Message(
            kind=kind,
            channel_name=channel,
            sender=sender,
            raw_text="%s: %s" % (sender, text),
            text=text,
            snr=snr,
            rssi=rssi,
            path=path,
            path_hash_size=1,
            is_flood=is_flood,
            runtime=self.mgr.node.runtime,
        )

    def send(self, **kwargs):
        return self.mgr.handle_message(self.message(**kwargs))

    # -- assets and manifest ---------------------------------------------------

    def test_assets_are_offline_and_served_with_etags(self):
        status, ctype, body, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy Bots", body)
        self.assertIn(b"/style.css", body)
        self.assertIn(b"/app.js", body)
        self.assertIn(b"Return to manager", body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        status, _ctype, body304, headers304 = self.static(
            "/", {"if-none-match": headers["ETag"]}
        )
        self.assertEqual(status, 304)
        self.assertEqual(body304, b"")
        self.assertEqual(headers304["ETag"], headers["ETag"])
        status, ctype, body, _ = self.static("/style.css")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/css")
        self.assertIn(b".editor-layout", body)
        self.assertIn(b".activity-card", body)
        status, ctype, body, _ = self.static("/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b'credentials: "same-origin"', body)
        self.assertIn(b"/api/session", body)
        self.assertNotIn(b"sessionStorage", body)
        self.assertIn(b"/api/test", body)
        self.assertNotIn(b"event: activity", body)
        status, ctype, body, _ = self.static("/favicon.svg")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "image/svg+xml")
        status, ctype, body, _ = self.static("/fonts/instrument-sans.woff2")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "font/woff2")
        self.assertEqual(body[:4], b"wOF2")
        for path in ("/index.html", "/style.css", "/app.js"):
            _s, _ct, payload, _h = self.static(path)
            self.assertNotIn(b"http://", payload.lower())
            self.assertNotIn(b"https://", payload.lower())

    def test_manifest_packages_all_assets(self):
        from mcmpy import _apps

        manifest = _apps.validate_manifest(
            _apps.load_manifest(BOT_DIR), "bot"
        )
        self.assertEqual(manifest["entry"], "main")
        self.assertEqual(manifest["version"], "1.0.0")
        paths = {item["path"] for item in manifest["files"]}
        for required in (
            "__init__.py", "main.py", "index.html", "style.css", "app.js",
            "favicon.svg", "fonts/instrument-sans.woff2",
            "fonts/plex-mono-400.woff2", "fonts/plex-mono-500.woff2",
            "fonts/LICENSE-instrument-sans.txt", "fonts/LICENSE-ibm-plex-mono.txt",
        ):
            self.assertIn(required, paths)

    # -- station and channels --------------------------------------------------

    def test_station_is_headless_identity_persists_and_has_no_extra_endpoints(self):
        snap = self.snapshot()
        self.assertEqual(snap["station"]["name"], "Bots Station")
        self.assertFalse(snap["station"]["advertises"])
        self.assertTrue(snap["station"]["headless"])
        self.assertEqual(
            {item["token"] for item in snap["reply_tokens"]},
            {"match", "sender", "message", "hops", "path"},
        )
        pubkey = snap["station"]["pubkey"]
        self.assertEqual(len(pubkey), 64)
        self.assertIsNone(self.mgr.node.port)
        self.assertFalse(self.mgr.node.ble)
        self.assertEqual(self.mgr.node.port, None)
        self.assertTrue(self.mgr._subscription.active)
        self.assertTrue(
            any(
                sub.event == flt.Events.MESSAGE and sub.active
                for sub in self.mgr.node.runtime.subscriptions()
            )
        )
        self.reload_manager()
        self.assertEqual(self.snapshot()["station"]["pubkey"], pubkey)
        # This app never advertises, handles DMs or listens for commands.
        self.assertEqual(self.mgr.node.runtime.messaging._advert_blobs, {})
        self.assertEqual(len(self.mgr.node.runtime._subscriptions), 1)
        self.assertEqual(self.mgr.node.runtime._responders, [])
        self.assertEqual(self.mgr.node.runtime._commands, {})

    def test_channels_add_replace_guard_and_never_return_secrets(self):
        key1 = "00112233445566778899aabbccddeeff"
        key2 = "ffeeddccbbaa99887766554433221100"
        data = self.add_channel("#weather")
        snap = data["state"]
        self.assertEqual(snap["channels"][0]["name"], "#weather")
        self.assertEqual(snap["channels"][0]["kind"], "hashtag")
        self.assertEqual(snap["channels"][0]["hash"], "%02X" % self.mgr.node.channel("#weather").hash)
        self.assertNotIn("psk", snap["channels"][0])
        self.add_channel("field-ops", kind="private", psk_hex=key1)
        snap = self.snapshot()
        private = [c for c in snap["channels"] if c["name"] == "field-ops"][0]
        self.assertEqual(private["kind"], "private")
        self.assertNotIn(key1, json.dumps(snap))
        self.assertNotIn("key", private)
        old_hash = private["hash"]
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels/replace",
            {"name": "field-ops", "psk_hex": key2},
        )
        self.assertEqual(status, 200, payload)
        self.assertNotIn(key2, payload.decode())
        changed = [c for c in json.loads(payload)["state"]["channels"] if c["name"] == "field-ops"][0]
        self.assertEqual(changed["hash"], "%02X" % self.mgr.node.channel("field-ops").hash)
        self.assertNotEqual(changed["hash"], old_hash)
        # Hashtag keys cannot be replaced and channels need a valid key.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels/replace",
            {"name": "#weather", "psk_hex": key2},
        )
        self.assertEqual(status, 400)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels",
            {"kind": "private", "name": "bad", "psk_hex": "00"},
        )
        self.assertEqual(status, 400)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels",
            {"kind": "private", "name": "#nope", "psk_hex": key1},
        )
        self.assertEqual(status, 400)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels", {"kind": "hashtag", "name": "#weather"}
        )
        self.assertEqual(status, 409)
        # Channels referenced by bots cannot be removed.
        self.make_bot(name="OpsBot", channels=["field-ops"])
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels/remove", {"name": "field-ops"}
        )
        self.assertEqual(status, 409)
        self.assertIn(b"OpsBot", payload)
        # Removing an unused channel works and persists.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/channels/remove", {"name": "#weather"}
        )
        self.assertEqual(status, 200, payload)
        self.assertIsNone(self.mgr.node.channel("#weather"))
        self.reload_manager()
        names = {c["name"] for c in self.snapshot()["channels"]}
        self.assertEqual(names, {"field-ops"})

    def test_channel_table_supports_more_than_eight_channels(self):
        names = []
        for i in range(16):
            name = "#c%d" % i
            names.append(name)
            self.add_channel(name)
        snap = self.snapshot()
        self.assertEqual([c["name"] for c in snap["channels"]], names)
        self.assertEqual(snap["limits"]["max_channels"], 255)
        self.reload_manager()
        self.assertEqual(
            [c["name"] for c in self.snapshot()["channels"]], names
        )

    # -- validation ------------------------------------------------------------

    def test_bot_and_rule_validation_is_atomic(self):
        self.add_channel("#weather")
        bad_name = self.make_bot_error(name="Bad:Name")
        self.assertEqual(bad_name, 400)
        self.make_bot(name="WeatherBot")
        status, _ctype, payload = self.dispatch(
            "POST", "/api/bots",
            {"name": "weatherbot", "channels": ["#weather"], "rules": [self.rule()]},
        )
        self.assertEqual(status, 400)
        self.assertIn(b"already in use", payload)
        before = self.snapshot()
        cases = [
            {"name": "NoChannel", "channels": [], "rules": [self.rule()]},
            {"name": "NoRules", "channels": ["#weather"], "rules": []},
            {"name": "BadRegex", "channels": ["#weather"], "rules": [self.rule(regex="(")]},
            {"name": "BadToken", "channels": ["#weather"], "rules": [self.rule(reply="hello {nope}")]},
            {"name": "BadGroup", "channels": ["#weather"], "rules": [self.rule(regex="(a)", reply="{2}")]},
            {"name": "BadBrace", "channels": ["#weather"], "rules": [self.rule(reply="hello {1")]},
            {"name": "NoSenders", "channels": ["#weather"], "rules": [self.rule(sender_mode="only", senders=[])]},
            {"name": "RemovedChannelToken", "channels": ["#weather"], "rules": [self.rule(reply="on {channel}")]},
            {"name": "RemovedRouteToken", "channels": ["#weather"], "rules": [self.rule(reply="via {route}")]},
            {"name": "RemovedSnrToken", "channels": ["#weather"], "rules": [self.rule(reply="snr {snr}")]},
            {"name": "RemovedRssiToken", "channels": ["#weather"], "rules": [self.rule(reply="rssi {rssi}")]},
            {"name": "BadRuleChannel", "channels": ["#weather"], "rules": [self.rule(channel="#other")]},
            {"name": "TooLongTemplate", "channels": ["#weather"], "rules": [self.rule(reply="x" * 401)]},
        ]
        for case in cases:
            status, _ctype, payload = self.dispatch("POST", "/api/bots", case)
            self.assertEqual(status, 400, (case["name"], payload))
        after = self.snapshot()
        self.assertEqual(len(after["bots"]), 1)
        self.assertEqual(after["bots"][0]["name"], "WeatherBot")
        self.assertEqual(before["event_seq"], after["event_seq"])
        # Updating a bot is also atomic: a bad rule leaves the old revision.
        bot = after["bots"][0]
        broken = dict(bot)
        broken["rules"] = [self.rule(regex=")")]
        status, _ctype, _payload = self.dispatch("PUT", "/api/bots/b1", broken)
        self.assertEqual(status, 400)
        self.assertEqual(self.snapshot()["bots"][0]["rules"][0]["regex"], r"^weather (.+)$")

    def make_bot_error(self, **bot):
        status, _ctype, _payload = self.dispatch("POST", "/api/bots", bot)
        return status

    # -- routing, matching and substitutions -----------------------------------

    def test_first_matching_rule_wins_and_reply_uses_bot_sender_name(self):
        self.add_channel("#weather")
        rules = [
            self.rule(name="Mars only", regex="^weather mars$", reply="Mars only"),
            self.rule(
                name="General weather",
                regex="^weather (.+)$",
                reply="{sender} {1}|{match}|{message}|h{hops}|{path}",
            ),
        ]
        created = self.make_bot(name="WeatherBot", rules=rules)
        bot = created["state"]["bots"][0]
        self.assertEqual(bot["limit_bytes"], 160 - len("WeatherBot: "))
        entry = self.send(text="weather mars", hops=3, snr=7.25, rssi=-90)
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["status"], "replied")
        self.assertEqual(outcome["rule_name"], "Mars only")
        self.assertEqual(outcome["reply"], "Mars only")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["channel"], "#weather")
        self.assertEqual(self.sent[0]["sender_name"], "WeatherBot")
        self.assertEqual(self.sent[0]["text"], "Mars only")
        self.assertEqual(self.sent[0]["wire"], "WeatherBot: Mars only")
        self.assertNotIn("Bots Station", self.sent[0]["wire"])
        entry = self.send(text="weather venus", hops=3, snr=7.25, rssi=-90)
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["rule_name"], "General weather")
        self.assertEqual(
            outcome["reply"],
            "Alice venus|weather venus|weather venus|h3|01 02 03",
        )
        self.assertEqual(self.sent[1]["sender_name"], "WeatherBot")
        self.assertEqual(self.sent[1]["text"], outcome["reply"])

    def test_first_match_owns_response_even_when_it_cannot_render(self):
        self.add_channel("#weather")
        rules = [
            self.rule(name="Needs path", regex="^weather (.+)$", reply="path {path}"),
            self.rule(name="Fallback", regex="^weather (.+)$", reply="fallback"),
        ]
        self.make_bot(name="PathBot", rules=rules)
        entry = self.send(text="weather mars", path=b"")
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["rule_name"], "Needs path")
        self.assertEqual(outcome["status"], "source_unavailable")
        self.assertIn("path", outcome["error"])
        self.assertEqual(self.sent, [])

    def test_optional_capture_missing_skips_reply(self):
        self.add_channel("#weather")
        self.make_bot(
            name="OptBot",
            rules=[self.rule(regex=r"^ping(?: (extra))?$", reply="got {1}")],
        )
        entry = self.send(text="ping")
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["status"], "source_unavailable")
        self.assertIn("capture", outcome["error"])
        self.assertEqual(self.sent, [])
        entry = self.send(text="ping extra")
        self.assertEqual(entry["outcomes"][0]["status"], "replied")
        self.assertEqual(entry["outcomes"][0]["reply"], "got extra")

    def test_template_escaping_and_optional_facts(self):
        self.add_channel("#weather")
        self.make_bot(
            name="EchoBot",
            rules=[self.rule(regex="^echo (.+)$", reply="{{literal}} {1} {sender} {message} h{hops} {path}")],
        )
        entry = self.send(text="echo hi")
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["status"], "replied")
        self.assertEqual(outcome["reply"], "{literal} hi Alice echo hi h3 01 02 03")

    def test_sender_filter_and_channel_and_regex_matching(self):
        self.add_channel("#weather")
        self.make_bot(
            name="FilterBot",
            rules=[
                self.rule(
                    name="Sender only",
                    regex="^ping$",
                    reply="pong",
                    sender_mode="only",
                    senders=["Alice", "Bob"],
                )
            ],
        )
        self.assertEqual(self.send(text="ping", sender="Mallory")["outcomes"][0]["status"], "no_match")
        self.assertEqual(self.send(text="ping", sender="alice")["outcomes"][0]["status"], "no_match")
        # Packet route, hop count and signal metadata no longer affect matching.
        ok = self.send(text="ping", sender="Alice", hops=1, snr=-20, is_flood=False)
        self.assertEqual(ok["outcomes"][0]["status"], "replied")
        ok = self.send(text="ping", sender="Bob", hops=9, snr=20.0, is_flood=True)
        self.assertEqual(ok["outcomes"][0]["status"], "replied")
        self.assertEqual([s["sender_name"] for s in self.sent], ["FilterBot", "FilterBot"])
        self.assertEqual([s["text"] for s in self.sent], ["pong", "pong"])

    def test_channel_rule_and_bot_channel_selection(self):
        self.add_channel("#weather")
        self.add_channel("#ops")
        self.make_bot(
            name="OpsBot",
            channels=["#weather", "#ops"],
            rules=[
                self.rule(channel="#ops", regex="^status$", reply="ops only"),
                self.rule(channel="", regex="^status$", reply="any channel"),
            ],
        )
        entry = self.send(channel="#weather", text="status")
        self.assertEqual(entry["outcomes"][0]["reply"], "any channel")
        entry = self.send(channel="#ops", text="status")
        self.assertEqual(entry["outcomes"][0]["reply"], "ops only")
        # Messages on channels the bot does not listen on produce no outcome.
        self.add_channel("#other")
        entry = self.send(channel="#other", text="status")
        self.assertEqual(entry["outcomes"], [])

    def test_matching_bots_reply_independently_with_their_own_names(self):
        self.add_channel("#weather")
        self.make_bot(name="FirstBot", rules=[self.rule(regex="^hi$", reply="first")])
        self.make_bot(name="SecondBot", rules=[self.rule(regex="^hi$", reply="second")])
        entry = self.send(text="hi")
        self.assertEqual([o["status"] for o in entry["outcomes"]], ["replied", "replied"])
        self.assertEqual([o["bot_name"] for o in entry["outcomes"]], ["FirstBot", "SecondBot"])
        self.assertEqual(
            [(s["sender_name"], s["text"]) for s in self.sent],
            [("FirstBot", "first"), ("SecondBot", "second")],
        )

    def test_disabled_bots_are_skipped_and_bot_sender_names_do_not_loop(self):
        self.add_channel("#weather")
        self.make_bot(name="EnabledBot", rules=[self.rule(regex="^hi$", reply="hi")])
        self.make_bot(name="OffBot", enabled=False, rules=[self.rule(regex="^hi$", reply="off")])
        entry = self.send(text="hi")
        self.assertEqual([o["bot_name"] for o in entry["outcomes"]], ["EnabledBot"])
        before_observed = self.mgr._observed
        self.assertIsNone(self.send(text="hi", sender="EnabledBot"))
        self.assertIsNone(self.send(text="hi", sender="OffBot"))
        self.assertEqual(self.mgr._observed, before_observed)
        # Direct messages are ignored by the listener and manager.
        self.assertIsNone(self.mgr.handle_message(self.message(kind="contact")))
        # The station's own name is ignored as a sender too.
        self.assertIsNone(self.send(text="hi", sender="Bots Station"))

    def test_pacing_pause_and_error_outcomes(self):
        self.add_channel("#weather")
        self.make_bot(name="SlowBot", min_interval_s=60, rules=[self.rule(regex="^hi$", reply="hello")])
        first = self.send(text="hi")
        self.assertEqual(first["outcomes"][0]["status"], "replied")
        second = self.send(text="hi")
        outcome = second["outcomes"][0]
        self.assertEqual(outcome["status"], "pacing")
        self.assertEqual(outcome["reply"], "hello")
        self.assertEqual(outcome["retry_in_s"], 60)
        self.assertEqual(len(self.sent), 1)
        mesh.clock._set_now_ms(59999)
        self.assertEqual(self.send(text="hi")["outcomes"][0]["status"], "pacing")
        mesh.clock._set_now_ms(60000)
        self.assertEqual(self.send(text="hi")["outcomes"][0]["status"], "replied")
        self.assertEqual(len(self.sent), 2)
        # Global pause gates every bot and survives reload.
        status, _ctype, payload = self.dispatch("POST", "/api/pause", {"paused": True})
        self.assertEqual(status, 200)
        paused = self.send(text="hi")
        self.assertEqual(paused["outcomes"][0]["status"], "paused")
        self.assertEqual(len(self.sent), 2)
        self.reload_manager()
        self.assertTrue(self.snapshot()["paused"])
        self.assertEqual(self.send(text="hi")["outcomes"][0]["status"], "paused")
        self.assertEqual(self.sent, [])
        self.dispatch("POST", "/api/pause", {"paused": False})
        # Failed enqueue records an error and consumes pacing.
        self.install_sender(self.mgr, success=False)
        self.mgr._last_reply_ms.clear()
        failed = self.send(text="hi")
        self.assertEqual(failed["outcomes"][0]["status"], "error")
        self.assertIn("queued", failed["outcomes"][0]["error"])

    def test_reply_limit_skips_without_truncation(self):
        self.add_channel("#weather")
        long_reply = "x" * 151
        self.make_bot(
            name="LongNameBot",
            rules=[self.rule(regex="^go$", reply=long_reply)],
        )
        limit = 160 - len("LongNameBot: ")
        entry = self.send(text="go")
        outcome = entry["outcomes"][0]
        self.assertEqual(outcome["status"], "too_long")
        self.assertEqual(outcome["bytes"], 151)
        self.assertEqual(outcome["limit"], limit)
        self.assertEqual(outcome["reply"], long_reply)
        self.assertEqual(self.sent, [])

    def test_rule_results_never_truncate_multibyte_silently(self):
        self.add_channel("#weather")
        # 60 three-byte characters plus prefix fits in characters but not bytes.
        reply = "\u2603" * 60
        self.make_bot(name="UnicodeBot", rules=[self.rule(regex="^go$", reply=reply)])
        outcome = self.send(text="go")["outcomes"][0]
        self.assertEqual(outcome["status"], "too_long")
        self.assertEqual(outcome["bytes"], 180)
        self.assertEqual(self.sent, [])

    # -- device-side test endpoint ---------------------------------------------

    def test_test_endpoint_uses_same_rules_without_transmitting(self):
        self.add_channel("#weather")
        bot = {
            "name": "PreviewBot",
            "enabled": True,
            "channels": ["#weather"],
            "min_interval_s": 0,
            "rules": [self.rule(name="Weather", regex="^weather (.+)$", reply="Got {1} from {sender} hops {hops} path {path}")],
        }
        sample = {
            "channel": "#weather", "sender": "Alice", "text": "weather mars",
            "hops": 2, "path": "A4 C2",
        }
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": bot, "sample": sample}
        )
        self.assertEqual(status, 200, payload)
        result = json.loads(payload)
        self.assertTrue(result["matched"])
        self.assertEqual(result["status"], "would_reply")
        self.assertEqual(result["reply"], "Got mars from Alice hops 2 path A4 C2")
        self.assertEqual(result["captures"], ["mars"])
        self.assertEqual(result["rule_name"], "Weather")
        self.assertEqual(result["bytes"], len(result["reply"]))
        self.assertEqual(result["limit"], 160 - len("PreviewBot: "))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.mgr.state["bots"], [])
        # No match.
        sample["text"] = "status"
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": bot, "sample": sample}
        )
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(payload)["matched"])
        # A freshly added blank rule is a placeholder and does not block
        # previewing the completed rules; saving still requires filling it.
        draft_with_blank = dict(bot)
        draft_with_blank["rules"] = list(bot["rules"]) + [self.rule(regex="", reply="")]
        sample["text"] = "weather mars"
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": draft_with_blank, "sample": sample}
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(json.loads(payload)["status"], "would_reply")
        # Invalid draft returns a clear error instead of saving.
        bot["rules"][0]["reply"] = "{2}"
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": bot, "sample": sample}
        )
        self.assertEqual(status, 400)
        self.assertIn(b"capture", payload)
        # Too-long and missing values are reported without sending.
        sample["text"] = "weather mars"
        bot["rules"][0]["reply"] = "x" * 150
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": bot, "sample": sample}
        )
        self.assertEqual(status, 200)
        too_long = json.loads(payload)
        self.assertEqual(too_long["status"], "too_long")
        bot["rules"][0]["reply"] = "path {path}"
        sample["path"] = ""
        status, _ctype, payload = self.dispatch(
            "POST", "/api/test", {"bot": bot, "sample": sample}
        )
        self.assertEqual(json.loads(payload)["status"], "source_unavailable")

    # -- persistence and activity ----------------------------------------------

    def test_persisted_configuration_reloads_but_activity_and_timers_do_not(self):
        self.add_channel("#weather")
        self.make_bot(
            name="PersistBot",
            min_interval_s=12,
            rules=[self.rule(name="Keep", regex="^weather (.+)$", reply="ok {1}")],
        )
        self.send(text="weather mars")
        self.assertEqual(self.snapshot()["stats"]["replies"], 1)
        with open(self.state_path(), "r") as f:
            state_doc = json.loads(f.read())
        self.assertEqual(state_doc["bots"][0]["name"], "PersistBot")
        self.assertEqual(state_doc["bots"][0]["min_interval_s"], 12)
        self.assertNotIn("psk", json.dumps(state_doc).lower())
        self.reload_manager()
        snap = self.snapshot()
        self.assertEqual(len(snap["bots"]), 1)
        self.assertEqual(snap["bots"][0]["rules"][0]["reply"], "ok {1}")
        self.assertEqual(snap["channels"][0]["name"], "#weather")
        self.assertEqual(snap["activity"], [])
        self.assertEqual(snap["stats"], {"observed": 0, "replies": 0})
        self.assertIsNone(snap["bots"][0]["last_reply_at"])
        # Pacing state also reset: first message replies immediately.
        entry = self.send(text="weather venus")
        self.assertEqual(entry["outcomes"][0]["status"], "replied")

    def test_activity_is_bounded_clearable_and_has_live_events(self):
        self.add_channel("#weather")
        self.make_bot(name="CountBot", rules=[self.rule(regex="^hi$", reply="hello")])
        cap = self.mod.MAX_ACTIVITY
        for i in range(cap + 5):
            self.send(text="hi", sender="User%d" % i)
        snap = self.snapshot()
        self.assertEqual(len(snap["activity"]), cap)
        self.assertEqual(snap["stats"]["observed"], cap + 5)
        self.assertEqual(snap["stats"]["replies"], cap + 5)
        self.assertEqual(snap["activity"][-1]["sender"], "User%d" % (cap + 4))
        since = snap["activity"][-3]["seq"]
        status, _ctype, payload = self.dispatch("GET", "/api/activity?since=%d" % since)
        self.assertEqual(status, 200)
        listed = json.loads(payload)
        self.assertEqual(len(listed["activity"]), 2)
        status, _ctype, payload = self.dispatch("GET", "/api/events?since=0")
        self.assertEqual(status, 200)
        self.assertIn(b"event: activity", payload)
        self.assertIn(b"event: config", payload)
        status, _ctype, payload = self.dispatch("DELETE", "/api/activity")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(payload)["state"]["activity"], [])
        events = self.mgr.events_after(0, 200)
        self.assertEqual(events[-1]["type"], "activity_cleared")
        self.assertEqual(self.snapshot()["stats"]["observed"], cap + 5)

    def test_successful_reply_updates_last_reply_and_stats(self):
        self.add_channel("#weather")
        self.make_bot(name="HiBot", rules=[self.rule(regex="^hi$", reply="hello")])
        self.send(text="hi")
        snap = self.snapshot()
        self.assertEqual(snap["stats"]["replies"], 1)
        self.assertAlmostEqual(snap["bots"][0]["last_reply_at"], 1700000000)
        self.assertAlmostEqual(snap["bots"][0]["last_reply_ms"], 0)
        # The station observes messages without retaining a companion inbox.
        self.assertEqual(self.mgr.node.pending_messages(), 0)

    # -- auth ------------------------------------------------------------------

    def test_password_sessions_hash_storage_and_lockout(self):
        snap = self.snapshot()
        self.assertTrue(snap["open_access"])
        self.assertFalse(snap["password_set"])
        status, _ctype, payload = self.dispatch("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(payload)["open_access"])
        # Open access mutations are allowed.
        self.add_channel("#weather")
        # The shared password is manager-owned; apps reject local password changes.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/security", {"password": "secret-pass-1"}
        )
        self.assertEqual(status, 400, payload)
        mesh.auth.set_password("secret-pass-1")
        snap = self.mgr.snapshot()
        self.assertTrue(snap["password_set"])
        self.assertFalse(snap["open_access"])
        manager_cfg = os.path.join(self.tmp, "manager", "config.json")
        with open(manager_cfg, "r") as f:
            state_text = f.read()
        self.assertNotIn("secret-pass-1", state_text)
        self.assertIn("password_hash", state_text)
        # Protected routes and SSE require a session; static stays public.
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        self.assertEqual(self.dispatch("GET", "/api/events")[0], 401)
        self.assertEqual(self.static("/")[0], 200)
        status, _ctype, payload, headers = self.dispatch(
            "POST", "/api/session", {"password": "secret-pass-1"}
        )
        self.assertEqual(status, 200, payload)
        token = json.loads(payload)["token"]
        self.assertIn("Set-Cookie", headers)
        self.assertIn("mcmpy_session=", headers["Set-Cookie"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        cookie_headers = {"cookie": "mcmpy_session=" + token}
        self.assertEqual(self.dispatch("GET", "/api/state", headers=cookie_headers)[0], 200)
        snap = self.snapshot(headers=cookie_headers)
        self.assertTrue(snap["password_set"])
        self.assertFalse(snap["open_access"])
        self.assertNotIn("secret-pass-1", json.dumps(snap))
        status, _ctype, payload = self.dispatch("GET", "/api/session", headers=cookie_headers)
        session = json.loads(payload)
        self.assertTrue(session["authenticated"])
        self.assertTrue(session["auth_required"])
        self.assertEqual(session["expires_in_s"], 43200)
        # Failed attempts lock out after five tries.
        status, _ctype, payload = self.dispatch(
            "POST", "/api/session", {"password": "wrong"}
        )
        self.assertEqual(status, 401)
        for _ in range(4):
            self.dispatch("POST", "/api/session", {"password": "wrong"})
        status, _ctype, payload = self.dispatch(
            "POST", "/api/session", {"password": "wrong"}
        )
        self.assertEqual(status, 401)
        self.assertIn(b"Too many", payload)
        mesh.clock.adjust(31)
        status, _ctype, payload, headers = self.dispatch(
            "POST", "/api/session", {"password": "secret-pass-1"}
        )
        self.assertEqual(status, 200)
        fresh = json.loads(payload)["token"]
        self.assertTrue(fresh)
        # Sign-out clears the shared cookie in the browser.
        status, _ctype, _payload, headers = self.dispatch(
            "DELETE", "/api/session", headers={"cookie": "mcmpy_session=" + fresh}
        )
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        # Changing the shared password invalidates every prior session.
        mesh.auth.set_password("secret-pass-2")
        self.assertEqual(self.dispatch("GET", "/api/state", headers=cookie_headers)[0], 401)
        status, _ctype, payload, _headers = self.dispatch(
            "POST", "/api/session", {"password": "secret-pass-2"}
        )
        self.assertEqual(status, 200)
        new_headers = {"cookie": "mcmpy_session=" + json.loads(payload)["token"]}
        self.assertEqual(self.dispatch("GET", "/api/state", headers=new_headers)[0], 200)
        # Short passwords are rejected by the shared auth service.
        with self.assertRaises(ValueError):
            mesh.auth.set_password("short")
        # Clearing restores open access and ignores stale session tokens.
        mesh.auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)
        self.assertEqual(self.dispatch("GET", "/api/state", headers=new_headers)[0], 200)

    def test_session_expires_after_twelve_idle_hours(self):
        self.add_channel("#weather")
        mesh.auth.set_password("secret-pass-1")
        status, _ctype, payload, _headers = self.dispatch(
            "POST", "/api/session", {"password": "secret-pass-1"}
        )
        self.assertEqual(status, 200, payload)
        headers = {"cookie": "mcmpy_session=" + json.loads(payload)["token"]}
        self.assertEqual(self.dispatch("GET", "/api/state", headers=headers)[0], 200)
        mesh.clock.set_unix(1700000000 + 12 * 60 * 60 + 1)
        self.assertEqual(self.dispatch("GET", "/api/state", headers=headers)[0], 401)

    def test_http_server_end_to_end_auth_and_sse(self):
        self.add_channel("#weather")
        self.make_bot(name="HttpBot", rules=[self.rule(regex="^hi$", reply="hello")])
        mesh.auth.set_password("http-secret-1")
        status, _ctype, payload, _headers = self.dispatch(
            "POST", "/api/session", {"password": "http-secret-1"}
        )
        self.assertEqual(status, 200, payload)
        token = json.loads(payload)["token"]
        mgr = self.mgr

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
                data = await request(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertIn(b"mcmpy Bots", data)
                data = await request(b"GET /api/state HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"401 Unauthorized", data)
                authed = (
                    b"GET /api/state HTTP/1.1\r\nHost: x\r\nCookie: mcmpy_session="
                    + token.encode() + b"\r\n\r\n"
                )
                data = await request(authed)
                self.assertIn(b"200 OK", data)
                self.assertIn(b'"name": "HttpBot"', data)

                # An authenticated SSE stream opens and delivers event frames.
                mgr._emit_event("activity", {"entry": {"seq": 99}, "stats": mgr._stats()})
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(
                    b"GET /api/events?since=0 HTTP/1.1\r\nHost: x\r\nCookie: mcmpy_session="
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
                saw_activity = False
                for _ in range(40):
                    line = await asyncio.wait_for(reader.readline(), 3)
                    if line.startswith(b"event: activity"):
                        saw_activity = True
                        break
                self.assertTrue(saw_activity)
                writer.close()
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())

    # -- manager ---------------------------------------------------------------

    def test_return_to_manager_requests_boot_flag_and_resets(self):
        status, _ctype, payload = self.dispatch("POST", "/api/manager", {})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(payload)["manager"])
        self.assertTrue(self.mgr.pending_manager)
        self.mgr.reboot_now()
        self.assertEqual(self.reset_calls, [1])
        self.assertFalse(self.mgr.pending_manager)
        flag = os.path.join(self.tmp, "manager", "manager.flag")
        self.assertTrue(os.path.exists(flag))

    def test_bot_crud_lifecycle(self):
        self.add_channel("#weather")
        created = self.make_bot(name="TempBot")
        bot_id = created["id"]
        snap = created["state"]
        self.assertEqual(snap["bots"][0]["id"], bot_id)
        # Update name, rules and interval.
        updated = dict(snap["bots"][0])
        updated["name"] = "RenamedBot"
        updated["min_interval_s"] = 30
        updated["rules"] = [self.rule(name="New", regex="^new$", reply="new reply")]
        status, _ctype, payload = self.dispatch("PUT", "/api/bots/" + bot_id, updated)
        self.assertEqual(status, 200, payload)
        result = json.loads(payload)
        self.assertEqual(result["state"]["bots"][0]["name"], "RenamedBot")
        self.assertEqual(result["state"]["bots"][0]["rules"][0]["name"], "New")
        self.assertEqual(self.send(text="new")["outcomes"][0]["reply"], "new reply")
        self.assertEqual(self.sent[0]["sender_name"], "RenamedBot")
        # Duplicate name on update is rejected.
        second = self.make_bot(name="OtherBot")
        other = dict(result["state"]["bots"][0])
        other["name"] = "OtherBot"
        self.assertEqual(
            self.dispatch("PUT", "/api/bots/" + bot_id, other)[0], 400
        )
        # Delete removes active config and compiled rules.
        status, _ctype, payload = self.dispatch("DELETE", "/api/bots/" + second["id"])
        self.assertEqual(status, 200)
        self.assertEqual([b["name"] for b in json.loads(payload)["state"]["bots"]], ["RenamedBot"])
        self.assertEqual(self.dispatch("DELETE", "/api/bots/" + second["id"])[0], 404)

    # -- scheduled posts -------------------------------------------------------

    def test_schedule_validation_limits_and_persistence(self):
        self.add_channel("#weather")
        self.add_channel("#other")
        created = self.make_bot(
            name="ScheduleBot",
            channels=["#weather"],
            schedules=[
                self.schedule(id="s1", name="Hourly", text="Hi at {time} on {date} {uptime} {battery} {{ok}}"),
            ],
        )
        bot = created["state"]["bots"][0]
        self.assertEqual(bot["schedules"][0]["id"], "s1")
        self.assertEqual(bot["schedules"][0]["channel"], "#weather")
        self.assertEqual(bot["schedules"][0]["every_s"], 3600)
        self.assertGreater(bot["schedules"][0]["next_run_in_s"], 0)
        snap = self.snapshot()
        self.assertEqual(snap["schedule_tokens"][0]["token"], "time")
        self.assertEqual(snap["limits"]["max_schedules_per_bot"], 4)
        self.assertEqual(snap["limits"]["schedule_min_s"], 30)

        # Auto-assigned schedule ids and persistence across reload.
        created2 = self.make_bot(
            name="SecondBot",
            channels=["#other"],
            schedules=[self.schedule(channel="#other", text="plain")],
        )
        self.assertEqual(created2["state"]["bots"][1]["schedules"][0]["id"], "s1")
        with open(self.state_path(), "r") as f:
            doc = json.loads(f.read())
        self.assertEqual(len(doc["bots"][0]["schedules"]), 1)
        self.assertEqual(doc["bots"][0]["schedules"][0]["text"].split(" ")[0], "Hi")
        self.reload_manager()
        snap = self.snapshot()
        self.assertEqual(snap["bots"][0]["schedules"][0]["name"], "Hourly")
        self.assertEqual(snap["bots"][1]["schedules"][0]["channel"], "#other")
        self.assertEqual(snap["activity"], [])
        self.assertIsNone(snap["bots"][0]["schedules"][0]["last_sent_at"])

        bad_schedules = [
            self.schedule(channel="#missing"),
            self.schedule(channel=""),
            self.schedule(every_s=1),
            self.schedule(every_s=9999999),
            self.schedule(text=""),
            self.schedule(text="bad {token}"),
            self.schedule(text="unclosed {time"),
            self.schedule(text="unmatched }"),
            self.schedule(text="x" * 401),
            self.schedule(id="bad id"),
        ]
        for sched in bad_schedules:
            doc = {
                "name": "BadScheduleBot",
                "channels": ["#weather"],
                "rules": [self.rule()],
                "schedules": [sched],
            }
            self.assertEqual(self.dispatch("POST", "/api/bots", doc)[0], 400, sched)
        # Per-bot and duplicate schedule id limits.
        doc = {
            "name": "TooMany",
            "channels": ["#weather"],
            "rules": [self.rule()],
            "schedules": [self.schedule() for _ in range(5)],
        }
        self.assertEqual(self.dispatch("POST", "/api/bots", doc)[0], 400)
        doc["schedules"] = [self.schedule(id="dup"), self.schedule(id="dup")]
        self.assertEqual(self.dispatch("POST", "/api/bots", doc)[0], 400)
        # Schedule channel must be one of the bot's channels.
        doc["name"] = "Mismatch"
        doc["schedules"] = [self.schedule(channel="#other")]
        self.assertEqual(self.dispatch("POST", "/api/bots", doc)[0], 400)

    def test_schedule_tick_renders_tokens_and_records_activity(self):
        self.add_channel("#weather")
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        self.make_bot(
            name="WxBot",
            schedules=[
                self.schedule(
                    id="s1", every_s=60,
                    text="now {time} date {date} up {uptime} bat {battery} {{ok}}",
                )
            ],
        )
        with mock.patch.object(self.mod.battery, "voltage_mv", return_value=4100):
            self.mgr.tick_schedules(now_ms=59000, now_s=1800000059)
            self.assertEqual(self.sent, [])
            self.mgr.tick_schedules(now_ms=60000, now_s=1800000060)
            self.assertEqual(len(self.sent), 1)
            # Missed intervals are skipped, not caught up in a burst.
            self.mgr.tick_schedules(now_ms=120000, now_s=1800000120)
            self.assertEqual(len(self.sent), 2)
            self.mgr.tick_schedules(now_ms=120001, now_s=1800000121)
            self.assertEqual(len(self.sent), 2)
            # Next due time advanced to 120000 + 60000, not 60000 + 300000.
            self.mgr.tick_schedules(now_ms=180000, now_s=1800000180)
            self.assertEqual(len(self.sent), 3)
        self.assertEqual(len(self.sent), 3)
        sent = self.sent[0]
        self.assertEqual(sent["channel"], "#weather")
        self.assertEqual(sent["sender_name"], "WxBot")
        self.assertIn("now 08:00 UTC date 2027-01-15", sent["text"])
        self.assertIn("up 0s bat 4.10V {ok}", sent["text"])
        self.assertLessEqual(len(sent["wire"].encode()), 160)
        snap = self.snapshot()
        schedule = snap["bots"][0]["schedules"][0]
        self.assertEqual(schedule["last_sent_at"], 1800000180)
        self.assertGreater(schedule["next_run_in_s"], 0)
        activity = snap["activity"][-1]
        self.assertEqual(activity["route"], "schedule")
        self.assertEqual(activity["sender"], "WxBot")
        self.assertEqual(activity["outcomes"][0]["status"], "scheduled")
        self.assertEqual(activity["outcomes"][0]["schedule_id"], "s1")
        self.assertEqual(activity["outcomes"][0]["bytes"], len(sent["text"].encode()))
        self.assertEqual(snap["stats"], {"observed": 0, "replies": 0})


    def test_schedule_pause_disable_failures_and_send_now(self):
        self.add_channel("#weather")
        clock.set_unix(1800000000)
        clock._set_now_ms(0)
        created = self.make_bot(
            name="RelayBot",
            schedules=[
                self.schedule(id="s1", every_s=30, text="tick {time}"),
                self.schedule(id="s2", every_s=30, text="x" * 200),
            ],
        )
        bot_id = created["id"]
        self.mgr.tick_schedules(now_ms=30000, now_s=1800000030)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["sender_name"], "RelayBot")
        self.assertEqual(self.mgr.activity[-1]["outcomes"][0]["status"], "too_long")
        self.assertIn("limit is", self.mgr.activity[-1]["outcomes"][0]["error"])

        # Pause advances timers without sending.
        self.mgr.set_pause({"paused": True})
        self.mgr.tick_schedules(now_ms=60000, now_s=1800000060)
        self.assertEqual(len(self.sent), 1)
        self.mgr.set_pause({"paused": False})
        self.mgr.tick_schedules(now_ms=89999, now_s=1800000070)
        self.assertEqual(len(self.sent), 1)
        self.mgr.tick_schedules(now_ms=90000, now_s=1800000080)
        self.assertEqual(len(self.sent), 2)

        # Disabled schedule and disabled bot are skipped.
        snap = self.snapshot()
        updated = dict(snap["bots"][0])
        updated["schedules"] = [dict(item) for item in snap["bots"][0]["schedules"]]
        updated["schedules"][0]["enabled"] = False
        updated["schedules"][1]["enabled"] = False
        status, _ctype, payload = self.dispatch("PUT", "/api/bots/" + bot_id, updated)
        self.assertEqual(status, 200, payload)
        self.mgr.tick_schedules(now_ms=120000, now_s=1800000100)
        self.assertEqual(len(self.sent), 2)
        updated["schedules"][0]["enabled"] = True
        updated["enabled"] = False
        status, _ctype, payload = self.dispatch("PUT", "/api/bots/" + bot_id, updated)
        self.assertEqual(status, 200, payload)
        self.mgr.tick_schedules(now_ms=150000, now_s=1800000110)
        self.assertEqual(len(self.sent), 2)

        # Explicit send now works on the saved bot regardless of pause.
        self.mgr.set_pause({"paused": True})
        status, _ctype, payload = self.dispatch(
            "POST", "/api/bots/" + bot_id + "/schedules/s1/send", {}
        )
        self.assertEqual(status, 200, payload)
        result = json.loads(payload)
        self.assertEqual(result["outcome"]["status"], "scheduled")
        self.assertEqual(result["outcome"]["reply"], "tick 08:00 UTC")
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.dispatch("POST", "/api/bots/" + bot_id + "/schedules/missing/send", {})[0], 404)

        # Missing battery or an unsynced clock skip the post and record why.
        self.mgr.set_pause({"paused": False})
        clock._set_now_ms(0)
        clock.set_unix(0)
        status, _ctype, payload = self.dispatch(
            "POST", "/api/bots/" + bot_id + "/schedules/s1/send", {}
        )
        self.assertEqual(status, 200, payload)
        result = json.loads(payload)
        self.assertEqual(result["outcome"]["status"], "missing_value")
        self.assertIn("clock", result["outcome"]["error"])
        self.assertEqual(len(self.sent), 3)
        clock.set_unix(1800000000)
        with mock.patch.object(self.mod.battery, "voltage_mv", return_value=None):
            updated = dict(self.snapshot()["bots"][0])
            updated["enabled"] = True
            updated["schedules"] = [dict(item) for item in self.snapshot()["bots"][0]["schedules"]]
            updated["schedules"][0]["text"] = "battery {battery}"
            updated["schedules"][1]["text"] = "x" * 200
            status, _ctype, payload = self.dispatch("PUT", "/api/bots/" + bot_id, updated)
            self.assertEqual(status, 200, payload)
            status, _ctype, payload = self.dispatch(
                "POST", "/api/bots/" + bot_id + "/schedules/s1/send", {}
            )
        self.assertEqual(status, 200, payload)
        result = json.loads(payload)
        self.assertEqual(result["outcome"]["status"], "missing_value")
        self.assertIn("battery", result["outcome"]["error"])
        self.assertEqual(len(self.sent), 3)


if __name__ == "__main__":
    unittest.main()