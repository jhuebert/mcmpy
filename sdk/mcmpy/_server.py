"""MeshCore repeater/room protocol server behavior.

Attached to a ``Repeater`` runtime so it behaves like MeshCore's
``simple_repeater`` firmware for logged-in clients: ANON_REQ login and
discovery requests, authenticated REQ status/telemetry/owner/ACL/neighbours,
remote admin CLI over TXT_TYPE_CLI_COMMAND/CLI_DATA, and node discovery
control traffic.
"""

import os
import struct

from . import clock as _clock
from . import storage as _storage
from ._config import ACL_FILENAME, config_file_path
from ._model import OUT_PATH_UNKNOWN, Packet, decode_path_len, encode_path_len, path_byte_len
from ._constants import (
    PAYLOAD_CONTROL,
    PERM_ACL_ADMIN,
    PERM_ACL_GUEST,
    PERM_ACL_READ_ONLY,
    PERM_ACL_ROLE_MASK,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_FLOOD,
    VERSION,
)
from .messaging import (
    ADV_TYPE_REPEATER,
    REQ_TYPE_GET_ACCESS_LIST,
    REQ_TYPE_GET_NEIGHBOURS,
    REQ_TYPE_GET_OWNER_INFO,
    REQ_TYPE_GET_STATUS,
    REQ_TYPE_GET_TELEMETRY_DATA,
    REQ_TYPE_KEEP_ALIVE,
    REQ_TYPE_SUBSCRIBE,
    REQ_TYPE_UNSUBSCRIBE,
    RESP_SERVER_LOGIN_OK,
    ReplyEchoGuard,
    is_valid_utf8_text_and_padding,
    TXT_TYPE_CLI_COMMAND,
    TXT_TYPE_CLI_DATA,
    TXT_TYPE_PLAIN,
)

FIRMWARE_VER_LEVEL = 2

ANON_REQ_TYPE_REGIONS = 0x01
ANON_REQ_TYPE_OWNER = 0x02
ANON_REQ_TYPE_BASIC = 0x03

CTL_TYPE_NODE_DISCOVER_REQ = 0x80
CTL_TYPE_NODE_DISCOVER_RESP = 0x90

MIN_LOCAL_ADVERT_INTERVAL = 60
MAX_ACL_CLIENTS = 32
REPLAY_BOOT_SLACK = 10


def _rand4():
    try:
        return bytes(os.urandom(4))
    except Exception:
        return struct.pack("<I", int(_clock.now_seconds()) & 0xFFFFFFFF)


class RepeaterServer:
    def __init__(self, node):
        self.node = node
        self.runtime = node.runtime
        self.clients = {}
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        self._replay_floor = now - REPLAY_BOOT_SLACK if now > REPLAY_BOOT_SLACK else 0
        self._login_fail_start = 0
        self._login_fail_count = 0
        self._pending_discover_tag = 0
        self._pending_discover_until = 0
        self._anon_window_start = 0
        self._anon_count = 0
        self._discover_window_start = 0
        self._discover_count = 0
        self._acl_path = config_file_path(node.config().path, ACL_FILENAME)
        self._reply_echo = ReplyEchoGuard()
        self._load_acl()

    def _rate_allow(self, attr_prefix, maximum, secs):
        now = int(self.runtime.now_seconds())
        start = getattr(self, attr_prefix + "_window_start")
        count = getattr(self, attr_prefix + "_count")
        if now < start + secs:
            count += 1
            setattr(self, attr_prefix + "_count", count)
            return count <= maximum
        setattr(self, attr_prefix + "_window_start", now)
        setattr(self, attr_prefix + "_count", 1)
        return True

    def _anon_allow(self):
        return self._rate_allow("_anon", 4, 180)

    def _discover_allow(self):
        return self._rate_allow("_discover", 4, 120)

    @staticmethod
    def _new_client(pubkey, permissions=0, last_activity=0, replay_floor=0):
        floor = int(replay_floor or 0) & 0xFFFFFFFF
        return {
            "pubkey": pubkey,
            "permissions": permissions,
            "shared_login": False,
            "last_timestamp": floor,
            "last_req_timestamp": floor,
            "last_activity": last_activity,
            "out_path_len": 0xFF,
            "out_path": b"",
            "sync_since": 0,
            "shared_secret": b"",
        }

    def _login_fail_blocked(self):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        return (
            self._login_fail_count >= 4
            and now < self._login_fail_start + 180
        )

    def _login_fail_note(self):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        if now < self._login_fail_start + 180:
            self._login_fail_count += 1
        else:
            self._login_fail_start = now
            self._login_fail_count = 1

    def _drop_client(self, pub):
        if pub in self.clients:
            del self.clients[pub]
            self.runtime.telemetry.clear_subscriber(pub)
            return True
        return False

    def _make_room_for_client(self, shared):
        if len(self.clients) < MAX_ACL_CLIENTS:
            return True
        # Evict the least recently active unsaved/shared entry first. Shared
        # logins never evict saved grants; an admin grant may evict the oldest
        # non-admin saved entry when no unsaved entry exists.
        oldest_unsaved = None
        oldest_saved = None
        for pub, client in self.clients.items():
            perms = int(client.get("permissions", 0))
            if (perms & PERM_ACL_ROLE_MASK) == PERM_ACL_ADMIN:
                continue
            activity = int(client.get("last_activity", 0) or 0)
            if perms == 0 or client.get("shared_login"):
                if oldest_unsaved is None or activity < int(oldest_unsaved[1].get("last_activity", 0) or 0):
                    oldest_unsaved = (pub, client)
            elif not shared:
                if oldest_saved is None or activity < int(oldest_saved[1].get("last_activity", 0) or 0):
                    oldest_saved = (pub, client)
        victim = oldest_unsaved if oldest_unsaved is not None else (None if shared else oldest_saved)
        if victim is None:
            return False
        return self._drop_client(victim[0])

    # -- ACL persistence ---------------------------------------------------

    def _load_acl(self):
        path = self._acl_path
        if not path:
            return
        data = _storage.load_json(path, None)
        if not isinstance(data, list):
            return
        for item in data:
            try:
                pub = bytes.fromhex(item["pubkey"])
                if len(pub) != 32:
                    continue
                validator = getattr(self.runtime.backend, "is_small_order", None)
                if validator is not None and validator(pub):
                    continue
                perms = int(item.get("permissions", 0)) & 0xFF
                client = self._new_client(
                    pub, perms, int(item.get("last_activity", 0))
                )
                out_path_len = int(item.get("out_path_len", 0xFF)) & 0xFF
                out_path = bytes.fromhex(item.get("out_path", "") or "")
                if out_path_len == OUT_PATH_UNKNOWN:
                    out_path = b""
                else:
                    decoded = decode_path_len(out_path_len)
                    if decoded is None or len(out_path) != decoded[0] * decoded[1]:
                        out_path_len = OUT_PATH_UNKNOWN
                        out_path = b""
                client.update({
                    "last_timestamp": max(int(item.get("last_timestamp", 0)), self._replay_floor),
                    "last_req_timestamp": max(
                        int(item.get("last_req_timestamp", 0)), self._replay_floor
                    ),
                    "out_path_len": out_path_len,
                    "out_path": out_path,
                    "sync_since": int(item.get("sync_since", 0)),
                })
                self.clients[pub] = client
                if self.runtime.contact_find(pub) is None:
                    self.runtime.add_contact(
                        pub,
                        "client-" + pub[:4].hex(),
                        0,
                        0,
                        last_seen=client["last_activity"] or int(self.runtime.now_seconds()),
                        out_path=client["out_path"],
                        out_path_len=client["out_path_len"],
                    )
            except Exception:
                continue

    def _save_acl(self):
        path = self._acl_path
        if not path:
            return
        entries = []
        for pub, client in self.clients.items():
            if client.get("shared_login"):
                continue
            if not client.get("permissions"):
                continue
            entries.append(
                {
                    "pubkey": pub.hex(),
                    "permissions": int(client["permissions"]) & 0xFF,
                    "last_timestamp": int(client.get("last_timestamp", 0)),
                    "last_req_timestamp": int(client.get("last_req_timestamp", 0)),
                    "last_activity": int(client.get("last_activity", 0)),
                    "out_path_len": int(client.get("out_path_len", 0xFF)),
                    "out_path": bytes(client.get("out_path", b"")).hex(),
                    "sync_since": int(client.get("sync_since", 0)),
                }
            )
        try:
            _storage.save_json(path, entries)
        except Exception:
            pass

    def acl_snapshot(self):
        """Return persisted ACL clients as plain dicts (pubkey as bytes)."""
        out = []
        for pub, client in self.clients.items():
            if not int(client.get("permissions", 0) or 0):
                continue
            out.append(
                {
                    "pubkey": bytes(pub),
                    "permissions": int(client["permissions"]) & 0xFF,
                    "shared_login": bool(client.get("shared_login", False)),
                    "last_activity": int(client.get("last_activity", 0) or 0),
                    "last_timestamp": int(client.get("last_timestamp", 0) or 0),
                    "out_path_len": int(client.get("out_path_len", 0xFF)),
                }
            )
        out.sort(key=lambda c: c["pubkey"])
        return out

    def remove_acl_client(self, pubkey):
        """Remove one ACL client by exact pubkey and persist the ACL."""
        pub = bytes(pubkey)
        if pub not in self.clients:
            return False
        del self.clients[pub]
        self.runtime.telemetry.clear_subscriber(pub)
        self._save_acl()
        return True

    def _client_for(self, pubkey):
        client = self.clients.get(bytes(pubkey))
        if client is None:
            return None
        return client

    def _touch_contact(self, pub, timestamp, reset_path=False, persist=True):
        contact = self.runtime.contact_find(pub)
        if contact is None:
            self.runtime.add_contact(
                pub,
                "client-" + pub[:4].hex(),
                0,
                0,
                last_seen=timestamp,
                out_path=b"",
                out_path_len=0xFF,
                mark_dirty=persist,
            )
        elif reset_path:
            self.runtime.set_contact_meta(
                pub, out_path_len=0xFF, out_path=b"", mark_dirty=persist
            )
        else:
            self.runtime.set_contact_meta(
                pub, last_advert=contact.last_advert, mark_dirty=persist
            )
        if persist:
            self.runtime.mark_dirty()

    # -- ANON_REQ handling -------------------------------------------------

    def handle_anon_request(self, req):
        if not req:
            return None
        data = bytes(req.get("data", b""))
        if not data:
            return None
        peer = bytes(req.get("peer", b""))
        if len(peer) != 32:
            return None
        is_flood = bool(req.get("is_flood", True))
        sender_ts = int(req.get("tag", 0)) & 0xFFFFFFFF
        first = data[0]
        if first == 0 or first >= 0x20:
            return self._handle_login(peer, data, sender_ts, is_flood)
        if first not in (ANON_REQ_TYPE_REGIONS, ANON_REQ_TYPE_OWNER, ANON_REQ_TYPE_BASIC):
            return None
        if is_flood:
            return None
        # Discovery request data: subtype + reply_path_len + reply_path.
        if len(data) < 2:
            return None
        enc = data[1]
        decoded = decode_path_len(enc)
        if decoded is None:
            return None
        hs, cnt = decoded
        nbytes = hs * cnt
        if nbytes > 64 or len(data) < 2 + nbytes:
            return None
        if not self._anon_allow():
            return None
        req["_reply_path_enc"] = enc
        req["_reply_path"] = bytes(data[2 : 2 + nbytes])
        if first == ANON_REQ_TYPE_REGIONS:
            return self._anon_regions(sender_ts)
        if first == ANON_REQ_TYPE_OWNER:
            return self._anon_owner(sender_ts)
        return self._anon_basic(sender_ts)

    def _handle_login(self, peer, data, sender_ts, is_flood):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        if not is_valid_utf8_text_and_padding(data, allow_extended=False):
            return None
        raw_password = data.split(b"\x00", 1)[0]
        try:
            password = raw_password.decode("utf-8", "replace")
        except Exception:
            password = ""
        client = self.clients.get(peer)
        blank_acl = password == ""
        should_save = False
        if blank_acl and client is not None:
            if sender_ts <= int(client.get("last_timestamp", 0)):
                return None
            perms = int(client.get("permissions", 0))
            shared = bool(client.get("shared_login", False))
            client["last_timestamp"] = sender_ts
            client["last_req_timestamp"] = sender_ts
            client["last_activity"] = now
        else:
            if client is None and self._login_fail_blocked():
                return None
            perms = None
            if self.node.check_admin_password(password):
                perms = PERM_ACL_ADMIN
            elif self.runtime.read_only_password and password == self.runtime.read_only_password:
                perms = PERM_ACL_READ_ONLY
            elif self.runtime.guest_password and password == self.runtime.guest_password:
                perms = PERM_ACL_GUEST
            elif password == "" and self.runtime.guest_password == "":
                # MeshCore repeater treats a blank guest password as guest access.
                perms = PERM_ACL_GUEST
            if perms is None:
                self._login_fail_note()
                return None
            shared = perms != PERM_ACL_ADMIN
            if client is not None:
                if sender_ts <= int(client.get("last_timestamp", 0)):
                    return None
            elif sender_ts <= self._replay_floor:
                return None
            old_role = int(client.get("permissions", 0)) & PERM_ACL_ROLE_MASK if client else -1
            old_shared = bool(client.get("shared_login", False)) if client else False
            if client is None:
                if not self._make_room_for_client(shared):
                    return None
                client = self._new_client(peer, 0, now, self._replay_floor)
                self.clients[peer] = client
                should_save = True
            new_role = perms & PERM_ACL_ROLE_MASK
            if shared:
                # Shared logins never overwrite saved grants and never lower a
                # role already held by a shared session.
                if old_role < 0 or (
                    (old_role == 0 and old_shared)
                    or (old_shared and new_role > old_role)
                ):
                    client["permissions"] = perms & 0xFF
                    client["shared_login"] = True
                    should_save = False
                elif old_shared and new_role < old_role:
                    pass
            else:
                if old_role != PERM_ACL_ADMIN or old_shared or client.get("permissions") != perms:
                    should_save = True
                client["permissions"] = perms & 0xFF
                client["shared_login"] = False
            client["last_timestamp"] = sender_ts
            client["last_req_timestamp"] = sender_ts
            client["last_activity"] = now
        if is_flood:
            client["out_path_len"] = 0xFF
            client["out_path"] = b""
        transient = bool(client.get("shared_login"))
        self._touch_contact(peer, now, reset_path=is_flood, persist=not transient)
        if should_save:
            self._save_acl()
        effective_perms = int(client.get("permissions", 0)) & 0xFF
        server_ts = int(self.runtime.messaging._timestamp()) & 0xFFFFFFFF
        body = bytes(
            (
                RESP_SERVER_LOGIN_OK,
                0,
                1 if (effective_perms & PERM_ACL_ROLE_MASK) == PERM_ACL_ADMIN else 0,
                effective_perms,
            )
        ) + _rand4() + bytes((FIRMWARE_VER_LEVEL,))
        return struct.pack("<I", server_ts) + body

    # -- region helpers ----------------------------------------------------

    def _region_entries(self):
        return list(getattr(self.node, "regions", []))

    def _denied_regions(self):
        raw = self.runtime.kv_get("sys.region_denied")
        if not raw:
            return set()
        try:
            return set(x for x in bytes(raw).decode().split(",") if x)
        except Exception:
            return set()

    def _set_denied_regions(self, denied):
        val = ",".join(sorted(denied)).encode()
        if val:
            self.runtime.kv_set("sys.region_denied", val)
        else:
            self.runtime.kv_del("sys.region_denied")

    def _find_region(self, target):
        if target == "*":
            return "*"
        prefix = target[1:] if target.startswith("#") else target
        partial = None
        for name, _key in self._region_entries():
            short = name[1:] if name.startswith("#") else name
            if short == prefix:
                return name
            if short.startswith(prefix):
                partial = name
        return partial

    def _find_region_exact(self, target):
        if target == "*":
            return "*"
        short_target = target[1:] if target.startswith("#") else target
        for name, _key in self._region_entries():
            short = name[1:] if name.startswith("#") else name
            if short == short_target:
                return name
        return None

    def _region_home(self):
        raw = self.runtime.kv_get("sys.region_home")
        if not raw:
            return "*"
        try:
            name = bytes(raw).decode()
        except Exception:
            return "*"
        if name == "*":
            return "*"
        if self._find_region_exact(name) is not None:
            return name
        return "*"

    def _allowed_region_names(self):
        denied = self._denied_regions()
        names = []
        if "*" not in denied:
            names.append("*")
        for name, _key in self._region_entries():
            if name in denied:
                continue
            short = name[1:] if name.startswith("#") else name
            if short and short not in names:
                names.append(short)
        return names

    def _anon_regions(self, sender_ts):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        out = bytearray()
        for name in self._allowed_region_names():
            raw = name.encode("utf-8", "replace")
            sep = b"," if out else b""
            if len(out) + len(sep) + len(raw) > 160:
                break
            out.extend(sep)
            out.extend(raw)
        return struct.pack("<II", sender_ts, now) + bytes(out)

    def _anon_owner(self, sender_ts):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        text = ("%s\n%s" % (self.node.name(), self.runtime.owner_info or "")).encode(
            "utf-8", "replace"
        )
        return struct.pack("<II", sender_ts, now) + text

    def _anon_basic(self, sender_ts):
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        features = 0
        if not getattr(self.runtime, "_forwarding_enabled", True):
            features |= 0x80
        return struct.pack("<II", sender_ts, now) + bytes((features,))

    # -- authenticated REQ handling ---------------------------------------

    def _status_bytes(self):
        return self.runtime.messaging._generic_status_payload(self.runtime)

    def _telemetry_scope(self, req):
        raw = req.get("raw") if req else None
        if raw:
            try:
                pkt = Packet(raw)
                if pkt.transport:
                    name = self.runtime._resolve_region(pkt)
                    if name is not None and name != "*":
                        key = self.runtime._regions.get(name)
                        if key is not None and len(key) >= 16 and any(key[:16]):
                            return name, bytes(key[:16])
            except Exception:
                pass
        name = str(getattr(self.runtime, "default_scope_name", "") or "")
        if name == "*":
            return name, b""
        key = bytes(getattr(self.runtime, "default_scope_key", b"") or b"")
        if len(key) >= 16 and any(key[:16]):
            return name, key[:16]
        if name:
            for region_name, region_key in self._region_entries():
                if region_name == name:
                    return name, bytes(region_key[:16])
        return name, b""

    def _telemetry_deliver(self, identity, push_tag, timestamp, lpp, scope_key):
        client = self._client_for(identity)
        out_path = None
        out_path_len = None
        if client is not None:
            out_path = bytes(client.get("out_path", b"") or b"")
            out_path_len = int(client.get("out_path_len", 0xFF))
        return self.runtime.messaging._send_response_push(
            identity,
            push_tag,
            timestamp,
            lpp,
            scope_key=scope_key,
            out_path=out_path,
            out_path_len=out_path_len,
        )

    def _handle_request(self, req):
        if not req:
            return None
        peer = bytes(req.get("peer", b""))
        client = self._client_for(peer)
        if client is None:
            return None
        data = bytes(req.get("data", b""))
        if not data:
            return None
        tag = int(req.get("tag", 0)) & 0xFFFFFFFF
        if tag <= int(client.get("last_req_timestamp", 0)):
            return None
        perms = int(client.get("permissions", 0))
        role = perms & PERM_ACL_ROLE_MASK
        req_type = data[0]
        req_args = data[1:]
        if req_type in (
            REQ_TYPE_GET_TELEMETRY_DATA,
            REQ_TYPE_SUBSCRIBE,
            REQ_TYPE_UNSUBSCRIBE,
        ):
            scope = self._telemetry_scope(req) if req_type == REQ_TYPE_SUBSCRIBE else None
            outcome = self.runtime.telemetry.handle_request(
                data,
                tag=tag,
                repeater=True,
                identity=peer,
                permissions=perms,
                scope=scope,
                deliver=self._telemetry_deliver,
                budget=self.runtime.telemetry.response_budget_for_request(req.get("raw")),
            )
            if not outcome.is_reply:
                return None
            client["last_req_timestamp"] = tag
            client["last_activity"] = int(self.runtime.now_seconds()) & 0xFFFFFFFF
            return outcome.payload
        payload = None
        if req_type == REQ_TYPE_GET_STATUS:
            payload = self._status_bytes()
        elif req_type == REQ_TYPE_KEEP_ALIVE:
            payload = b""
        elif req_type == REQ_TYPE_GET_OWNER_INFO:
            payload = ("%s\n%s\n%s" % (
                VERSION,
                self.node.name(),
                self.runtime.owner_info or "",
            )).encode("utf-8", "replace")
        elif req_type == REQ_TYPE_GET_ACCESS_LIST:
            if role != PERM_ACL_ADMIN:
                return None
            if len(req_args) >= 2 and (req_args[0] != 0 or req_args[1] != 0):
                return None
            # Leave room for the 4-byte tag, cipher/MAC and, on a flooded
            # reply, the embedded return path plus PATH header bytes.
            max_entries_bytes = 172
            raw = req.get("raw")
            if raw:
                try:
                    rpkt = Packet(raw)
                    if rpkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
                        max_entries_bytes = max(0, 170 - path_byte_len(
                            encode_path_len(rpkt.path_hash_size, rpkt.path_hash_count)
                        ))
                except Exception:
                    pass
            out = bytearray()
            for pub, c in self.clients.items():
                if not c.get("permissions"):
                    continue
                if len(out) + 7 > max_entries_bytes:
                    break
                out.extend(pub[:6])
                out.append(int(c["permissions"]) & 0xFF)
            payload = bytes(out)
        elif req_type == REQ_TYPE_GET_NEIGHBOURS:
            payload = self._neighbours_reply(req_args)
        if payload is None:
            return None
        client["last_req_timestamp"] = tag
        client["last_activity"] = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        return struct.pack("<I", tag) + payload

    def handle_request(self, req):
        return self._handle_request(req)

    def _neighbours_reply(self, req_args):
        if len(req_args) < 6:
            return None
        if req_args[0] != 0:
            return None
        count = req_args[1]
        offset = struct.unpack_from("<H", req_args, 2)[0]
        order_by = req_args[4]
        prefix_len = min(req_args[5], 32)
        now_up = int(_clock.uptime_seconds())
        entries = []
        for info in getattr(self.runtime, "neighbors", {}).values():
            secs_ago = self.runtime.neighbor_age_seconds(info, now_up)
            entries.append(
                (
                    bytes(info["pubkey"]),
                    int(secs_ago),
                    int(info.get("snr_q4", 0)) & 0xFF,
                )
            )
        if order_by == 0:
            entries.sort(key=lambda e: e[1])
        elif order_by == 1:
            entries.sort(key=lambda e: e[1], reverse=True)
        elif order_by == 2:
            entries.sort(key=lambda e: e[2] if e[2] < 128 else e[2] - 256, reverse=True)
        elif order_by == 3:
            entries.sort(key=lambda e: e[2] if e[2] < 128 else e[2] - 256)
        total = len(entries)
        out = bytearray()
        results = 0
        for i in range(count):
            idx = i + offset
            if idx >= total:
                break
            if len(out) + prefix_len + 5 > 130:
                break
            pub, secs_ago, snr = entries[idx]
            out.extend(pub[:prefix_len])
            out.extend(struct.pack("<I", secs_ago))
            out.append(snr)
            results += 1
        return struct.pack("<HH", total, results) + bytes(out)

    # -- remote CLI over TXT ----------------------------------------------

    def text_gate(self, peer, txt_type):
        client = self._client_for(peer)
        if client is None:
            return False
        if (int(client.get("permissions", 0)) & PERM_ACL_ROLE_MASK) != PERM_ACL_ADMIN:
            return False
        return txt_type in (TXT_TYPE_PLAIN, TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND)

    def echoes_reply(self, plaintext):
        return self._reply_echo.matches(plaintext)

    def note_invalid_text(self, peer, txt_type):
        try:
            self.runtime._log_error(
                "invalid_text",
                ValueError("invalid text payload from %s" % bytes(peer)[:2].hex()),
            )
        except Exception:
            pass

    def handle_text(self, req):
        if not req:
            return False
        contact = req.get("contact")
        if contact is None:
            return False
        client = self._client_for(contact.pubkey)
        if client is None:
            return False
        role = int(client.get("permissions", 0)) & PERM_ACL_ROLE_MASK
        txt_type = int(req.get("txt_type", 0))
        if role != PERM_ACL_ADMIN:
            return False
        if txt_type not in (TXT_TYPE_PLAIN, TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND):
            return False
        plaintext = req.get("plaintext")
        if plaintext is not None and self._reply_echo.matches(plaintext):
            return False
        text = req.get("text", "") or ""
        ts = int(req.get("timestamp", 0)) & 0xFFFFFFFF
        if ts < int(client.get("last_timestamp", 0)):
            return False
        is_retry = ts == int(client.get("last_timestamp", 0))
        client["last_timestamp"] = ts
        client["last_activity"] = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        if is_retry:
            return True
        reply = self.execute_cli(text, ts)
        self.runtime.messaging.send_cli_data(
            contact, reply, avoid_timestamp=ts, echo_guard=self._reply_echo
        )
        return True

    # -- node discovery control -------------------------------------------

    def handle_control(self, req):
        data = bytes(req.get("data", b""))
        if not data:
            return
        if int(req.get("route", 2)) not in (2, 3) or int(req.get("path_hash_count", 0)) != 0:
            return
        if (data[0] & 0x80) == 0:
            return
        ctl = data[0] & 0xF0
        if ctl == CTL_TYPE_NODE_DISCOVER_REQ and len(data) >= 6:
            if not getattr(self.runtime, "_forwarding_enabled", True):
                return
            if self.node.advert_interval() == 0 and self.node.flood_advert_interval() == 0:
                return
            if not self._discover_allow():
                return
            filter_mask = data[1]
            tag = struct.unpack_from("<I", data, 2)[0]
            since = struct.unpack_from("<I", data, 6)[0] if len(data) >= 10 else 0
            if not (filter_mask & (1 << ADV_TYPE_REPEATER)):
                return
            if int(getattr(self.runtime, "discovery_mod_timestamp", 0)) < since:
                return
            prefix_only = bool(data[0] & 0x01)
            pub = bytes(self.runtime.pubkey)
            snr_q4 = int(req.get("snr_q4", 0)) & 0xFF
            payload = bytes((CTL_TYPE_NODE_DISCOVER_RESP | ADV_TYPE_REPEATER, snr_q4))
            payload += struct.pack("<I", tag)
            payload += pub[:8] if prefix_only else pub
            try:
                delay = int.from_bytes(os.urandom(2), "little") % 2001
            except Exception:
                delay = (tag * 73) % 2001
            try:
                self.runtime.send(
                    payload,
                    route=2,
                    payload_type=PAYLOAD_CONTROL,
                    delay_ms=delay,
                )
            except Exception:
                pass
        elif ctl == CTL_TYPE_NODE_DISCOVER_RESP and len(data) >= 6:
            node_type = data[0] & 0x0F
            if node_type != ADV_TYPE_REPEATER:
                return
            if len(data) < 38:
                return
            tag = struct.unpack_from("<I", data, 2)[0]
            if not self._pending_discover_tag or tag != self._pending_discover_tag:
                return
            if self.runtime.now_ms > self._pending_discover_until:
                self._pending_discover_tag = 0
                return
            pub = bytes(data[6:38])
            if pub == bytes(self.runtime.pubkey):
                return
            now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
            try:
                self.runtime.put_neighbor(
                    pub,
                    {
                        "pubkey": pub,
                        "advert_timestamp": now,
                        "heard_timestamp": now,
                        "heard_uptime_s": int(_clock.uptime_seconds()),
                        "snr_q4": int(req.get("snr_q4", 0)),
                    },
                )
            except Exception:
                pass

    def send_discover_request(self):
        tag = int(self.runtime.now_ms ^ 0x5A5A5A5A) & 0xFFFFFFFF
        if not tag:
            tag = 1
        self._pending_discover_tag = tag
        self._pending_discover_until = self.runtime.now_ms + 60000
        payload = bytes((CTL_TYPE_NODE_DISCOVER_REQ, 1 << ADV_TYPE_REPEATER))
        payload += struct.pack("<II", tag, 0)
        try:
            self.runtime.send(payload, route=2, payload_type=PAYLOAD_CONTROL)
        except Exception:
            pass

    # -- CLI implementation ------------------------------------------------

    def _format_region_tree(self):
        denied = self._denied_regions()
        home = self._region_home()
        star = "*"
        if home == "*":
            star += "^"
        if "*" not in denied:
            star += " F"
        lines = [star]
        for name, _key in self._region_entries():
            short = name[1:] if name.startswith("#") else name
            line = " " + short
            if home == name:
                line += "^"
            if name not in denied:
                line += " F"
            lines.append(line)
        return "\n".join(lines)

    def _region_command(self, line):
        parts = line.split()
        if len(parts) == 1:
            return self._format_region_tree()
        sub = parts[1]
        if sub == "def":
            # Flat fallback: add every token as a region (hierarchy not modeled).
            for tok in parts[2:]:
                name = tok.split("|")[0].split(",")[0]
                if name and name != "*":
                    self.node.add_region(name)
            return self._format_region_tree()
        if sub == "put" and len(parts) >= 3:
            if len(parts) >= 4 and self._find_region(parts[3]) is None:
                return "Err - unknown parent"
            self.node.add_region(parts[2])
            denied = self._denied_regions()
            if parts[2] in denied:
                denied.discard(parts[2])
                self._set_denied_regions(denied)
            return "OK - (flood allowed)"
        if sub == "remove" and len(parts) >= 3:
            found = self._find_region_exact(parts[2])
            if found is None:
                return "Err - not found"
            self.node.remove_region(found)
            denied = self._denied_regions()
            if found in denied:
                denied.discard(found)
                self._set_denied_regions(denied)
            if self._region_home() == found:
                self.runtime.kv_del("sys.region_home")
            return "OK"
        if sub in ("allowf", "denyf") and len(parts) >= 3:
            found = self._find_region(parts[2])
            if found is None:
                return "Err - unknown region"
            denied = self._denied_regions()
            if sub == "denyf":
                denied.add(found)
            else:
                denied.discard(found)
            self._set_denied_regions(denied)
            self.runtime.persist_settings()
            return "OK"
        if sub == "get" and len(parts) >= 3:
            found = self._find_region(parts[2])
            if found is None:
                return "Err - unknown region"
            denied = self._denied_regions()
            if found == "*":
                return " *" if "*" in denied else " * F"
            return (" %s" % found) if found in denied else (" %s F" % found)
        if sub == "default":
            if len(parts) == 2:
                return " default scope is %s" % (self.runtime.default_scope_name or "<null>")
            name = parts[2]
            if name == "<null>":
                self.runtime.default_scope_name = ""
                self.runtime.default_scope_key = b"\x00" * 16
                self.runtime.kv_del("sys.scope")
                self.runtime.persist_settings()
                return " default scope is now <null>"
            found = self._find_region(name)
            if found is None:
                self.node.add_region(name)
                found = self._find_region(name)
            if found is None:
                return "Err - region table full"
            denied = self._denied_regions()
            if found in denied:
                denied.discard(found)
                self._set_denied_regions(denied)
            if found == "*":
                self.runtime.default_scope_name = "*"
                self.runtime.default_scope_key = b"\x00" * 16
            else:
                key = None
                for n, k in self._region_entries():
                    if n == found:
                        key = k
                        break
                if key is None:
                    return "Err - region table full"
                self.runtime.default_scope_name = found
                self.runtime.default_scope_key = key
            self.runtime.kv_set("sys.scope", found.encode())
            self.runtime.persist_settings()
            return " default scope is now %s" % found
        if sub == "home":
            if len(parts) == 2:
                return " home is %s" % self._region_home()
            found = self._find_region(parts[2])
            if found is None:
                return "Err - unknown region"
            if found == "*":
                self.runtime.kv_del("sys.region_home")
            else:
                self.runtime.kv_set("sys.region_home", found.encode())
            self.runtime.persist_settings()
            return " home is now %s" % found
        if sub == "save":
            self.runtime.persist_settings()
            return "OK"
        if sub == "list":
            if len(parts) < 3 or parts[2] not in ("allowed", "denied"):
                return "Err - use 'allowed' or 'denied'"
            denied = self._denied_regions()
            if parts[2] == "allowed":
                names = self._allowed_region_names()
            else:
                names = []
                if "*" in denied:
                    names.append("*")
                for name, _key in self._region_entries():
                    if name in denied:
                        short = name[1:] if name.startswith("#") else name
                        if short and short not in names:
                            names.append(short)
            return ",".join(names) if names else "-none-"
        if sub == "load":
            return ""
        return "Err - ??"
    def _neighbors_text(self):
        now_up = int(_clock.uptime_seconds())
        entries = []
        for info in getattr(self.runtime, "neighbors", {}).values():
            secs = self.runtime.neighbor_age_seconds(info, now_up)
            entries.append((secs, info))
        entries.sort(key=lambda e: (e[0], bytes(e[1]["pubkey"])))
        lines = []
        for secs, info in entries[:8]:
            lines.append("%s:%d:%d" % (bytes(info["pubkey"])[:4].hex(), secs, int(info.get("snr_q4", 0))))
        return "\n".join(lines) if lines else "-none-"

    def execute_cli(self, command, sender_timestamp=0):
        prefix = ""
        command = (command or "").strip()
        if len(command) > 4 and command[2] == "|":
            prefix = command[:3]
            command = command[3:].strip()
        reply = self._execute_cli(command, sender_timestamp)
        if prefix:
            return prefix + (reply or "")
        return reply

    def _execute_cli(self, command, sender_timestamp):
        rt = self.runtime
        if command == "advert":
            rt.after(1.5, lambda: self.node.send_advert(flood=True))
            return "OK - Advert sent"
        if command.startswith("clock"):
            if command == "clock sync":
                if sender_timestamp > int(_clock.now_seconds()):
                    rt.set_clock(sender_timestamp + 1)
                    return "OK - clock set: %s - %s UTC" % (
                        _clock.hms()[:5],
                        _clock.dmy(),
                    )
                return "ERR: clock cannot go backwards"
            return rt._firmware_cli("clock")
        if command.startswith("setperm "):
            parts = command[8:].split()
            if len(parts) < 2:
                return "Err - bad params"
            try:
                pub = bytes.fromhex(parts[0])
                perms = int(parts[1], 0) & 0xFF
            except Exception:
                return "Err - bad params"
            if len(pub) < 1:
                return "Err - bad pubkey"
            if (perms & PERM_ACL_ROLE_MASK) == PERM_ACL_GUEST:
                existing = None
                for p, c in self.clients.items():
                    if p.startswith(pub):
                        existing = p
                        break
                if existing is None:
                    return "Err - invalid params"
                self._drop_client(existing)
                self._save_acl()
                return "OK"
            if len(pub) != 32:
                return "Err - invalid params"
            validator = getattr(self.runtime.backend, "is_small_order", None)
            if validator is not None and validator(pub):
                return "Err - invalid params"
            client = self.clients.get(pub)
            if client is None:
                if not self._make_room_for_client(False):
                    return "Err - table full"
                client = self._new_client(
                    pub, perms, int(rt.now_seconds()) & 0xFFFFFFFF, self._replay_floor
                )
                self.clients[pub] = client
            else:
                client["permissions"] = perms
                client["shared_login"] = False
            self._save_acl()
            return "OK"
        if command == "get acl":
            out = []
            for pub, c in self.clients.items():
                if not c.get("permissions"):
                    continue
                out.append("%02X %s" % (int(c["permissions"]), pub.hex()))
            return "\n".join(out)
        if command.startswith("region"):
            return self._region_command(command)
        if command == "neighbors":
            return self._neighbors_text()
        if command.startswith("neighbor.remove "):
            arg = command[16:].strip()
            try:
                prefix = bytes.fromhex(arg) if arg else b""
            except Exception:
                return "ERR: bad pubkey"
            for pub in list(getattr(rt, "neighbors", {}).keys()):
                if not prefix or pub.startswith(prefix):
                    del rt.neighbors[pub]
            return "OK"
        if command == "discover.neighbors":
            self.send_discover_request()
            return "OK - Discover sent"
        if command in ("help", "?"):
            return "get/set/region/neighbors/advert/password/ver/board/role/clock/reboot/mcmpy"
        out = rt._firmware_cli(command, admin=True)
        if out is not None:
            return out
        # Allow user-registered @node.command handlers and runtime CLI.
        out = self.node.run_command(command, admin=True, role="admin")
        if out and not out.startswith("error: unknown command"):
            return out
        return "Unknown command"
