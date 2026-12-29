# MicroPython unix-port smoke test for the Stats app and diagnostics API.
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps")

import mcmpy as mesh
from mcmpy import _config as config_mod, clock

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-stats-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"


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
mesh.reset()
clock.set_unix(1800000000)
from stats import main as statsapp

mgr = statsapp.make_stats(
    reset_fn=lambda: None,
    asset_dir="apps/stats",
)
status, ctype, _body = mgr.dispatch("GET", "/", b"", {})[:3]
assert status == 200 and ctype == "text/html"
assert mgr.dispatch("GET", "/app.js", b"", {})[0] == 200

state = json.loads(mgr.dispatch("GET", "/api/state", b"", {})[2])
assert state["app"]["id"] == "stats"
assert state["app"]["port"] == 8500
assert state["diagnostics"]["active_nodes"] == 0
assert state["diagnostics"]["resources"]["contacts"]["combined_limit"] == 0
assert state["traffic"]["rx_frames"] == 0
assert "tx_queue_limit" in state["radio"]

node = mesh.Companion("stats-smoke", port=None, ble=False)
node.add_channel("#stats", psk=b"secret")
node.add_contact("alice", b"\x03" * 32)
rt = node.runtime
raw_diag = rt.backend.diag()
assert len(raw_diag) == 25
d = rt.diagnostics()
assert d["memory"]["kernel_bytes"] > 0
assert d["resources"]["contacts"]["used"] == 1
assert d["resources"]["contacts"]["limit"] == 255
assert d["resources"]["channels"]["used"] >= 1
state = json.loads(mgr.dispatch("GET", "/api/state", b"", {})[2])
diag = state["diagnostics"]
assert diag["active_nodes"] == 1
assert diag["resources"]["contacts"]["used"] == 1
assert diag["resources"]["contacts"]["combined_limit"] == 255
assert diag["resources"]["channels"]["limit_per_node"] == 255
assert "stats-smoke" not in json.dumps(diag)

node._dispose()
state = json.loads(mgr.dispatch("GET", "/api/state", b"", {})[2])
assert state["diagnostics"]["active_nodes"] == 0
print("mpy stats smoke ok")