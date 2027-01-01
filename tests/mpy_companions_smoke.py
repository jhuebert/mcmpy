# MicroPython unix-port smoke test for the Companions app.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/companions")

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy import storage
from mcmpy._app import AppContext

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-companions-" + _suffix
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
import main as companionsapp

mesh.run = _orig_run
mesh.reset()


def make_mgr():
    app = AppContext("companions", "apps/companions", "Companions", "1.0.0")
    return companionsapp.make_companions(
        state_path=ROOT + "/config/apps/companions/state.json",
        asset_dir="apps/companions",
        reset_fn=lambda: None,
        app=app,
    )


mgr = make_mgr()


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
assert b"mcmpy Companions" in body and b"/app.js" in body and b"mcTopbar" in body
assert b'id="mcNav"' in body and b'data-nav="backup"' not in body
assert b'data-nav="messages"' not in body and b'data-nav="network"' not in body
status, ctype, body, _ = static("/app.js")
assert status == 200 and b"/api/companions" in body and b"/api/backup" not in body
assert b"McmpyUI.nav" in body and b"McmpyUI.authFlow" in body
assert b'id: "companions"' in body
assert b"/api/messages" not in body and b"/api/events" not in body and b"/api/clock" not in body
assert b"sessionStorage" not in body and b"EventSource" not in body

status, ctype, body = dispatch("GET", "/api/state")[:3]
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "companions" and state["device"]["port"] == 8100
assert state["nodes"] == []
assert "needs_setup" not in state["device"]
assert "counts" not in state and "traces" not in state and "path_discoveries" not in state
assert state["port_block"] == {"min": 8101, "max": 8199, "next_free": 8101}

result = dispatch("POST", "/api/companions", {"name": "Bot 1"})
assert result[0] == 200, result
added = json.loads(result[2])
assert added["companion"]["id"] == "c1" and added["companion"]["port"] == 8101
assert dispatch("POST", "/api/companions", {"name": "Bad", "port": 5000})[0] == 400
assert dispatch("POST", "/api/companions", {"name": "Dup", "port": 8101})[0] == 400
for method, path in (
    ("GET", "/api/messages"),
    ("GET", "/api/events"),
    ("POST", "/api/clock/sync"),
    ("POST", "/api/setup"),
    ("POST", "/api/nodes/c1/channels"),
    ("POST", "/api/nodes/c1/contacts"),
    ("POST", "/api/nodes/c1/command"),
    ("POST", "/api/nodes/c1/path-discovery"),
    ("POST", "/api/nodes/c1/trace"),
    ("GET", "/api/packets"),
    ("GET", "/api/filters"),
    ("GET", "/api/backup"),
    ("POST", "/api/backup/import"),
):
    assert dispatch(method, path, {})[0] == 404, (method, path)

# Deleting a companion erases its saved config directory.
# Shared manager-owned password and SSO cookie work on MicroPython.
mesh.auth.set_password("smoke-pass-123")
assert dispatch("GET", "/api/state")[0] == 401
result = dispatch("POST", "/api/session", {"password": "smoke-pass-123"})
assert result[0] == 200, result
token = json.loads(result[2])["token"]
cookie = {"cookie": "mcmpy_session=" + token}
assert dispatch("GET", "/api/state", headers=cookie)[0] == 200
mesh.auth.clear_password()
mesh.reset()
print("MicroPython Companions app smoke test: OK")