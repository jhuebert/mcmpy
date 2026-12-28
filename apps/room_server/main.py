# MeshCore-compatible room server built as a "fancy" headless Companion.
#
# Wire protocol matches MeshCore room servers:
#   * advert type ADV_TYPE_ROOM
#   * room login ANON_REQ: timestamp, sync_since, password
#   * login response: server timestamp, RESP_SERVER_LOGIN_OK, keepalive,
#     admin/guest flag, permissions, random blob, firmware level
#   * logged-in clients post plain contact text (auto-ACKed)
#   * unseen posts are pushed as signed plain text with the author's 4-byte
#     pubkey prefix and acknowledged by the client
#
# The last 32 posts live in RAM (same ring size as MeshCore's room server).
# Identity/config live under /config/apps/room_server/room/ because the app
# runs with its own config scope. The node is a Companion, so it
# does not auto-advertise: call room.send_advert() (or the built-in "advert"
# CLI command) when you want it to announce itself, or add your own @mesh.every
# advert timer. Change the passwords before deploying.
#
# Runs as the "room_server" app (app.json + this main.py). Developers can
# still copy main.py to /main.py for a quick legacy deploy.
import os
import struct

import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy import clock

ROOM_NAME = "Room Server"
ADMIN_PASSWORD = "password"
GUEST_PASSWORD = "hello"
ALLOW_READ_ONLY = False

MAX_POSTS = 32
MAX_POST_TEXT_LEN = 151  # MeshCore room server: 160 - 9 byte signed header
POST_SYNC_DELAY_SECONDS = 2
PUSH_TIMEOUT_MS = 12000
PUSH_MAX_FAILURES = 3

PERM_GUEST = 0
PERM_READ_ONLY = 1
PERM_READ_WRITE = 2
PERM_ADMIN = 3
FIRMWARE_VER_LEVEL = 1


def _unique_time(state):
    now = int(clock.now_seconds()) & 0xFFFFFFFF
    if now <= state["last_ts"]:
        now = (state["last_ts"] + 1) & 0xFFFFFFFF
    state["last_ts"] = now
    return now


def make_room(app=None):
    create = app.Companion if app is not None else mesh.Companion
    room = create("room", port=None, ble=False, adv_type=mesh.ADV_TYPE_ROOM)
    room.name(ROOM_NAME)
    room.admin_password(ADMIN_PASSWORD)
    room.advert_loc_policy(2)

    state = {
        "posts": [],
        "clients": {},
        "pending": {},
        "last_ts": 0,
        "next_id": 1,
        "sequence": 0,
    }

    def store_post(author, text):
        text = (text or "").replace("\r", " ").replace("\n", " ").strip()
        if not text:
            return None
        post = {
            "id": state["next_id"],
            "author": bytes(author),
            "text": text[:MAX_POST_TEXT_LEN],
            "ts": _unique_time(state),
            "queued_ms": room.now_ms(),
        }
        state["next_id"] += 1
        state["posts"].append(post)
        if len(state["posts"]) > MAX_POSTS:
            del state["posts"][0 : len(state["posts"]) - MAX_POSTS]
        return post

    def login_permissions(password):
        if room.check_admin_password(password):
            return PERM_ADMIN
        if password == GUEST_PASSWORD:
            return PERM_READ_WRITE
        if ALLOW_READ_ONLY:
            return PERM_GUEST
        return None

    @room.listen(
        flt.Events.REQUEST,
        when=flt.ValueMatch(flt.Field.REQUEST_ANON, flt.Operator.IS, True),
    )
    def on_request(ctx):
        req = ctx.source
        ctx.claim()
        data = bytes(req.get("data", b""))
        if len(data) < 4:
            return
        sync_since = struct.unpack_from("<I", data, 0)[0]
        password = data[4:].split(b"\x00")[0].decode("utf-8", "replace")
        sender_ts = int(req.get("tag", 0)) & 0xFFFFFFFF
        peer = bytes(req["peer"])
        client = state["clients"].get(peer)
        if password == "" and client is not None:
            # Blank password for an already-known ACL client keeps its state.
            perm = client["permissions"]
        else:
            perm = login_permissions(password)
            if perm is None:
                return  # invalid password: MeshCore rooms stay silent
            if client is not None and sender_ts <= client.get("last_login_ts", 0):
                return  # replay
            if room.contact_find(peer) is None:
                room.add_contact("client-" + peer[:4].hex(), peer, type=0)
            if client is not None and client.get("pending_ack"):
                state["pending"].pop(client["pending_ack"], None)
            client = {
                "permissions": perm,
                "sync_since": sync_since,
                "last_login_ts": sender_ts,
                "last_msg_ts": 0,
                "pending_ack": 0,
                "pending_ts": 0,
                "pending_at": 0,
                "failures": 0,
            }
            state["clients"][peer] = client
        server_ts = _unique_time(state)
        perm_flag = 1 if perm == PERM_ADMIN else (2 if perm == PERM_GUEST else 0)
        try:
            rnd = os.urandom(4)
        except Exception:
            state["sequence"] = (state["sequence"] + 1) & 0xFFFFFFFF
            rnd = struct.pack("<I", state["sequence"])
        body = bytes(
            (mesh.RESP_SERVER_LOGIN_OK, 0, perm_flag, perm)
        ) + rnd + bytes((FIRMWARE_VER_LEVEL,))
        room.send_response(peer, server_ts, body, request=req)

    def _accept_message(client, msg):
        ts = int(msg.timestamp) & 0xFFFFFFFF
        if ts <= client.get("last_msg_ts", 0):
            return False
        client["last_msg_ts"] = ts
        return True

    @room.listen(
        flt.Events.MESSAGE,
        when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
    )
    def on_message(ctx):
        msg = ctx.source
        client = state["clients"].get(msg.pubkey)
        if msg.txt_type in (mesh.TXT_TYPE_CLI_COMMAND, mesh.TXT_TYPE_CLI_DATA):
            if client is None or client["permissions"] != PERM_ADMIN:
                return
            if not _accept_message(client, msg):
                return
            out = room.run_command(msg.text, admin=True, role="admin")
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
            out = (out or "")[:MAX_POST_TEXT_LEN + 9]
            if out:
                room.send_message(
                    msg.pubkey, out, txt_type=mesh.TXT_TYPE_CLI_DATA
                )
            return
        if msg.txt_type != mesh.TXT_TYPE_PLAIN:
            return
        if client is None or (client["permissions"] & 3) < PERM_READ_WRITE:
            return
        if not _accept_message(client, msg):
            return
        store_post(msg.pubkey, msg.text)

    def push_posts():
        now_ms = room.now_ms()
        for pubkey, client in list(state["clients"].items()):
            if client["pending_ack"]:
                if now_ms - client["pending_at"] >= PUSH_TIMEOUT_MS:
                    state["pending"].pop(client["pending_ack"], None)
                    client["pending_ack"] = 0
                    client["failures"] += 1
                continue
            if client["failures"] >= PUSH_MAX_FAILURES:
                continue
            for post in state["posts"]:
                if post["author"] == pubkey:
                    continue
                if post["ts"] <= client["sync_since"]:
                    continue
                if now_ms < post["queued_ms"] + POST_SYNC_DELAY_SECONDS * 1000:
                    continue
                res = room.send_message(
                    pubkey,
                    post["text"],
                    txt_type=mesh.TXT_TYPE_SIGNED_PLAIN,
                    attempt=client["failures"] & 3,
                    timestamp=post["ts"],
                    signed_prefix=post["author"][:4],
                )
                if res.success:
                    client["pending_ack"] = res.ack
                    client["pending_ts"] = post["ts"]
                    client["pending_at"] = now_ms
                    state["pending"][res.ack] = pubkey
                break

    @room.listen(flt.Events.ACK)
    def on_ack(ctx):
        ev = ctx.source
        if not ev.get("matched"):
            return
        ack = int(ev.get("ack", 0)) & 0xFFFFFFFF
        pubkey = state["pending"].pop(ack, None)
        if pubkey is None:
            return
        client = state["clients"].get(pubkey)
        if client is None or client["pending_ack"] != ack:
            return
        client["pending_ack"] = 0
        client["failures"] = 0
        if client["pending_ts"] > client["sync_since"]:
            client["sync_since"] = client["pending_ts"]

    @room.command("room.post", role="admin")
    def room_post(ctx):
        post = store_post(room.pubkey, ctx.args)
        ctx.reply(("OK #%d" % post["id"]) if post is not None else "ERR empty message")

    if app is not None:
        app.every(seconds=1, fn=push_posts)
    else:
        mesh.every(seconds=1, fn=push_posts)
    return room


def setup(app):
    make_room(app=app)
