# MicroPython unix-port smoke test for the WebUI example. Kept in its own
# process: importing main starts fresh state with the repeater disabled and no
# companions, and the MicroPython kernel pool (8 slots) is shared across this
# process.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/webui")

import mcmpy as mesh

try:
    import json
except ImportError:
    import ujson as json

# Unique root per run: state mutated by this smoke must not leak into the next.
try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-webui-" + _suffix
try:
    os.mkdir(ROOT)
except OSError:
    pass

_orig_run = mesh.run
mesh.run = lambda *a, **k: None
import main as webui

mesh.run = _orig_run
mesh.reset()

mgr = webui.make_webui(
    state_path=ROOT + "/webui/state.json", asset_dir="apps/webui"
)

def static(path, headers=None):
    result = mgr.dispatch("GET", path, b"", headers or {})
    status, ctype, body = result[0], result[1], result[2]
    resp_headers = result[3] if len(result) > 3 else {}
    if hasattr(body, "read"):
        body = body.read()
    return status, ctype, body, resp_headers


status, ctype, body, headers = static("/")
assert status == 200 and ctype == "text/html" and b"mcmpy WebUI" in body
assert b"/style.css" in body and b"/app.js" in body
assert b"Sign in to continue" in body and b"Return to manager" in body
assert b"Configure" in body and b"Messages" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers

status, ctype, body, headers = static("/style.css")
assert status == 200 and ctype == "text/css"
assert b".login-screen" in body and b".settings-layout" in body and b".messenger" in body
assert b".conv-layout" not in body
status, _ctype, body, headers304 = static("/style.css", {"if-none-match": headers["ETag"]})
assert status == 304 and body == b"" and headers304["ETag"] == headers["ETag"]

status, ctype, body, _headers = static("/favicon.svg")
assert status == 200 and ctype == "image/svg+xml" and b"<svg" in body

status, ctype, body, _headers = static("/fonts/instrument-sans.woff2")
assert status == 200 and ctype == "font/woff2" and body[:4] == b"wOF2"

status, ctype, body, _headers = static("/app.js")
assert status == 200
assert b"X-Mcmpy-Session" in body and b"/api/session" in body and b"localStorage" in body
assert b"EventSource" not in body

status, ctype, body = mgr.dispatch("GET", "/api/state")
assert status == 200
doc = json.loads(body)
repeater = doc["nodes"][0]
assert repeater["enabled"] is False
assert repeater["live"] is False
assert repeater["pending"] is False
assert repeater["status"] == "disabled"
assert doc["device"]["needs_setup"] is True
assert doc["ble_id"] is None
assert [n["id"] for n in doc["nodes"]] == ["repeater"]
assert "channels" not in repeater and "contacts" not in repeater
assert doc["radio"]["preset_count"] == 0 and not doc["radio"]["time_sharing"]
assert doc["device"]["reboot_required"] is False

status, ctype, body = mgr.dispatch("GET", "/api/state?compact=1")
assert status == 200
compact = json.loads(body)
assert compact["compact"] and "contacts" not in compact["nodes"][0]

status, ctype, body = mgr.dispatch("GET", "/api/messages?node=repeater")
assert status == 200 and json.loads(body)["messages"] == []

# Token sessions replace Basic Auth; static assets stay public.
status, ctype, body = mgr.dispatch(
    "POST", "/api/security", json.dumps({"webui_password": "smoke-pw-123"}).encode()
)
assert status == 200
first = json.loads(body)
assert first["password_set"] and first["token"]
token = first["token"]
assert mgr.dispatch("GET", "/api/state")[0] == 401
assert mgr.dispatch("GET", "/api/state", headers={"x-mcmpy-session": token})[0] == 200
status, ctype, body = mgr.dispatch("GET", "/api/session", headers={"x-mcmpy-session": token})
assert status == 200
session = json.loads(body)
assert session["auth_required"] and session["authenticated"] and session["expires_in_s"] == 43200
assert static("/")[0] == 200
assert mgr.dispatch("POST", "/api/session", json.dumps({"password": "bad"}).encode())[0] == 401
status, ctype, body = mgr.dispatch(
    "POST", "/api/session", json.dumps({"password": "smoke-pw-123"}).encode()
)
assert status == 200 and json.loads(body)["token"]
fresh = json.loads(body)["token"]
assert mgr.dispatch("DELETE", "/api/session", headers={"x-mcmpy-session": token})[0] == 200
assert mgr.dispatch("GET", "/api/state", headers={"x-mcmpy-session": token})[0] == 401
assert mgr.dispatch("GET", "/api/state", headers={"x-mcmpy-session": fresh})[0] == 200
status, ctype, body = mgr.dispatch(
    "POST",
    "/api/security",
    json.dumps({"webui_password": ""}).encode(),
    headers={"x-mcmpy-session": fresh},
)
assert status == 200 and not json.loads(body)["password_set"]
assert mgr.dispatch("GET", "/api/state")[0] == 200

status, ctype, body = mgr.dispatch(
    "POST",
    "/api/companions",
    json.dumps({"name": "Smoke Bot", "port": 5001, "adv_type": 4, "idle_timeout_s": 0}).encode(),
)
assert status == 200, body
added = json.loads(body)
assert added["reboot_required"]
assert added["companion"]["id"] == "c1"
assert added["companion"]["config_name"] == "companion1"
assert "adv_type" not in added["companion"] and "idle_timeout_s" not in added["companion"]
doc = json.loads(mgr.dispatch("GET", "/api/state")[2])
assert doc["device"]["reboot_required"]

status, ctype, body = mgr.dispatch(
    "POST", "/api/ble", json.dumps({"id": "c1"}).encode()
)
assert status == 200 and json.loads(body)["ble_id"] == "c1"

status, ctype, body = mgr.dispatch(
    "POST", "/api/ble", json.dumps({"id": "nope"}).encode()
)
assert status == 400

# Simulate restart: nodes are rebuilt from saved state.
mesh.reset()
mgr = webui.make_webui(
    state_path=ROOT + "/webui/state.json", asset_dir="apps/webui"
)
doc = json.loads(mgr.dispatch("GET", "/api/state")[2])
assert doc["ble_id"] == "c1"
assert [n["id"] for n in doc["nodes"]] == ["repeater", "c1"]
assert doc["nodes"][1]["live"] and doc["nodes"][1]["ble"]
assert doc["nodes"][1]["port"] == 5001

status, ctype, body = mgr.dispatch(
    "POST", "/api/nodes/c1/channels", json.dumps({"action": "add", "name": "#smoke"}).encode()
)
assert status == 200, body

status, ctype, body = mgr.dispatch(
    "POST", "/api/nodes/c1/radio", json.dumps({"sf": 9, "tx_duty_cycle": 10}).encode()
)
assert status == 200 and json.loads(body)["ok"]
doc = json.loads(mgr.dispatch("GET", "/api/state")[2])
assert doc["radio"]["preset_count"] == 1
assert doc["radio"]["presets"][0]["node_ids"] == ["c1"]
assert doc["radio"]["presets"][0]["sf"] == 9
assert doc["nodes"][1]["tx_duty_cycle"] == 10.0

status, ctype, body = mgr.dispatch("POST", "/api/nodes/c1/command", json.dumps({"line": "help"}).encode())
assert status == 200 and b"commands:" in body

status, ctype, body = mgr.dispatch("POST", "/api/manager", b"{}")
assert status == 200 and json.loads(body)["manager"]

mesh.reset()
print("MicroPython WebUI smoke test: OK")
