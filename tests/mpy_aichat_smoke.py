# MicroPython unix-port smoke test for the AI Chat app. Kept in its own process
# because it creates a Companion node on the shared device.
import asyncio
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps")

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
ROOT = "/tmp/mcmpy-mpy-aichat-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)
mesh.reset()

from aichat import main as aichatapp

mgr = aichatapp.make_aichat(
    state_path=ROOT + "/config/apps/aichat/state.json",
    memory_path=ROOT + "/config/apps/aichat/memory.json",
    reset_fn=lambda: None,
    asset_dir="apps/aichat",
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
assert status == 200 and ctype == "text/html", (status, ctype)
assert b"mcmpy AI Chat" in body and b"mcTopbar" in body and b"/app.js" in body
assert static("/app.js")[0] == 200
assert static("/style.css")[0] == 200
shared = static("/mcmpy-ui.js")
assert shared[0] == 200 and len(shared[2]) > 0
assert b"sessionStorage" not in static("/app.js")[2]

status, ctype, body = dispatch("GET", "/api/state")
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "aichat"
assert state["app"]["port"] == 8600
assert state["bot"]["name"] == "Meshy"
assert state["station"]["name"] == "AI Chat Station"
assert state["station"]["path_hash_mode"] == 1
assert state["channel"]["region"] == ""
assert mgr.node.manual_add_contacts() == 1
assert mgr.node.autoadd_config() == 0
assert mgr.node.path_hash_mode() == 1
assert mgr.node.runtime.suppress_requests is True
assert state["channel_configured"] is False
assert state["model_configured"] is False
assert state["limits"]["max_reply_bytes"] == 139
assert state["limits"]["memory_chars"] == 1500
assert state["limits"]["context_chars"] == 5000
assert state["behavior"]["min_reply_delay_s"] == 10
assert state["behavior"]["max_messages_per_hour"] == 30

# Bot, single channel and write-only keys.
status, ctype, body = dispatch(
    "PUT",
    "/api/bot",
    {
        "name": "Meshy",
        "personality": "Playful and curious.",
        "channel": {"kind": "hashtag", "name": "#mpy"},
    },
)
assert status == 200, body
assert [str(c.name) for c in mgr.node.channels()] == ["#mpy"]
status, ctype, body = dispatch(
    "PUT",
    "/api/bot",
    {
        "name": "Meshy",
        "personality": "Playful and curious.",
        "channel": {"kind": "private", "name": "mpy-room", "psk_hex": "aa" * 16},
    },
)
assert status == 200, body
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["channel"]["kind"] == "private" and state["channel"]["key_set"] is True
assert "aa" * 16 not in json.dumps(state)
with open(ROOT + "/config/apps/aichat/state.json") as f:
    assert "aa" * 16 in f.read()
# Restore a hashtag for message handling.
dispatch(
    "PUT",
    "/api/bot",
    {
        "name": "Meshy",
        "personality": "Playful and curious.",
        "channel": {"kind": "hashtag", "name": "#mpy"},
    },
)

status, ctype, body = dispatch(
    "PUT",
    "/api/model",
    {
        "url": "http://127.0.0.1:1/v1",
        "model": "smoke-model",
        "api_key": "smoke-secret-key",
        "temperature": 0.4,
        "max_tokens": 256,
        "timeout_s": 10,
        "verify_tls": True,
    },
)
assert status == 200, body
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["model"]["api_key_set"] is True
assert "smoke-secret-key" not in json.dumps(state)
# Blank key keeps saved key.
dispatch("PUT", "/api/model", {"api_key": "", "temperature": 0.5})
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["model"]["api_key_set"] is True and state["model"]["temperature"] == 0.5

sent = []


class FakeResult:
    success = True

    def __bool__(self):
        return True


def fake_send(channel, text, timestamp=None, sender_name=None, path=None, path_hash_size=1, delay_ms=0):
    sent.append((channel, text, sender_name))
    return FakeResult()


mgr.node.runtime.messaging.send_channel_text = fake_send

msg = Message(
    kind="channel",
    channel_name="#mpy",
    sender="Alice",
    raw_text="Alice: hello Meshy",
    text="hello Meshy",
    snr=7.0,
    rssi=-90,
    path=b"\x01\x02",
    path_hash_size=1,
    is_flood=True,
    runtime=mgr.node.runtime,
)
entry = mgr.handle_message(msg)
assert entry is not None
assert mgr.memory.snapshot()["transcript_entries"] == 1
# Direct messages and other channels are ignored.
dm = Message(kind="contact", contact_name="Alice", text="dm", runtime=mgr.node.runtime)
assert mgr.handle_message(dm) is None
other = Message(
    kind="channel", channel_name="#other", sender="Alice", raw_text="Alice: x",
    text="x", runtime=mgr.node.runtime,
)
assert mgr.handle_message(other) is None


async def fake_chat_completion(config, messages, tools):
    assert config["model"] == "smoke-model"
    assert [tool["function"]["name"] for tool in tools] == [
        "send_message", "set_wakeup", "update_memory"
    ]
    assert "hello Meshy" in messages[1]["content"]
    return {
        "calls": [
            {"name": "send_message", "arguments": {"text": "Hello from MicroPython"}},
            {"name": "send_message", "arguments": {"text": "ignored"}},
            {"name": "update_memory", "arguments": {"notes": "Alice said hello."}},
            {"name": "set_wakeup", "arguments": {"minutes": 5, "reason": "check in"}},
        ],
        "tool_errors": [],
        "usage": {"prompt_tokens": 10, "completion_tokens": 4},
    }


original_chat = aichatapp.ai.chat_completion
aichatapp.ai.chat_completion = fake_chat_completion
mesh.clock._set_now_ms(2000)


async def run_turn():
    mgr._running = True
    mgr._tick()
    task = mgr._request_task
    assert task is not None
    await task
    mgr._running = False


asyncio.run(run_turn())
aichatapp.ai.chat_completion = original_chat
assert len(sent) == 1, sent
assert sent[0][0] == "#mpy"
assert sent[0][2] == "Meshy"
assert sent[0][1] == "@[Alice] Hello from MicroPython"
assert len(sent[0][1].encode("utf-8")) < 140
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["status"]["last_request"]["state"] == "ok"
assert state["status"]["last_request"]["sent"] is True
assert state["status"]["memory"]["notes"] == "Alice said hello."
assert state["status"]["pending_wake"]["due_in_s"] == 300
assert state["status"]["memory"]["transcript_entries"] == 2
assert "smoke-secret-key" not in json.dumps(state)

# A long reply is fitted below the wire limit on device too.
mesh.clock._set_now_ms(30000)
mgr._last_request = {"state": "ok", "kind": "message", "when_s": 0, "tools": [], "tool_errors": []}
mgr._apply_tool_calls([
    {"name": "send_message", "arguments": {"text": "long " * 60}},
    {"name": "send_message", "arguments": {"text": "ignored"}},
])
assert len(sent) == 2
assert len(sent[1][1].encode("utf-8")) < 140
assert len(("Meshy: " + sent[1][1]).encode("utf-8")) <= 160

# Pause ignores messages, clears the wake and persists.
status, ctype, body = dispatch("POST", "/api/pause", {"paused": True})
assert status == 200
state = json.loads(body)["state"]
assert state["paused"] is True
assert state["status"]["pending_wake"] is None
assert mgr.handle_message(msg) is None
assert state["status"]["memory"]["transcript_entries"] == 3

# Forget clears notes, transcript and pending wake but keeps configuration.
status, ctype, body = dispatch("POST", "/api/forget", {})
state = json.loads(body)["state"]
assert state["status"]["memory"]["notes"] == ""
assert state["status"]["memory"]["transcript_entries"] == 0
assert state["bot"]["name"] == "Meshy"
assert state["channel"]["name"] == "#mpy"

# Shared manager-owned password and SSO cookie work on MicroPython too.
mesh.auth.set_password("smoke-pass-123")
assert dispatch("GET", "/api/state")[0] == 401
login = dispatch("POST", "/api/session", {"password": "smoke-pass-123"})
assert login[0] == 200
token = json.loads(login[2])["token"]
assert "HttpOnly" in login[3]["Set-Cookie"]
cookie = {"cookie": "mcmpy_session=" + token}
assert dispatch("GET", "/api/state", headers=cookie)[0] == 200
assert dispatch("POST", "/api/security", {"password": "x"}, headers=cookie)[0] == 400
mesh.auth.clear_password()
assert dispatch("GET", "/api/state")[0] == 200

# Configuration and memory survive reload, and wake is dropped from RAM.
mesh.reset()
mgr = aichatapp.make_aichat(
    state_path=ROOT + "/config/apps/aichat/state.json",
    memory_path=ROOT + "/config/apps/aichat/memory.json",
    reset_fn=lambda: None,
    asset_dir="apps/aichat",
)
state = json.loads(dispatch("GET", "/api/state")[2])
assert state["paused"] is True
assert state["channel"]["name"] == "#mpy"
assert state["model"]["model"] == "smoke-model"
assert state["model"]["api_key_set"] is True
assert state["status"]["pending_wake"] is None

print("mpy aichat smoke ok")
