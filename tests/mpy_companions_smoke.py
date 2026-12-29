# MicroPython unix-port smoke test for the Companions app.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/companions")

import mcmpy as mesh
from mcmpy import _config as config_mod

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
    return companionsapp.make_companions(
        state_path=ROOT + "/config/apps/companions/state.json",
        asset_dir="apps/companions",
        reset_fn=lambda: None,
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
assert b"mcmpy Companions" in body and b"/app.js" in body and b"Return to manager" in body
assert b'data-nav="messages"' in body and b'data-nav="traffic"' not in body
status, ctype, body, _ = static("/app.js")
assert status == 200 and b"/api/companions" in body and b"sessionStorage" not in body

status, ctype, body = dispatch("GET", "/api/state")[:3]
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "companions" and state["device"]["port"] == 8100
assert state["nodes"] == []
assert state["port_block"] == {"min": 8101, "max": 8199, "next_free": 8101}

result = dispatch("POST", "/api/companions", {"name": "Bot 1"})
assert result[0] == 200, result
added = json.loads(result[2])
assert added["companion"]["id"] == "c1" and added["companion"]["port"] == 8101
assert dispatch("POST", "/api/companions", {"name": "Bad", "port": 5000})[0] == 400
assert dispatch("POST", "/api/companions", {"name": "Dup", "port": 8101})[0] == 400
assert dispatch("GET", "/api/packets")[0] == 404
assert dispatch("GET", "/api/filters")[0] == 404

# More than five companions are accepted by the app (fresh state, six TCP nodes).
mesh.reset()
state_path = ROOT + "/config/apps/companions/state.json"
state_doc = {
    "version": 1,
    "next_seq": 7,
    "setup_done": True,
    "ble_id": "c1",
    "companions": [
        {
            "id": "c%d" % i,
            "config_name": "companion%d" % i,
            "name": "Bot %d" % i,
            "port": 8100 + i,
            "admin": True,
            "read_only": False,
            "allow_secrets": True,
        }
        for i in range(1, 7)
    ],
}
with open(state_path, "w") as f:
    json.dump(state_doc, f)
mgr = make_mgr()
doc = json.loads(dispatch("GET", "/api/state")[2])
assert len(doc["nodes"]) == 6 and all(n["live"] for n in doc["nodes"])
assert doc["port_block"]["next_free"] == 8107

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
