# MicroPython unix-port smoke test for the Trail app.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps")

import mcmpy as mesh
from mcmpy import _config as config_mod, clock
from mcmpy.messaging import Message

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-trail-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"


def _mkdirs(path):
    cur = ""
    for part in path.split("/"):
        if not part:
            continue
        cur += "/" + part
        try:
            os.mkdir(cur)
        except OSError:
            pass


_mkdirs(ROOT + "/config")
mesh.reset()
clock.set_unix(1800000000)
clock._set_now_ms(0)

from trail import main as trailapp

sent = []


class OkResult:
    def __init__(self, success=True):
        self.success = success

    def __bool__(self):
        return self.success


node = mesh.Companion("trail", port=None, ble=False)
mgr = trailapp.make_trail(
    state_path=ROOT + "/config/apps/trail/state.json",
    node=node,
    reset_fn=lambda: None,
    asset_dir="apps/trail",
)


def fake_send(channel, text, **kwargs):
    sent.append({
        "channel": channel,
        "text": text,
        "wire": "%s: %s" % (kwargs.get("sender_name") or node.name(), text),
    })
    return OkResult(True)


mgr.node.send_channel_message = fake_send


def dispatch(method, path, doc=None, headers=None):
    body = b"" if doc is None else json.dumps(doc).encode()
    return mgr.dispatch(method, path, body, headers or {})


def static(path):
    result = dispatch("GET", path)
    status, ctype, body = result[0], result[1], result[2]
    headers = result[3] if len(result) > 3 else {}
    if hasattr(body, "read"):
        body = body.read()
    return status, ctype, body, headers


status, ctype, body, headers = static("/")
assert status == 200 and ctype == "text/html"
assert b"mcmpy <b>Trail</b>" in body and b"/app.js" in body and b"Return to manager" in body
status, ctype, body, headers = static("/style.css")
assert status == 200 and ctype == "text/css" and b".status-line" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
assert static("/app.js")[0] == 200

status, _ctype, body = dispatch("GET", "/api/state")
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "trail" and state["app"]["port"] == 8800
assert state["channels"] == []
assert state["game"]["phase"] == "idle"

status, _ctype, body = dispatch("POST", "/api/channels", {"name": "#trail"})
assert status == 200, body
status, _ctype, body = dispatch(
    "POST", "/api/settings",
    {"channel": "#trail", "seats": 2, "round_interval_s": 30},
)
assert status == 200, body


def message(text, sender):
    return Message(
        "channel",
        channel_name="#trail",
        sender=sender,
        text=text,
        raw=("smoke-" + sender + text).encode(),
    )


for name in ("Alice", "Bob", "Carol"):
    result = mgr.handle_message(message("join", name))
    assert result["outcome"] == "joined", result
assert mgr.active_players() == ["Alice", "Bob"]
assert mgr.waiting_players() == ["Carol"]
assert mgr.handle_message(message("go", "Carol"))["outcome"] == "spectator"
assert mgr.handle_message(message("go", "Alice"))["outcome"] == "accepted"
assert mgr.handle_message(message("hunt", "Bob"))["outcome"] == "accepted"
base = trailapp._mono_ms()
mgr._next_round_ms = base + 30000
assert mgr.tick_game(now_ms=base + 29999, now_s=1800000000) is None
result = mgr.tick_game(now_ms=base + 30000, now_s=1800000030)
assert result is not None and result["sent"] is True
assert "Day 2:" in sent[-1]["text"]
assert "Alice go" in sent[-1]["text"]
assert len(sent[-1]["wire"].encode()) <= 160
assert mgr._game()["party"] == ["Bob", "Carol", "Alice"]
assert mgr.active_players() == ["Bob", "Carol"]

status, _ctype, body = dispatch("POST", "/api/game/new")
assert status == 200, body
state = json.loads(body)["state"]
assert state["game"]["day"] == 1 and state["game"]["distance"] == 0
assert state["game"]["party"] == ["Bob", "Carol", "Alice"]
assert state["game"]["phase"] == "running"

status, _ctype, body = dispatch("POST", "/api/channels/remove", {"name": "#trail"})
assert status == 200, body
assert json.loads(dispatch("GET", "/api/state")[2])["settings"]["channel"] == ""

print("mpy trail smoke ok")
