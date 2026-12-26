# MicroPython unix-port smoke test for manager mode, app install and app-scoped configs.
import binascii
import hashlib
import json
import os
import sys

sys.path.insert(0, "sdk")

import mcmpy as mesh
from mcmpy import _apps
from mcmpy import _config as config_mod
from mcmpy import _manager as manager_mod
from mcmpy import storage
from mcmpy._runtime import Runtime

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-manager-" + _suffix
os.mkdir(ROOT)
config_mod._CONFIG_ROOT = ROOT + "/config"
config_mod._set_app_id(None)

calls = []
svc = manager_mod.ManagerService(
    root=ROOT,
    features={"wifi": False, "ble": True},
    reset_fn=lambda: calls.append(1),
    manager_port=8080,
)


def call(method, path, body=None, headers=None):
    raw = b"" if body is None else json.dumps(body).encode()
    result = svc.dispatch(method, path, raw, headers or {})
    status, payload = result[0], result[2]
    return status, payload


status, payload = call("GET", "/")
assert status == 200 and b"mcmpy Manager" in payload and b"style.css" in payload
status, payload = call("GET", "/style.css")
assert status == 200 and b".file-shell" in payload
result = svc.dispatch("GET", "/style.css", b"", {})
etag = result[3]["ETag"]
assert result[3]["Cache-Control"] == "public, no-cache"
status, payload = call("GET", "/style.css", None, {"If-None-Match": etag})
assert status == 304 and payload == b""
status, payload = call("GET", "/favicon.svg")
assert status == 200 and b"<svg" in payload
status, payload = call("GET", "/app.js")
assert status == 200 and b"Web Bluetooth" in payload
status, payload = call("GET", "/api/info")
assert status == 200 and json.loads(payload)["initialized"] is False
status, _ = call("GET", "/api/files/list?path=/")
assert status == 401
status, _ = call("POST", "/api/setup", {"password": "smoke123"})
assert status == 200
auth = {"x-mcmpy-password": "smoke123"}
status, payload = call("GET", "/api/info", None, auth)
info = json.loads(payload)
assert status == 200 and info["authenticated"] is True and "sta_ssid" in info["network"], payload
assert info["network"]["mode"] == "sta_ap"

status, payload = call("POST", "/api/files/mkdir", {"path": "/notes"}, auth)
assert status == 200, payload
data = b"hello micro manager\n"
digest = binascii.hexlify(hashlib.sha256(data).digest()).decode()
status, payload = call("POST", "/api/files/write", {
    "path": "/notes/a.txt",
    "offset": 0,
    "total_size": len(data),
    "data_b64": binascii.b2a_base64(data).decode().strip(),
    "sha256": digest,
}, auth)
result = json.loads(payload)
assert status == 200 and result["final"] and result["sha256"] == digest, payload
status, payload = call("GET", "/api/files/read?path=/notes/a.txt&offset=0&length=64", None, auth)
assert status == 200
assert binascii.a2b_base64(json.loads(payload)["data_b64"]) == data

# Stage and install a small app through the same endpoints the UI uses.
status, _ = call("POST", "/api/apps/stage", {"id": "smoke"}, auth)
assert status == 200
manifest = json.dumps({
    "id": "smoke", "name": "Smoke", "version": "1.0.0",
    "description": "Smoke app", "api_version": 1, "entry": "main", "features": [],
    "files": [{"path": "main.py"}],
}).encode()
for path, content in (("/apps/.staging/smoke/app.json", manifest),
                      ("/apps/.staging/smoke/main.py", b"import mcmpy\n")):
    status, payload = call("POST", "/api/files/write", {
        "path": path, "offset": 0, "total_size": len(content),
        "data_b64": binascii.b2a_base64(content).decode().strip(),
    }, auth)
    assert status == 200, payload
status, payload = call("POST", "/api/apps/install", {"id": "smoke"}, auth)
assert status == 200 and json.loads(payload)["manifest"]["id"] == "smoke"
status, payload = call("POST", "/api/apps/activate", {"id": "smoke"}, auth)
assert status == 200 and json.loads(payload)["reboot_required"]

# App config scope applies to Config and node configs, while radio stays global.
dec = _apps.boot_decision(apps_dir=ROOT + "/apps", legacy_main=ROOT + "/none", check_button=False)
assert dec["mode"] == "app" and dec["app"] == "smoke"
config_mod._set_app_id("smoke")
assert mesh.Config("settings").path == ROOT + "/config/apps/smoke/settings/"
assert mesh.app_config_dir() == ROOT + "/config/apps/smoke/"
assert mesh.app_config_dir("settings") == ROOT + "/config/apps/smoke/settings/"
assert mesh.radio.config().path == ROOT + "/config/radio/"
from mcmpy import net

assert net.config().path == ROOT + "/config/network/"

# BLE manager line protocol uses the same dispatcher and password.
from mcmpy import ble_manager

ble = ble_manager.BleManagerService(svc)
req = {"id": 7, "method": "GET", "path": "/api/apps", "password": "smoke123"}
res = json.loads(ble.handle_line(json.dumps(req).encode()))
assert res["id"] == 7 and res["status"] == 200
apps = json.loads(binascii.a2b_base64(res["body_b64"]))["apps"]
assert apps[0]["id"] == "smoke" and apps[0]["active"]

config_mod._set_app_id(None)
mesh.reset()

rt = Runtime()
assert "mcmpy" in rt.run_command("help")
assert rt.run_command("mcmpy") == "mcmpy commands: manager boot"
assert rt.run_command("mcmpy manager bogus").startswith("error: unknown mcmpy command")
assert rt.run_command("mcmpy manager boot") == "OK - manager mode on next boot"
assert storage.exists(ROOT + "/config/manager/manager.flag")
dec = _apps.boot_decision(apps_dir=ROOT + "/apps", legacy_main=ROOT + "/none", check_button=False)
assert dec["mode"] == "manager" and dec["reason"] == "flag"
print("MicroPython manager smoke test: OK")
