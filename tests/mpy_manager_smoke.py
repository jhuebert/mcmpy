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
from mcmpy import power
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

calls = []
svc = manager_mod.ManagerService(
    root=ROOT,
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
assert status == 200 and b"HttpTransport" in payload and b"Web Bluetooth" not in payload
status, payload = call("GET", "/api/info")
assert status == 200 and json.loads(payload)["initialized"] is False
status, _ = call("GET", "/api/files/list?path=/")
assert status == 401
result = svc.dispatch("POST", "/api/setup", json.dumps({"password": "smoke123"}).encode(), {})
assert result[0] == 200
token = json.loads(result[2])["token"]
auth = {"cookie": "mcmpy_session=" + token}
status, payload = call("GET", "/api/info", None, auth)
info = json.loads(payload)
assert status == 200 and info["authenticated"] is True and "sta_ssid" in info["network"], payload
assert info["network"]["mode"] == "sta_ap"
status, payload = call("GET", "/api/state", None, auth)
state = json.loads(payload)
assert state["radio"]["freq_mhz"] == 869.618
assert state["radio"]["bw_khz"] == 62.5
assert state["radio"]["int_thresh"] == 0
assert state["radio"]["agc_reset_interval"] == 0
assert state["radio"]["rx_power_saving"] == "off"
status, payload = call("POST", "/api/radio", {
    "freq_mhz": 915.0, "bw_khz": 125.0, "sf": 9, "cr": 6,
    "tx_power": 17, "preamble": 16, "tx_duty_cycle": 10.0,
    "cad_enabled": False, "int_thresh": 12, "agc_reset_interval": 32,
    "rx_power_saving": "conservative",
}, auth)
assert status == 200, payload
res = json.loads(payload)
assert res["ok"] and res["applied"] is False
assert res["radio"]["freq_khz"] == 915000 and res["radio"]["sf"] == 9
assert res["radio"]["int_thresh"] == 12 and res["radio"]["agc_reset_interval"] == 32
assert res["radio"]["rx_power_saving"] == "conservative"
assert res["radio"]["rx_power_saving_rx_us"] > 0
status, payload = call("POST", "/api/radio", {"sf": 99}, auth)
assert status == 400, payload
status, payload = call("POST", "/api/radio", {"int_thresh": 300}, auth)
assert status == 400, payload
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
assert storage.stat_info(ROOT + "/notes") == (True, 0)
assert storage.stat_info(ROOT + "/notes/a.txt") == (False, len(data))
assert storage.is_dir(ROOT + "/notes") and not storage.is_dir(ROOT + "/notes/a.txt")
assert storage.list_entries(ROOT + "/notes") == [("a.txt", False, len(data))]
assert storage.tree_size(ROOT + "/notes") == len(data)
status, payload = call("GET", "/api/files/list?path=/notes", None, auth)
assert status == 200
entries = json.loads(payload)["entries"]
assert len(entries) == 1 and entries[0]["name"] == "a.txt"
assert entries[0]["size"] == len(data)

# Stage and install a small app through the same endpoints the UI uses.
status, _ = call("POST", "/api/apps/stage", {"id": "smoke"}, auth)
assert status == 200
manifest = json.dumps({
    "id": "smoke", "name": "Smoke", "version": "1.0.0",
    "description": "Smoke app", "api_version": 1, "entry": "main",
    "files": [{"path": "__init__.py"}, {"path": "main.py"}],
}).encode()
for path, content in (("/apps/.staging/smoke/app.json", manifest),
                      ("/apps/.staging/smoke/__init__.py", b""),
                      ("/apps/.staging/smoke/main.py",
                       b"def setup(app):\n    pass\n")):
    status, payload = call("POST", "/api/files/write", {
        "path": path, "offset": 0, "total_size": len(content),
        "data_b64": binascii.b2a_base64(content).decode().strip(),
    }, auth)
    assert status == 200, payload
status, payload = call("POST", "/api/apps/install", {"id": "smoke"}, auth)
assert status == 200 and json.loads(payload)["manifest"]["id"] == "smoke"
status, payload = call("POST", "/api/apps/enable", {"id": "smoke"}, auth)
assert status == 200 and json.loads(payload)["reboot_required"]
assert json.loads(payload)["enabled_apps"] == ["smoke"]
status, payload = call("GET", "/api/apps", None, auth)
assert status == 200
apps = json.loads(payload)
assert apps["apps"][0]["id"] == "smoke" and apps["apps"][0]["size"] > 0
app_size = apps["apps"][0]["size"]
extra = b"extra\n"
status, payload = call("POST", "/api/files/write", {
    "path": "/apps/smoke/extra.txt", "offset": 0, "total_size": len(extra),
    "data_b64": binascii.b2a_base64(extra).decode().strip(),
}, auth)
assert status == 200, payload
status, payload = call("GET", "/api/apps", None, auth)
assert status == 200
assert json.loads(payload)["apps"][0]["size"] == app_size + len(extra)

# Per-app config scope applies through the explicit app context; radio and
# network configs stay global.
dec = _apps.boot_decision(apps_dir=ROOT + "/apps", check_button=False)
assert dec["mode"] == "apps" and dec["apps"][0]["app"] == "smoke"
ctx = mesh.AppContext("smoke", ROOT + "/apps/smoke")
assert ctx.config("settings").path == ROOT + "/config/apps/smoke/settings/"
assert ctx.config_dir() == ROOT + "/config/apps/smoke/"
assert ctx.config_dir("settings") == ROOT + "/config/apps/smoke/settings/"
assert mesh.radio.config().path == ROOT + "/config/radio/"
from mcmpy import net

assert net.config().path == ROOT + "/config/network/"
assert power.config().path == ROOT + "/config/power/"
assert power.wifi_auto_stop() is False
assert power.status()["wifi_boot_window_ms"] == 120000

# Manager WiFi auto-stop setting persists globally; the CLI reports the live
# power status and tuning fields.
status, payload = call("POST", "/api/power", {"wifi_auto_stop": True}, auth)
assert status == 200 and json.loads(payload)["power"]["wifi_auto_stop"] is True, payload
with open(ROOT + "/config/power/config.json") as _f:
    assert json.load(_f)["wifi_auto_stop"] is True
status, payload = call("POST", "/api/power", {"wifi_auto_stop": False}, auth)
assert status == 200 and json.loads(payload)["power"]["wifi_auto_stop"] is False

# Admin CLI exposes mcmpy commands and persisted WiFi settings; mismatch
# firmware commands such as powersaving, poweroff and stats-* are omitted.
rt = Runtime()
assert "wifi_auto_stop" not in rt.run_command("help")
assert rt.run_command("powersaving", role="admin") == "error: unknown command 'powersaving'"
assert rt.run_command("poweroff", role="admin") == "error: unknown command 'poweroff'"
assert rt.run_command("shutdown", role="admin") == "error: unknown command 'shutdown'"
assert rt.run_command("stats-core", role="admin") == "error: unknown command 'stats-core'"
assert rt.run_command("set wifi.ssid SolarNet", role="admin") == "OK"
assert rt.run_command("set wifi.pwd solar-secret", role="admin") == "OK"
assert rt.run_command("set wifi.mode sta", role="admin") == "OK"
assert rt.run_command("get wifi.ssid", role="admin") == "> SolarNet"
assert rt.run_command("get wifi.pwd", role="admin") == "> ***"
assert rt.run_command("get wifi.pwd", role="admin", allow_secrets=True) == "> solar-secret"
assert rt.run_command("set wifi.mode bogus", role="admin") == "Error, mode must be ap, sta or sta_ap"
assert rt.run_command("mcmpy", role="admin") == "mcmpy commands: manager boot, power"
assert "cpu_freq_hz=" in rt.run_command("mcmpy power", role="admin")
assert "wifi_auto_stop=" in rt.run_command("mcmpy power", role="admin")
assert rt.run_command("mcmpy manager boot", role="admin") == "OK - manager mode on next boot"
assert storage.exists(ROOT + "/config/manager/manager.flag")

mesh.reset()
print("MicroPython manager smoke test: OK")
