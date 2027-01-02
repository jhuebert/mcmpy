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
    config_root=ROOT + "/config/apps/repeater/",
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
assert status == 200 and b"/api/filters" in body and b"/api/packets" in body
assert b"sessionStorage" not in body and b"Advanced console" not in body

status, ctype, body = dispatch("GET", "/api/state")[:3]
assert status == 200, body
state = json.loads(body)
assert state["app"]["id"] == "repeater" and state["device"]["port"] == 8000
assert state["repeater"]["live"] is True and "nodes" not in state
assert state["repeater"]["admin_password_is_default"] is True
assert state["packets"]["seq"] == 0

status, ctype, body = dispatch("POST", "/api/repeater", {"name": "Smoke Repeater"})[:3]
assert status == 200 and json.loads(body)["name"] == "Smoke Repeater", body
status, ctype, body = dispatch("POST", "/api/repeater", {"admin_password": "smoke-admin"})[:3]
assert status == 200 and json.loads(body)["admin_password_is_default"] is False, body
assert b"smoke-admin" not in dispatch("GET", "/api/state")[2]
for mode in ("zero", "flood"):
    status, ctype, body = dispatch("POST", "/api/advert", {"mode": mode})[:3]
    assert status == 200 and json.loads(body)["flood"] is (mode == "flood"), body
assert dispatch("POST", "/api/advert", {"mode": "bad"})[0] == 400

status, ctype, body = dispatch("GET", "/api/filters")[:3]
assert status == 200, body
filters = json.loads(body)
assert filters["revision"] == 1
doc = {
    "version": 1,
    "rules_enabled": True,
    "monitor": False,
    "rules": [
        {
            "id": "r1",
            "name": "Drop raw",
            "enabled": True,
            "action": "drop",
            "match": {"types": ["raw_custom"]},
            "probability": 100,
            "throttle_s": 0,
        }
    ],
    "services": {
        "advert_limiter": {"enabled": False, "hours": 0},
        "dead_pair": {"enabled": False},
    },
}
status, ctype, body = dispatch(
    "PUT", "/api/filters", {"revision": 1, "document": doc}
)[:3]
assert status == 200, body
assert json.loads(body)["revision"] == 2
status, ctype, body = dispatch(
    "POST", "/api/filters/channels", {"revision": 2, "name": "#test"}
)[:3]
assert status == 200, body
assert json.loads(body)["channels"][0]["derived"] is True

raw = mesh.build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"hi")
mgr.repeater.runtime.backend.inject_rx(raw, -20, -70, 100)
mgr.repeater.runtime.step(100)
status, ctype, body = dispatch("GET", "/api/packets")[:3]
assert status == 200, body
packets = json.loads(body)
assert packets["seq"] == 1 and packets["packets"][0]["outcome"] == "blocked", packets
assert packets["packets"][0]["decisions"][0]["name"] == "Drop raw"

for method, path in (
    ("GET", "/api/events"),
    ("POST", "/api/setup"),
    ("GET", "/api/backup"),
):
    assert dispatch(method, path, {})[0] == 404, (method, path)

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
