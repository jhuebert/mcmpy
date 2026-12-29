# MicroPython unix-port smoke test for the Bridge app.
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
ROOT = "/tmp/mcmpy-mpy-bridge-" + _suffix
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

from bridge import main as bridgeapp

node = mesh.Companion("bridge", port=None, ble=False)
mgr = bridgeapp.make_bridge(
    state_path=ROOT + "/config/apps/bridge/state.json",
    node=node,
    reset_fn=lambda: None,
    asset_dir="apps/bridge",
)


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
assert b"mcmpy <b>Bridge</b>" in body and b"/app.js" in body and b"Return to manager" in body
status, ctype, body, headers = static("/style.css")
assert status == 200 and ctype == "text/css" and b".token-output" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
assert static("/app.js")[0] == 200
assert b'credentials: "same-origin"' in static("/app.js")[2]

status, _ctype, body = dispatch("GET", "/api/state")
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "bridge" and state["app"]["port"] == 8600
assert state["identity"]["role"] == "companion" and state["identity"]["repeat"] is False
assert state["channels"] == []
assert state["openapi"] == "/api/v1/openapi.json"

status, _ctype, body = dispatch("GET", "/api/v1/openapi.json")
assert status == 200
assert json.loads(body)["openapi"] == "3.1.0"

code = json.loads(dispatch("POST", "/api/pairing", {"name": "Home Assistant", "scopes": ["read", "send", "manage"]})[2])
assert len(code["code"]) == 8
paired = json.loads(dispatch("POST", "/api/v1/pair", {"code": code["code"]})[2])
token = paired["token"]
headers = {"authorization": "Bearer " + token}
status, _ctype, body = dispatch("GET", "/api/v1/status", headers=headers)
assert status == 200, body
assert json.loads(body)["capabilities"]
assert "mcb_" not in json.dumps(json.loads(dispatch("GET", "/api/state")[2]))

status, _ctype, body = dispatch("POST", "/api/v1/channels", {"name": "#local"}, headers=headers)
assert status == 201, body
status, _ctype, body = dispatch(
    "PUT", "/api/v1/preferences", {"channels": ["#local"], "allow_dms": True}, headers=headers
)
assert status == 200, body
status, _ctype, body = dispatch(
    "POST", "/api/v1/contacts",
    {"name": "Alice", "pubkey": bytes(range(1, 33)).hex()},
    headers=headers,
)
assert status == 201, body

msg = Message(
    "channel",
    channel_name="#local",
    sender="Alice",
    text="hello from mesh",
    raw=b"smoke-raw",
    path=b"\xaa\xbb",
    snr=7.0,
    rssi=-70,
)
event = mgr.record_message(msg)
assert event is not None and event["data"]["text"] == "hello from mesh"
assert event["data"]["path"] == "AA BB"
status, _ctype, body = dispatch(
    "GET", "/api/v1/events?since=0", headers=headers
)
assert status == 200, body
batch = json.loads(body)
assert batch["generation"] == mgr.generation
assert any(e["type"] == "message" for e in batch["events"])

status, _ctype, body = dispatch(
    "POST", "/api/webhooks",
    {"name": "Smoke", "url": "http://192.0.2.1/hook", "events": ["message"]},
)
assert status == 200, body
created = json.loads(body)
assert created["webhook"]["secret_set"] and len(created["secret_once"]) == 32
assert created["secret_once"] not in json.dumps(json.loads(dispatch("GET", "/api/state")[2]))

status, _ctype, body = dispatch(
    "POST", "/api/webhooks", {"name": "bad", "url": "ftp://bad", "events": ["message"]}
)
assert status == 400

print("mpy bridge smoke ok")
