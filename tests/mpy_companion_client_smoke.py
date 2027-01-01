# MicroPython unix-port smoke test for local companion attachments and the
# Companion Client app backend.
import asyncio
import json
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/companion_client")

import mcmpy as mesh
from mcmpy import _config as config_mod

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-companion-client-" + _suffix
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
mesh.clock._set_now_ms(0)

node = mesh.Companion("cc-smoke", port=51210, admin=False, read_only=True, allow_secrets=False)
hidden = mesh.Companion("cc-hidden")
entries = mesh.local_companions()
assert len(entries) == 1, entries
entry = entries[0]
assert entry["name"] == "cc-smoke" and entry["port"] == 51210
assert entry["read_only"] and not entry["allow_secrets"] and not entry["allow_cli"]
pub = entry["pubkey"]


async def test_local():
    client = await mesh.open_local_companion(pub)
    client.send(bytes((1, 3, 0, 0, 0, 0, 0, 0)))
    frame = await client.read_frame()
    assert frame[0] == 5, frame
    client.send(bytes((8,)) + b"blocked")
    frame = await client.read_frame()
    assert frame[0] == 1 and frame[1] == 1, frame
    client.close()
    for _ in range(100):
        if not node.runtime.has_companion():
            break
        await asyncio.sleep(0.01)
    assert not node.runtime.has_companion()


asyncio.run(test_local())

import main as clientapp

mgr = clientapp.make_companion_client(asset_dir="apps/companion_client", reset_fn=lambda: None)

def static(path):
    result = mgr.dispatch("GET", path, b"", {})
    body = result[2]
    if hasattr(body, "read"):
        body = body.read()
    return result[0], result[1], body


status, ctype, html = static("/")
assert status == 200 and ctype == "text/html"
assert b"mcmpy Companion Client" in html
assert b"/mcmpy-ui.css" in html and b"/mcmpy-ui.js" in html
assert b'id="mcTopbar"' in html and b'id="mcNav"' in html
assert b"/client.js" in html and b"/fonts/" not in html
status, ctype, js = static("/app.js")
assert status == 200 and b"/api/bridge" in js
for marker in (b"McmpyUI.authFlow(", b"McmpyUI.topbar(", b"McmpyUI.nav(", b"McmpyUI.dialog("):
    assert marker in js, marker
assert b"sessionStorage" not in js and b"localStorage" not in js
assert static("/client.js")[0] == 200
assert static("/style.css")[0] == 200
assert static("/mcmpy-ui.js")[0] == 200
assert static("/mcmpy-icons.svg")[0] == 200

status, _ctype, body = mgr.dispatch("GET", "/api/state", b"", {})[:3]
assert status == 200
state = json.loads(body)
assert state["app"]["id"] == "companion_client" and state["app"]["port"] == 8700
assert state["webui_auth"] is False and state["manager_managed_auth"] is True
assert len(state["companions"]) == 1

status, _ctype, body = mgr.dispatch(
    "POST", "/api/bridge", json.dumps({"pubkey": pub}).encode(), {}
)[:3]
assert status == 200, body
bridge = json.loads(body)
assert bridge["token"] and bridge["companion"]["name"] == "cc-smoke"
mgr.close_all()
result = mgr.dispatch("POST", "/api/bridge", json.dumps({"pubkey": "00"}).encode(), {})
assert result[0] == 404, result
print("mpy companion client smoke ok")