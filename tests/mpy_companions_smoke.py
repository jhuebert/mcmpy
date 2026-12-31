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
assert b"mcmpy Companions" in body and b"/app.js" in body and b"Return to manager" in body
assert b'data-nav="companions"' in body and b'data-nav="backup"' in body
assert b'data-nav="messages"' not in body and b'data-nav="network"' not in body
status, ctype, body, _ = static("/app.js")
assert status == 200 and b"/api/companions" in body and b"/api/backup" in body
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
):
    assert dispatch(method, path, {})[0] == 404, (method, path)

# Deleting a companion erases its saved config directory.
_cfg_dir = ROOT + "/config/apps/companions/companion1"
_mkdirs(_cfg_dir)
with open(_cfg_dir + "/config.json", "w") as _f:
    _f.write("{}\n")
result = dispatch("DELETE", "/api/companions/c1", {})
assert result[0] == 200, result
assert json.loads(result[2])["config_erased"]
assert not storage.exists(_cfg_dir + "/config.json")

# More than five companions are accepted by the app (fresh state, six TCP nodes).
mesh.reset()
state_path = ROOT + "/config/apps/companions/state.json"
state_doc = {
    "version": 1,
    "next_seq": 7,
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
result = dispatch("POST", "/api/nodes/c1/ble-pin", {"pin": 654321})
assert result[0] == 200, result
result = dispatch("POST", "/api/nodes/c1/advert", {"mode": "zero"})
assert result[0] == 200, result
_cfg_dir = ROOT + "/config/apps/companions/companion1"
_mkdirs(_cfg_dir + "/nested")
with open(_cfg_dir + "/config.json", "wb") as _f:
    _f.write(b'{"name": "Restored Bot"}\n')
with open(_cfg_dir + "/nested/blob.bin", "wb") as _f:
    _f.write(b"\x00\xff\x01")
with open(_cfg_dir + "/config.json.tmp", "wb") as _f:
    _f.write(b"temp")
backup = json.loads(dispatch("GET", "/api/backup")[2])
assert backup["format"] == "mcmpy-companions-backup" and len(backup["state"]["companions"]) == 6
assert "companion1/config.json" in backup["files"]
assert "companion1/nested/blob.bin" in backup["files"]
assert "companion1/config.json.tmp" not in backup["files"]
with open(_cfg_dir + "/config.json", "wb") as _f:
    _f.write(b"tampered")
_stale = ROOT + "/config/apps/companions/companion9/config.json"
_mkdirs(ROOT + "/config/apps/companions/companion9")
with open(_stale, "wb") as _f:
    _f.write(b"stale")
result = dispatch("POST", "/api/backup/import", backup)
assert result[0] == 200, result
assert json.loads(result[2])["files_restored"] >= 2
assert mgr.nodes == {}
assert not storage.exists(_stale)
assert storage.read_file(_cfg_dir + "/config.json") == b'{"name": "Restored Bot"}\n'
assert storage.read_file(_cfg_dir + "/nested/blob.bin") == b"\x00\xff\x01"
assert not storage.exists(_cfg_dir + "/config.json.tmp")
assert dispatch("POST", "/api/backup/import", {"state": backup["state"], "files": {"../bad": ""}})[0] == 400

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