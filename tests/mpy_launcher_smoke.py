# MicroPython unix-port smoke test for the built-in launcher core page.
import json
import os
import sys

sys.path.insert(0, "sdk")

import mcmpy as mesh
from mcmpy import _apps
from mcmpy import _config as config_mod
from mcmpy import _launcher
from mcmpy import storage

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-launcher-" + _suffix
os.mkdir(ROOT)
config_mod._CONFIG_ROOT = ROOT + "/config"

resets = []
svc = _launcher.make_launcher(
    [
        {
            "id": "companions",
            "name": "Companions",
            "version": "1.0.0",
            "description": "Companion manager",
            "port": 8100,
        },
        {
            "id": "cli",
            "name": "CLI",
            "version": "1.0.0",
            "description": "Headless helper",
        },
    ],
    port=8080,
    reset_fn=lambda: resets.append(1),
)


def call(method, path, body=None, headers=None):
    raw = b"" if body is None else json.dumps(body).encode()
    result = svc.dispatch(method, path, raw, headers or {})
    return result[0], result[1], result[2], (result[3] if len(result) > 3 else {})


status, ctype, html, headers = call("GET", "/")
assert status == 200 and ctype == "text/html; charset=utf-8"
assert b'data-mcmpy-page="launcher"' in html and b"mcmpy Launcher" in html
assert b'id="mcTopbar"' in html and b'id="mcNav"' in html
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
assert call("GET", "/style.css")[0] == 200
assert call("GET", "/app.js")[0] == 200
assert call("GET", "/favicon.svg")[0] == 200
assert call("GET", "/mcmpy-ui.js")[0] == 200
assert call("GET", "/mcmpy-icons.svg")[0] == 200

status, ctype, payload, _ = call("GET", "/api/state")
assert status == 200 and ctype == "application/json"
state = json.loads(payload)
assert state["app"]["id"] == "launcher" and state["app"]["port"] == 8080
assert state["webui_auth"] is False and state["manager_managed_auth"] is True
assert state["apps"][0]["id"] == "companions" and state["apps"][0]["port"] == 8100
assert state["apps"][1]["id"] == "cli" and state["apps"][1]["port"] is None
assert "device" in state and "wifi" in state

mesh.auth.set_password("launcher-pass-123")
assert call("GET", "/api/state")[0] == 401
assert call("GET", "/mcmpy-ui.js")[0] == 200
assert call("POST", "/api/session", {"password": "wrong"})[0] == 401
result = svc.dispatch(
    "POST", "/api/session", json.dumps({"password": "launcher-pass-123"}).encode(), {}
)
assert result[0] == 200, result
token = json.loads(result[2])["token"]
cookie = {"cookie": "mcmpy_session=" + token}
assert call("GET", "/api/state", headers=cookie)[0] == 200
assert call("POST", "/api/security", {}, headers=cookie)[0] == 400

status, _ctype, payload, _ = call("POST", "/api/manager", {}, headers=cookie)
assert status == 200 and json.loads(payload)["manager"] is True
assert svc.pending_manager is True
svc.reboot_now()
assert resets == [1]
assert _apps.read_registry()["enabled"] == []
assert storage.exists(ROOT + "/config/manager/manager.flag"), "manager boot flag"
assert svc.pending_manager is False
mesh.auth.clear_password()
mesh.reset()
print("MicroPython launcher smoke test: OK")
