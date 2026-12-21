# MicroPython unix-port smoke test for the WebUI example. Kept in its own
# process: importing webui builds a repeater plus two companions, and the
# MicroPython kernel pool (8 slots) is shared across this process.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "examples")

import mcmpy as mesh

try:
    import json
except ImportError:
    import ujson as json

ROOT = "/tmp/mcmpy-mpy-webui"
try:
    os.mkdir(ROOT)
except OSError:
    pass

_orig_run = mesh.run
mesh.run = lambda *a, **k: None
import webui

mesh.run = _orig_run
mesh.reset()

mgr = webui.make_webui(state_path=ROOT + "/webui/state.json")

status, ctype, body = mgr.dispatch("GET", "/")
assert status == 200 and ctype == "text/html" and b"mcmpy WebUI" in body

status, ctype, body = mgr.dispatch("GET", "/api/state")
assert status == 200
doc = json.loads(body)
assert doc["repeater"]["enabled"]
assert doc["ble_id"] == "c1"
assert len(doc["companions"]) == 2
assert doc["companions"][0]["port"] == 5000 and doc["companions"][0]["ble"]
assert doc["companions"][1]["port"] is None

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
    "POST", "/api/radio", json.dumps({"sf": 9}).encode()
)
assert status == 200 and json.loads(body)["ok"]

mesh.reset()
print("MicroPython WebUI smoke test: OK")
