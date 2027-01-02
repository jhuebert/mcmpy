import asyncio
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))
sys.path.insert(0, os.path.join(ROOT, "apps"))

import mcmpy as mesh  # noqa: E402
from mcmpy import _apps, _config as config_mod, auth, clock, http  # noqa: E402
from mcmpy.messaging import Message  # noqa: E402
from aichat import ai as aichat_ai  # noqa: E402
from aichat import main as aichat_main  # noqa: E402
from aichat import memory as aichat_memory  # noqa: E402

AICHAT_DIR = os.path.join(ROOT, "apps", "aichat")
HASHTAG = "#chat"


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


class AIChatAppTests(unittest.TestCase):
    def setUp(self):
        mesh.reset()
        mesh.clock.set_unix(1700000000)
        mesh.clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-aichat-")
        config_mod._CONFIG_ROOT = self.tmp
        self.reset_calls = []
        self.mgr = self.new_manager()
        self.sent = []
        self.install_sender(self.mgr)

    def tearDown(self):
        try:
            auth.set_password("")
        except Exception:
            pass
        mesh.reset()
        mesh.clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state_path(self):
        return os.path.join(self.tmp, "config", "apps", "aichat", "state.json")

    def memory_path(self):
        return os.path.join(self.tmp, "config", "apps", "aichat", "memory.json")

    def new_manager(self):
        return aichat_main.make_aichat(
            state_path=self.state_path(),
            memory_path=self.memory_path(),
            reset_fn=lambda: self.reset_calls.append(1),
            asset_dir=AICHAT_DIR,
            port=8600,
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
            content = bytes(plaintext[5:]).decode("utf-8")
            prefix, body = content.split(": ", 1)
            sent.append({
                "channel": channel_info[1],
                "wire": content,
                "wire_bytes": len(content.encode("utf-8")),
                "sender_name": prefix,
                "text": body,
                "payload_type": payload_type,
                "delay_ms": delay_ms,
            })
            return OkResult(success)

        mgr.node.runtime.messaging._send_channel_payload = fake_payload

    def dispatch(self, method, path, doc=None, headers=None):
        body = b"" if doc is None else json.dumps(doc).encode()
        return self.mgr.dispatch(method, path, body, headers or {})

    def json_call(self, method, path, doc=None, headers=None, expect=200):
        result = self.dispatch(method, path, doc, headers)
        self.assertEqual(result[0], expect, result[2])
        return json.loads(result[2])

    def snapshot(self, headers=None):
        result = self.dispatch("GET", "/api/state", headers=headers)
        self.assertEqual(result[0], 200, result[2])
        return json.loads(result[2])

    def static(self, path, headers=None):
        result = self.mgr.dispatch("GET", path, b"", headers or {})
        status, ctype, payload = result[0], result[1], result[2]
        resp_headers = result[3] if len(result) > 3 else {}
        if isinstance(payload, http.FileBody):
            payload = payload.read()
        if resp_headers.get("Content-Encoding") == "gzip" and payload:
            payload = gzip.decompress(payload)
        return status, ctype, payload, resp_headers

    def configure_chat(self, name="Meshy", channel=HASHTAG, url="http://127.0.0.1:9999/v1", model="test-model"):
        data = {
            "name": name,
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag" if channel.startswith("#") else "private", "name": channel},
        }
        if not channel.startswith("#"):
            data["channel"]["psk_hex"] = "11" * 16
        self.json_call("PUT", "/api/bot", data)
        if url or model:
            self.json_call("PUT", "/api/model", {"url": url, "model": model})

    def message(self, channel=HASHTAG, sender="Alice", text="hello Meshy", kind="channel"):
        return Message(
            kind=kind,
            channel_name=channel,
            sender=sender,
            raw_text="%s: %s" % (sender, text),
            text=text,
            snr=7.0,
            rssi=-90,
            path=b"\x01\x02",
            path_hash_size=1,
            is_flood=True,
            runtime=self.mgr.node.runtime,
        )

    def advance(self, seconds):
        clock._set_now_ms((clock._now_ms_override or 0) + int(seconds * 1000))

    # -- assets, manifest and shared UI ----------------------------------------

    def test_assets_manifest_and_shared_web_foundation(self):
        status, ctype, body, headers = self.static("/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html")
        self.assertIn(b"mcmpy AI Chat", body)
        self.assertIn(b"/mcmpy-ui.css", body)
        self.assertIn(b"/mcmpy-ui.js", body)
        self.assertIn(b'id="mcTopbar"', body)
        self.assertIn(b'id="mcNav"', body)
        self.assertIn(b'id="saveBarMount"', body)
        self.assertEqual(headers["Cache-Control"], "public, no-cache")
        self.assertIn("ETag", headers)
        self.assertEqual(self.static("/", {"if-none-match": headers["ETag"]})[0], 304)
        self.assertEqual(self.static("/style.css")[0], 200)
        self.assertEqual(self.static("/app.js")[0], 200)
        self.assertEqual(self.static("/favicon.svg")[1], "image/svg+xml")
        shared = self.static("/mcmpy-ui.js")
        self.assertEqual(shared[0], 200)
        shared_body = gzip.decompress(shared[2]) if shared[2][:2] == b"\x1f\x8b" else shared[2]
        self.assertIn(b"credentials: \"same-origin\"", shared_body)
        self.assertIn(b"/api/session", shared_body)
        app_js = self.static("/app.js")[2]
        for marker in (
            b"McmpyUI.authFlow(", b"McmpyUI.topbar(", b"McmpyUI.nav(",
            b"McmpyUI.unsaved(", b"McmpyUI.saveBar(", b"McmpyUI.confirm(",
            b"/api/bot", b"/api/model", b"/api/behavior", b"/api/pause",
            b"/api/forget", b"/api/model/test", b"behaviorReplyDelay",
            b"channelRegion", b"stationPathHash", b"Contact auto-add",
        ):
            self.assertIn(marker, app_js)
        for forbidden in (
            b"sessionStorage", b"confirmDialog(", b"id=\"loginForm\"",
            b"id=\"boot\"", b"data-mc-theme-choice",
        ):
            self.assertNotIn(forbidden, app_js)
        for path in ("/", "/style.css", "/app.js"):
            text = self.static(path)[2]
            self.assertNotIn(b"http:" + b"//", text)
            self.assertNotIn(b"https:" + b"//", text)
            self.assertNotIn(b"@font-face", text)
            self.assertNotIn(b"cdn", text.lower())
        manifest = _apps.validate_manifest(_apps.load_manifest(AICHAT_DIR), "aichat")
        self.assertEqual(manifest["id"], "aichat")
        self.assertEqual(manifest["name"], "AI Chat")
        self.assertEqual(manifest["port"], 8600)
        self.assertEqual(manifest["network"], "required")
        self.assertEqual(manifest["entry"], "main")
        listed = set(item["path"] for item in manifest["files"])
        for name in ("__init__.py", "main.py", "ai.py", "memory.py", "index.html", "style.css", "app.js", "favicon.svg"):
            self.assertIn(name, listed)
        self.assertNotIn("README.md", listed)

    def test_shared_auth_and_private_routes(self):
        snapshot = self.snapshot()
        self.assertTrue(snapshot["manager_managed_auth"])
        self.assertFalse(snapshot["webui_auth"])
        # Open access state reports webui_auth False.
        auth.set_password("aichat-pass-123")
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 401)
        login = self.json_call("POST", "/api/session", {"password": "aichat-pass-123"})
        self.assertIn("token", login)
        token = login["token"]
        result = self.dispatch("POST", "/api/session", {"password": "wrong"})
        self.assertEqual(result[0], 401)
        cookie = {"Cookie": "mcmpy_session=" + token}
        self.assertEqual(self.dispatch("GET", "/api/state", headers=cookie)[0], 200)
        self.assertEqual(self.dispatch("POST", "/api/security", {"password": "x"}, headers=cookie)[0], 400)
        self.assertEqual(self.dispatch("POST", "/api/reboot", headers=cookie)[0], 200)
        auth.clear_password()
        self.assertEqual(self.dispatch("GET", "/api/state")[0], 200)

    # -- configuration ---------------------------------------------------------

    def test_defaults_and_bot_channel_validation(self):
        snapshot = self.snapshot()
        self.assertEqual(snapshot["app"]["id"], "aichat")
        self.assertEqual(snapshot["app"]["name"], "AI Chat")
        self.assertEqual(snapshot["app"]["port"], 8600)
        self.assertEqual(snapshot["station"]["name"], "AI Chat Station")
        self.assertTrue(snapshot["station"]["headless"])
        self.assertFalse(snapshot["station"]["advertises"])
        self.assertEqual(snapshot["station"]["path_hash_mode"], 1)
        self.assertEqual(snapshot["station"]["region"], "")
        self.assertEqual(snapshot["channel"]["region"], "")
        self.assertEqual(self.mgr.node.manual_add_contacts(), 1)
        self.assertEqual(self.mgr.node.autoadd_config(), 0)
        self.assertEqual(self.mgr.node.path_hash_mode(), 1)
        self.assertFalse(self.mgr.node.repeat())
        self.assertFalse(self.mgr.node.multi_acks())
        self.assertTrue(self.mgr.node.runtime.suppress_requests)
        self.assertEqual(snapshot["bot"]["name"], "Meshy")
        self.assertEqual(snapshot["bot"]["personality"], aichat_main.DEFAULT_PERSONALITY)
        self.assertFalse(snapshot["channel_configured"])
        self.assertFalse(snapshot["model_configured"])
        self.assertFalse(snapshot["paused"])
        self.assertEqual(snapshot["behavior"]["min_reply_delay_s"], 10)
        self.assertEqual(snapshot["behavior"]["min_send_gap_s"], 20)
        self.assertEqual(snapshot["behavior"]["max_messages_per_hour"], 30)
        self.assertEqual(snapshot["behavior"]["wake_min_minutes"], 1)
        self.assertEqual(snapshot["behavior"]["wake_max_minutes"], 1440)
        self.assertEqual(snapshot["behavior"]["retry_delay_s"], 30)
        self.assertEqual(snapshot["limits"]["max_reply_bytes"], 139)
        self.assertEqual(snapshot["limits"]["effective_reply_bytes"], 139)
        self.assertEqual(snapshot["limits"]["memory_chars"], 1500)
        self.assertEqual(snapshot["limits"]["context_chars"], 5000)
        self.assertEqual(snapshot["limits"]["debounce_s"], 2)
        self.assertEqual(snapshot["limits"]["presets"]["openrouter_url"], "https://openrouter.ai/api/v1")
        self.assertEqual(snapshot["limits"]["presets"]["local_url"], "http://192.168.1.10:8080/v1")

        # Hashtag channel attaches and replaces any extra node channels.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG},
        })
        self.assertEqual([str(c.name) for c in self.mgr.node.channels()], [HASHTAG])
        self.mgr.node.add_channel("#extra")
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy2",
            "personality": "Playful and kind.",
            "channel": {"kind": "hashtag", "name": "#other"},
        })
        self.assertEqual([str(c.name) for c in self.mgr.node.channels()], ["#other"])
        self.assertNotIn("Public", [str(c.name) for c in self.mgr.node.channels()])

        # Private keys are validated, write-only and preserved on blank keep.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "private", "name": "secret-room", "psk_hex": "aa" * 16},
        })
        snapshot = self.snapshot()
        self.assertEqual(snapshot["channel"]["name"], "secret-room")
        self.assertEqual(snapshot["channel"]["kind"], "private")
        self.assertTrue(snapshot["channel"]["key_set"])
        self.assertNotIn("aa" * 16, json.dumps(snapshot))
        self.assertEqual([str(c.name) for c in self.mgr.node.channels()], ["secret-room"])
        # Blank preserves the key for the same private channel.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "private", "name": "secret-room"},
        })
        self.assertEqual(self.snapshot()["channel"]["key_set"], True)
        # New private name requires a key.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "private", "name": "other-room"},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "private", "name": "other-room", "psk_hex": "1234"},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": "no-hash"},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "private", "name": "#bad"},
        }, expect=400)
        # Switching to hashtag clears the private key.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG},
        })
        snapshot = self.snapshot()
        self.assertFalse(snapshot["channel"]["key_set"])
        with open(self.state_path()) as f:
            self.assertNotIn("aa" * 16, f.read())
        # Name and personality validation.
        self.json_call("PUT", "/api/bot", {
            "name": "Bad:Name",
            "personality": "x",
            "channel": {"kind": "hashtag", "name": HASHTAG},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "x" * 32,
            "personality": "x",
            "channel": {"kind": "hashtag", "name": HASHTAG},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": "x" * (aichat_main.MAX_PERSONALITY_CHARS + 1),
            "channel": {"kind": "hashtag", "name": HASHTAG},
        }, expect=400)
        long_name = "M" * 31
        self.json_call("PUT", "/api/bot", {
            "name": long_name,
            "personality": "Friendly.",
            "channel": {"kind": "hashtag", "name": HASHTAG},
        })
        snapshot = self.snapshot()
        self.assertEqual(snapshot["limits"]["effective_reply_bytes"], 160 - len((long_name + ": ").encode("utf-8")))
        # Clearing channel is supported and leaves the station with no channels.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": ""},
        })
        self.assertEqual([str(c.name) for c in self.mgr.node.channels()], [])
        self.assertFalse(self.snapshot()["channel_configured"])

    def test_headless_station_path_hash_and_region(self):
        self.configure_chat()
        # Default 2-byte hops and no region. Public region names are canonicalized.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": "bayarea"},
            "path_hash_mode": 2,
        })
        snapshot = self.snapshot()
        self.assertEqual(snapshot["station"]["path_hash_mode"], 2)
        self.assertEqual(snapshot["station"]["region"], "#bayarea")
        self.assertEqual(snapshot["channel"]["region"], "#bayarea")
        self.assertEqual(self.mgr.node.path_hash_mode(), 2)
        self.assertEqual(self.mgr.node.runtime.default_scope_name, "#bayarea")
        self.assertEqual(self.mgr.node.runtime.default_scope_key,
                         aichat_main.mesh.region_key("#bayarea"))
        self.assertIsNotNone(self.mgr.node.channel(HASHTAG))
        self.assertIsNotNone(self.mgr.node.channel("#bayarea"))
        # Changing region removes the previous region and updates the default scope.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": "#ridge"},
            "path_hash_mode": 1,
        })
        self.assertEqual(self.mgr.node.runtime.default_scope_name, "#ridge")
        self.assertEqual(self.mgr.node.regions_list, [("#ridge", aichat_main.mesh.region_key("#ridge"))])
        self.assertIsNone(self.mgr.node.channel("#bayarea"))
        self.assertEqual(self.mgr.node.path_hash_mode(), 1)
        # Clearing region clears the default scope and removes the region channel.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": ""},
        })
        self.assertEqual(self.snapshot()["station"]["region"], "")
        self.assertEqual(self.mgr.node.regions_list, [])
        self.assertEqual(self.mgr.node.runtime.default_scope_name, "")
        self.assertIsNone(self.mgr.node.channel("#ridge"))
        self.assertIsNotNone(self.mgr.node.channel(HASHTAG))
        # Invalid regions and path hash modes are rejected.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": "$private"},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": "*"},
        }, expect=400)
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "path_hash_mode": 3,
        }, expect=400)
        # State reload keeps path hash mode and region.
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG, "region": "#ridge"},
            "path_hash_mode": 2,
        })
        self.reload_manager()
        snapshot = self.snapshot()
        self.assertEqual(snapshot["station"]["path_hash_mode"], 2)
        self.assertEqual(snapshot["station"]["region"], "#ridge")
        self.assertEqual(self.mgr.node.path_hash_mode(), 2)
        self.assertEqual(self.mgr.node.runtime.default_scope_name, "#ridge")

    def test_model_write_only_and_behavior_validation(self):
        self.json_call("PUT", "/api/model", {
            "url": "https://openrouter.ai/api/v1",
            "model": "openai/test-model",
            "api_key": "sk-secret-one",
            "temperature": 0.4,
            "max_tokens": 256,
            "timeout_s": 20,
            "verify_tls": False,
        })
        snapshot = self.snapshot()
        self.assertTrue(snapshot["model"]["api_key_set"])
        self.assertEqual(snapshot["model"]["model"], "openai/test-model")
        self.assertFalse(snapshot["model"]["verify_tls"])
        text = json.dumps(snapshot)
        self.assertNotIn("sk-secret-one", text)
        with open(self.state_path()) as f:
            self.assertIn("sk-secret-one", f.read())
        # Blank key keeps saved key; clear removes it.
        self.json_call("PUT", "/api/model", {"api_key": "", "temperature": 0.5})
        self.assertTrue(self.snapshot()["model"]["api_key_set"])
        self.assertEqual(self.snapshot()["model"]["temperature"], 0.5)
        self.json_call("PUT", "/api/model", {"clear_api_key": True})
        self.assertFalse(self.snapshot()["model"]["api_key_set"])
        with open(self.state_path()) as f:
            self.assertNotIn("sk-secret-one", f.read())
        # Validation errors.
        self.json_call("PUT", "/api/model", {"url": "ftp://example"}, expect=400)
        self.json_call("PUT", "/api/model", {"url": "https://example/v1", "temperature": 3}, expect=400)
        self.json_call("PUT", "/api/model", {"url": "https://example/v1", "max_tokens": 1}, expect=400)
        self.json_call("PUT", "/api/model", {"url": "https://example/v1", "timeout_s": 999}, expect=400)
        self.json_call("PUT", "/api/model", {"url": "https://example/v1", "verify_tls": "yes"}, expect=400)
        # Behavior ranges and wake ordering.
        self.json_call("PUT", "/api/behavior", {
            "min_reply_delay_s": 5,
            "min_send_gap_s": 0,
            "max_messages_per_hour": 2,
            "wake_min_minutes": 5,
            "wake_max_minutes": 60,
            "retry_delay_s": 0,
        })
        snapshot = self.snapshot()
        self.assertEqual(snapshot["behavior"]["min_reply_delay_s"], 5)
        self.assertEqual(snapshot["behavior"]["min_send_gap_s"], 0)
        self.assertEqual(snapshot["behavior"]["max_messages_per_hour"], 2)
        self.assertEqual(snapshot["behavior"]["wake_min_minutes"], 5)
        self.assertEqual(snapshot["behavior"]["wake_max_minutes"], 60)
        self.assertEqual(snapshot["behavior"]["retry_delay_s"], 0)
        self.json_call("PUT", "/api/behavior", {"wake_min_minutes": 61, "wake_max_minutes": 60}, expect=400)
        self.json_call("PUT", "/api/behavior", {"max_messages_per_hour": 0}, expect=400)
        self.json_call("PUT", "/api/behavior", {"min_send_gap_s": -1}, expect=400)
        self.json_call("PUT", "/api/behavior", {"min_reply_delay_s": -1}, expect=400)
        self.json_call("PUT", "/api/behavior", {"min_reply_delay_s": 3601}, expect=400)

    def test_message_filtering_memory_reload_pause_and_forget(self):
        self.configure_chat()
        # Direct messages, other channels and own/spoofed sender names are ignored.
        self.assertIsNone(self.mgr.handle_message(self.message(kind="contact", text="dm")))
        self.assertIsNone(self.mgr.handle_message(self.message(channel="#other", text="other")))
        self.assertIsNone(self.mgr.handle_message(self.message(sender="Meshy", text="spoof")))
        self.assertIsNone(self.mgr.handle_message(self.message(sender="AI Chat Station", text="station")))
        self.assertEqual(self.mgr.memory.snapshot()["transcript_entries"], 0)
        entry = self.mgr.handle_message(self.message(sender="Alice", text="hello Meshy"))
        self.assertIsNotNone(entry)
        self.assertEqual(self.mgr.memory.snapshot()["transcript_entries"], 1)
        self.assertEqual(self.mgr.memory.snapshot()["notes"], "")
        self.assertEqual(self.mgr.snapshot()["status"]["pending_messages"], 1)
        self.assertEqual(self.mgr.snapshot()["status"]["stats"]["messages_seen"], 1)
        self.assertTrue(os.path.exists(self.memory_path()))

        # Reload retains transcript entries but labels them from an earlier boot.
        self.reload_manager()
        self.assertEqual(self.mgr.memory.snapshot()["transcript_entries"], 1)
        old = self.mgr.memory.entries[0]
        self.assertEqual(old["sender"], "Alice")
        self.assertEqual(old["text"], "hello Meshy")
        self.assertIsNone(self.mgr.memory.age_seconds(old, 100))

        # Pause persists, ignores new traffic without recording, and clears wake.
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([{
            "name": "set_wakeup",
            "arguments": {"minutes": 5, "reason": "check in"},
        }])
        self.assertIsNotNone(self.mgr.snapshot()["status"]["pending_wake"])
        result = self.json_call("POST", "/api/pause", {"paused": True})
        self.assertTrue(result["state"]["paused"])
        self.assertIsNone(self.mgr.snapshot()["status"]["pending_wake"])
        self.reload_manager()
        self.assertTrue(self.snapshot()["paused"])
        self.assertIsNone(self.mgr.handle_message(self.message(sender="Bob", text="paused message")))
        self.assertEqual(self.mgr.memory.snapshot()["transcript_entries"], 1)
        self.json_call("POST", "/api/pause", {"paused": False})
        self.assertFalse(self.snapshot()["paused"])

        # Memory notes persist and channel changes keep transcript and notes
        # while clearing pending messages and wake-ups.
        self.mgr.memory.set_notes("Alice likes short jokes.")
        self.assertEqual(self.snapshot()["status"]["memory"]["notes"], "Alice likes short jokes.")
        self.reload_manager()
        self.assertEqual(self.mgr.memory.notes, "Alice likes short jokes.")
        before = self.mgr.memory.snapshot()["transcript_entries"]
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 5}}])
        self.json_call("PUT", "/api/bot", {
            "name": "Meshy",
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": "#moved"},
        })
        snapshot = self.snapshot()
        self.assertEqual(snapshot["channel"]["name"], "#moved")
        self.assertEqual(snapshot["status"]["memory"]["transcript_entries"], before)
        self.assertEqual(snapshot["status"]["memory"]["notes"], "Alice likes short jokes.")
        self.assertIsNone(snapshot["status"]["pending_wake"])
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 5}}])
        result = self.json_call("POST", "/api/forget", {})
        self.assertEqual(result["state"]["status"]["memory"]["notes"], "")
        self.assertEqual(result["state"]["status"]["memory"]["transcript_entries"], 0)
        self.assertIsNone(result["state"]["status"]["pending_wake"])
        self.assertEqual(self.snapshot()["bot"]["name"], "Meshy")
        self.assertEqual(self.snapshot()["channel"]["name"], "#moved")

    def test_transcript_and_notes_budgets(self):
        self.configure_chat()
        for i in range(140):
            entry = self.mgr.memory.append("Sender%02d" % (i % 20), ("message %03d " % i) + "x" * 120, False, i)
            self.assertIsNotNone(entry)
        meta = self.mgr.memory.snapshot()
        self.assertLessEqual(meta["transcript_entries"], 100)
        self.assertLessEqual(meta["transcript_bytes"], 32768)
        self.assertLessEqual(os.path.getsize(self.memory_path()), 32768)
        # Newest entries are kept.
        self.assertIn("message 139", self.mgr.memory.entries[-1]["text"])
        # Model memory updates are capped at 1500 characters and reject non-strings.
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([{"name": "update_memory", "arguments": {"notes": "n" * 2000}}])
        self.assertEqual(len(self.mgr.memory.notes), 1500)
        self.mgr._apply_tool_calls([{"name": "update_memory", "arguments": {"notes": 5}}])
        self.assertEqual(len(self.mgr.memory.notes), 1500)
        self.mgr._apply_tool_calls([{"name": "update_memory", "arguments": {"notes": ""}}])
        self.assertEqual(self.mgr.memory.notes, "")
        # Bad loaded config falls back to defaults and records errors.
        with open(self.state_path(), "w") as f:
            f.write(json.dumps({
                "bot": {"name": "Bad:Name", "personality": 4},
                "channel": {"name": "#ok", "kind": "weird", "psk": "zz"},
                "model": {"url": "ftp://bad", "temperature": 9},
                "behavior": {"wake_min_minutes": 100, "wake_max_minutes": 50},
            }))
        self.reload_manager()
        self.assertEqual(self.mgr.state["bot"]["name"], "Meshy")
        self.assertTrue(self.mgr.config_errors)
        self.assertEqual(self.mgr.state["channel"]["name"], "#ok")

    def test_send_tools_guardrails_memory_and_wake(self):
        self.configure_chat()
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        # First send_message wins; extra send_message calls and unknown tools are ignored.
        calls = [
            {"name": "send_message", "arguments": {"text": "Hello channel!"}},
            {"name": "send_message", "arguments": {"text": "Second ignored"}},
            {"name": "unknown_tool", "arguments": {}},
            {"name": "set_wakeup", "arguments": {"minutes": 30, "reason": "check garden"}},
            {"name": "update_memory", "arguments": {"notes": "Alice likes beans."}},
        ]
        self.mgr._apply_tool_calls(calls)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["channel"], HASHTAG)
        self.assertEqual(self.sent[0]["sender_name"], "Meshy")
        self.assertEqual(self.sent[0]["wire"], "Meshy: Hello channel!")
        self.assertEqual(self.sent[0]["wire_bytes"], len("Meshy: Hello channel!".encode("utf-8")))
        self.assertEqual(self.mgr.memory.notes, "Alice likes beans.")
        wake = self.mgr.snapshot()["status"]["pending_wake"]
        self.assertEqual(wake["due_in_s"], 1800)
        self.assertEqual(wake["reason"], "check garden")
        self.assertIn("unknown tool: unknown_tool", self.mgr._last_request["tool_errors"])
        # Cancel wake with minutes 0.
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 0}}])
        self.assertIsNone(self.mgr.snapshot()["status"]["pending_wake"])
        # Wake limits clamp rather than fail.
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 0.2, "reason": "low"}}])
        self.assertEqual(self.mgr.snapshot()["status"]["pending_wake"]["due_in_s"], 60)
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 99999, "reason": "high"}}])
        self.assertEqual(self.mgr.snapshot()["status"]["pending_wake"]["due_in_s"], 1440 * 60)
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 0}}])

        # Minimum send gap skips a too-early response, then allows after the gap.
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "Too soon"}}])
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.mgr.snapshot()["status"]["stats"]["rate_limited"], 1)
        self.advance(21)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "After gap"}}])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[1]["text"], "After gap")

        # Hourly cap with minimum gap disabled.
        self.json_call("PUT", "/api/behavior", {
            "min_send_gap_s": 0,
            "max_messages_per_hour": 2,
        })
        # Existing two sends count in the rolling hour, so a third is skipped.
        self.advance(5)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "Capped"}}])
        self.assertEqual(len(self.sent), 2)
        self.advance(3601)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "Allowed again"}}])
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.mgr.snapshot()["status"]["stats"]["replies_sent"], 3)

    def test_send_text_fitting_and_utf8(self):
        self.configure_chat()
        self.json_call("PUT", "/api/behavior", {"min_send_gap_s": 0, "max_messages_per_hour": 60})
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        long_text = ("word " * 80).strip()
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": long_text}}])
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0]["text"]
        self.assertLess(len(body.encode("utf-8")), 140)
        self.assertLessEqual(self.sent[0]["wire_bytes"], 160)
        self.assertRegex(body, r"^word( word)*$")
        # UTF-8 multibyte characters are not cut mid-character.
        self.advance(1)
        utf8_text = "café " + "😀" * 80
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": utf8_text}}])
        self.assertEqual(len(self.sent), 2)
        body = self.sent[1]["text"]
        raw = body.encode("utf-8")
        self.assertLessEqual(len(raw), 138)
        self.assertEqual(raw.decode("utf-8"), body)
        self.assertTrue(body.startswith("café"))
        # Longer bot name shrinks the body limit to fit the wire message.
        long_name = "Meshy" + "X" * 26
        self.json_call("PUT", "/api/bot", {
            "name": long_name,
            "personality": aichat_main.DEFAULT_PERSONALITY,
            "channel": {"kind": "hashtag", "name": HASHTAG},
        })
        limit = ai_limit = aichat_ai.reply_byte_limit(long_name)
        self.assertEqual(ai_limit, 160 - len((long_name + ": ").encode("utf-8")))
        self.advance(1)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "z" * 300}}])
        self.assertEqual(len(self.sent), 3)
        self.assertLessEqual(len(self.sent[2]["text"].encode("utf-8")), limit)
        self.assertLessEqual(self.sent[2]["wire_bytes"], 160)
        self.assertEqual(self.sent[2]["sender_name"], long_name)
        # Newlines and control characters become plain single-line text.
        self.advance(1)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "line one\nline two\tmore"}}])
        self.assertEqual(self.sent[3]["text"], "line one line two more")
        # Replies automatically tag batch senders with @[Sender] and respect
        # the byte limit. Model-supplied mentions are not duplicated.
        self.mgr._request_messages = [{"sender": "Alice"}, {"sender": "Bob"}]
        self.advance(1)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "Hello both"}}])
        self.assertEqual(self.sent[4]["text"], "@[Alice] @[Bob] Hello both")
        self.assertLessEqual(self.sent[4]["wire_bytes"], 160)
        self.advance(1)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "Hi @[Alice]!"}}])
        self.assertEqual(self.sent[5]["text"], "Hi @[Alice]!")
        self.advance(1)
        self.mgr._apply_tool_calls([{"name": "send_message", "arguments": {"text": "w " * 100}}])
        self.assertTrue(self.sent[6]["text"].startswith("@[Alice] @[Bob] "))
        self.assertLessEqual(self.sent[6]["wire_bytes"], 160)
        self.mgr._request_messages = []


class FakeModelServer:
    def __init__(self):
        self.server = None
        self.port = 0
        self.requests = []
        self.responder = None

    async def start(self):
        async def handle(reader, writer):
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                raw += chunk
            head, _, rest = raw.partition(b"\r\n\r\n")
            lines = head.decode("utf-8").split("\r\n")
            method, path, _version = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    headers[key.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0") or "0")
            while len(rest) < length:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                rest += chunk
            body = rest[:length]
            request = {
                "method": method,
                "path": path,
                "headers": headers,
                "body": body,
            }
            try:
                request["json"] = json.loads(body.decode("utf-8")) if body else {}
            except Exception:
                request["json"] = None
            self.requests.append(request)
            status = 200
            doc = {"choices": [{"message": {"role": "assistant", "content": ""}}]}
            if self.responder is not None:
                result = await self.responder(request)
                if isinstance(result, tuple):
                    status, doc = result
                else:
                    doc = result
            if isinstance(doc, (dict, list)):
                payload = json.dumps(doc).encode("utf-8")
            elif isinstance(doc, str):
                payload = doc.encode("utf-8")
            else:
                payload = bytes(doc or b"")
            reason = {200: "OK", 401: "Unauthorized", 503: "Service Unavailable"}.get(status, "Status")
            writer.write(
                ("HTTP/1.1 %d %s\r\nContent-Type: application/json\r\n"
                 "Content-Length: %d\r\nConnection: close\r\n\r\n" % (status, reason, len(payload))).encode()
                + payload
            )
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


def _tool_response(calls=None, content="", usage=None, model="test-model"):
    message = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    doc = {"choices": [{"message": message, "finish_reason": "stop"}], "model": model}
    if usage is not None:
        doc["usage"] = usage
    return 200, doc


def _call(name, arguments):
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"type": "function", "function": {"name": name, "arguments": raw}}


class AIChatTurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        mesh.reset()
        clock.set_unix(1700000000)
        clock._set_now_ms(0)
        self._old_config_root = config_mod._CONFIG_ROOT
        self.tmp = tempfile.mkdtemp(prefix="mcmpy-aichat-turn-")
        config_mod._CONFIG_ROOT = self.tmp
        self.server = FakeModelServer()
        await self.server.start()
        self.mgr = aichat_main.make_aichat(
            state_path=os.path.join(self.tmp, "config", "apps", "aichat", "state.json"),
            memory_path=os.path.join(self.tmp, "config", "apps", "aichat", "memory.json"),
            reset_fn=lambda: None,
            asset_dir=AICHAT_DIR,
            port=8600,
        )
        self.sent = []
        self.install_sender(self.mgr)
        self.mgr.update_bot({
            "name": "Meshy",
            "personality": "Playful and curious.",
            "channel": {"kind": "hashtag", "name": HASHTAG},
        })
        self.mgr.update_model({
            "url": "http://127.0.0.1:%d/v1" % self.server.port,
            "model": "test-model",
            "api_key": "sk-test-key",
            "temperature": 0.3,
            "max_tokens": 128,
            "timeout_s": 10,
            "verify_tls": True,
        })
        self.mgr._running = True

    async def asyncTearDown(self):
        self.mgr._running = False
        await self.server.stop()
        mesh.reset()
        clock._set_now_ms(None)
        config_mod._CONFIG_ROOT = self._old_config_root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def install_sender(self, mgr):
        sent = self.sent

        def fake_payload(channel_info, payload_type, plaintext, path, path_hash_size, delay_ms):
            content = bytes(plaintext[5:]).decode("utf-8")
            prefix, body = content.split(": ", 1)
            sent.append({
                "channel": channel_info[1],
                "wire": content,
                "wire_bytes": len(content.encode("utf-8")),
                "sender_name": prefix,
                "text": body,
                "delay_ms": delay_ms,
            })
            return OkResult(True)

        mgr.node.runtime.messaging._send_channel_payload = fake_payload

    def message(self, sender="Alice", text="hello Meshy", channel=HASHTAG):
        return Message(
            kind="channel",
            channel_name=channel,
            sender=sender,
            raw_text="%s: %s" % (sender, text),
            text=text,
            runtime=self.mgr.node.runtime,
        )

    def advance(self, seconds):
        clock._set_now_ms((clock._now_ms_override or 0) + int(seconds * 1000))

    async def run_pending(self):
        self.mgr._tick()
        task = self.mgr._request_task
        self.assertIsNotNone(task, "no request task started")
        await task
        return task

    async def test_message_turn_prompt_tools_and_reply(self):
        self.server.responder = lambda req: asyncio.sleep(
            0, _tool_response(
                calls=[_call("send_message", {"text": "Hi Alice!"})],
                content="I should say hi.",
                usage={"prompt_tokens": 123, "completion_tokens": 11, "total_tokens": 134},
            )
        )
        self.mgr.handle_message(self.message(text="hello Meshy"))
        # Not before the short batch window.
        self.mgr._tick()
        self.assertIsNone(self.mgr._request_task)
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.server.requests), 1)
        req = self.server.requests[0]
        self.assertEqual(req["method"], "POST")
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["headers"].get("authorization"), "Bearer sk-test-key")
        self.assertEqual(req["headers"].get("content-type"), "application/json")
        payload = req["json"]
        self.assertEqual(payload["model"], "test-model")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["tool_choice"], "auto")
        self.assertEqual(payload["temperature"], 0.3)
        self.assertEqual(payload["max_tokens"], 128)
        tools = [tool["function"]["name"] for tool in payload["tools"]]
        self.assertEqual(tools, ["send_message", "set_wakeup", "update_memory"])
        send_schema = payload["tools"][0]["function"]["parameters"]["properties"]["text"]
        self.assertIn("130", payload["tools"][0]["function"]["description"])
        self.assertIn("@[Alice]", payload["tools"][0]["function"]["description"])
        self.assertEqual(len(payload["messages"]), 2)
        system = payload["messages"][0]["content"]
        user = payload["messages"][1]["content"]
        self.assertIn("You are Meshy, an AI assistant", system)
        self.assertIn("not human", system)
        self.assertIn("Playful and curious.", system)
        self.assertIn(HASHTAG, system)
        self.assertIn("People use this channel mainly to talk with you", system)
        self.assertIn("Sender names are display labels", system)
        self.assertIn("@[Name]", system)
        self.assertIn("automatically prepend @[Alice]", system)
        self.assertIn("130", system)
        self.assertIn("@[Name]", payload["tools"][0]["function"]["description"])
        self.assertIn("[just now] Alice: hello Meshy", user)
        self.assertIn("Relative boot time", user)
        self.assertIn("Wall-clock date and time are unknown", user)
        self.assertIn("Private memory notes", user)
        self.assertIn("(no notes yet)", user)
        # Model prose is ignored; only send_message is posted, with an
        # automatic sender mention and the minimum reply delay.
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "@[Alice] Hi Alice!")
        self.assertEqual(self.sent[0]["sender_name"], "Meshy")
        self.assertEqual(self.sent[0]["delay_ms"], 8000)
        snap = self.mgr.snapshot()
        last = snap["status"]["last_request"]
        self.assertEqual(last["state"], "ok")
        self.assertEqual(last["kind"], "message")
        self.assertEqual(last["tools"], ["send_message"])
        self.assertTrue(last["sent"])
        self.assertFalse(last["truncated"])
        self.assertFalse(last["short_retry"])
        self.assertEqual(last["prompt_tokens"], 123)
        self.assertEqual(last["completion_tokens"], 11)
        self.assertEqual(last["latency_ms"] >= 0, True)
        self.assertEqual(snap["status"]["stats"]["replies_sent"], 1)
        entries = self.mgr.memory.entries
        self.assertEqual([e["from_bot"] for e in entries], [False, True])
        self.assertEqual(entries[-1]["text"], "@[Alice] Hi Alice!")
        with open(self.mgr.memory.path) as f:
            self.assertIn("@[Alice] Hi Alice!", f.read())

    async def test_shorter_reply_retry_and_truncation_fallback(self):
        responses = [
            _tool_response(calls=[
                _call("send_message", {"text": "word " * 50}),
                _call("update_memory", {"notes": "keep this note"}),
            ]),
            _tool_response(calls=[_call("send_message", {"text": "Short reply"})]),
            _tool_response(calls=[_call("send_message", {"text": "word " * 50})]),
            _tool_response(calls=[_call("send_message", {"text": "word " * 50})]),
        ]

        async def responder(req):
            return responses.pop(0)

        self.server.responder = responder
        self.mgr.handle_message(self.message(text="hello"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.server.requests), 2)
        retry_user = self.server.requests[1]["json"]["messages"][-1]["content"]
        self.assertIn("too long", retry_user)
        self.assertIn("130", retry_user)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "@[Alice] Short reply")
        snap = self.mgr.snapshot()
        last = snap["status"]["last_request"]
        self.assertTrue(last["short_retry"])
        self.assertFalse(last["truncated"])
        self.assertIn("update_memory", last["tools"])
        self.assertIn("send_message", last["tools"])
        self.assertEqual(snap["status"]["memory"]["notes"], "keep this note")

        # If the retry is still too long, the reply is safely truncated.
        self.advance(30)
        self.mgr.handle_message(self.message(text="another"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.server.requests), 4)
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(self.sent[1]["text"].startswith("@[Alice] word"))
        self.assertLessEqual(len(self.sent[1]["text"].encode("utf-8")), 139)
        self.assertLessEqual(self.sent[1]["wire_bytes"], 160)
        last = self.mgr.snapshot()["status"]["last_request"]
        self.assertTrue(last["short_retry"])
        self.assertTrue(last["truncated"])

    async def test_batching_consecutive_messages_and_debounce(self):
        responses = [
            _tool_response(calls=[_call("send_message", {"text": "Batch reply"})]),
        ]
        async def responder(req):
            return responses.pop(0)
        self.server.responder = responder
        self.mgr.handle_message(self.message(sender="Alice", text="first"))
        self.advance(1)
        self.mgr.handle_message(self.message(sender="Bob", text="second"))
        # Debounce runs from the first message, not the last.
        self.advance(1)
        await self.run_pending()
        self.assertEqual(len(self.server.requests), 1)
        user = self.server.requests[0]["json"]["messages"][1]["content"]
        self.assertIn("Alice: first", user)
        self.assertIn("Bob: second", user)
        # Both messages appear in the new-message section, not duplicated in history.
        self.assertEqual(user.count("Alice: first"), 1)
        self.assertEqual(user.count("Bob: second"), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "@[Alice] @[Bob] Batch reply")

    async def test_silence_and_context_budget(self):
        self.server.responder = lambda req: asyncio.sleep(0, _tool_response(content="Thinking silently.", usage={}))
        # Fill the transcript with older messages and long memory notes.
        self.mgr.memory.set_notes("N" * 1500)
        for i in range(30):
            self.mgr.memory.append("Person%02d" % i, ("old message %02d " % i) + "x" * 80, False, 0)
        self.mgr.handle_message(self.message(text="newest message please"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.sent), 0)
        payload = self.server.requests[0]["json"]
        system = payload["messages"][0]["content"]
        user = payload["messages"][1]["content"]
        self.assertLessEqual(len(system) + len(user), aichat_ai.MAX_CONTEXT_CHARS)
        self.assertIn("newest message please", user)
        self.assertIn("N" * 100, user)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["last_request"]["state"], "ok")
        self.assertEqual(snap["status"]["last_request"]["tools"], [])
        self.assertFalse(snap["status"]["last_request"]["sent"])
        self.assertEqual(snap["status"]["stats"]["replies_sent"], 0)
        self.assertEqual(snap["status"]["memory"]["notes_chars"], 1500)

    async def test_tool_validation_memory_wake_and_stale_protection(self):
        started = asyncio.Event()
        release = asyncio.Event()
        requests = []

        async def responder(req):
            requests.append(req)
            if len(requests) == 1:
                started.set()
                await release.wait()
                return _tool_response(calls=[
                    _call("send_message", {"text": "old reply"}),
                    _call("send_message", {"text": "ignored second"}),
                    _call("update_memory", {"notes": "m" * 2000}),
                    _call("set_wakeup", {"minutes": 10, "reason": "follow up"}),
                    _call("unknown", {"x": 1}),
                    _call("send_message", "not-json"),
                ])
            return _tool_response(calls=[_call("send_message", {"text": "fresh reply"})])

        self.server.responder = responder
        self.mgr.handle_message(self.message(sender="Alice", text="first message"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        self.mgr._tick()
        task = self.mgr._request_task
        self.assertIsNotNone(task)
        await asyncio.wait_for(started.wait(), 2)
        # New message arrives while the first request is still in flight.
        self.advance(1)
        self.mgr.handle_message(self.message(sender="Bob", text="second message"))
        release.set()
        await task
        # The stale response is discarded completely: no send, memory, or wake.
        self.assertEqual(len(self.sent), 0)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["last_request"]["state"], "stale")
        self.assertEqual(snap["status"]["stats"]["stale_discarded"], 1)
        self.assertEqual(snap["status"]["memory"]["notes"], "")
        self.assertIsNone(snap["status"]["pending_wake"])
        # Next request re-evaluates with the newer message included.
        self.mgr._tick()
        task = self.mgr._request_task
        self.assertIsNotNone(task)
        await task
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "@[Bob] fresh reply")
        second_user = requests[1]["json"]["messages"][1]["content"]
        self.assertIn("Bob: second message", second_user)
        self.assertIn("Alice: first message", second_user)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["last_request"]["state"], "ok")
        self.assertEqual(snap["status"]["last_request"]["tools"], ["send_message"])
        # Successful tools from a normal turn are bounded and validated.
        self.advance(30)
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([
            {"name": "send_message", "arguments": {"text": "one"}},
            {"name": "send_message", "arguments": {"text": "two"}},
            {"name": "update_memory", "arguments": {"notes": "x" * 2000}},
            {"name": "set_wakeup", "arguments": {"minutes": 10, "reason": "follow up"}},
            {"name": "unknown", "arguments": {}},
        ])
        snap = self.mgr.snapshot()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(snap["status"]["memory"]["notes"]), 1500)
        self.assertEqual(snap["status"]["pending_wake"]["reason"], "follow up")
        self.assertIn("unknown tool: unknown", snap["status"]["last_request"]["tool_errors"])
        # Malformed JSON arguments are rejected by the response parser.
        parsed = aichat_ai.parse_response({
            "choices": [{"message": {"tool_calls": [
                _call("send_message", "{bad json"),
                _call("update_memory", {"notes": "ok"}),
            ]}}]
        })
        self.assertEqual([c["name"] for c in parsed["calls"]], ["update_memory"])
        self.assertTrue(parsed["tool_errors"])

    async def test_wake_fires_relative_and_is_dropped_on_reboot(self):
        self.server.responder = lambda req: asyncio.sleep(0, _tool_response(
            calls=[_call("send_message", {"text": "Checking in!"})]
        ))
        self.mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 2, "reason": "see how the garden is"}}])
        self.assertEqual(self.mgr.snapshot()["status"]["pending_wake"]["due_in_s"], 120)
        self.advance(119)
        self.mgr._tick()
        self.assertIsNone(self.mgr._request_task)
        self.advance(1)
        await self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "Checking in!")
        user = self.server.requests[0]["json"]["messages"][1]["content"]
        self.assertIn("Wake-up due: see how the garden is", user)
        self.assertIn("(no new channel messages)", user)
        snap = self.mgr.snapshot()
        self.assertIsNone(snap["status"]["pending_wake"])
        self.assertEqual(snap["status"]["stats"]["wakes_fired"], 1)
        # Reload drops the wake because it is RAM-only, and no startup model call occurs.
        self.mgr._apply_tool_calls([{"name": "set_wakeup", "arguments": {"minutes": 2, "reason": "lost"}}])
        count = len(self.server.requests)
        mesh.reset()
        self.mgr = aichat_main.make_aichat(
            state_path=os.path.join(self.tmp, "config", "apps", "aichat", "state.json"),
            memory_path=os.path.join(self.tmp, "config", "apps", "aichat", "memory.json"),
            reset_fn=lambda: None,
            asset_dir=AICHAT_DIR,
            port=8600,
        )
        self.mgr._running = True
        self.sent = []
        self.install_sender(self.mgr)
        self.assertEqual(len(self.server.requests), count)
        self.assertIsNone(self.mgr.snapshot()["status"]["pending_wake"])
        self.assertEqual(self.mgr.memory.snapshot()["transcript_entries"], 1)
        for entry in self.mgr.memory.entries:
            self.assertIsNone(self.mgr.memory.age_seconds(entry, 100))
        self.mgr._tick()
        self.assertIsNone(self.mgr._request_task)
        self.assertEqual(len(self.server.requests), count)

    async def test_retry_once_and_no_retry_after_second_failure(self):
        outcomes = []

        async def responder(req):
            if not outcomes:
                return _tool_response()
            return outcomes.pop(0)

        self.mgr.update_behavior({"retry_delay_s": 30})
        outcomes.extend([
            (503, {"error": {"message": "busy"}}),
            _tool_response(calls=[_call("send_message", {"text": "Recovered"})]),
        ])
        self.server.responder = responder
        self.mgr.handle_message(self.message(text="are you there"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.sent), 0)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["last_request"]["state"], "error")
        self.assertIn("503", snap["status"]["last_error"])
        self.assertIsNotNone(snap["status"]["retry_due_in_s"])
        self.assertGreaterEqual(snap["status"]["retry_due_in_s"], 29)
        self.advance(29)
        self.mgr._tick()
        self.assertIsNone(self.mgr._request_task)
        self.advance(1)
        await self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["text"], "@[Alice] Recovered")
        self.assertIsNone(self.mgr.snapshot()["status"]["retry_due_in_s"])
        # Two failures produce only one retry.
        outcomes.extend([
            (503, {"error": {"message": "busy one"}}),
            (503, {"error": {"message": "busy two"}}),
        ])
        self.mgr.handle_message(self.message(text="again"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.advance(30)
        await self.run_pending()
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.mgr.snapshot()["status"]["retry_due_in_s"])
        self.advance(120)
        self.mgr._tick()
        self.assertIsNone(self.mgr._request_task)
        self.assertEqual(len(self.sent), 1)

    async def test_pause_discards_inflight_and_ignores_traffic(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def responder(req):
            started.set()
            await release.wait()
            return _tool_response(calls=[_call("send_message", {"text": "should not send"})])

        self.server.responder = responder
        self.mgr.handle_message(self.message(text="hello"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        self.mgr._tick()
        task = self.mgr._request_task
        await asyncio.wait_for(started.wait(), 2)
        self.mgr.set_pause({"paused": True})
        self.assertEqual(len(self.mgr._pending), 0)
        self.assertIsNone(self.mgr.snapshot()["status"]["pending_wake"])
        entry = self.mgr.handle_message(self.message(text="while paused"))
        self.assertIsNone(entry)
        release.set()
        await task
        self.assertEqual(len(self.sent), 0)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["last_request"]["state"], "stale")
        self.assertEqual(snap["status"]["stats"]["messages_seen"], 1)
        self.assertEqual(snap["status"]["memory"]["transcript_entries"], 1)
        self.mgr.set_pause({"paused": False})
        self.assertFalse(self.mgr.snapshot()["paused"])

    async def test_model_test_endpoint_and_secret_redaction(self):
        async def responder(req):
            return 401, {"error": {"message": "bad key sk-secret-draft"}}
        self.server.responder = responder
        result = self.mgr.start_model_test({
            "url": "http://127.0.0.1:%d/v1" % self.server.port,
            "model": "test-model",
            "api_key": "sk-secret-draft",
        })
        self.assertEqual(result["state"]["model_test"]["state"], "testing")
        task = self.mgr._model_test_task
        self.assertIsNotNone(task)
        await task
        snap = self.mgr.snapshot()
        self.assertEqual(snap["model_test"]["state"], "failed")
        self.assertIn("[redacted]", snap["model_test"]["error"])
        self.assertNotIn("sk-secret-draft", json.dumps(snap))
        self.assertNotIn("sk-test-key", json.dumps(snap))
        # Request failure also redacts the saved key if an endpoint echoes it.
        async def fail(req):
            return 500, {"error": {"message": "echo sk-test-key"}}
        self.server.responder = fail
        self.mgr.handle_message(self.message(text="trigger failure"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        await self.run_pending()
        snap = self.mgr.snapshot()
        self.assertIn("[redacted]", snap["status"]["last_error"])
        self.assertNotIn("sk-test-key", json.dumps(snap))
        # Successful test uses saved key when draft key is blank and sends no channel message.
        test_requests = []
        async def ok(req):
            test_requests.append(req)
            return _tool_response(content="OK")
        self.server.responder = ok
        self.mgr.start_model_test({
            "url": "http://127.0.0.1:%d/v1" % self.server.port,
            "model": "test-model",
            "api_key": "",
        })
        task = self.mgr._model_test_task
        await task
        snap = self.mgr.snapshot()
        self.assertEqual(snap["model_test"]["state"], "ok")
        self.assertGreaterEqual(snap["model_test"]["latency_ms"], 0)
        self.assertEqual(len(self.sent), 0)
        self.assertTrue(test_requests)
        self.assertEqual(test_requests[-1]["headers"].get("authorization"), "Bearer sk-test-key")
        self.assertIn("tools", test_requests[-1]["json"])
        self.assertEqual(len(test_requests[-1]["json"]["tools"]), 3)

    async def test_forget_during_inflight_discards_response(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def responder(req):
            started.set()
            await release.wait()
            return _tool_response(calls=[
                _call("send_message", {"text": "too late"}),
                _call("update_memory", {"notes": "should not persist"}),
            ])

        self.server.responder = responder
        self.mgr.handle_message(self.message(text="remember this"))
        self.advance(aichat_main.BATCH_DEBOUNCE_S)
        self.mgr._tick()
        task = self.mgr._request_task
        await asyncio.wait_for(started.wait(), 2)
        self.mgr.forget_conversation()
        release.set()
        await task
        self.assertEqual(len(self.sent), 0)
        snap = self.mgr.snapshot()
        self.assertEqual(snap["status"]["memory"]["transcript_entries"], 0)
        self.assertEqual(snap["status"]["memory"]["notes"], "")
        self.assertEqual(snap["status"]["last_request"]["state"], "stale")


if __name__ == "__main__":
    unittest.main()
