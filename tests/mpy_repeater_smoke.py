# MicroPython unix-port smoke test for the Repeater app.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/repeater")

import mcmpy as mesh
from mcmpy import _config as config_mod

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-repeater-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"
os.mkdir(ROOT)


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

_orig_run = mesh.run
mesh.run = lambda *a, **k: None
import main as repeaterapp

mesh.run = _orig_run
mesh.reset()

mgr = repeaterapp.make_repeater(
    state_path=ROOT + "/config/apps/repeater/state.json",
    asset_dir="apps/repeater",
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
assert b"mcmpy Repeater" in body and b"/app.js" in body and b"mcTopbar" in body
status, ctype, body, headers = static("/style.css")
assert status == 200 and ctype == "text/css"
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
status, ctype, body, _ = static("/app.js")
assert status == 200 and b"/api/filters" in body and b"sessionStorage" not in body
assert b"Access and sign-in" not in body and b"Power and manager" not in body

status, ctype, body = dispatch("GET", "/api/state")[:3]
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "repeater" and state["device"]["port"] == 8000
assert state["nodes"][0]["live"] is True
assert state["device"]["needs_setup"] is True

status, ctype, body = dispatch("POST", "/api/repeater", {"name": "Hilltop", "latitude": 47.6})[:3]
assert status == 200, body
assert mgr.repeater.name() == "Hilltop"
status, ctype, body = dispatch("POST", "/api/repeater", {"admin_password": "x" * 16})[:3]
assert status == 400, body
status, ctype, body = dispatch("POST", "/api/repeater", {"admin_password": "x" * 15})[:3]
assert status == 200, body
assert mgr.repeater.check_admin_password("x" * 15)
status, ctype, body = dispatch("POST", "/api/radio", {"sf": 9})[:3]
assert status == 404, body
assert mesh.radio.config().sf.get() == 8
status, ctype, body = dispatch("POST", "/api/setup", {"repeater": {"name": "Hilltop 2"}})[:3]
assert status == 200 and json.loads(body)["ok"]
status, ctype, body = dispatch("GET", "/api/filters")[:3]
assert status == 200 and json.loads(body)["nodes"][0]["id"] == "repeater"
assert dispatch("GET", "/api/backup")[0] == 404
assert dispatch("POST", "/api/backup/import", {})[0] == 404

# Shared manager-owned password and SSO cookie work on MicroPython.
mesh.auth.set_password("smoke-pass-123")
assert dispatch("GET", "/api/state")[0] == 401
result = dispatch("POST", "/api/session", {"password": "smoke-pass-123"})
assert result[0] == 200, result
token = json.loads(result[2])["token"]
assert "HttpOnly" in result[3]["Set-Cookie"]
cookie = {"cookie": "mcmpy_session=" + token}
assert dispatch("GET", "/api/state", headers=cookie)[0] == 200
mesh.auth.clear_password()
assert dispatch("GET", "/api/state")[0] == 200
mesh.reset()
print("MicroPython Repeater app smoke test: OK")
