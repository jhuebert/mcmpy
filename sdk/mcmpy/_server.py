"""MeshCore repeater/room protocol server behavior.

Attached to a ``Repeater`` runtime so it behaves like MeshCore's
``simple_repeater`` firmware for logged-in clients: ANON_REQ login and
discovery requests, authenticated REQ status/telemetry/owner/ACL/neighbours,
remote admin CLI over TXT_TYPE_CLI_COMMAND/CLI_DATA, and node discovery
control traffic.
"""

import json
import os
import struct

from . import clock as _clock
from . import radio as _radio
from . import storage as _storage
from ._constants import (
    PAYLOAD_CONTROL,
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
    TXT_TYPE_CLI_COMMAND,
    TXT_TYPE_CLI_DATA,
    TXT_TYPE_PLAIN,
)

PERM_GUEST = 0
PERM_READ_ONLY = 1
PERM_READ_WRITE = 2
PERM_ADMIN = 3
PERM_ROLE_MASK = 3
FIRMWARE_VER_LEVEL = 2

ANON_REQ_TYPE_REGIONS = 0x01
ANON_REQ_TYPE_OWNER = 0x02
ANON_REQ_TYPE_BASIC = 0x03

CTL_TYPE_NODE_DISCOVER_REQ = 0x80
CTL_TYPE_NODE_DISCOVER_RESP = 0x90

TELEM_PERM_BASE = 0x01
TELEM_PERM_LOCATION = 0x02
TELEM_PERM_ENVIRONMENT = 0x04

MIN_LOCAL_ADVERT_INTERVAL = 60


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
        self._pending_discover_tag = 0
        self._pending_discover_until = 0
        self._anon_window_start = 0
        self._anon_count = 0
        self._discover_window_start = 0
        self._discover_count = 0
        self._acl_path = self._derive_acl_path(node.config.path)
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
    def _derive_acl_path(path):
        if not path:
            return None
        if path.endswith(".json"):
            return path[:-5] + ".acl.json"
        return path + ".acl.json"

    # -- ACL persistence ---------------------------------------------------

    def _load_acl(self):
        path = self._acl_path
        if not path:
            return
        try:
            if not _storage._exists(path):
                return
            raw = _storage.read_file(path)
            data = json.loads(raw.decode())
        except Exception:
            return
        if not isinstance(data, list):
            return
        for item in data:
            try:
                pub = bytes.fromhex(item["pubkey"])
                if len(pub) != 32:
                    continue
                perms = int(item.get("permissions", 0)) & 0xFF
                client = {
                    "pubkey": pub,
                    "permissions": perms,
                    "shared_login": False,
                    "last_timestamp": int(item.get("last_timestamp", 0)),
                    "last_req_timestamp": int(item.get("last_req_timestamp", 0)),
                    "last_activity": int(item.get("last_activity", 0)),
                    "out_path_len": int(item.get("out_path_len", 0xFF)),
                    "out_path": bytes.fromhex(item.get("out_path", "") or ""),
                    "sync_since": int(item.get("sync_since", 0)),
                    "shared_secret": b"",
                }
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
            _storage.atomic_write(path, json.dumps(entries).encode() + b"\n")
        except Exception:
            pass

    def _client_for(self, pubkey):
        client = self.clients.get(bytes(pubkey))
        if client is None:
            return None
        return client

    def _touch_contact(self, pub, timestamp, reset_path=False):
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
            )
        elif reset_path:
            self.runtime.set_contact_meta(pub, out_path_len=0xFF, out_path=b"")
        else:
            self.runtime.set_contact_meta(pub, last_advert=contact.last_advert)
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
        if enc >= 0xC0:
            return None
        hs = (enc >> 6) + 1
        cnt = enc & 0x3F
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
        raw_password = data.split(b"\x00", 1)[0]
        try:
            password = raw_password.decode("utf-8", "replace")
        except Exception:
            password = ""
        client = self.clients.get(peer)
        blank_acl = password == ""
        if blank_acl and client is not None:
            perms = int(client.get("permissions", 0))
            shared = bool(client.get("shared_login", False))
            client["last_activity"] = now
        else:
            perms = None
            if self.node.check_admin_password(password):
                perms = PERM_ADMIN
            elif self.runtime.read_only_password and password == self.runtime.read_only_password:
                perms = PERM_READ_ONLY
            elif self.runtime.guest_password and password == self.runtime.guest_password:
                perms = PERM_GUEST
            elif password == "" and self.runtime.guest_password == "":
                # MeshCore repeater treats a blank guest password as guest access.
                perms = PERM_GUEST
            if perms is None:
                return None
            shared = perms != PERM_ADMIN
            if client is not None:
                if sender_ts <= int(client.get("last_timestamp", 0)):
                    return None
            if client is None:
                client = {
                    "pubkey": peer,
                    "permissions": 0,
                    "shared_login": False,
                    "last_timestamp": 0,
                    "last_req_timestamp": 0,
                    "last_activity": now,
                    "out_path_len": 0xFF,
                    "out_path": b"",
                    "sync_since": 0,
                    "shared_secret": b"",
                }
                self.clients[peer] = client
            if (not shared) or int(client.get("permissions", 0)) == 0 or client.get("shared_login"):
                client["permissions"] = perms & 0xFF
                client["shared_login"] = shared
            client["last_timestamp"] = sender_ts
            client["last_activity"] = now
        if is_flood:
            client["out_path_len"] = 0xFF
            client["out_path"] = b""
        self._touch_contact(peer, now, reset_path=is_flood)
        if not shared:
            self._save_acl()
        server_ts = int(self.runtime.messaging._timestamp()) & 0xFFFFFFFF
        body = bytes(
            (
                RESP_SERVER_LOGIN_OK,
                0,
                1 if (perms & PERM_ROLE_MASK) == PERM_ADMIN else 0,
                perms & 0xFF,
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
        text = ",".join(self._allowed_region_names())[:160].encode("utf-8", "replace")
        return struct.pack("<II", sender_ts, now) + text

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
        rt = self.runtime
        st = rt.stats()
        uptime = (rt.now_ms // 1000) & 0xFFFFFFFF
        snr_q4 = max(-32768, min(32767, int(round(rt.messaging.last_snr * 4))))
        rssi = max(-32768, min(32767, int(rt.messaging.last_rssi)))
        return struct.pack(
            "<HHhhIIIIIIIIHhHHII",
            int(rt.battery_mv) & 0xFFFF,
            0,
            0,
            rssi,
            st["rx_total"] & 0xFFFFFFFF,
            st["tx_total"] & 0xFFFFFFFF,
            (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF,
            uptime,
            st["tx_total"] & 0xFFFFFFFF,
            0,
            st["rx_valid"] & 0xFFFFFFFF,
            st["rx_direct_forwarded"] & 0xFFFFFFFF,
            min(len(rt.errors()), 0xFFFF),
            snr_q4,
            st["rx_dup"] & 0xFFFF,
            0,
            0,
            0,
        )

    def _telemetry_bytes(self, req_args, perms):
        rt = self.runtime
        inverse = req_args[0] if req_args else 0
        perm_mask = (~inverse) & 0xFF
        if (perms & PERM_ROLE_MASK) == PERM_GUEST:
            perm_mask = 0
        mv = int(rt.battery_mv)
        if mv < 0:
            mv = 0
        elif mv > 655350:
            mv = 655350
        out = bytearray(bytes((1, 0x74)) + struct.pack(">H", mv // 10))
        if perm_mask & TELEM_PERM_ENVIRONMENT:
            extra = getattr(rt, "telemetry_lpp", b"") or b""
            out.extend(bytes(extra))
        return bytes(out)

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
        role = perms & PERM_ROLE_MASK
        req_type = data[0]
        req_args = data[1:]
        payload = None
        if req_type == REQ_TYPE_GET_STATUS:
            payload = self._status_bytes()
        elif req_type == REQ_TYPE_GET_TELEMETRY_DATA:
            payload = self._telemetry_bytes(req_args, perms)
        elif req_type == REQ_TYPE_KEEP_ALIVE:
            payload = b""
        elif req_type == REQ_TYPE_GET_OWNER_INFO:
            payload = ("%s\n%s\n%s" % (
                VERSION,
                self.node.name(),
                self.runtime.owner_info or "",
            )).encode("utf-8", "replace")
        elif req_type == REQ_TYPE_GET_ACCESS_LIST:
            if role != PERM_ADMIN:
                return None
            if len(req_args) >= 2 and (req_args[0] != 0 or req_args[1] != 0):
                return None
            out = bytearray()
            for pub, c in self.clients.items():
                if not c.get("permissions"):
                    continue
                out.extend(pub[:6])
                out.append(int(c["permissions"]) & 0xFF)
                if len(out) > 160:
                    break
            payload = bytes(out)
        elif req_type == REQ_TYPE_GET_NEIGHBOURS:
            payload = self._neighbours_reply(req_args)
        elif req_type == REQ_TYPE_SUBSCRIBE:
            if role < PERM_READ_ONLY or len(req_args) < 8:
                return None
            timeout = struct.unpack_from("<H", req_args, 4)[0]
            if timeout > 3600:
                timeout = 3600
            min_deltas_len = req_args[7]
            if not (3 <= min_deltas_len <= 32):
                payload = b"\x00" * 4
            else:
                client["sub"] = {
                    "tag": struct.unpack_from("<I", req_args, 0)[0],
                    "expiry": (int(self.runtime.now_seconds()) + timeout) & 0xFFFFFFFF,
                }
                scope = self.runtime.default_scope_name or ""
                payload = struct.pack("<HH", timeout, 0) + scope.encode("utf-8", "replace")
        elif req_type == REQ_TYPE_UNSUBSCRIBE:
            if role < PERM_READ_ONLY:
                return None
            client.pop("sub", None)
            payload = b"\x00" * 8 + _rand4()[:2]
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
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        entries = []
        for info in getattr(self.runtime, "neighbors", {}).values():
            heard = int(info.get("heard_timestamp", 0))
            secs_ago = (now - heard) & 0xFFFFFFFF
            if secs_ago > 0x7FFFFFFF:
                secs_ago = 0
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

    def handle_text(self, req):
        if not req:
            return False
        contact = req.get("contact")
        if contact is None:
            return False
        client = self._client_for(contact.pubkey)
        if client is None:
            return False
        role = int(client.get("permissions", 0)) & PERM_ROLE_MASK
        txt_type = int(req.get("txt_type", 0))
        if role != PERM_ADMIN:
            return False
        if txt_type not in (TXT_TYPE_PLAIN, TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND):
            return False
        text = req.get("text", "") or ""
        ts = int(req.get("timestamp", 0)) & 0xFFFFFFFF
        if ts < int(client.get("last_timestamp", 0)):
            return True
        is_retry = ts == int(client.get("last_timestamp", 0))
        client["last_timestamp"] = ts
        client["last_activity"] = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        if is_retry:
            return True
        reply = self.execute_cli(text, ts)
        if reply:
            reply = str(reply)
            if len(reply) > 160:
                reply = reply[:160]
            try:
                self.runtime.messaging.send_contact_text(
                    contact,
                    reply,
                    txt_type=TXT_TYPE_CLI_DATA,
                    attempt=0,
                    timestamp=None,
                    delay_ms=600,
                    track_ack=False,
                )
            except Exception:
                pass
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
            delay = (tag % 5) * 80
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
                neighbors = self.runtime.neighbors
                neighbors[pub] = {
                    "pubkey": pub,
                    "advert_timestamp": now,
                    "heard_timestamp": now,
                    "snr_q4": int(req.get("snr_q4", 0)),
                }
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

    @staticmethod
    def _ftoa(value):
        text = ("%.6f" % float(value)).rstrip("0")
        if text.endswith("."):
            text += "0"
        return text

    @staticmethod
    def _ftoa3(value):
        text = ("%.3f" % float(value)).rstrip("0").rstrip(".")
        return text or "0"

    @staticmethod
    def _parse_float(text, default=0.0):
        try:
            return float(text)
        except Exception:
            return default

    @staticmethod
    def _parse_int(text, default=0):
        try:
            return int(str(text).strip(), 0)
        except Exception:
            return default

    def _get_radio_text(self):
        rt = self.runtime
        return "> %s,%s,%d,%d" % (
            self._ftoa(rt.freq_khz / 1000.0),
            self._ftoa3(rt.bw_hz / 1000.0),
            int(rt.sf),
            int(rt.cr),
        )

    def _set_radio(self, text):
        parts = text.replace(",", " ").split()
        if len(parts) < 4:
            return "Error, invalid radio params"
        try:
            freq_khz = int(round(float(parts[0]) * 1000))
            bw_hz = int(round(float(parts[1]) * 1000))
            sf = int(parts[2])
            cr = int(parts[3])
        except Exception:
            return "Error, invalid radio params"
        if not (150000 <= freq_khz <= 2500000 and 7000 <= bw_hz <= 500000 and 5 <= sf <= 12 and 5 <= cr <= 8):
            return "Error, invalid radio params"
        if not self.runtime.set_radio_params(freq_khz, bw_hz, sf, cr):
            return "Error, invalid radio params"
        self.runtime.sync_radio_module()
        self.runtime.persist_settings()
        return "OK - reboot to apply"

    def _get_value(self, key):
        rt = self.runtime
        if key == "name":
            return "> %s" % self.node.name()
        if key == "radio":
            return self._get_radio_text()
        if key == "freq":
            return "> %s" % self._ftoa(rt.freq_khz / 1000.0)
        if key == "tx":
            return "> %d" % int(rt.tx_power)
        if key == "af":
            return "> %s" % self._ftoa(getattr(rt, "airtime_factor", 1.0))
        if key == "dutycycle":
            af = float(getattr(rt, "airtime_factor", 1.0))
            return "> %.1f%%" % (100.0 / (af + 1.0))
        if key == "repeat":
            return "> %s" % ("on" if getattr(rt, "repeat_en", 0) else "off")
        if key == "lat":
            return "> %s" % self._ftoa(rt.latitude / 1000000.0)
        if key == "lon":
            return "> %s" % self._ftoa(rt.longitude / 1000000.0)
        if key == "public.key":
            return "> " + bytes(rt.pubkey).hex()
        if key == "role":
            return "> repeater"
        if key == "guest.password":
            return "> %s" % (rt.guest_password or "")
        if key == "ro.password":
            return "> %s" % (rt.read_only_password or "")
        if key == "owner.info":
            return "> " + (rt.owner_info or "").replace("\n", "|")
        if key == "allow.read.only":
            return "> %s" % ("on" if rt.allow_read_only else "off")
        if key == "advert.interval":
            return "> %d" % (self.node.advert_interval() // 60)
        if key == "flood.advert.interval":
            return "> %d" % (self.node.flood_advert_interval() // 3600)
        if key == "flood.max":
            return "> %d" % int(getattr(rt, "flood_max", 64))
        if key == "flood.max.unscoped":
            return "> %d" % int(getattr(rt, "flood_max_unscoped", 64))
        if key == "flood.max.advert":
            return "> %d" % int(getattr(rt, "flood_max_advert", 8))
        if key == "path.hash.mode":
            return "> %d" % int(rt.path_hash_mode)
        if key == "multi.acks":
            return "> %d" % int(rt.multi_acks)
        if key == "loop.detect":
            return "> " + ("off", "minimal", "moderate", "strict")[min(3, max(0, int(getattr(rt, "loop_detect", 1))))]
        if key == "advert.loc":
            pol = int(getattr(rt, "advert_loc_policy", 0))
            return "> " + ("none", "share", "prefs")[min(2, max(0, pol))]
        if key == "rxdelay":
            return "> %s" % self._ftoa(getattr(rt, "rx_delay_base", 0.0))
        if key == "txdelay":
            return "> %s" % self._ftoa(getattr(rt, "tx_delay_factor", 0.5))
        if key == "direct.txdelay":
            return "> %s" % self._ftoa(getattr(rt, "direct_tx_delay_factor", 0.2))
        if key == "int.thresh":
            return "> %d" % int(getattr(rt, "int_thresh", 0))
        if key == "agc.reset.interval":
            return "> %d" % int(getattr(rt, "agc_reset_interval", 0))
        if key == "cad":
            return "> %s; channel busy: 0" % ("on" if getattr(rt, "cad_enabled", 0) else "off")
        if key == "repeat":
            return "> %s" % ("on" if getattr(rt, "repeat_en", 0) else "off")
        # custom vars: get <name> falls back to custom.<name>
        val = rt.kv_get("custom." + key)
        if val is not None:
            return "> " + bytes(val).decode("utf-8", "replace")
        return "??: " + key

    def _set_value(self, key, value):
        rt = self.runtime
        value = value.strip()
        if key == "name":
            if not value or any(ch in value for ch in "[]\\:,?*"):
                return "Error, bad chars"
            try:
                self.node.name(value[:31])
            except Exception:
                return "Error, bad chars"
            self.runtime.persist_settings()
            return "OK"
        if key == "radio":
            return self._set_radio(value)
        if key == "freq":
            try:
                freq_khz = int(round(float(value) * 1000))
            except Exception:
                return "Error, invalid frequency"
            if not (150000 <= freq_khz <= 2500000):
                return "Error, invalid frequency"
            if not rt.set_radio_params(freq_khz, rt.bw_hz, rt.sf, rt.cr):
                return "Error, invalid frequency"
            rt.sync_radio_module()
            rt.persist_settings()
            return "OK - reboot to apply"
        if key == "tx":
            try:
                power = int(value)
            except Exception:
                return "Error, invalid tx power"
            if not (-9 <= power <= 22):
                return "Error, invalid tx power"
            if not rt.set_tx_power(power):
                return "Error, invalid tx power"
            rt.sync_radio_module()
            rt.persist_settings()
            return "OK"
        if key == "af":
            af = self._parse_float(value, -1.0)
            if af < 0 or af > 9:
                return "ERROR: af must be 0-9"
            rt.airtime_factor = af
            rt.tuning_af_ms = int(round(af * 1000))
            rt.persist_settings()
            return "OK"
        if key == "dutycycle":
            dc = self._parse_float(value, 0.0)
            if dc < 1 or dc > 100:
                return "ERROR: dutycycle must be 1-100"
            af = (100.0 / dc) - 1.0
            rt.airtime_factor = af
            rt.tuning_af_ms = int(round(af * 1000))
            rt.persist_settings()
            return "OK - %.1f%%" % (100.0 / (af + 1.0))
        if key == "repeat":
            on = value.lower() in ("on", "1", "true", "yes")
            rt.repeat_en = 1 if on else 0
            rt.set_forwarding(on)
            rt.persist_settings()
            return "OK - repeat is now %s" % ("ON" if on else "OFF")
        if key == "lat":
            try:
                lat = float(value)
            except Exception:
                return "Error, invalid latitude"
            if lat < -90 or lat > 90:
                return "Error, invalid latitude"
            self.node.set_position(lat, rt.longitude / 1000000.0)
            return "OK"
        if key == "lon":
            try:
                lon = float(value)
            except Exception:
                return "Error, invalid longitude"
            if lon < -180 or lon > 180:
                return "Error, invalid longitude"
            self.node.set_position(rt.latitude / 1000000.0, lon)
            return "OK"
        if key == "guest.password":
            pw = value[:15]
            if pw and (self.node.check_admin_password(pw) or (rt.read_only_password and pw == rt.read_only_password)):
                return "Error, must differ from admin and ro passwords"
            rt.guest_password = pw
            rt.persist_settings()
            return "OK"
        if key == "ro.password":
            pw = value[:15]
            if pw and (self.node.check_admin_password(pw) or (rt.guest_password and pw == rt.guest_password)):
                return "Error, must differ from admin and guest passwords"
            rt.read_only_password = pw
            rt.persist_settings()
            return "OK"
        if key == "owner.info":
            text = value.replace("|", "\n")[:120]
            rt.owner_info = text
            rt.persist_settings()
            return "OK"
        if key == "allow.read.only":
            rt.allow_read_only = 1 if value.lower() in ("on", "1", "true", "yes") else 0
            rt.persist_settings()
            return "OK"
        if key == "advert.interval":
            mins = self._parse_int(value, -1)
            if mins < 0 or (mins > 0 and (mins < MIN_LOCAL_ADVERT_INTERVAL or mins > 240)):
                return "Error: interval range is %d-240 minutes" % MIN_LOCAL_ADVERT_INTERVAL
            self.node.advert_interval(mins * 60)
            return "OK"
        if key == "flood.advert.interval":
            hours = self._parse_int(value, -1)
            if hours < 0 or (hours > 0 and (hours < 3 or hours > 168)):
                return "Error: interval range is 3-168 hours"
            self.node.flood_advert_interval(hours * 3600)
            return "OK"
        if key == "flood.max":
            m = self._parse_int(value, 255)
            if m < 0 or m > 64:
                return "Error, max 64"
            rt.flood_max = m
            rt.persist_settings()
            return "OK"
        if key == "flood.max.unscoped":
            m = self._parse_int(value, 255)
            if m < 0 or m > 64:
                return "Error, max 64"
            rt.flood_max_unscoped = m
            rt.persist_settings()
            return "OK"
        if key == "flood.max.advert":
            m = self._parse_int(value, 255)
            if m < 0 or m > 64:
                return "Error, max 64"
            rt.flood_max_advert = m
            rt.persist_settings()
            return "OK"
        if key == "path.hash.mode":
            mode = self._parse_int(value, 9)
            if mode not in (0, 1, 2):
                return "Error, must be 0,1, or 2"
            self.node.path_hash_mode(mode)
            return "OK"
        if key == "multi.acks":
            v = self._parse_int(value, 0)
            if v not in (0, 1):
                return "Error, must be 0 or 1"
            self.node.multi_acks(bool(v))
            return "OK"
        if key == "loop.detect":
            names = {"off": 0, "minimal": 1, "moderate": 2, "strict": 3}
            if value.lower() not in names:
                return "Error, must be: off, minimal, moderate, or strict"
            rt.loop_detect = names[value.lower()]
            rt.persist_settings()
            return "OK"
        if key == "advert.loc":
            names = {"none": 0, "share": 1, "prefs": 2}
            if value.lower() not in names:
                return "Error, invalid policy"
            rt.advert_loc_policy = names[value.lower()]
            rt.persist_settings()
            return "OK"
        if key == "rxdelay":
            val = self._parse_float(value, -1.0)
            if val < 0 or val > 20:
                return "Error, must be 0-20"
            rt.rx_delay_base = val
            rt.tuning_rx_ms = int(round(val * 1000))
            rt.persist_settings()
            return "OK"
        if key == "txdelay":
            val = self._parse_float(value, -1.0)
            if val < 0 or val > 2:
                return "Error, must be 0-2"
            rt.tx_delay_factor = val
            rt.persist_settings()
            return "OK"
        if key == "direct.txdelay":
            val = self._parse_float(value, -1.0)
            if val < 0 or val > 2:
                return "Error, must be 0-2"
            rt.direct_tx_delay_factor = val
            rt.persist_settings()
            return "OK"
        if key == "int.thresh":
            rt.int_thresh = max(0, min(255, self._parse_int(value, 0)))
            rt.persist_settings()
            return "OK"
        if key == "agc.reset.interval":
            secs = max(0, min(1020, self._parse_int(value, 0)))
            secs -= secs % 4
            rt.agc_reset_interval = secs
            rt.persist_settings()
            return "OK - interval rounded to %d" % secs
        if key == "cad":
            rt.cad_enabled = 1 if value.lower() in ("on", "1", "true", "yes") else 0
            rt.persist_settings()
            return "OK"
        # custom vars
        if len(key) >= 1:
            rt.kv_set("custom." + key, value.encode())
            rt.persist_settings()
            return "OK"
        return "unknown config: " + key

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
        now = int(self.runtime.now_seconds()) & 0xFFFFFFFF
        entries = []
        for info in getattr(self.runtime, "neighbors", {}).values():
            secs = (now - int(info.get("heard_timestamp", 0))) & 0xFFFFFFFF
            entries.append((int(info.get("heard_timestamp", 0)), info))
        entries.sort(key=lambda e: e[0], reverse=True)
        lines = []
        for _heard, info in entries[:8]:
            secs = (now - int(info.get("heard_timestamp", 0))) & 0xFFFFFFFF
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

    def _set_clock(self, epoch):
        epoch = int(epoch) & 0xFFFFFFFF
        _clock.set_unix(epoch)
        try:
            self.runtime.time_offset = (
                int(self.runtime.time_offset)
                + epoch
                - int(self.runtime.now_seconds())
            )
        except Exception:
            pass

    def _execute_cli(self, command, sender_timestamp):
        rt = self.runtime
        if command == "ver":
            return "mcmpy %s" % VERSION
        if command == "board":
            return _radio.board or "mcmpy"
        if command == "role":
            return "repeater"
        if command == "reboot":
            rt.reboot()
            return ""
        if command in ("poweroff", "shutdown"):
            rt.reboot()
            return ""
        if command == "clear stats":
            self.node.reset_stats()
            return "(OK - stats reset)"
        if command.startswith("clock"):
            if command == "clock sync":
                if sender_timestamp > int(_clock.now_seconds()):
                    self._set_clock(sender_timestamp + 1)
                    return "OK - clock set: %s - %s UTC" % (
                        _clock.hms()[:5],
                        _clock.dmy(),
                    )
                return "ERR: clock cannot go backwards"
            return "%s - %s UTC" % (_clock.hms()[:5], _clock.dmy())
        if command.startswith("time "):
            secs = self._parse_int(command[5:], 0)
            if secs > int(_clock.now_seconds()):
                self._set_clock(secs)
                return "OK - clock set: %s - %s UTC" % (
                    _clock.hms()[:5],
                    _clock.dmy(),
                )
            return "(ERR: clock cannot go backwards)"
        if command == "advert":
            rt.after(1.5, lambda: self.node.send_advert(flood=True))
            return "OK - Advert sent"
        if command == "advert.zerohop":
            rt.after(1.5, lambda: self.node.send_advert(flood=False))
            return "OK - zerohop advert sent"
        if command.startswith("password "):
            pw = command[9:].strip()[:15]
            if not pw:
                return "Error, empty password"
            if (rt.guest_password and pw == rt.guest_password) or (rt.read_only_password and pw == rt.read_only_password):
                return "Error, must differ from guest and ro passwords"
            self.node.admin_password(pw)
            return "password now: " + pw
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
            if (perms & PERM_ROLE_MASK) == PERM_GUEST:
                existing = None
                for p, c in self.clients.items():
                    if p.startswith(pub):
                        existing = p
                        break
                if existing is None:
                    return "Err - invalid params"
                self.clients.pop(existing, None)
                self._save_acl()
                return "OK"
            if len(pub) != 32:
                return "Err - invalid params"
            client = self.clients.get(pub)
            if client is None:
                client = {
                    "pubkey": pub,
                    "permissions": perms,
                    "shared_login": False,
                    "last_timestamp": 0,
                    "last_req_timestamp": 0,
                    "last_activity": int(rt.now_seconds()) & 0xFFFFFFFF,
                    "out_path_len": 0xFF,
                    "out_path": b"",
                    "sync_since": 0,
                    "shared_secret": b"",
                }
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
        if command.startswith("stats-core"):
            st = rt.stats()
            return '{"battery_mv":%d,"uptime_secs":%d,"errors":%d,"queue_len":%d}' % (
                int(rt.battery_mv),
                (rt.now_ms // 1000) & 0xFFFFFFFF,
                min(len(rt.errors()), 0xFFFF),
                0,
            )
        if command.startswith("stats-radio"):
            st = rt.stats()
            return '{"noise_floor":0,"last_rssi":%d,"last_snr":%.2f,"tx_air_secs":%d,"rx_air_secs":0}' % (
                int(rt.messaging.last_rssi),
                rt.messaging.last_snr,
                (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF,
            )
        if command.startswith("stats-packets"):
            st = rt.stats()
            return '{"recv":%d,"sent":%d,"flood_tx":%d,"direct_tx":0,"flood_rx":%d,"direct_rx":%d,"recv_errors":0}' % (
                st["rx_total"],
                st["tx_total"],
                st["tx_total"],
                st["rx_valid"],
                st["rx_direct_forwarded"],
            )
        if command.startswith("log "):
            return "   ok"
        if command.startswith("tempradio "):
            return "Error, invalid params"
        if command.startswith("get "):
            return self._get_value(command[4:].strip())
        if command.startswith("set "):
            rest = command[4:].strip()
            if not rest:
                return "Error, missing value"
            parts = rest.split(None, 1)
            key = parts[0]
            value = parts[1] if len(parts) > 1 else ""
            return self._set_value(key, value)
        if command in ("help", "?"):
            return "get/set/region/neighbors/advert/password/ver/board/role/clock/reboot"
        # Allow user-registered @node.command handlers and runtime CLI.
        out = self.node.run_command(command, admin=True, role="admin")
        if out and not out.startswith("error: unknown command"):
            return out
        return "Unknown command"
