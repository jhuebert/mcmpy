# MicroPython unix-port smoke test for the WebUI example. Kept in its own
# process: importing main builds a repeater plus two companions, and the
# MicroPython kernel pool (8 slots) is shared across this process.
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

status, ctype, body = mgr.dispatch("GET", "/")
assert status == 200 and ctype == "text/html" and b"mcmpy WebUI" in body
assert b"/style.css" in body and b"/app.js" in body and b"Conversations" in body

status, ctype, body = mgr.dispatch("GET", "/style.css")
assert status == 200 and ctype == "text/css" and b".conv-layout" in body

status, ctype, body = mgr.dispatch("GET", "/favicon.svg")
assert status == 200 and ctype == "image/svg+xml" and b"<svg" in body

status, ctype, body = mgr.dispatch("GET", "/app.js")
assert status == 200 and b"EventSource" in body and b"localStorage" in body

status, ctype, body = mgr.dispatch("GET", "/api/state")
assert status == 200
doc = json.loads(body)
repeater = doc["nodes"][0]
assert repeater["enabled"]
assert doc["ble_id"] == "c1"
assert [n["id"] for n in doc["nodes"]] == ["repeater", "c1", "c2"]
assert doc["nodes"][1]["port"] == 5000 and doc["nodes"][1]["ble"]
assert doc["nodes"][2]["port"] is None
assert doc["nodes"][1]["channels"]
assert doc["radio"]["tx_duty_cycle"] == 50.0
assert repeater["advert_interval_s"] == 0
assert repeater["flood_advert_interval_s"] == 47 * 3600

status, ctype, body = mgr.dispatch("GET", "/api/state?compact=1")
assert status == 200
compact = json.loads(body)
assert compact["compact"] and "contacts" not in compact["nodes"][1]

status, ctype, body = mgr.dispatch("GET", "/api/messages?node=c1")
assert status == 200 and json.loads(body)["messages"] == []

status, ctype, body = mgr.dispatch(
    "POST", "/api/nodes/c1/channels", json.dumps({"action": "add", "name": "#smoke"}).encode()
)
assert status == 200, body

status, ctype, body = mgr.dispatch(
    "POST", "/api/companions", json.dumps({"name": "Smoke Bot", "port": 5001}).encode()
)
assert status == 200, body
assert json.loads(body)["reboot_required"]

status, ctype, body = mgr.dispatch(
    "POST", "/api/ble", json.dumps({"id": "c3"}).encode()
)
assert status == 200 and json.loads(body)["ble_id"] == "c3"

status, ctype, body = mgr.dispatch(
    "POST", "/api/ble", json.dumps({"id": "nope"}).encode()
)
assert status == 400

status, ctype, body = mgr.dispatch(
    "POST", "/api/radio", json.dumps({"sf": 9, "tx_duty_cycle": 10}).encode()
)
assert status == 200 and json.loads(body)["ok"]
assert json.loads(mgr.dispatch("GET", "/api/state")[2])["radio"]["tx_duty_cycle"] == 10.0

status, ctype, body = mgr.dispatch("POST", "/api/nodes/c1/command", json.dumps({"line": "help"}).encode())
assert status == 200 and b"commands:" in body

status, ctype, body = mgr.dispatch("POST", "/api/manager", b"{}")
assert status == 200 and json.loads(body)["manager"]

mesh.reset()
print("MicroPython WebUI smoke test: OK")
