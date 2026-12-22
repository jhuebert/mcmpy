# Premier mcmpy WebUI example: repeater + companions on one device.
#
# Serves a styled, fully offline web UI (index.html, style.css, app.js in
# this directory, deployed to /webui/) plus a JSON API on WEBUI_PORT. From
# the browser you can:
#   * view live device, radio, node, packet and message activity (SSE with
#     polling fallback; browser localStorage mirrors history per device)
#   * configure the repeater and radio (applied to running nodes immediately)
#   * manage channels, regions, contacts, neighbours and repeater ACL
#     clients for every node
#   * chat (channel and direct messages) from the browser. The WebUI is an
#     in-process observer: it never drains the companion inbox, so messages
#     stay queued for an eventual TCP/BLE companion client.
#   * add/remove companions and pick which companion is exposed over BLE
#   * run node CLI commands, send traces, request path discovery
#   * set WiFi STA credentials and an optional WebUI password, export or
#     import the desired topology backup, and reboot
#
# Desired topology (repeater on/off, companion list, BLE pick, WiFi) is kept
# in /config/webui/state.json and applied on boot. Companion add/remove and
# BLE changes therefore save and require a reboot: the C kernel owns a fixed
# pool of node slots, so nodes are created fresh each boot instead of being
# created/destroyed live. Repeater, radio, channel, region and contact
# changes apply immediately to the running nodes. The page makes this
# explicit with a reboot banner.
#
# Deploy (connected ESP32 board, for example):
#   tools/deploy.sh xiao_s3_wio --main examples/webui/main.py \
#     --file examples/webui/index.html:webui/index.html \
#     --file examples/webui/style.css:webui/style.css \
#     --file examples/webui/app.js:webui/app.js --port /dev/ttyACM0
#
# Edit WIFI_SSID / WIFI_PASSWORD below first (or set them later in the UI,
# which stores them in /config/webui/state.json). If no STA SSID is
# configured or the STA join fails, a fallback AP (AP_SSID) is started so the
# UI stays reachable at http://192.168.4.1:8080/ for setup.
import binascii
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

import mcmpy as mesh
from mcmpy import battery, clock, net, radio, storage

WIFI_SSID = ""
WIFI_PASSWORD = ""
HOSTNAME = "mcmpy-webui"
WEBUI_PORT = 8080
WEBUI_PASSWORD = ""  # optional HTTP Basic password (user "admin"); "" = open
AP_SSID = "mcmpy-webui"
AP_PASSWORD = "mcmpy-webui"  # fallback setup AP, WPA needs >= 8 characters

MAX_COMPANIONS = 6  # device has 8 kernel slots; keep headroom for a repeater
STATE_VERSION = 1
INBOX_LIMIT = 128  # WebUI observes but never drains companion inboxes
MAX_MESSAGES = 96
MAX_PACKETS = 96
MAX_ADVERTS = 48
MAX_EVENTS = 128
MAX_HISTORY = 72
MAX_TRACES = 32
MAX_CONTACTS_SHOWN = 256
ASSET_DIR = "/webui"
STATIC_FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/style.css": "style.css",
    "/app.js": "app.js",
}
CONTENT_TYPES = {
    "index.html": "text/html",
    "style.css": "text/css",
    "app.js": "application/javascript",
}
REASONS = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    500: "Internal Server Error",
}
COMPANION_DEFAULTS = {
    "adv_type": 1,
    "allow_secrets": True,
    "idle_timeout_s": 28800,
    "heartbeat_s": 15,
}


# -- state -------------------------------------------------------------------


def _state_path():
    from mcmpy import _config as config_mod

    root = config_mod._CONFIG_ROOT.rstrip("/")
    return root + "/webui/state.json"


def _default_state():
    companions = []
    for comp_id, name, port in (
        ("c1", "Companion 1", 5000),
        ("c2", "Companion 2", None),
    ):
        entry = {
            "id": comp_id,
            "config_name": "companion" + comp_id[1:],
            "name": name,
            "port": port,
            "admin": True,
            "read_only": False,
        }
        entry.update(COMPANION_DEFAULTS)
        companions.append(entry)
    return {
        "version": STATE_VERSION,
        "next_seq": 3,
        "setup_done": False,
        "repeater": {"enabled": True, "config_name": "repeater"},
        "companions": companions,
        "ble_id": "c1",
        "wifi": {"ssid": "", "password": ""},
        "webui_password": "",
    }


def _normalize_state(doc):
    """Merge a persisted or imported document over the current defaults."""
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    for key in ("version", "next_seq", "ble_id", "webui_password", "setup_done"):
        if key in doc:
            state[key] = doc[key]
    if isinstance(doc.get("repeater"), dict):
        for key, value in doc["repeater"].items():
            if key in state["repeater"]:
                state["repeater"][key] = value
    if isinstance(doc.get("wifi"), dict):
        for key in ("ssid", "password"):
            if key in doc["wifi"]:
                state["wifi"][key] = doc["wifi"][key] or ""
    if isinstance(doc.get("companions"), list):
        companions = []
        for entry in doc["companions"]:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            clean = {
                "id": str(entry.get("id")),
                "config_name": str(entry.get("config_name") or entry.get("id")),
                "name": str(entry.get("name") or entry.get("id")),
                "port": entry.get("port"),
                "admin": bool(entry.get("admin", True)),
                "read_only": bool(entry.get("read_only", False)),
            }
            for key, default in COMPANION_DEFAULTS.items():
                value = entry.get(key, default)
                clean[key] = value if key in ("allow_secrets",) else int(value or default)
                if key == "allow_secrets":
                    clean[key] = bool(entry.get(key, default))
            companions.append(clean)
        state["companions"] = companions
    return state


def _load_state(path):
    try:
        if not storage._exists(path):
            return _default_state()
        return _normalize_state(json.loads(storage.read_file(path).decode()))
    except Exception:
        return _default_state()


def _save_state(path, state):
    storage.atomic_write(path, json.dumps(state).encode() + b"\n")


def _boot_id():
    try:
        return bytes(os.urandom(4)).hex()
    except Exception:
        return "%08x" % (int(clock.now_ms()) & 0xFFFFFFFF)


# -- assets --------------------------------------------------------------------


def _default_asset_dir():
    here = ""
    try:
        here = os.path.dirname(__file__)
    except Exception:
        here = ""
    for cand in (ASSET_DIR, here, "examples/webui", "/examples/webui", "."):
        if cand and storage._exists(cand.rstrip("/") + "/index.html"):
            return cand.rstrip("/")
    return ASSET_DIR


# -- validation helpers ----------------------------------------------------------


def _want_bool(data, key, default=None):
    if key not in data:
        return default
    value = data[key]
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("1", "true", "on", "yes"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("0", "false", "off", "no"):
        return False
    raise ValueError("%s must be true or false" % key)


def _want_int(data, key, default=None, lo=None, hi=None):
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if isinstance(value, bool):
        raise ValueError("%s must be an integer" % key)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be an integer" % key)
    if lo is not None and value < lo:
        raise ValueError("%s must be >= %d" % (key, lo))
    if hi is not None and value > hi:
        raise ValueError("%s must be <= %d" % (key, hi))
    return value


def _want_float(data, key, default=None, lo=None, hi=None):
    if key not in data or data[key] is None:
        return default
    try:
        value = float(data[key])
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % key)
    if lo is not None and value < lo:
        raise ValueError("%s must be >= %s" % (key, lo))
    if hi is not None and value > hi:
        raise ValueError("%s must be <= %s" % (key, hi))
    return value


def _want_str(data, key, default=None, max_len=None, allow_empty=True):
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % key)
    if max_len is not None and len(value) > max_len:
        raise ValueError("%s is too long (max %d characters)" % (key, max_len))
    if not allow_empty and not value.strip():
        raise ValueError("%s must not be empty" % key)
    return value


def _check_port(port, companions, exclude_id=None, webui_port=WEBUI_PORT):
    if port is None or port == 0:
        return None
    if port < 1 or port > 65535:
        raise ValueError("port must be 1..65535 (0 or blank = headless)")
    if port == webui_port:
        raise ValueError("port %d is used by the WebUI itself" % port)
    for entry in companions:
        if entry.get("id") != exclude_id and entry.get("port") == port:
            raise ValueError("port %d is already used by %s" % (port, entry.get("id")))
    return port


def _default_reset():
    try:
        import machine

        machine.reset()
    except Exception:
        pass


def _hex(value):
    try:
        return bytes(value or b"").hex().upper()
    except Exception:
        return ""


def _path_text(raw, hash_size=1):
    raw = bytes(raw or b"")
    hash_size = int(hash_size or 1)
    if hash_size < 1:
        hash_size = 1
    return " ".join(raw[i : i + hash_size].hex().upper() for i in range(0, len(raw), hash_size))


def _ring_append(items, item, limit):
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _error_dicts(errors):
    out = []
    for err in errors or []:
        if isinstance(err, (list, tuple)) and len(err) >= 2:
            out.append({"where": str(err[0]), "error": str(err[1])})
        else:
            out.append({"where": "error", "error": str(err)})
    return out[-16:]


def _parse_query(query):
    params = {}
    if not query:
        return params
    for part in query.split("&"):
        if not part:
            continue
        key, _sep, value = part.partition("=")
        try:
            from urllib.parse import unquote_plus

            key = unquote_plus(key)
            value = unquote_plus(value)
        except Exception:
            pass
        params[key] = value
    return params


def _split_path(path):
    clean = (path or "/").split("#", 1)[0]
    if "?" in clean:
        base, query = clean.split("?", 1)
    else:
        base, query = clean, ""
    return base or "/", _parse_query(query)


# -- manager -----------------------------------------------------------------------


class WebUIManager:
    """Owns desired state, live nodes, observers, rings and HTTP dispatch."""

    def __init__(self, state, state_path, reset_fn=None, webui_port=WEBUI_PORT, asset_dir=None):
        self.state = state
        self.state_path = state_path
        self.reset_fn = reset_fn or _default_reset
        self.webui_port = int(webui_port)
        self.asset_dir = asset_dir or _default_asset_dir()
        self.repeater = None
        self.nodes = {}
        self.pending_reboot = False
        self.boot_id = _boot_id()
        self.messages = []
        self.packets = []
        self.adverts = []
        self.events = []
        self.history = []
        self.traces = []
        self.path_discoveries = {}
        self._event_seq = 0
        self._msg_seq = 0
        self._pkt_seq = 0
        self._pending_acks = {}
        self._observers_registered = False

    # -- persistence / boot ----------------------------------------------------

    def save(self):
        _save_state(self.state_path, self.state)

    def effective_wifi(self):
        wifi = self.state.get("wifi") or {}
        if wifi.get("ssid"):
            return wifi.get("ssid") or "", wifi.get("password") or ""
        return WIFI_SSID, WIFI_PASSWORD

    def webui_password(self):
        return self.state.get("webui_password") or WEBUI_PASSWORD or ""

    def read_asset(self, name):
        # No cache: assets total over 100 KB and MCU heap is precious. They
        # are read from flash once per page load.
        return storage.read_file(self.asset_dir.rstrip("/") + "/" + name)

    def build_nodes(self):
        """Create live nodes from desired state (call once at boot)."""
        self.repeater = None
        self.nodes = {}
        rpt_cfg = self.state.get("repeater") or {}
        if rpt_cfg.get("enabled"):
            self.repeater = mesh.Repeater(rpt_cfg.get("config_name") or "repeater")
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            node = mesh.Companion(
                entry.get("config_name") or entry.get("id"),
                port=entry.get("port"),
                ble=bool(ble_id and entry.get("id") == ble_id),
                admin=bool(entry.get("admin", True)),
                read_only=bool(entry.get("read_only", False)),
                allow_secrets=bool(entry.get("allow_secrets", True)),
                idle_timeout_s=int(entry.get("idle_timeout_s", 28800) or 0),
                heartbeat_s=int(entry.get("heartbeat_s", 15) or 0),
                adv_type=int(entry.get("adv_type", 1) or 1),
            )
            want_name = entry.get("name") or ""
            if want_name and want_name != node.name():
                node.name(want_name)
            self.nodes[entry["id"]] = node
        self._register_observers()
        return self

    def _all_nodes(self):
        out = []
        if self.repeater is not None:
            out.append(("repeater", self.repeater, "repeater", self.state.get("repeater") or {}))
        for entry in self.state.get("companions", []):
            node = self.nodes.get(entry.get("id"))
            if node is not None:
                out.append((entry["id"], node, "companion", entry))
        return out

    def node_by_id(self, node_id):
        node_id = str(node_id or "")
        if node_id == "repeater":
            if self.repeater is None:
                raise KeyError("repeater is disabled")
            return "repeater", self.repeater, "repeater", self.state.get("repeater") or {}
        entry = None
        for cand in self.state.get("companions", []):
            if cand.get("id") == node_id:
                entry = cand
                break
        node = self.nodes.get(node_id)
        if node is None:
            if entry is None:
                raise KeyError("unknown node %r" % (node_id,))
            raise ValueError("node %r is pending reboot" % (node_id,))
        return node_id, node, "companion", entry

    def reboot_now(self):
        self.pending_reboot = False
        self.reset_fn()

    # -- observers / rings -------------------------------------------------------

    def _register_observers(self):
        if self._observers_registered:
            return
        self._observers_registered = True
        for node_id, node, _kind, _entry in self._all_nodes():
            try:
                node.inbox_limit(INBOX_LIMIT)
            except Exception:
                pass

            def on_message(msg, _id=node_id):
                self._capture_message(_id, msg)

            def on_ack(obj, _id=node_id):
                self._capture_ack(_id, obj)

            def on_path(obj, _id=node_id):
                self._emit_event("path", {"node_id": _id, "peer": _hex((obj or {}).get("peer"))})

            def on_response(obj, _id=node_id):
                self._capture_response(_id, obj)

            def on_trace(obj, _id=node_id):
                self._capture_trace(_id, obj)

            for event, fn in (
                ("message", on_message),
                ("ack", on_ack),
                ("path", on_path),
                ("response", on_response),
                ("trace", on_trace),
            ):
                try:
                    node.on(event, fn)
                except Exception:
                    pass
        try:
            mesh.on("rx", lambda pkt: self._capture_packet(pkt, "rx"))
            mesh.on("tx", lambda pkt: self._capture_packet(pkt, "tx"))
            mesh.on("advert", self._capture_advert)
        except Exception:
            pass
        try:
            mesh.every(5, self.sample_history)
        except Exception:
            pass

    def _emit_event(self, etype, data):
        self._event_seq += 1
        event = {"seq": self._event_seq, "type": etype, "time": clock.iso(), "data": data}
        _ring_append(self.events, event, MAX_EVENTS)
        return event

    def events_after(self, seq, limit=64):
        out = [e for e in self.events if e.get("seq", 0) > int(seq or 0)]
        return out[-int(limit):]

    def _capture_message(self, node_id, msg):
        try:
            node_name = ""
            for nid, node, _k, _e in self._all_nodes():
                if nid == node_id:
                    node_name = node.name()
                    break
            item = self._message_dict(node_id, node_name, msg, "in", "received", 0)
            if any(m.get("key") == item["key"] for m in self.messages):
                return
            _ring_append(self.messages, item, MAX_MESSAGES)
            self._emit_event("message", item)
        except Exception:
            pass

    def _message_dict(self, node_id, node_name, msg, direction, status, ack):
        self._msg_seq += 1
        raw = bytes(getattr(msg, "raw", b"") or b"")
        kind = getattr(msg, "kind", "") or ""
        hash_size = int(getattr(msg, "path_hash_size", 1) or 1)
        path = bytes(getattr(msg, "path", b"") or b"")
        is_flood = bool(getattr(msg, "is_flood", True))
        hops = len(path) // hash_size if hash_size else 0
        pubkey = _hex(getattr(msg, "pubkey", b""))
        channel_name = getattr(msg, "channel_name", "") or getattr(msg, "channel", "") or ""
        text = getattr(msg, "text", "") or ""
        sender = getattr(msg, "sender", "") or getattr(msg, "contact_name", "") or ""
        timestamp = int(getattr(msg, "timestamp", 0) or 0)
        key = "|".join(
            [
                node_id,
                direction,
                kind,
                channel_name,
                pubkey,
                sender,
                str(timestamp),
                text[:160],
            ]
        )
        data = bytes(getattr(msg, "data", b"") or b"")
        return {
            "seq": self._msg_seq,
            "key": key,
            "node_id": node_id,
            "node_name": node_name,
            "direction": direction,
            "status": status,
            "kind": kind,
            "pubkey": pubkey,
            "contact_name": getattr(msg, "contact_name", "") or "",
            "channel_name": channel_name,
            "channel_idx": int(getattr(msg, "channel_idx", 0) or 0),
            "sender": sender,
            "text": text,
            "raw_text": getattr(msg, "raw_text", text) or text,
            "txt_type": int(getattr(msg, "txt_type", 0) or 0),
            "data_type": int(getattr(msg, "data_type", 0) or 0),
            "data_hex": _hex(data) if kind == "channel_data" or data else "",
            "attempt": int(getattr(msg, "attempt", 0) or 0),
            "timestamp": timestamp,
            "timestamp_ms": int(getattr(msg, "timestamp_ms", 0) or 0),
            "snr": float(getattr(msg, "snr", 0.0) or 0.0),
            "rssi": int(getattr(msg, "rssi", 0) or 0),
            "hops": hops,
            "path": _path_text(path, hash_size),
            "path_hex": _hex(path),
            "path_hash_size": hash_size,
            "is_flood": is_flood,
            "ack": int(ack or 0),
            "raw_hex": _hex(raw)[:512],
        }

    def _capture_ack(self, node_id, obj):
        try:
            if not isinstance(obj, dict) or not obj.get("matched"):
                return
            ack = int(obj.get("ack", 0) or 0)
            seq = self._pending_acks.pop((node_id, ack), None)
            for item in self.messages:
                if item.get("seq") == seq:
                    item["status"] = "acked"
                    item["trip_ms"] = int(obj.get("trip_ms", 0) or 0)
                    break
            self._emit_event(
                "ack",
                {
                    "node_id": node_id,
                    "ack": ack,
                    "trip_ms": int(obj.get("trip_ms", 0) or 0),
                    "peer": _hex(obj.get("peer")),
                    "message_seq": seq,
                },
            )
        except Exception:
            pass

    def _capture_response(self, node_id, obj):
        try:
            if not isinstance(obj, dict) or obj.get("kind") != "path_discovery":
                return
            peer = _hex(obj.get("peer"))
            item = {
                "node_id": node_id,
                "peer": peer,
                "tag": int(obj.get("tag", 0) or 0),
                "data_hex": _hex(obj.get("data")),
                "in_path": _path_text(obj.get("in_path"), ((int(obj.get("in_path_len_enc", 0) or 0) >> 6) + 1)),
                "in_path_hex": _hex(obj.get("in_path")),
                "in_path_len_enc": int(obj.get("in_path_len_enc", 0) or 0),
                "time": clock.iso(),
            }
            contact = None
            for _nid, node, _k, _e in self._all_nodes():
                if _nid == node_id:
                    try:
                        contact = node.contact_find(bytes.fromhex(peer.lower()))
                    except Exception:
                        contact = None
                    break
            if contact is not None:
                item["out_path"] = _path_text(contact.out_path, ((int(contact.out_path_len) >> 6) + 1) if contact.out_path_len != 0xFF else 1)
                item["out_path_hex"] = _hex(contact.out_path)
                item["out_path_len"] = int(contact.out_path_len)
            self.path_discoveries[node_id + ":" + peer] = item
            self._emit_event("path_discovery", item)
        except Exception:
            pass

    def _capture_trace(self, node_id, obj):
        try:
            if not isinstance(obj, dict):
                return
            hashes = bytes(obj.get("path_hashes", obj.get("data", b"")) or b"")
            snrs = []
            for b in bytes(obj.get("path_snrs", b"") or b""):
                snrs.append(((b - 256) if b > 127 else b) / 4.0)
            item = {
                "node_id": node_id,
                "tag": int(obj.get("tag", 0) or 0),
                "auth": int(obj.get("auth", 0) or 0),
                "flags": int(obj.get("flags", 0) or 0),
                "path_hashes_hex": _hex(hashes),
                "path_snrs": snrs,
                "final_snr": float(obj.get("snr", 0.0) or 0.0),
                "final_snr_q4": int(obj.get("final_snr_q4", 0) or 0),
                "rssi": int(obj.get("rssi", 0) or 0),
                "time": clock.iso(),
            }
            _ring_append(self.traces, item, MAX_TRACES)
            self._emit_event("trace", item)
        except Exception:
            pass

    def _capture_packet(self, pkt, direction):
        try:
            self._pkt_seq += 1
            origin = getattr(pkt, "origin", None)
            origin_id = ""
            if origin is not None:
                for nid, node, _k, _e in self._all_nodes():
                    if node is origin:
                        origin_id = nid
                        break
            raw = bytes(getattr(pkt, "raw", b"") or b"")
            item = {
                "seq": self._pkt_seq,
                "key": "%s:%d" % (self.boot_id, self._pkt_seq),
                "direction": direction,
                "origin_id": origin_id,
                "route": int(getattr(pkt, "route", 0) or 0),
                "route_name": ("Flood" if getattr(pkt, "is_flood", False) else "Direct"),
                "payload_type": int(getattr(pkt, "payload_type", 0) or 0),
                "payload_type_name": getattr(pkt, "payload_type_name", "") or "",
                "payload_len": int(getattr(pkt, "payload_len", 0) or 0),
                "header": int(raw[0]) if raw else 0,
                "snr": float(getattr(pkt, "snr", 0.0) or 0.0),
                "rssi": int(getattr(pkt, "rssi", 0) or 0),
                "hops": int(getattr(pkt, "hops", 0) or 0),
                "path": _path_text(getattr(pkt, "path", b""), getattr(pkt, "path_hash_size", 1)),
                "path_hex": _hex(getattr(pkt, "path", b"")),
                "path_hash_size": int(getattr(pkt, "path_hash_size", 1) or 1),
                "channel_hash": getattr(pkt, "channel_hash", None),
                "src_hash": getattr(pkt, "src_hash", None),
                "packet_hash": _hex(getattr(pkt, "packet_hash", b""))[:16],
                "flags": int(getattr(pkt, "flags", 0) or 0),
                "forwarded": bool(getattr(pkt, "forwarded", False)),
                "dropped": bool(getattr(pkt, "dropped", False)),
                "timestamp_ms": int(getattr(pkt, "timestamp_ms", 0) or 0),
                "payload_hex": _hex(getattr(pkt, "payload", b""))[:384],
                "raw_hex": _hex(raw)[:384],
            }
            _ring_append(self.packets, item, MAX_PACKETS)
            self._emit_event("packet", item)
        except Exception:
            pass

    def _capture_advert(self, adv):
        try:
            if not isinstance(adv, dict):
                return
            item = {
                "pubkey": _hex(adv.get("pubkey")),
                "name": adv.get("name", "") or "",
                "adv_type": int(adv.get("adv_type", 0) or 0),
                "timestamp": int(adv.get("timestamp", 0) or 0),
                "lat": float(adv.get("lat", 0.0) or 0.0),
                "lon": float(adv.get("lon", 0.0) or 0.0),
                "snr": float(adv.get("snr", 0.0) or 0.0),
                "rssi": int(adv.get("rssi", 0) or 0),
                "verified": bool(adv.get("verified", False)),
                "time": clock.iso(),
            }
            _ring_append(self.adverts, item, MAX_ADVERTS)
            self._emit_event("advert", item)
        except Exception:
            pass

    def sample_history(self):
        try:
            totals = {"rx_total": 0, "tx_total": 0, "rx_forwarded": 0}
            for _nid, node, _k, _e in self._all_nodes():
                stats = node.stats() or {}
                for key in totals:
                    totals[key] += int(stats.get(key, 0) or 0)
            st = radio.status() or {}
            item = {
                "time": clock.iso(),
                "uptime_s": int(clock.uptime_seconds()),
                "rx_total": totals["rx_total"],
                "tx_total": totals["tx_total"],
                "rx_forwarded": totals["rx_forwarded"],
                "battery_mv": battery.voltage_mv(),
                "noise_floor_dbm": int(st.get("noise_floor_dbm", 0) or 0),
                "cad_busy_count": int(st.get("cad_busy_count", 0) or 0),
            }
            _ring_append(self.history, item, MAX_HISTORY)
            return item
        except Exception:
            return None

    # -- snapshot ------------------------------------------------------------

    def _stats_dict(self, node):
        try:
            stats = node.stats() or {}
        except Exception:
            return {}
        return {k: int(v) for k, v in stats.items() if isinstance(v, int)}

    def _contact_dict(self, contact):
        out_len = int(getattr(contact, "out_path_len", 0xFF))
        if out_len == 0xFF:
            hops = None
            hash_size = 1
        else:
            hash_size = (out_len >> 6) + 1
            hops = out_len & 0x3F
        return {
            "pubkey": _hex(contact.pubkey),
            "name": contact.name or "",
            "type": int(getattr(contact, "type", 0) or 0),
            "last_seen": int(getattr(contact, "last_seen", 0) or 0),
            "last_advert": int(getattr(contact, "last_advert", 0) or 0),
            "out_path": _path_text(contact.out_path, hash_size),
            "out_path_len": out_len,
            "out_hops": hops,
            "path_hash_size": hash_size,
        }

    def _node_snapshot(self, node_id, node, kind, entry, compact=False):
        entry = entry or {}
        if node is None:
            snap = {
                "id": node_id,
                "kind": kind,
                "config_name": entry.get("config_name") or node_id,
                "name": entry.get("name") or "",
                "pubkey": "",
                "live": False,
                "pending": True,
                "port": entry.get("port"),
                "ble": bool(self.state.get("ble_id") == node_id),
                "admin": bool(entry.get("admin", True)),
                "read_only": bool(entry.get("read_only", False)),
                "allow_secrets": bool(entry.get("allow_secrets", True)),
                "adv_type": int(entry.get("adv_type", 1) or 1),
                "stats": {},
                "errors": [],
                "pending_inbox": 0,
                "status": "pending reboot",
            }
            if not compact:
                snap.update({
                    "channels": [],
                    "regions": [],
                    "contacts": [],
                    "neighbors": [],
                    "acl_clients": [],
                })
            return snap
        contacts = []
        contact_by_pub = {}
        if not compact:
            try:
                raw_contacts = list(node.contacts())[:MAX_CONTACTS_SHOWN]
                contacts = [self._contact_dict(c) for c in raw_contacts]
                contact_by_pub = {_hex(c.pubkey): c for c in raw_contacts}
            except Exception:
                contacts = []
        neighbors = []
        if not compact:
            try:
                for info in node.neighbors():
                    pub = _hex(info.get("pubkey"))
                    known = contact_by_pub.get(pub)
                    neighbors.append(
                        {
                            "pubkey": pub,
                            "name": info.get("name") or (known.name if known else ""),
                            "snr": float(info.get("snr", 0.0) or 0.0),
                            "heard_timestamp": int(info.get("heard_timestamp", 0) or 0),
                            "advert_timestamp": int(info.get("advert_timestamp", 0) or 0),
                            "latitude": float(getattr(known, "latitude", 0) or 0) / 1000000.0 if known else 0.0,
                            "longitude": float(getattr(known, "longitude", 0) or 0) / 1000000.0 if known else 0.0,
                        }
                    )
            except Exception:
                neighbors = []
        acl = []
        if kind == "repeater" and not compact:
            try:
                for client in node.acl_clients():
                    pub = _hex(client.get("pubkey"))
                    known = contact_by_pub.get(pub)
                    acl.append(
                        {
                            "pubkey": pub,
                            "name": known.name if known else "",
                            "permissions": int(client.get("permissions", 0) or 0),
                            "shared_login": bool(client.get("shared_login", False)),
                            "last_activity": int(client.get("last_activity", 0) or 0),
                            "last_timestamp": int(client.get("last_timestamp", 0) or 0),
                            "out_path_len": int(client.get("out_path_len", 0xFF)),
                        }
                    )
            except Exception:
                acl = []
        channels = []
        if not compact:
            try:
                channels = [
                    {"name": c.name, "hash": int(c.hash) if c.hash is not None else None}
                    for c in node.channels()
                ]
            except Exception:
                channels = []
        regions = []
        if not compact:
            try:
                regions = [{"name": r[0]} for r in node.regions_list]
            except Exception:
                regions = []
        ble_pin = 0
        try:
            ble_pin = int(getattr(node.runtime, "ble_pin", 0) or 0)
        except Exception:
            ble_pin = 0
        pos = node.position()
        snap = {
            "id": node_id,
            "kind": kind,
            "config_name": entry.get("config_name") or "",
            "name": node.name(),
            "pubkey": _hex(node.pubkey),
            "live": True,
            "pending": False,
            "position": list(pos) if kind == "repeater" else None,
            "latitude": pos[0],
            "longitude": pos[1],
            "port": getattr(node, "port", None) if kind == "companion" else None,
            "ble": bool(getattr(node, "ble", False)) if kind == "companion" else False,
            "ble_name": getattr(node, "ble_name", "") or "" if kind == "companion" else "",
            "ble_pin": ble_pin,
            "admin": bool(getattr(node, "admin", True)) if kind == "companion" else False,
            "read_only": bool(getattr(node, "read_only", False)) if kind == "companion" else False,
            "allow_secrets": bool(getattr(node, "allow_secrets", True)) if kind == "companion" else True,
            "role": getattr(node, "role", "") or "" if kind == "companion" else "",
            "idle_timeout_s": int(getattr(node, "idle_timeout_s", 0) or 0),
            "heartbeat_s": int(getattr(node, "heartbeat_s", 0) or 0),
            "adv_type": int(getattr(node, "_adv_type", 1) or 1),
            "tls": bool(getattr(node, "tls_cert", "") or getattr(node, "tls_key", "")),
            "status": node.status() if kind == "companion" else "repeater core",
            "stats": self._stats_dict(node),
            "errors": _error_dicts(node.errors()),
            "pending_inbox": int(node.pending_messages()),
            "repeat": bool(node.repeat()) if hasattr(node, "repeat") else False,
            "owner_info": node.owner_info() or "" if hasattr(node, "owner_info") else "",
            "guest_password": node.guest_password() or "" if hasattr(node, "guest_password") else "",
            "read_only_password": node.read_only_password() or "" if hasattr(node, "read_only_password") else "",
            "allow_read_only": bool(node.allow_read_only()) if hasattr(node, "allow_read_only") else False,
            "advert_loc_policy": int(node.advert_loc_policy()) if hasattr(node, "advert_loc_policy") else 0,
            "path_hash_mode": int(node.path_hash_mode()) if hasattr(node, "path_hash_mode") else 0,
            "multi_acks": bool(node.multi_acks()) if hasattr(node, "multi_acks") else False,
        }
        if not compact:
            snap["channels"] = channels
            snap["regions"] = regions
            snap["contacts"] = contacts
            snap["neighbors"] = neighbors
            snap["acl_clients"] = acl
        if kind == "repeater":
            try:
                snap["advert_interval_s"] = int(node.advert_interval())
                snap["flood_advert_interval_s"] = int(node.flood_advert_interval())
            except Exception:
                snap["advert_interval_s"] = 0
                snap["flood_advert_interval_s"] = 0
            snap["enabled"] = True
        return snap

    def _tx_duty_cycle_percent(self):
        for _nid, node, _kind, _entry in self._all_nodes():
            rt = getattr(node, "runtime", None)
            if rt is not None:
                af = float(getattr(rt, "airtime_factor", 1.0) or 0.0)
                return round(100.0 / (af + 1.0), 2)
        return 50.0

    def snapshot(self, compact=False):
        if not self.history:
            self.sample_history()
        st = radio.status()
        try:
            wifi = net.wifi_status()
        except Exception:
            wifi = {"mode": "unavailable", "sta": {"ip": ""}, "ap": {"ip": ""}}
        used_kb, total_kb = storage.statvfs_kb("/")
        machine_name = ""
        try:
            machine_name = os.uname().machine  # noqa: B018 - MicroPython uname
        except Exception:
            pass
        mem_free = None
        try:
            import gc

            mem_free = int(gc.mem_free())
        except Exception:
            mem_free = None
        nodes = []
        repeater_snap = None
        rpt_entry = self.state.get("repeater") or {}
        if self.repeater is not None or rpt_entry.get("enabled"):
            repeater_snap = self._node_snapshot("repeater", self.repeater, "repeater", rpt_entry, compact)
            repeater_snap["enabled"] = self.repeater is not None
            nodes.append(repeater_snap)
        else:
            repeater_snap = self._node_snapshot("repeater", None, "repeater", rpt_entry, compact)
            repeater_snap["enabled"] = False
            nodes.append(repeater_snap)
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            snap = self._node_snapshot(entry["id"], self.nodes.get(entry["id"]), "companion", entry, compact)
            snap["ble"] = bool(ble_id and entry["id"] == ble_id and snap["live"])
            nodes.append(snap)
        try:
            device_errors = _error_dicts(mesh.get_device().errors())
        except Exception:
            device_errors = []
        needs_setup = not bool(self.state.get("setup_done")) and (
            repeater_snap.get("name") in ("", rpt_entry.get("config_name") or "repeater")
            or not self.effective_wifi()[0]
        )
        return {
            "device": {
                "board": st.get("board") or "",
                "machine": machine_name,
                "version": mesh.VERSION,
                "battery_mv": battery.voltage_mv(),
                "uptime_s": clock.uptime_seconds(),
                "now_iso": clock.iso(),
                "epoch": int(clock.now_seconds()),
                "storage_used_kb": used_kb,
                "storage_total_kb": total_kb,
                "mem_free": mem_free,
                "boot_id": self.boot_id,
                "webui_port": self.webui_port,
                "webui_auth": bool(self.webui_password()),
                "needs_setup": bool(needs_setup),
                "event_seq": self._event_seq,
            },
            "wifi": wifi,
            "wifi_configured_ssid": self.effective_wifi()[0],
            "radio": {
                "freq_khz": st["freq_khz"],
                "freq_mhz": st["freq_khz"] / 1000.0,
                "bw_hz": st["bw_hz"],
                "sf": st["sf"],
                "cr": st["cr"],
                "tx_power": st["tx_power"],
                "preamble": st["preamble"],
                "preamble_auto": bool(st["preamble_auto"]),
                "initialized": bool(st["initialized"]),
                "noise_floor_dbm": int(st.get("noise_floor_dbm", 0) or 0),
                "cad_busy_count": int(st.get("cad_busy_count", 0) or 0),
                "tx_duty_cycle": self._tx_duty_cycle_percent(),
            },
            "compact": bool(compact),
            "nodes": nodes,
            "ble_id": self.state.get("ble_id"),
            "counts": {
                "messages": len(self.messages),
                "packets": len(self.packets),
                "adverts": len(self.adverts),
                "traces": len(self.traces),
                "events": self._event_seq,
            },
            "history": list(self.history[-MAX_HISTORY:]),
            "adverts": list(self.adverts[-16:]),
            "traces": list(self.traces[-16:]),
            "path_discoveries": list(self.path_discoveries.values())[-16:],
            "device_errors": device_errors,
            "features": {"sse": True, "polling": True, "local_nodes": True},
        }

    # -- mutations: repeater / radio ------------------------------------------------

    def _find_companion(self, comp_id):
        for entry in self.state.get("companions", []):
            if entry.get("id") == comp_id:
                return entry
        return None

    def apply_repeater(self, data):
        reboot_required = False
        enabled = _want_bool(data, "enabled")
        rpt_cfg = self.state.setdefault(
            "repeater", {"enabled": True, "config_name": "repeater"}
        )
        if enabled is not None and bool(enabled) != bool(rpt_cfg.get("enabled")):
            rpt_cfg["enabled"] = bool(enabled)
            self.save()
            reboot_required = True
        if self.repeater is None:
            if enabled is None or not enabled:
                return {"ok": True, "reboot_required": reboot_required}
            raise ValueError("repeater is disabled; reboot to enable it first")
        node = self.repeater
        name = _want_str(data, "name", max_len=31, allow_empty=False)
        if name is not None:
            node.name(name)
        lat = _want_float(data, "latitude", lo=-90.0, hi=90.0)
        lon = _want_float(data, "longitude", lo=-180.0, hi=180.0)
        if lat is not None or lon is not None:
            cur_lat, cur_lon = node.position()
            node.set_position(lat if lat is not None else cur_lat, lon if lon is not None else cur_lon)
        for key, setter, max_len in (
            ("owner_info", node.owner_info, 120),
            ("guest_password", node.guest_password, 15),
            ("read_only_password", node.read_only_password, 15),
        ):
            value = _want_str(data, key, max_len=max_len)
            if value is not None:
                setter(value)
        checks = (
            ("allow_read_only", node.allow_read_only, None, None, "bool"),
            ("repeat", node.repeat, None, None, "bool"),
            ("advert_loc_policy", node.advert_loc_policy, 0, 2, "int"),
            ("advert_interval_s", node.advert_interval, 0, None, "int"),
            ("flood_advert_interval_s", node.flood_advert_interval, 0, None, "int"),
            ("path_hash_mode", node.path_hash_mode, 0, 2, "int"),
            ("multi_acks", node.multi_acks, None, None, "bool"),
        )
        for key, setter, lo, hi, kind in checks:
            value = _want_bool(data, key) if kind == "bool" else _want_int(data, key, lo=lo, hi=hi)
            if value is not None:
                setter(value)
        admin_pw = data.get("admin_password")
        if admin_pw:
            if not isinstance(admin_pw, str):
                raise ValueError("admin_password must be a string")
            node.admin_password(admin_pw)
        return {"ok": True, "reboot_required": reboot_required}

    def apply_radio(self, data):
        cfg = radio.config()
        freq_khz = _want_int(data, "freq_khz", lo=150000, hi=2500000)
        freq_mhz = _want_float(data, "freq_mhz", lo=150.0, hi=2500.0)
        if freq_mhz is not None:
            freq_khz = int(round(freq_mhz * 1000))
        if freq_khz is not None:
            cfg.freq_khz.set(freq_khz)
        for key, field, lo, hi in (
            ("bw_hz", cfg.bw_hz, 7000, 500000),
            ("sf", cfg.sf, 5, 12),
            ("cr", cfg.cr, 5, 8),
            ("tx_power", cfg.tx_power, -9, 22),
            ("preamble", cfg.preamble, 0, 65535),
        ):
            value = _want_int(data, key, lo=lo, hi=hi)
            if value is not None:
                field.set(value)
        duty = _want_float(data, "tx_duty_cycle", lo=1.0, hi=100.0)
        if duty is not None:
            for _nid, node, _kind, _entry in self._all_nodes():
                reply = node.run_command("set dutycycle %s" % duty, role="owner")
                if isinstance(reply, str) and reply.startswith("ERROR"):
                    raise ValueError(reply)
        return {"ok": True, "reboot_required": False}

    # -- mutations: companions ---------------------------------------------------------

    def _companion_entry(self, data, companions):
        entry = {
            "name": _want_str(data, "name", max_len=31, allow_empty=False),
            "port": _check_port(_want_int(data, "port", default=0), companions, webui_port=self.webui_port),
            "admin": bool(_want_bool(data, "admin", default=True)),
            "read_only": bool(_want_bool(data, "read_only", default=False)),
        }
        for key, default in COMPANION_DEFAULTS.items():
            if key == "allow_secrets":
                entry[key] = bool(_want_bool(data, key, default=default))
            elif key == "adv_type":
                entry[key] = _want_int(data, key, default=default, lo=1, hi=4)
            elif key == "idle_timeout_s":
                entry[key] = _want_int(data, key, default=default, lo=0, hi=604800)
            else:
                entry[key] = _want_int(data, key, default=default, lo=0, hi=3600)
        return entry

    def add_companion(self, data):
        companions = self.state.setdefault("companions", [])
        if len(companions) >= MAX_COMPANIONS:
            raise ValueError("at most %d companions per device" % MAX_COMPANIONS)
        entry = self._companion_entry(data, companions)
        if entry["name"] is None:
            entry["name"] = "Companion %d" % (len(companions) + 1)
        seq = int(self.state.get("next_seq") or 1)
        while True:
            comp_id = "c%d" % seq
            config_name = "companion%d" % seq
            seq += 1
            if self._find_companion(comp_id) is None and all(c.get("config_name") != config_name for c in companions):
                break
        self.state["next_seq"] = seq
        entry["id"] = comp_id
        entry["config_name"] = config_name
        companions.append(entry)
        self.save()
        return {"ok": True, "reboot_required": True, "companion": entry}

    def edit_companion(self, comp_id, data):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        reboot_required = False
        clean = {}
        if "name" in data:
            name = _want_str(data, "name", max_len=31, allow_empty=False)
            if name is None:
                raise ValueError("name is required")
            clean["name"] = name
        if "port" in data:
            clean["port"] = _check_port(
                _want_int(data, "port", default=0), self.state.get("companions", []),
                exclude_id=comp_id, webui_port=self.webui_port,
            )
        for key in ("admin", "read_only", "allow_secrets"):
            value = _want_bool(data, key)
            if value is not None:
                clean[key] = bool(value)
        for key, lo, hi in (("adv_type", 1, 4), ("idle_timeout_s", 0, 604800), ("heartbeat_s", 0, 3600)):
            value = _want_int(data, key, lo=lo, hi=hi)
            if value is not None:
                clean[key] = value
        ble_pin = None
        if "ble_pin" in data:
            ble_pin = _want_int(data, "ble_pin", lo=0, hi=999999)
            if ble_pin is None:
                raise ValueError("ble_pin is required")
        node = self.nodes.get(comp_id)
        for key, value in clean.items():
            if entry.get(key) != value:
                entry[key] = value
                if key != "name":
                    reboot_required = True
        if node is not None:
            if "name" in clean and clean["name"] != node.name():
                node.name(clean["name"])
            if ble_pin is not None:
                node.set_ble_pin(ble_pin)
                try:
                    node.save()
                except Exception:
                    pass
        self.save()
        return {"ok": True, "reboot_required": reboot_required, "companion": entry}

    def remove_companion(self, comp_id):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        self.state["companions"] = [c for c in self.state.get("companions", []) if c.get("id") != comp_id]
        if self.state.get("ble_id") == comp_id:
            self.state["ble_id"] = None
        self.save()
        return {"ok": True, "reboot_required": True, "removed": comp_id}

    def set_ble(self, data):
        comp_id = data.get("id")
        if comp_id in ("", "none", "None"):
            comp_id = None
        if comp_id is not None:
            if not isinstance(comp_id, str):
                raise ValueError("id must be a companion id string or null")
            if self._find_companion(comp_id) is None:
                raise ValueError("unknown companion %r" % (comp_id,))
        changed = comp_id != self.state.get("ble_id")
        self.state["ble_id"] = comp_id
        self.save()
        return {"ok": True, "ble_id": comp_id, "reboot_required": bool(changed)}

    def set_ble_pin(self, comp_id, data):
        _nid, node, kind, _entry = self.node_by_id(comp_id)
        if kind != "companion":
            raise ValueError("BLE PIN applies to a companion")
        pin = _want_int(data, "pin", lo=0, hi=999999)
        if pin is None and "ble_pin" in data:
            pin = _want_int(data, "ble_pin", lo=0, hi=999999)
        if pin is None:
            raise ValueError("pin is required")
        node.set_ble_pin(pin)
        try:
            node.save()
        except Exception:
            pass
        return {"ok": True, "reboot_required": False, "ble_pin": int(pin)}

    # -- mutations: wifi / security / backup / setup -------------------------------------

    def set_wifi(self, data):
        if "ssid" not in data:
            raise ValueError("ssid is required")
        ssid = _want_str(data, "ssid", max_len=32)
        if ssid is None:
            raise ValueError("ssid must be a string")
        if "password" in data and data["password"] is None:
            raise ValueError("password must be a string")
        password = _want_str(data, "password", default="", max_len=64)
        self.state["wifi"] = {"ssid": ssid, "password": password}
        self.save()
        return {"ok": True, "reboot_required": True}

    def scan_wifi(self):
        try:
            found = net.scan_wifi()
        except Exception as exc:
            raise ValueError("WiFi scan unavailable: %s" % (exc,))
        return {"ok": True, "networks": found[:32]}

    def set_security(self, data):
        password = _want_str(data, "webui_password", default=None, max_len=64)
        if password is None:
            return {"ok": True, "reboot_required": False}
        if password and len(password) < 8:
            raise ValueError("webui_password must be at least 8 characters (or blank to clear)")
        self.state["webui_password"] = password
        self.save()
        return {"ok": True, "reboot_required": False}

    def sync_clock(self):
        if asyncio is None:
            raise ValueError("asyncio unavailable on this port")
        try:
            loop = asyncio.get_running_loop()
        except Exception:
            try:
                loop = asyncio.get_event_loop()
            except Exception:
                raise ValueError("no running event loop for NTP sync")
        task = loop.create_task(net.sync_time())
        return {"ok": True, "started": True, "task": str(task)}

    def backup_export(self, include_secrets=False):
        doc = json.loads(json.dumps(self.state))
        if not include_secrets:
            if doc.get("wifi"):
                doc["wifi"]["password"] = "***" if doc["wifi"].get("password") else ""
            if doc.get("webui_password"):
                doc["webui_password"] = "***"
        return {
            "format": "mcmpy-webui-state",
            "version": STATE_VERSION,
            "exported_at": clock.iso(),
            "include_secrets": bool(include_secrets),
            "state": doc,
        }

    def backup_import(self, data):
        doc = data.get("state") if isinstance(data.get("state"), dict) else data
        if not isinstance(doc, dict) or not isinstance(doc.get("companions"), list):
            raise ValueError("backup must be a WebUI state object")
        wifi = doc.get("wifi") or {}
        if wifi.get("password") == "***" or doc.get("webui_password") == "***":
            raise ValueError("redacted backup cannot restore secrets; re-export with include_secrets")
        self.state = _normalize_state(doc)
        self.state["setup_done"] = bool(doc.get("setup_done", True))
        self.save()
        return {"ok": True, "reboot_required": True}

    def apply_setup(self, data):
        result = {"ok": True, "reboot_required": False}
        repeater_data = data.get("repeater") if isinstance(data.get("repeater"), dict) else data
        if repeater_data:
            result = self.apply_repeater(dict(repeater_data))
        if any(k in data for k in ("freq_mhz", "freq_khz", "bw_hz", "sf", "cr", "tx_power", "preamble")):
            self.apply_radio(data)
        wifi_data = data.get("wifi") if isinstance(data.get("wifi"), dict) else data
        if "ssid" in wifi_data or "password" in wifi_data:
            wifi = self.set_wifi(wifi_data)
            result["reboot_required"] = bool(result.get("reboot_required") or wifi["reboot_required"])
        if "webui_password" in data:
            self.set_security(data)
        self.state["setup_done"] = True
        self.save()
        result["ok"] = True
        return result

    # -- mutations: per-node mesh -------------------------------------------------------

    def _node_channels(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        action = str(data.get("action") or "add").lower()
        name = _want_str(data, "name", max_len=63, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        if action == "add":
            if node.channel(name) is not None:
                raise ValueError("channel %r already exists on this node" % name)
            psk_hex = data.get("psk_hex") or data.get("psk")
            if psk_hex:
                if not isinstance(psk_hex, str):
                    raise ValueError("psk_hex must be a hex string")
                try:
                    psk = bytes.fromhex(psk_hex.strip())
                except Exception:
                    raise ValueError("psk_hex must be valid hex")
                node.add_channel(name, psk=psk)
            else:
                node.add_channel(name)
        elif action == "remove":
            node.remove_channel(name)
        else:
            raise ValueError("action must be add or remove")
        return {"ok": True, "reboot_required": False}

    def _node_regions(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        action = str(data.get("action") or "add").lower()
        name = _want_str(data, "name", max_len=31, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        if action == "add":
            psk_hex = data.get("psk_hex")
            if psk_hex:
                try:
                    psk = bytes.fromhex(str(psk_hex).strip())
                except Exception:
                    raise ValueError("psk_hex must be valid hex")
                node.add_region(name, psk=psk)
            else:
                node.add_region(name)
        elif action == "remove":
            node.remove_region(name)
        else:
            raise ValueError("action must be add or remove")
        return {"ok": True, "reboot_required": False}

    def _node_contacts(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        action = str(data.get("action") or "add").lower()
        if action == "remove":
            ref = data.get("pubkey") or data.get("ref") or data.get("name")
            if ref is None:
                raise ValueError("pubkey or name is required")
            resolved = ref
            if isinstance(ref, str) and len(ref.strip()) == 64:
                try:
                    resolved = bytes.fromhex(ref.strip())
                except Exception:
                    pass
            if not node.remove_contact(resolved):
                raise KeyError("unknown contact %r" % (ref,))
            return {"ok": True, "reboot_required": False}
        if action != "add":
            raise ValueError("action must be add or remove")
        name = _want_str(data, "name", max_len=31, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        pubkey_hex = _want_str(data, "pubkey", max_len=128, allow_empty=False)
        if pubkey_hex is None:
            raise ValueError("pubkey must be 64 hex characters")
        try:
            pubkey = bytes.fromhex(pubkey_hex.strip())
        except Exception:
            raise ValueError("pubkey must be 64 hex characters")
        if len(pubkey) != 32:
            raise ValueError("pubkey must be 64 hex characters")
        node.add_contact(
            name,
            pubkey,
            type=_want_int(data, "type", default=1, lo=0, hi=15),
            flags=_want_int(data, "flags", default=0, lo=0, hi=255),
        )
        return {"ok": True, "reboot_required": False}

    def _node_neighbor_remove(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        ref = data.get("pubkey") or data.get("ref") or data.get("name")
        if ref is None:
            raise ValueError("pubkey is required")
        resolved = ref
        if isinstance(ref, str) and len(ref.strip()) >= 4:
            try:
                resolved = bytes.fromhex(ref.strip())
            except Exception:
                resolved = ref
        if not node.remove_neighbor(resolved):
            raise KeyError("unknown neighbor %r" % (ref,))
        return {"ok": True, "reboot_required": False}

    def _node_acl_remove(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "repeater":
            raise ValueError("ACL clients are only available on the repeater")
        ref = data.get("pubkey") or data.get("ref")
        if ref is None:
            raise ValueError("pubkey is required")
        resolved = ref
        if isinstance(ref, str):
            try:
                resolved = bytes.fromhex(ref.strip())
            except Exception:
                resolved = ref
        if not node.remove_acl_client(resolved):
            raise KeyError("unknown ACL client %r" % (ref,))
        return {"ok": True, "reboot_required": False}

    def _node_command(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        line = _want_str(data, "line", max_len=512, allow_empty=False)
        if line is None:
            raise ValueError("line is required")
        out = node.run_command(line, role="owner")
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return {"ok": True, "output": str(out or "")[:8192]}

    def _node_discover(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "repeater" or not hasattr(node, "discover_neighbors"):
            raise ValueError("neighbour discovery is only available on the repeater")
        node.discover_neighbors()
        return {"ok": True, "node_id": node_id}

    def _node_advert(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        mode = str(data.get("mode") or "flood").lower()
        if mode in ("zero", "zero_hop", "zero-hop", "local"):
            flood = False
        elif mode in ("flood", ""):
            flood = True
        else:
            raise ValueError("mode must be flood or zero_hop")
        result = node.send_advert(flood=flood)
        return {"ok": True, "node_id": node_id, "flood": flood, "success": bool(getattr(result, "success", True))}

    def send_advert(self, data):
        target = data.get("target") or data.get("node_id") or "repeater"
        return self._node_advert(target, data)

    def _peer_bytes(self, node, value):
        if value is None:
            raise ValueError("pubkey is required")
        if isinstance(value, str):
            text = value.strip()
            contact = node.contact(text)
            if contact is not None:
                return bytes(contact.pubkey)
            try:
                pub = bytes.fromhex(text)
            except Exception:
                raise ValueError("pubkey must be 64 hex characters or a contact name")
            if len(pub) != 32:
                raise ValueError("pubkey must be 64 hex characters")
            return pub
        return bytes(value)

    def _node_path_discovery(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        pub = self._peer_bytes(node, data.get("pubkey") or data.get("peer") or data.get("contact"))
        result = node.send_path_discovery(pub)
        if result is None:
            raise ValueError("path discovery could not be sent (unknown contact?)")
        key = node_id + ":" + _hex(pub)
        self.path_discoveries[key] = {
            "node_id": node_id,
            "peer": _hex(pub),
            "tag": int(result.tag),
            "status": "sent",
            "time": clock.iso(),
        }
        return {"ok": True, "tag": int(result.tag), "timeout_ms": int(result.timeout_ms), "is_flood": bool(result.is_flood)}

    def _node_trace(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        hash_size = _want_int(data, "hash_size", default=1, lo=1, hi=4)
        if hash_size not in (1, 2, 4):
            raise ValueError("hash_size must be 1, 2 or 4")
        hops = data.get("hops") or []
        if not isinstance(hops, list) or not hops:
            raise ValueError("hops must be a non-empty list")
        path = bytearray()
        for hop in hops:
            if isinstance(hop, dict):
                hop = hop.get("pubkey") or hop.get("prefix") or hop.get("hex")
            if not isinstance(hop, str):
                raise ValueError("each hop must be a pubkey or hex prefix string")
            text = hop.strip().lower()
            try:
                raw = bytes.fromhex(text)
            except Exception:
                contact = node.contact(hop)
                if contact is None:
                    raise ValueError("unknown trace hop %r" % (hop,))
                raw = bytes(contact.pubkey)
            if len(raw) > hash_size:
                raw = raw[:hash_size]
            if len(raw) != hash_size:
                raise ValueError("each trace hop needs at least %d byte(s) of hex" % hash_size)
            path.extend(raw)
        result = node.send_trace(bytes(path), hash_size=hash_size)
        return {"ok": True, "success": bool(result.success), "tag": int(result.tag), "timeout_ms": int(result.timeout_ms), "path": _path_text(bytes(path), hash_size)}

    # -- messages ---------------------------------------------------------------

    def send_message(self, data):
        node_id = data.get("node_id") or data.get("node") or "repeater"
        _nid, node, _k, _e = self.node_by_id(node_id)
        kind = str(data.get("kind") or "contact").lower()
        if kind == "channel_data":
            text = _want_str(data, "text", max_len=1024) or ""
        else:
            text = _want_str(data, "text", max_len=1024, allow_empty=False)
        status = "sent"
        ack = 0
        result = None
        pubkey = b""
        channel_name = ""
        data_type = 0
        if kind == "channel":
            channel_name = _want_str(data, "channel", max_len=63, allow_empty=False)
            result = node.send_channel_message(channel_name, text)
        elif kind == "channel_data":
            channel_name = _want_str(data, "channel", max_len=63, allow_empty=False)
            data_type = _want_int(data, "data_type", lo=1, hi=65535)
            if data_type is None:
                raise ValueError("data_type is required")
            data_hex = _want_str(data, "data_hex", max_len=512) or ""
            try:
                payload = bytes.fromhex(data_hex.strip()) if data_hex.strip() else b""
            except Exception:
                raise ValueError("data_hex must be valid hex")
            result = node.send_channel_data(channel_name, data_type, payload)
        elif kind in ("contact", "dm", "direct"):
            peer = data.get("pubkey") or data.get("contact") or data.get("target")
            pub = self._peer_bytes(node, peer)
            pubkey = pub
            result = node.send_dm(pub, text)
        else:
            raise ValueError("kind must be channel, channel_data or contact")
        if result is None or not getattr(result, "success", False):
            raise ValueError("send failed (unknown channel/contact or message too long)")
        ack = int(getattr(result, "ack", 0) or 0)
        if ack:
            status = "pending"
        self._msg_seq += 1
        path = bytes(getattr(result, "path", b"") or b"")
        hash_size = int(getattr(result, "path_hash_size", 1) or 1)
        item = {
            "seq": self._msg_seq,
            "key": "|".join([node_id, "out", kind, channel_name, _hex(pubkey), node.name(), str(int(clock.now_seconds())), text[:160]]),
            "node_id": node_id,
            "node_name": node.name(),
            "direction": "out",
            "status": status,
            "kind": "channel_data" if kind == "channel_data" else kind,
            "pubkey": _hex(pubkey),
            "contact_name": "",
            "channel_name": channel_name,
            "channel_idx": 0,
            "sender": node.name(),
            "text": text,
            "raw_text": text,
            "txt_type": 0,
            "data_type": int(data_type) if kind == "channel_data" else 0,
            "data_hex": str(data.get("data_hex", "") or "").upper(),
            "attempt": 0,
            "timestamp": int(clock.now_seconds()),
            "timestamp_ms": int(clock.now_ms()),
            "snr": 0.0,
            "rssi": 0,
            "hops": len(path) // hash_size if hash_size else 0,
            "path": _path_text(path, hash_size),
            "path_hex": _hex(path),
            "path_hash_size": hash_size,
            "is_flood": bool(getattr(result, "is_flood", True)),
            "ack": ack,
            "timeout_ms": int(getattr(result, "timeout_ms", 0) or 0),
            "raw_hex": "",
        }
        if ack:
            self._pending_acks[(node_id, ack)] = item["seq"]
        _ring_append(self.messages, item, MAX_MESSAGES)
        self._emit_event("message", item)
        return {"ok": True, "message": item, "success": True, "is_flood": item["is_flood"], "ack": ack, "timeout_ms": item["timeout_ms"]}

    # -- HTTP dispatch ------------------------------------------------------------

    def _authorized(self, headers):
        password = self.webui_password()
        if not password:
            return True
        auth = (headers or {}).get("authorization") or ""
        if not auth.lower().startswith("basic "):
            return False
        try:
            decoded = binascii.a2b_base64(auth[6:].strip()).decode()
        except Exception:
            return False
        _user, _sep, given = decoded.partition(":")
        return given == password

    def dispatch(self, method, path, body=b"", headers=None):
        """Route one request. Returns (status, content_type, body_bytes)."""
        method = (method or "GET").upper()
        path_only, query = _split_path(path)
        if not self._authorized(headers):
            return 401, "application/json", b'{"error":"unauthorized","auth":"required"}'
        try:
            if method == "GET" and path_only in STATIC_FILES:
                name = STATIC_FILES[path_only]
                return 200, CONTENT_TYPES[name], self.read_asset(name)
            if method == "GET" and path_only == "/favicon.ico":
                return 204, "image/x-icon", b""
            if method == "GET" and path_only == "/api/state":
                compact = query.get("compact") in ("1", "true", "yes")
                return _json_response(200, self.snapshot(compact))
            if method == "GET" and path_only == "/api/messages":
                return _json_response(200, self._list_messages(query))
            if method == "GET" and path_only == "/api/packets":
                return _json_response(200, self._list_packets(query))
            if method == "GET" and path_only == "/api/events":
                since = int(query.get("since", 0) or 0)
                payload = "".join(_sse_event(e) for e in self.events_after(since, 128))
                return 200, "text/event-stream", payload.encode()
            if method == "GET" and path_only == "/api/backup":
                include = query.get("include_secrets") in ("1", "true", "yes")
                return _json_response(200, self.backup_export(include))
            if path_only.startswith("/api/"):
                data = _parse_body(body) if method in ("POST", "PUT", "PATCH") else {}
                return self._dispatch_post(method, path_only, data)
            return _json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return _json_response(404, {"error": str(exc).strip("'") or "not found"})
        except ValueError as exc:
            return _json_response(400, {"error": str(exc)})
        except Exception as exc:
            return _json_response(500, {"error": "internal error: %s" % (exc,)})

    def _list_messages(self, query):
        node_id = query.get("node") or ""
        try:
            limit = int(query.get("limit", MAX_MESSAGES) or MAX_MESSAGES)
        except Exception:
            limit = MAX_MESSAGES
        limit = max(1, min(limit, MAX_MESSAGES))
        items = [m for m in self.messages if not node_id or m.get("node_id") == node_id]
        return {"ok": True, "messages": items[-limit:], "pending_inbox": self._pending_counts()}

    def _pending_counts(self):
        out = {}
        for node_id, node, _k, _e in self._all_nodes():
            try:
                out[node_id] = int(node.pending_messages())
            except Exception:
                out[node_id] = 0
        return out

    def _list_packets(self, query):
        try:
            limit = int(query.get("limit", MAX_PACKETS) or MAX_PACKETS)
        except Exception:
            limit = MAX_PACKETS
        limit = max(1, min(limit, MAX_PACKETS))
        return {"ok": True, "packets": list(self.packets[-limit:])}

    def _dispatch_post(self, method, path, data):
        parts = [p for p in path.strip("/").split("/") if p]
        if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "companions"]:
            return _json_response(200, self.remove_companion(parts[2]))
        if method != "POST":
            return _json_response(404, {"error": "not found: " + path})
        # /api/nodes/<id>/<action>
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "nodes":
            node_id, action = parts[2], parts[3]
            if action == "channels":
                return _json_response(200, self._node_channels(node_id, data))
            if action == "regions":
                return _json_response(200, self._node_regions(node_id, data))
            if action == "contacts":
                return _json_response(200, self._node_contacts(node_id, data))
            if action == "command":
                return _json_response(200, self._node_command(node_id, data))
            if action == "advert":
                return _json_response(200, self._node_advert(node_id, data))
            if action == "discover":
                return _json_response(200, self._node_discover(node_id, data))
            if action == "path-discovery":
                return _json_response(200, self._node_path_discovery(node_id, data))
            if action == "trace":
                return _json_response(200, self._node_trace(node_id, data))
            if action == "ble-pin":
                return _json_response(200, self.set_ble_pin(node_id, data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "neighbors" and parts[4] == "remove":
            return _json_response(200, self._node_neighbor_remove(parts[2], data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "acl" and parts[4] == "remove":
            return _json_response(200, self._node_acl_remove(parts[2], data))
        if len(parts) == 3 and parts[:2] == ["api", "companions"]:
            comp_id = parts[2]
            return _json_response(200, self.edit_companion(comp_id, data))
        if len(parts) == 4 and parts[:2] == ["api", "companions"] and parts[3] == "delete":
            return _json_response(200, self.remove_companion(parts[2]))
        routes = {
            "/api/repeater": self.apply_repeater,
            "/api/radio": self.apply_radio,
            "/api/companions": self.add_companion,
            "/api/ble": self.set_ble,
            "/api/wifi": self.set_wifi,
            "/api/wifi/scan": lambda d: self.scan_wifi(),
            "/api/security": self.set_security,
            "/api/clock/sync": lambda d: self.sync_clock(),
            "/api/setup": self.apply_setup,
            "/api/advert": self.send_advert,
            "/api/messages/send": self.send_message,
            "/api/backup/import": self.backup_import,
        }
        if path in routes:
            return _json_response(200, routes[path](data))
        if path == "/api/reboot":
            self.pending_reboot = True
            return _json_response(200, {"ok": True, "reboot": True})
        return _json_response(404, {"error": "not found: " + path})


def _parse_body(body):
    if not body:
        return {}
    if isinstance(body, str):
        body = body.encode()
    doc = json.loads(bytes(body).decode())
    if not isinstance(doc, dict):
        raise ValueError("request body must be a JSON object")
    return doc


def _json_response(status, doc):
    return status, "application/json", json.dumps(doc).encode()


def _sse_event(event):
    return "id: %d\nevent: %s\ndata: %s\n\n" % (
        int(event.get("seq", 0)),
        str(event.get("type", "message")),
        json.dumps(event.get("data", {})),
    )


def make_webui(state_path=None, reset_fn=None, webui_port=WEBUI_PORT, asset_dir=None):
    """Load desired state and build live nodes from it."""
    path = state_path or _state_path()
    manager = WebUIManager(_load_state(path), path, reset_fn, webui_port, asset_dir=asset_dir)
    manager.build_nodes()
    return manager


# -- HTTP server -------------------------------------------------------------------


async def _read_exact(reader, count):
    readexactly = getattr(reader, "readexactly", None)
    if readexactly is not None:
        return await readexactly(count)
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = await reader.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _unauthorized(writer):
    body = b'{"error":"unauthorized","auth":"required"}'
    writer.write(
        (
            "HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\n"
            'WWW-Authenticate: Basic realm="mcmpy WebUI"\r\n'
            "Content-Length: %d\r\nConnection: close\r\n\r\n" % len(body)
        ).encode()
    )
    writer.write(body)


async def _stream_events(manager, writer, query):
    try:
        since = int(query.get("since", 0) or 0)
    except Exception:
        since = 0
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        b"Cache-Control: no-cache\r\nConnection: keep-alive\r\n\r\n"
    )
    await writer.drain()
    idle_loops = 0
    while True:
        transport = getattr(writer, "transport", None)
        if transport is not None:
            try:
                if transport.is_closing():
                    break
            except Exception:
                pass
        events = manager.events_after(since, 64)
        if events:
            for event in events:
                since = int(event.get("seq", since))
                writer.write(_sse_event(event).encode())
            await writer.drain()
            idle_loops = 0
            continue
        idle_loops += 1
        if idle_loops % 30 == 0:
            writer.write(b": ping\n\n")
            await writer.drain()
        await asyncio.sleep(0.5)


def _close_writer(writer):
    try:
        writer.close()
    except Exception:
        pass
    # MicroPython's Stream.close() is a no-op; the socket lives on .s.
    sock = getattr(writer, "s", None)
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


async def handle_client(manager, reader, writer):
    try:
        line = await reader.readline()
        if not line:
            return
        parts = line.decode().strip().split(" ", 2)
        if len(parts) < 2:
            return
        method, path = parts[0], parts[1]
        headers = {}
        content_length = 0
        while True:
            hline = await reader.readline()
            if hline in (b"\r\n", b"\n", b""):
                break
            text = hline.decode().strip()
            if ":" in text:
                key, value = text.split(":", 1)
                headers[key.strip().lower()] = value.strip()
                if key.strip().lower() == "content-length":
                    try:
                        content_length = int(value.strip())
                    except ValueError:
                        content_length = 0
        path_only, query = _split_path(path)
        if method == "GET" and path_only == "/api/events":
            if not manager._authorized(headers):
                _unauthorized(writer)
                await writer.drain()
                return
            await _stream_events(manager, writer, query)
            return
        body = b""
        if content_length > 0:
            body = await _read_exact(reader, min(content_length, 65536))
        dispatch_method = "GET" if method == "HEAD" else method
        status, ctype, payload = manager.dispatch(dispatch_method, path, body, headers)
        reason = REASONS.get(status, "OK")
        writer.write(
            (
                "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
                "Cache-Control: no-store\r\nConnection: close\r\n"
                % (status, reason, ctype, len(payload))
            ).encode()
        )
        if status == 401:
            writer.write(b'WWW-Authenticate: Basic realm="mcmpy WebUI"\r\n')
        writer.write(b"\r\n")
        if method != "HEAD":
            for off in range(0, len(payload), 4096):
                writer.write(payload[off : off + 4096])
                await writer.drain()
            if not payload:
                await writer.drain()
    except Exception:
        pass
    finally:
        _close_writer(writer)
        if manager.pending_reboot:
            try:
                await asyncio.sleep(1)
            except Exception:
                pass
            manager.reboot_now()


async def start_web(manager):
    ssid, password = manager.effective_wifi()
    ip = ""
    if ssid:
        try:
            ip = await net.start_sta(
                ssid, password or None, hostname=HOSTNAME, timeout_ms=20000
            )
        except Exception as exc:
            print("mcmpy WebUI: WiFi STA failed (%s); starting fallback AP" % (exc,))
            ip = ""
    if not ip:
        try:
            ip = net.start_ap(AP_SSID, AP_PASSWORD)
        except Exception as exc:
            print("mcmpy WebUI: fallback AP failed (%s)" % (exc,))
    if asyncio is None:
        print("mcmpy WebUI: asyncio unavailable on this port")
        return None
    server = await asyncio.start_server(
        lambda r, w: handle_client(manager, r, w), "0.0.0.0", manager.webui_port
    )
    status = net.wifi_status()
    shown_ip = ip or status["sta"].get("ip") or status["ap"].get("ip") or "?"
    print("mcmpy WebUI ready: http://%s:%d/ (WiFi %s)" % (shown_ip, manager.webui_port, status["mode"]))
    return server


MANAGER = make_webui()


@mesh.boot
async def _boot_webui():
    await start_web(MANAGER)


mesh.run()
