# MicroPython unix-port smoke test for the BBS app web console and DM node.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "apps/bbs")

import mcmpy as mesh
from mcmpy import _config as config_mod

try:
    import json
except ImportError:
    import ujson as json

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-bbs-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)

import main as bbsapp  # noqa: E402

mesh.reset()
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)
dev = mesh.get_device()
dev.simulate_air = True
resets = []
mgr = bbsapp.make_bbs(
    data_dir=ROOT + "/config/apps/bbs",
    asset_dir="apps/bbs",
    reset_fn=lambda: resets.append(True),
)
node = mgr.node


def dispatch(method, path, doc=None, headers=None):
    body = b"" if doc is None else json.dumps(doc).encode()
    result = mgr.dispatch(method, path, body, headers or {})
    out_headers = result[3] if len(result) == 4 else {}
    payload = result[2]
    if hasattr(payload, "read"):
        payload = payload.read()
    return result[0], result[1], payload, out_headers


def ask(client, text):
    client.runtime.messaging.clear_inbox()
    client.send_dm("bbs", text)
    out = []
    key = client.pubkey.hex()
    for _ in range(160):
        dev.run_for(25, step_ms=5)
        while True:
            msg = client.runtime.next_message()
            if msg is None:
                break
            out.append(msg.text)
        session = mgr.sessions.get(key)
        if out and (session is None or not session.parts):
            dev.run_for(25, step_ms=5)
            while True:
                msg = client.runtime.next_message()
                if msg is None:
                    break
                out.append(msg.text)
            break
    return "\n".join(out)


# Static assets are offline, ETag-enabled and served by the app itself.
status, ctype, body, headers = dispatch("GET", "/")
assert status == 200 and ctype == "text/html", (status, ctype)
assert b"mcmpy BBS" in body and b"/app.js" in body and b"Return to manager" in body
assert headers["Cache-Control"] == "public, no-cache" and "ETag" in headers
assert dispatch("GET", "/", headers={"if-none-match": headers["ETag"]})[0] == 304
status, ctype, body, _ = dispatch("GET", "/style.css")
assert status == 200 and ctype == "text/css" and b".room-layout" in body
status, ctype, app_js, _ = dispatch("GET", "/app.js")
assert status == 200 and b"McmpyUI" in app_js
assert b"Mail contents are hidden here" in app_js and b"sessionStorage" not in app_js
assert b"Access and sign-in" not in app_js and b"settings-logout" not in app_js
status, ctype, body, headers = dispatch("GET", "/mcmpy-ui.js")
assert status == 200 and ctype == "application/javascript" and len(body) > 0
assert headers.get("Content-Encoding") in (None, "gzip")

# Open access works, then the shared manager password protects every API route.
dev.start(0)
alice = mesh.Companion("alice", port=None, ble=False)
node.add_contact("alice", alice.pubkey)
alice.add_contact("bbs", node.pubkey)
assert "Welcome, alice" in ask(alice, "REGISTER alice mpy-pass-1234")
bob = mesh.Companion("bob", port=None, ble=False)
node.add_contact("bob", bob.pubkey)
bob.add_contact("bbs", node.pubkey)
assert "Welcome, bob" in ask(bob, "REGISTER bob mpy-pass-1234")

status, ctype, body, _ = dispatch("GET", "/api/state")
assert status == 200
state = json.loads(body)
assert state["app"]["id"] == "bbs" and state["app"]["port"] == 8300
assert state["open_access"] is True
assert [u["name"] for u in state["users"]] == ["alice", "bob"]
assert "mpy-pass-1234" not in body.decode()

mesh.auth.set_password("smoke-pass-123")
assert dispatch("GET", "/api/state")[0] == 401
status, ctype, body, headers = dispatch("POST", "/api/session", {"password": "smoke-pass-123"})
assert status == 200, body
token = json.loads(body)["token"]
assert "Set-Cookie" in headers and "HttpOnly" in headers["Set-Cookie"]
cookie = {"cookie": "mcmpy_session=" + token}
status, ctype, body, _ = dispatch("GET", "/api/state", headers=cookie)
assert status == 200
state = json.loads(body)
bob_id = [u["id"] for u in state["users"] if u["name"] == "bob"][0]
alice_id = [u["id"] for u in state["users"] if u["name"] == "alice"][0]

# Room and account operations persist and are visible to DM clients.
status, ctype, body, _ = dispatch(
    "POST",
    "/api/rooms",
    {"name": "MpyRoom", "description": "Smoke room", "min_level": 10},
    cookie,
)
assert status == 200, body
room_id = json.loads(body)["room"]["id"]
status, ctype, body, _ = dispatch(
    "POST", "/api/users/%d/validate" % bob_id, {}, cookie
)
assert status == 200, body
assert "Logged in as bob (user)" in ask(bob, "WHOAMI")
status, ctype, body, _ = dispatch(
    "PUT", "/api/users/%d" % bob_id, {"display_name": "Bobby"}, cookie
)
assert status == 200, body
assert [u["display"] for u in json.loads(body)["state"]["users"] if u["name"] == "bob"] == ["Bobby"]
status, ctype, body, _ = dispatch(
    "PUT", "/api/users/%d" % alice_id, {"level": 10}, cookie
)
assert status == 400 and b"last Sysop" in body, body
status, ctype, body, _ = dispatch(
    "POST", "/api/users/%d/password-reset" % bob_id, {}, cookie
)
assert status == 200, body
temp = json.loads(body)["temp_password"]
assert len(temp) == 10 and temp.encode() not in json.dumps(json.loads(body)["state"]).encode()

# Public messages are readable and moderatable. Mail contents stay hidden.
assert "Now in: Lobby" in ask(alice, "C Lobby")
assert "Type . to send" in ask(alice, "E hello from radio")
assert "Message posted." in ask(alice, ".")
status, ctype, body, _ = dispatch(
    "GET", "/api/rooms/%d/messages" % 1, headers=cookie
)
assert status == 200 and json.loads(body)["messages"][0]["body"] == "hello from radio"
mid = json.loads(body)["messages"][0]["id"]
mgr._post_message(2, "alice", "private smoke body", to="bob")
status, ctype, body, _ = dispatch(
    "GET", "/api/rooms/%d/messages" % 2, headers=cookie
)
assert status == 403 and b"hidden" in body
assert dispatch("DELETE", "/api/rooms/2/messages/%d" % mid, headers=cookie)[0] == 403
status, ctype, body, _ = dispatch(
    "DELETE", "/api/rooms/%d/messages/%d" % (1, mid), headers=cookie
)
assert status == 200, body
assert json.loads(body)["state"]["stats"]["public_messages"] == 0
status, ctype, body, _ = dispatch("GET", "/api/state", headers=cookie)
text = body.decode()
assert "private smoke body" not in text and "mpy-pass-1234" not in text
assert "smoke-pass-123" not in text

# Policy, activity, SSE and manual advert routes work on MicroPython.
status, ctype, body, _ = dispatch(
    "POST", "/api/policy", {"require_verify": False, "guest_room": "MpyRoom"}, cookie
)
assert status == 200, body
state = json.loads(body)["state"]
assert state["policy"]["require_verify"] is False
assert state["policy"]["guest_room"] == "MpyRoom"
status, ctype, body, _ = dispatch("GET", "/api/events?since=0", headers=cookie)
assert status == 200 and b"event: state" in body and b"event: activity" in body
assert b"private smoke body" not in body
status, ctype, body, _ = dispatch("GET", "/api/activity", headers=cookie)
assert status == 200 and json.loads(body)["activity"]
status, ctype, body, _ = dispatch("DELETE", "/api/activity", headers=cookie)
assert status == 200 and json.loads(body)["state"]["activity"] == []

sent = []


class FakeResult:
    success = True


def fake_advert(**kwargs):
    sent.append(kwargs)
    return FakeResult()


node.send_advert = fake_advert
status, ctype, body, _ = dispatch("POST", "/api/advert", {}, cookie)
assert status == 200 and json.loads(body)["success"] is True
assert sent == [{"flood": True}]

status, ctype, body, _ = dispatch("POST", "/api/manager", {}, cookie)
assert status == 200 and mgr.pending_manager is True
mgr.reboot_now()
assert resets == [True] and mgr.pending_manager is False

# Reload keeps accounts, rooms and policy while RAM-only activity and sessions clear.
mesh.reset()
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)
mgr = bbsapp.make_bbs(
    data_dir=ROOT + "/config/apps/bbs",
    asset_dir="apps/bbs",
    reset_fn=lambda: None,
)
node = mgr.node
status, ctype, body, _ = dispatch("GET", "/api/state", headers=cookie)
assert status == 200
state = json.loads(body)
assert [r["name"] for r in state["rooms"] if r["name"] == "MpyRoom"]
assert state["policy"]["guest_room"] == "MpyRoom"
assert state["activity"] == [] and state["sessions"] == []

print("MicroPython BBS smoke test: OK")
