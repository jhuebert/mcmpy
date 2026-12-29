# MicroPython unix-port smoke test for the Bots app. Kept in its own process
# because it creates a Companion node on the shared device and exercises the
# device regex/renderer through the real app module.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/bot")

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy.messaging import Message

try:
    import json
except ImportError:
    import ujson as json

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-bot-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)

_orig_run = mesh.run
mesh.run = lambda *a, **k: None
import main as botapp

mesh.run = _orig_run
mesh.reset()

mgr = botapp.make_bots(
    state_path=ROOT + "/config/apps/bot/state.json",
    asset_dir="apps/bot",
    reset_fn=lambda: None,
)


def dispatch(method, path, doc=None, headers=None):
    body = b"" if doc is None else json.dumps(doc).encode()
    return mgr.dispatch(method, path, body, headers or {})


def static(path):
    result = mgr.dispatch("GET", path, b"", {})
    status, ctype, body = result[0], result[1], result[2]
    headers = result[3] if len(result) > 3 else {}
    if hasattr(body, "read"):
        body = body.read()
    return status, ctype, body, headers


status, ctype, body, headers = static("/")
assert status == 200 and ctype == "text/html"
assert b"mcmpy Bots" in body and b"/app.js" in body and b"Return to manager" in body
status, ctype, body, headers304 = static("/style.css")
assert status == 200 and ctype == "text/css" and b".editor-layout" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
assert static("/app.js")[0] == 200
assert b'credentials: "same-origin"' in static("/app.js")[2]
assert b"sessionStorage" not in static("/app.js")[2]

status, ctype, body = dispatch("GET", "/api/state")
assert status == 200, body
state = json.loads(body)
assert state["station"]["name"] == "Bots Station"
assert state["open_access"] is True
assert state["channels"] == []
assert state["bots"] == []
assert state["limits"]["max_channels"] == 255

status, ctype, body = dispatch(
    "POST", "/api/channels", {"kind": "hashtag", "name": "#weather"}
)
assert status == 200, body
status, ctype, body = dispatch(
    "POST", "/api/channels", {"kind": "hashtag", "name": "#noop"}
)
assert status == 200, body
status, ctype, body = dispatch(
    "POST", "/api/channels", {"kind": "hashtag", "name": "#bad:name"}
)
# ':' is legal in a channel name; validation only rejects control characters.
assert status == 200, body
status, ctype, body = dispatch(
    "POST", "/api/channels/remove", {"name": "#bad:name"}
)
assert status == 200, body
status, ctype, body = dispatch("POST", "/api/channels/replace", {"name": "#weather", "psk_hex": "00" * 16})
assert status == 400

bot = {
    "name": "WeatherBot",
    "enabled": True,
    "channels": ["#weather"],
    "min_interval_s": 5,
    "rules": [
        {
            "name": "Weather",
            "enabled": True,
            "channel": "",
            "regex": r"^weather (.+)$",
            "sender_mode": "any",
            "senders": [],
            "reply": "{sender}: {1} [{match}] {{ok}} {hops} {path} {message}",
        }
    ],
}
status, ctype, body = dispatch("POST", "/api/bots", bot)
assert status == 200, body
created = json.loads(body)
bot_id = created["id"]
assert created["state"]["bots"][0]["limit_bytes"] == 160 - len("WeatherBot: ")

# Invalid regex and capture references are rejected on device too.
broken = dict(bot)
broken["rules"] = [dict(bot["rules"][0], regex="(")]
assert dispatch("POST", "/api/bots", broken)[0] == 400
broken["rules"] = [dict(bot["rules"][0], regex="(a)", reply="{2}")]
assert dispatch("POST", "/api/bots", broken)[0] == 400

# The test/preview endpoint uses the same MicroPython regex and renderer.
status, ctype, body = dispatch(
    "POST",
    "/api/test",
    {
        "bot": bot,
        "sample": {
            "channel": "#weather",
            "sender": "Alice",
            "text": "weather mars",
            "hops": 2,
            "path": "01 02",
        },
    },
)
assert status == 200, body
preview = json.loads(body)
assert preview["status"] == "would_reply", preview
assert preview["captures"] == ["mars"]
assert preview["reply"] == "Alice: mars [weather mars] {ok} 2 01 02 weather mars"

# Live dispatch sends with the bot name, not the shared station name.
sent = []


class FakeResult:
    success = True


def fake_send(channel, text, timestamp=None, sender_name=None, path=None, path_hash_size=1, delay_ms=0):
    sent.append((channel, text, sender_name))
    return FakeResult()


mgr.node.runtime.messaging.send_channel_text = fake_send
msg = Message(
    kind="channel",
    channel_name="#weather",
    sender="Alice",
    raw_text="Alice: weather mars",
    text="weather mars",
    snr=7.5,
    rssi=-90,
    path=b"\x01\x02\x03",
    path_hash_size=1,
    is_flood=True,
    runtime=mgr.node.runtime,
)
entry = mgr.handle_message(msg)
assert entry["outcomes"][0]["status"] == "replied", entry
assert entry["outcomes"][0]["rule_name"] == "Weather"
assert len(sent) == 1
assert sent[0][0] == "#weather"
assert sent[0][1] == "Alice: mars [weather mars] {ok} 3 01 02 03 weather mars"
assert sent[0][2] == "WeatherBot"

# Pacing suppresses the next reply immediately, then global pause persists.
entry = mgr.handle_message(msg)
assert entry["outcomes"][0]["status"] == "pacing", entry
assert len(sent) == 1
status, ctype, body = dispatch("POST", "/api/pause", {"paused": True})
assert status == 200 and json.loads(body)["state"]["paused"] is True

# Shared manager-owned password and SSO cookie work on MicroPython.
mesh.auth.set_password("smoke-pass-123")
with open(ROOT + "/config/manager/config.json") as f:
    manager_text = f.read()
assert "smoke-pass-123" not in manager_text and "password_hash" in manager_text
assert dispatch("GET", "/api/state")[0] == 401
result = dispatch("POST", "/api/session", {"password": "smoke-pass-123"})
assert result[0] == 200, result
token = json.loads(result[2])["token"]
assert "Set-Cookie" in result[3] and "HttpOnly" in result[3]["Set-Cookie"]
cookie = {"cookie": "mcmpy_session=" + token}
assert dispatch("GET", "/api/state", headers=cookie)[0] == 200
assert dispatch("POST", "/api/session", {"password": "wrong"})[0] == 401
assert dispatch("POST", "/api/security", {"password": "x"}, headers=cookie)[0] == 400
mesh.auth.clear_password()
assert dispatch("GET", "/api/state")[0] == 200
assert dispatch("GET", "/api/state", headers=cookie)[0] == 200
status, ctype, body = dispatch("GET", "/api/events?since=0")
assert status == 200 and b"event: activity" in body

# Activity is memory-only and configurations reload with the same station key.
pubkey = json.loads(dispatch("GET", "/api/state")[2])["station"]["pubkey"]
mesh.reset()
mgr = botapp.make_bots(
    state_path=ROOT + "/config/apps/bot/state.json",
    asset_dir="apps/bot",
    reset_fn=lambda: None,
)
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["station"]["pubkey"] == pubkey
assert state["paused"] is True
assert state["activity"] == []
assert [b["name"] for b in state["bots"]] == ["WeatherBot"]
assert [c["name"] for c in state["channels"]] == ["#weather", "#noop"]
assert state["bots"][0]["id"] == bot_id


# Scheduled posts validate, render and send through the saved bot endpoint.
status, ctype, body = dispatch("POST", "/api/pause", {"paused": False})
assert status == 200, body
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["schedule_tokens"] and state["limits"]["max_schedules_per_bot"] == 4
bot = state["bots"][0]
bot["schedules"] = [{
    "name": "Smoke schedule",
    "enabled": True,
    "channel": "#weather",
    "every_s": 60,
    "text": "scheduled {uptime} {{ok}}",
}]
status, ctype, body = dispatch("PUT", "/api/bots/" + bot["id"], bot)
assert status == 200, body
schedule = json.loads(body)["state"]["bots"][0]["schedules"][0]
assert schedule["id"] == "s1" and schedule["next_run_in_s"] > 0
sent = []
mgr.node.runtime.messaging.send_channel_text = fake_send
status, ctype, body = dispatch(
    "POST", "/api/bots/" + bot["id"] + "/schedules/s1/send", {}
)
assert status == 200, body
result = json.loads(body)
assert result["outcome"]["status"] == "scheduled", result
assert result["outcome"]["reply"].startswith("scheduled "), result
assert " {ok}" in result["outcome"]["reply"]
assert len(sent) == 1 and sent[0][2] == "WeatherBot", sent
