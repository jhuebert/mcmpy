# mcmpy Companions app: manage and message multiple companion nodes.
#
# Serves a styled, fully offline web UI (index.html, style.css, app.js in
# this app directory, installed under /apps/companions/) plus a JSON API on
# COMPANIONS_PORT (8100) and companion TCP endpoints in the app's port block
# 8101-8199. The app owns its configured Companion nodes and covers companion
# cards, BLE selection and PIN, ports, contacts, channels, neighbours, regions,
# routes, traces, messaging, console, radio settings, backup and restart.
#
# WiFi credentials and mode come from the shared device NetworkConfig at
# /config/network/config.json, configured in manager mode. The shared web
# password and SSO session are owned by manager mode via mesh.auth.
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
from mcmpy import auth, battery, clock, filtering as flt, http, net, radio, storage

APP_ID = "companions"
APP_NAME = "Companions"
APP_VERSION = "1.0.0"
COMPANIONS_PORT = 8100
COMPANION_PORT_MIN = 8101
COMPANION_PORT_MAX = 8199
MAX_BODY = 65536
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
AUTH_RETRY_MS = 30000
STATE_VERSION = 1
INBOX_LIMIT = 128
MAX_MESSAGES = 96
MAX_EVENTS = 128
MAX_TRACES = 32
MAX_CONTACTS_SHOWN = 256
COMPANION_ADV_TYPE = 1
COMPANION_IDLE_TIMEOUT_S = 28800
COMPANION_HEARTBEAT_S = 15
ASSET_DIR = "/companions"
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "application/javascript"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
    "/fonts/instrument-sans.woff2": ("fonts/instrument-sans.woff2", "font/woff2"),
    "/fonts/plex-mono-400.woff2": ("fonts/plex-mono-400.woff2", "font/woff2"),
    "/fonts/plex-mono-500.woff2": ("fonts/plex-mono-500.woff2", "font/woff2"),
}


class _AuthError(Exception):
    """Sign-in or session failure that maps to HTTP 401."""


# -- state -------------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/companions/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "next_seq": 1,
        "setup_done": False,
        "companions": [],
        "ble_id": None,
    }


def _normalize_state(doc):
    """Merge a persisted or imported document over the current defaults."""
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    for key in ("version", "next_seq", "ble_id", "setup_done"):
        if key in doc:
            state[key] = doc[key]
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
                "allow_secrets": bool(entry.get("allow_secrets", True)),
            }
            companions.append(clean)
        state["companions"] = companions
    return state


def _load_state(path):
    doc = storage.load_json(path, None)
    if doc is None:
        return _default_state()
    return _normalize_state(doc)


def _save_state(path, state):
    storage.save_json(path, state)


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
    for cand in (ASSET_DIR, here, "/apps/companions", "."):
        if not cand:
            continue
        base = cand.rstrip("/")
        if storage.exists(base + "/index.html") or storage.exists(base + "/index.html.gz"):
            return base
    return ASSET_DIR


# -- validation helpers ----------------------------------------------------------


def _check_port(port, companions, exclude_id=None):
    if port is None or port == 0:
        return None
    if port < COMPANION_PORT_MIN or port > COMPANION_PORT_MAX:
        raise ValueError(
            "companion port must be %d..%d (0 or blank = headless)"
            % (COMPANION_PORT_MIN, COMPANION_PORT_MAX)
        )
    for entry in companions:
        if entry.get("id") != exclude_id and entry.get("port") == port:
            raise ValueError("port %d is already used by %s" % (port, entry.get("id")))
    return port


def _next_free_port(companions):
    used = {}
    for entry in companions:
        port = entry.get("port")
        if port:
            used[int(port)] = True
    for port in range(COMPANION_PORT_MIN, COMPANION_PORT_MAX + 1):
        if not used.get(port):
            return port
    return None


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


def _hex_bytes(value, label, length=None, allow_empty=False, error=None):
    text = str(value or "").strip()
    if not text and allow_empty:
        return b""
    try:
        raw = bytes.fromhex(text)
    except Exception:
        raise ValueError(error or ("%s must be valid hex" % label))
    if length is not None and len(raw) != length:
        raise ValueError(error or ("%s must be %d bytes" % (label, length)))
    return raw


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


# -- manager -----------------------------------------------------------------------


class CompanionsManager:
    """Owns configured companion nodes, observers, rings and HTTP dispatch."""

    def __init__(self, state, state_path, reset_fn=None, port=COMPANIONS_PORT, asset_dir=None, app=None):
        self.state = state
        self.state_path = state_path
        self.app = app
        root = state_path.rsplit("/", 1)[0] if "/" in state_path else ""
        self.config_root = app.config_dir() if app is not None else (root + "/" if root else "/")
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.webui_port = self.port
        self.asset_dir = asset_dir or _default_asset_dir()
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        self.nodes = {}
        self.node_errors = {}
        self.pending_reboot = False
        self.pending_manager = False
        self.boot_id = _boot_id()
        self.messages = []
        self.events = []
        self.traces = []
        self.path_discoveries = {}
        self._event_seq = 0
        self._msg_seq = 0
        self._pending_acks = {}
        self._observers_registered = False
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self.reboot_required = False

    # -- persistence / boot ----------------------------------------------------

    def save(self):
        _save_state(self.state_path, self.state)

    def effective_wifi(self):
        try:
            cfg = net.config()
            return cfg.sta_ssid.get() or "", cfg.sta_password.get() or ""
        except Exception:
            return "", ""

    def build_nodes(self):
        """Create live companion nodes from desired state (call once at boot)."""
        self.nodes = {}
        self.node_errors = {}
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            make_companion = self.app.Companion if self.app is not None else mesh.Companion
            try:
                node = make_companion(
                    entry.get("config_name") or entry.get("id"),
                    port=entry.get("port"),
                    ble=bool(ble_id and entry.get("id") == ble_id),
                    admin=bool(entry.get("admin", True)),
                    read_only=bool(entry.get("read_only", False)),
                    allow_secrets=bool(entry.get("allow_secrets", True)),
                    idle_timeout_s=COMPANION_IDLE_TIMEOUT_S,
                    heartbeat_s=COMPANION_HEARTBEAT_S,
                    adv_type=COMPANION_ADV_TYPE,
                )
            except Exception as exc:
                self.node_errors[entry["id"]] = str(exc) or type(exc).__name__
                continue
            want_name = entry.get("name") or ""
            if want_name and want_name != node.name():
                node.name(want_name)
            self.nodes[entry["id"]] = node
        self._register_observers()
        return self

    def _all_nodes(self):
        out = []
        for entry in self.state.get("companions", []):
            node = self.nodes.get(entry.get("id"))
            if node is not None:
                out.append((entry["id"], node, "companion", entry))
        return out

    def node_by_id(self, node_id):
        node_id = str(node_id or "")
        entry = None
        for cand in self.state.get("companions", []):
            if cand.get("id") == node_id:
                entry = cand
                break
        node = self.nodes.get(node_id)
        if node is None:
            if entry is None:
                raise KeyError("unknown node %r" % (node_id,))
            if node_id in self.node_errors:
                raise ValueError("node %r is unavailable: %s" % (node_id, self.node_errors[node_id]))
            raise ValueError("node %r is pending reboot" % (node_id,))
        return node_id, node, "companion", entry

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        self.reboot_required = False
        if to_manager:
            from mcmpy import _apps

            _apps.request_manager_boot(reset=False)
        self.reset_fn()

    # -- observers / rings -------------------------------------------------------

    def _register_observers(self):
        if self._observers_registered:
            return
        self._observers_registered = True
        for node_id, node, kind, _entry in self._all_nodes():
            try:
                node.inbox_limit(INBOX_LIMIT)
            except Exception:
                pass

            def on_message(ctx, _id=node_id):
                self._capture_message(_id, ctx.source)

            def on_ack(ctx, _id=node_id):
                self._capture_ack(_id, ctx.source)

            def on_path(ctx, _id=node_id):
                self._emit_event("path", {"node_id": _id, "peer": _hex((ctx.source or {}).get("peer"))})

            def on_response(ctx, _id=node_id):
                self._capture_response(_id, ctx.source)

            def on_trace(ctx, _id=node_id):
                self._capture_trace(_id, ctx.source)

            for event, fn in (
                (flt.Events.MESSAGE, on_message),
                (flt.Events.ACK, on_ack),
                (flt.Events.PATH, on_path),
                (flt.Events.RESPONSE, on_response),
                (flt.Events.TRACE, on_trace),
            ):
                try:
                    node.listen(event, fn)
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
            "path": mesh.format_path(path, hash_size),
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
                "in_path": mesh.format_path(obj.get("in_path"), ((int(obj.get("in_path_len_enc", 0) or 0) >> 6) + 1)),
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
                item["out_path"] = mesh.format_path(contact.out_path, ((int(contact.out_path_len) >> 6) + 1) if contact.out_path_len != 0xFF else 1)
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
            "out_path": mesh.format_path(contact.out_path, hash_size),
            "out_path_len": out_len,
            "out_hops": hops,
            "path_hash_size": hash_size,
        }

    def _node_snapshot(self, node_id, node, kind, entry, compact=False):
        entry = entry or {}
        if node is None:
            error = self.node_errors.get(node_id) or ""
            snap = {
                "id": node_id,
                "kind": "companion",
                "config_name": entry.get("config_name") or node_id,
                "name": entry.get("name") or "",
                "pubkey": "",
                "live": False,
                "pending": not bool(error),
                "port": entry.get("port"),
                "ble": bool(self.state.get("ble_id") == node_id),
                "admin": bool(entry.get("admin", True)),
                "read_only": bool(entry.get("read_only", False)),
                "allow_secrets": bool(entry.get("allow_secrets", True)),
                "role": "admin" if entry.get("admin", True) else "client",
                "tls": False,
                "stats": {},
                "errors": [],
                "pending_inbox": 0,
                "capacity_error": error,
                "status": ("unavailable: " + error) if error else "pending reboot",
            }
            if not compact:
                snap["regions"] = []
                snap["neighbors"] = []
                snap["channels"] = []
                snap["contacts"] = []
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
            "kind": "companion",
            "config_name": entry.get("config_name") or "",
            "name": node.name(),
            "pubkey": _hex(node.pubkey),
            "live": True,
            "pending": False,
            "latitude": pos[0],
            "longitude": pos[1],
            "port": getattr(node, "port", None),
            "ble": bool(getattr(node, "ble", False)),
            "ble_name": getattr(node, "ble_name", "") or "",
            "ble_pin": ble_pin,
            "admin": bool(getattr(node, "admin", True)),
            "read_only": bool(getattr(node, "read_only", False)),
            "allow_secrets": bool(getattr(node, "allow_secrets", True)),
            "role": getattr(node, "role", "") or "",
            "tls": bool(getattr(node, "tls_cert", "") or getattr(node, "tls_key", "")),
            "status": node.status(),
            "stats": self._stats_dict(node),
            "errors": _error_dicts(node.errors()),
            "pending_inbox": int(node.pending_messages()),
            "repeat": bool(node.repeat()) if hasattr(node, "repeat") else False,
            "guest_password": node.guest_password() or "",
            "read_only_password": node.read_only_password() or "",
            "allow_read_only": bool(node.allow_read_only()),
            "advert_loc_policy": int(node.advert_loc_policy()),
            "path_hash_mode": int(node.path_hash_mode()),
            "multi_acks": bool(node.multi_acks()),
            "enabled": True,
        }
        if not compact:
            snap["regions"] = regions
            snap["neighbors"] = neighbors
            snap["channels"] = channels
            snap["contacts"] = contacts
        return snap

    def _tx_duty_cycle_percent(self):
        for _nid, node, _kind, _entry in self._all_nodes():
            rt = getattr(node, "runtime", None)
            if rt is not None:
                af = float(getattr(rt, "airtime_factor", 1.0) or 0.0)
                return round(100.0 / (af + 1.0), 2)
        return 50.0

    def snapshot(self, compact=False):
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
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            snap = self._node_snapshot(entry["id"], self.nodes.get(entry["id"]), "companion", entry, compact)
            snap["ble"] = bool(ble_id and entry["id"] == ble_id)
            nodes.append(snap)
        try:
            device_errors = _error_dicts(
                self.app.errors() if self.app is not None else mesh.get_device().errors()
            )
        except Exception:
            device_errors = []
        needs_setup = not bool(self.state.get("setup_done")) and not self.state.get("companions")
        return {
            "app": {"id": APP_ID, "name": APP_NAME, "version": APP_VERSION, "port": self.port},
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
                "port": self.port,
                "webui_port": self.port,
                "webui_auth": auth.required(),
                "manager_managed_auth": True,
                "reboot_required": bool(self.reboot_required or self.pending_reboot),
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
            "port_block": {"min": COMPANION_PORT_MIN, "max": COMPANION_PORT_MAX, "next_free": _next_free_port(self.state.get("companions", []))},
            "counts": {
                "messages": len(self.messages),
                "traces": len(self.traces),
                "events": self._event_seq,
            },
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

    def apply_radio(self, data):
        cfg = radio.config()
        freq_khz = http.want_int(data, "freq_khz", min=150000, max=2500000)
        freq_mhz = http.want_float(data, "freq_mhz", min=150.0, max=2500.0)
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
            value = http.want_int(data, key, min=lo, max=hi)
            if value is not None:
                field.set(value)
        duty = http.want_float(data, "tx_duty_cycle", min=1.0, max=100.0)
        if duty is not None:
            for _nid, node, _kind, _entry in self._all_nodes():
                reply = node.run_command("set dutycycle %s" % duty, role="owner")
                if isinstance(reply, str) and reply.startswith("ERROR"):
                    raise ValueError(reply)
        return {"ok": True, "reboot_required": False}

    # -- mutations: companions ---------------------------------------------------------

    def _companion_entry(self, data, companions):
        if "port" in data:
            port = _check_port(http.want_int(data, "port", default=0), companions)
        else:
            port = _next_free_port(companions)
            if port is None:
                raise ValueError(
                    "no free TCP port in %d..%d; use port 0 for a headless companion"
                    % (COMPANION_PORT_MIN, COMPANION_PORT_MAX)
                )
        return {
            "name": http.want_str(data, "name", max_len=31, allow_empty=False),
            "port": port,
            "admin": bool(http.want_bool(data, "admin", default=True)),
            "read_only": bool(http.want_bool(data, "read_only", default=False)),
            "allow_secrets": bool(http.want_bool(data, "allow_secrets", default=True)),
        }

    def add_companion(self, data):
        companions = self.state.setdefault("companions", [])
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
        self.state["setup_done"] = True
        self.save()
        self.reboot_required = True
        return {"ok": True, "reboot_required": True, "companion": entry}

    def edit_companion(self, comp_id, data):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        reboot_required = False
        clean = {}
        if "name" in data:
            name = http.want_str(data, "name", max_len=31, allow_empty=False)
            if name is None:
                raise ValueError("name is required")
            clean["name"] = name
        if "port" in data:
            clean["port"] = _check_port(
                http.want_int(data, "port", default=0), self.state.get("companions", []),
                exclude_id=comp_id,
            )
        for key in ("admin", "read_only", "allow_secrets"):
            value = http.want_bool(data, key)
            if value is not None:
                clean[key] = bool(value)
        ble_pin = None
        if "ble_pin" in data:
            ble_pin = http.want_int(data, "ble_pin", min=0, max=999999)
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
        if reboot_required:
            self.reboot_required = True
        return {"ok": True, "reboot_required": reboot_required, "companion": entry}

    def remove_companion(self, comp_id):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        self.state["companions"] = [c for c in self.state.get("companions", []) if c.get("id") != comp_id]
        if self.state.get("ble_id") == comp_id:
            self.state["ble_id"] = None
        self.save()
        self.reboot_required = True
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
        if changed:
            self.reboot_required = True
        return {"ok": True, "ble_id": comp_id, "reboot_required": bool(changed)}

    def set_ble_pin(self, comp_id, data):
        _nid, node, kind, _entry = self.node_by_id(comp_id)
        if kind != "companion":
            raise ValueError("BLE PIN applies to a companion")
        pin = http.want_int(data, "pin", min=0, max=999999)
        if pin is None and "ble_pin" in data:
            pin = http.want_int(data, "ble_pin", min=0, max=999999)
        if pin is None:
            raise ValueError("pin is required")
        node.set_ble_pin(pin)
        try:
            node.save()
        except Exception:
            pass
        return {"ok": True, "reboot_required": False, "ble_pin": int(pin)}

    # -- backup / setup ----------------------------------------------------------------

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
        return {
            "format": "mcmpy-companions-state",
            "version": STATE_VERSION,
            "exported_at": clock.iso(),
            "include_secrets": bool(include_secrets),
            "state": doc,
        }

    def backup_import(self, data):
        doc = data.get("state") if isinstance(data.get("state"), dict) else data
        if not isinstance(doc, dict) or not isinstance(doc.get("companions"), list):
            raise ValueError("backup must be a Companions app state object")
        self.state = _normalize_state(doc)
        self.state["setup_done"] = bool(doc.get("setup_done", True))
        self.save()
        self.reboot_required = True
        return {"ok": True, "reboot_required": True}

    def apply_setup(self, data):
        result = {"ok": True, "reboot_required": False}
        if any(k in data for k in ("freq_mhz", "freq_khz", "bw_hz", "sf", "cr", "tx_power", "preamble")):
            self.apply_radio(data)
        self.state["setup_done"] = True
        self.save()
        result["ok"] = True
        return result

    # -- mutations: per-node mesh -------------------------------------------------------

    def _node_channels(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "companion":
            raise ValueError("channels are only available on companions")
        action = str(data.get("action") or "add").lower()
        name = http.want_str(data, "name", max_len=63, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        if action == "add":
            if node.channel(name) is not None:
                raise ValueError("channel %r already exists on this node" % name)
            psk_hex = data.get("psk_hex") or data.get("psk")
            if psk_hex:
                if not isinstance(psk_hex, str):
                    raise ValueError("psk_hex must be a hex string")
                node.add_channel(name, psk=_hex_bytes(psk_hex, "psk_hex"))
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
        name = http.want_str(data, "name", max_len=31, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        if action == "add":
            psk_hex = data.get("psk_hex")
            if psk_hex:
                node.add_region(name, psk=_hex_bytes(psk_hex, "psk_hex"))
            else:
                node.add_region(name)
        elif action == "remove":
            node.remove_region(name)
        else:
            raise ValueError("action must be add or remove")
        return {"ok": True, "reboot_required": False}

    def _node_contacts(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "companion":
            raise ValueError("contacts are only available on companions")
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
        name = http.want_str(data, "name", max_len=31, allow_empty=False)
        if name is None:
            raise ValueError("name is required")
        pubkey_hex = http.want_str(data, "pubkey", max_len=128, allow_empty=False)
        if pubkey_hex is None:
            raise ValueError("pubkey must be 64 hex characters")
        pubkey = _hex_bytes(
            pubkey_hex, "pubkey", length=32, error="pubkey must be 64 hex characters"
        )
        node.add_contact(
            name,
            pubkey,
            type=http.want_int(data, "type", default=1, min=0, max=15),
            flags=http.want_int(data, "flags", default=0, min=0, max=255),
        )
        return {"ok": True, "reboot_required": False}

    def _node_neighbor_remove(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        ref = data.get("pubkey") or data.get("ref") or data.get("name")
        if ref is None:
            raise ValueError("pubkey is required")
        if not node.remove_neighbor(ref):
            raise KeyError("unknown neighbor %r" % (ref,))
        return {"ok": True, "reboot_required": False}

    def _node_command(self, node_id, data):
        _nid, node, _k, _e = self.node_by_id(node_id)
        line = http.want_str(data, "line", max_len=512, allow_empty=False)
        if line is None:
            raise ValueError("line is required")
        out = node.run_command(line, role="owner")
        if isinstance(out, bytes):
            out = out.decode("utf-8", "replace")
        return {"ok": True, "output": str(out or "")[:8192]}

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
        target = data.get("target") or data.get("node_id")
        if not target:
            companions = self.state.get("companions", [])
            if not companions:
                raise ValueError("no companion configured for advert")
            target = companions[0]["id"]
        return self._node_advert(target, data)

    def _peer_bytes(self, node, value):
        if value is None:
            raise ValueError("pubkey is required")
        if isinstance(value, str):
            text = value.strip()
            contact = node.contact(text)
            if contact is not None:
                return bytes(contact.pubkey)
            return _hex_bytes(
                text,
                "pubkey",
                length=32,
                error="pubkey must be 64 hex characters or a contact name",
            )
        return bytes(value)

    def _node_path_discovery(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "companion":
            raise ValueError("path discovery is only available on companions")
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
        hash_size = http.want_int(data, "hash_size", default=1, min=1, max=4)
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
        return {"ok": True, "success": bool(result.success), "tag": int(result.tag), "timeout_ms": int(result.timeout_ms), "path": mesh.format_path(bytes(path), hash_size)}

    # -- messages ---------------------------------------------------------------

    def send_message(self, data):
        node_id = data.get("node_id") or data.get("node") or "repeater"
        _nid, node, node_kind, _e = self.node_by_id(node_id)
        if node_kind != "companion":
            raise ValueError("messages are only available on companions")
        kind = str(data.get("kind") or "contact").lower()
        if kind == "channel_data":
            text = http.want_str(data, "text", max_len=1024) or ""
        else:
            text = http.want_str(data, "text", max_len=1024, allow_empty=False)
        status = "sent"
        ack = 0
        result = None
        pubkey = b""
        channel_name = ""
        data_type = 0
        if kind == "channel":
            channel_name = http.want_str(data, "channel", max_len=63, allow_empty=False)
            result = node.send_channel_message(channel_name, text)
        elif kind == "channel_data":
            channel_name = http.want_str(data, "channel", max_len=63, allow_empty=False)
            data_type = http.want_int(data, "data_type", min=1, max=65535)
            if data_type is None:
                raise ValueError("data_type is required")
            data_hex = http.want_str(data, "data_hex", max_len=512) or ""
            payload = _hex_bytes(data_hex, "data_hex", allow_empty=True)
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
            "path": mesh.format_path(path, hash_size),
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

    # -- auth and HTTP dispatch ----------------------------------------------------

    def _header(self, headers, name):
        return str(http._header(headers, name) or "")

    def _token_from(self, headers):
        return http.cookie(headers or {}, auth.cookie_name) or self._header(
            headers, "x-mcmpy-session"
        )

    def _authorized(self, headers):
        if not auth.required():
            return True
        token = self._token_from(headers)
        return bool(token and auth.verify_session(token))

    def session_status(self, headers=None):
        required = auth.required()
        status = auth.status()
        status.update({
            "ok": True,
            "authenticated": (not required) or self._authorized(headers),
        })
        return status

    def session_login(self, data):
        if not auth.required():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(clock.now_seconds())
        if now < self._auth_blocked_until:
            raise _AuthError(
                "Too many attempts. Try again in %d seconds."
                % ((self._auth_blocked_until - now + 999) // 1000)
            )
        supplied = data.get("password") if isinstance(data, dict) else None
        if not auth.verify_password(supplied):
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = int(clock.now_seconds()) + 30
                raise _AuthError("Too many attempts. Try again in 30 seconds.")
            raise _AuthError("Incorrect password")
        self._auth_failures = 0
        self._auth_blocked_until = 0
        return {
            "ok": True,
            "token": auth.issue_session(),
            "expires_in_s": auth.session_ttl_s,
        }

    def session_logout(self, headers=None):
        return {"ok": True}

    def _session_headers(self, token):
        if not token:
            return {}
        return {
            "Set-Cookie": http.set_cookie_header(
                auth.cookie_name, token, max_age=auth.session_ttl_s
            )
        }

    def _dispatch(self, method, path, body=b"", headers=None):
        """Route one request. Returns (status, content_type, body_bytes)."""
        method = (method or "GET").upper()
        path_only, query = http.split_path(path)
        response = self._static.response(method, path_only, headers)
        if response is not None:
            return response
        try:
            if path_only == "/api/session":
                if method == "GET":
                    return http.json_response(200, self.session_status(headers))
                if method == "POST":
                    data = http.parse_json_body(body)
                    result = self.session_login(data)
                    return http.json_response(
                        200, result, headers=self._session_headers(result.get("token"))
                    )
                if method == "DELETE":
                    headers_out = {
                        "Set-Cookie": http.clear_cookie_header(auth.cookie_name)
                    }
                    return http.json_response(
                        200, self.session_logout(headers), headers=headers_out
                    )
                return http.json_response(405, {"error": "method not allowed"})
            if not self._authorized(headers):
                return 401, "application/json", UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                compact = query.get("compact") in ("1", "true", "yes")
                return http.json_response(200, self.snapshot(compact))
            if method == "GET" and path_only == "/api/messages":
                return http.json_response(200, self._list_messages(query))
            if method == "GET" and path_only == "/api/events":
                since = int(query.get("since", 0) or 0)
                payload = "".join(http.sse_event(e) for e in self.events_after(since, 128))
                return 200, "text/event-stream", payload.encode()
            if method == "GET" and path_only == "/api/backup":
                include = query.get("include_secrets") in ("1", "true", "yes")
                return http.json_response(200, self.backup_export(include))
            if method == "POST" and path_only == "/api/security":
                return http.json_response(
                    400, {"error": "the shared web password is managed in manager mode"}
                )
            if path_only.startswith("/api/"):
                data = http.parse_json_body(body) if method in ("POST", "PUT", "PATCH") else {}
                return self._dispatch_post(method, path_only, data)
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except _AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        token = self._token_from(headers or {})
        fresh = auth.refresh_session(token) if token and auth.required() else None
        if not fresh:
            return result
        if len(result) == 4 and "Set-Cookie" in result[3]:
            return result
        extra = self._session_headers(fresh)
        if len(result) == 4:
            merged = dict(result[3])
            merged.update(extra)
            return result[0], result[1], result[2], merged
        return result[0], result[1], result[2], extra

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
        for node_id, node, kind, _e in self._all_nodes():
            if kind != "companion":
                continue
            try:
                out[node_id] = int(node.pending_messages())
            except Exception:
                out[node_id] = 0
        return out

    def _dispatch_post(self, method, path, data):
        parts = [p for p in path.strip("/").split("/") if p]
        if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "companions"]:
            return http.json_response(200, self.remove_companion(parts[2]))
        if method != "POST":
            return http.json_response(404, {"error": "not found: " + path})
        # /api/nodes/<id>/<action>
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "nodes":
            node_id, action = parts[2], parts[3]
            if action == "channels":
                return http.json_response(200, self._node_channels(node_id, data))
            if action == "regions":
                return http.json_response(200, self._node_regions(node_id, data))
            if action == "contacts":
                return http.json_response(200, self._node_contacts(node_id, data))
            if action == "command":
                return http.json_response(200, self._node_command(node_id, data))
            if action == "advert":
                return http.json_response(200, self._node_advert(node_id, data))
            if action == "path-discovery":
                return http.json_response(200, self._node_path_discovery(node_id, data))
            if action == "trace":
                return http.json_response(200, self._node_trace(node_id, data))
            if action == "ble-pin":
                return http.json_response(200, self.set_ble_pin(node_id, data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "neighbors" and parts[4] == "remove":
            return http.json_response(200, self._node_neighbor_remove(parts[2], data))
        if len(parts) == 3 and parts[:2] == ["api", "companions"]:
            comp_id = parts[2]
            return http.json_response(200, self.edit_companion(comp_id, data))
        if len(parts) == 4 and parts[:2] == ["api", "companions"] and parts[3] == "delete":
            return http.json_response(200, self.remove_companion(parts[2]))
        routes = {
            "/api/radio": self.apply_radio,
            "/api/companions": self.add_companion,
            "/api/ble": self.set_ble,
            "/api/clock/sync": lambda d: self.sync_clock(),
            "/api/setup": self.apply_setup,
            "/api/advert": self.send_advert,
            "/api/messages/send": self.send_message,
            "/api/backup/import": self.backup_import,
        }
        if path in routes:
            return http.json_response(200, routes[path](data))
        if path == "/api/reboot":
            self.pending_reboot = True
            self.pending_manager = False
            return http.json_response(200, {"ok": True, "reboot": True})
        if path == "/api/manager":
            self.pending_reboot = True
            self.pending_manager = True
            return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
        return http.json_response(404, {"error": "not found: " + path})


def _sse_events(manager, method, path, headers, writer):
    path_only, query = http.split_path(path)
    if method == "GET" and path_only == "/api/events":
        if not manager._authorized(headers):
            return http.write_response(
                writer,
                401,
                "application/json",
                UNAUTHORIZED_BODY,
            )
        try:
            since = int(query.get("since", 0) or 0)
        except Exception:
            since = 0
        return http.stream_events(writer, manager.events_after, since)
    return None


def make_companions(state_path=None, reset_fn=None, port=COMPANIONS_PORT, asset_dir=None, app=None):
    """Load desired state and build live companion nodes."""
    path = state_path or _state_path(app)
    manager = CompanionsManager(
        _load_state(path), path, reset_fn, port, asset_dir=asset_dir, app=app
    )
    manager.build_nodes()
    return manager


# -- HTTP server -------------------------------------------------------------------


async def handle_client(manager, reader, writer):
    async def _stream(method, path, headers, w):
        result = _sse_events(manager, method, path, headers, w)
        if result is not None:
            await result
            return True
        return False

    async def _on_close():
        if manager.pending_reboot:
            try:
                await asyncio.sleep(1)
            except Exception:
                pass
            manager.reboot_now()

    await http.handle_client(
        manager.dispatch,
        reader,
        writer,
        max_body=MAX_BODY,
        stream=_stream,
        on_close=_on_close,
    )


async def start_web(manager):
    if asyncio is None:
        print("mcmpy Companions: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Companions: WiFi start failed (%s)" % (exc,))
    handler = lambda r, w: handle_client(manager, r, w)
    if manager.app is not None:
        server = await manager.app.start_server("0.0.0.0", manager.port, handler)
    else:
        server = await asyncio.start_server(handler, "0.0.0.0", manager.port)
    status = net.wifi_status()
    sta = status.get("sta") or {}
    ap = status.get("ap") or {}
    shown_ip = (
        (sta.get("ip") if sta.get("connected") else "")
        or ap.get("ip")
        or sta.get("ip")
        or "?"
    )
    print("mcmpy Companions ready: http://%s:%d/ (WiFi %s)" % (shown_ip, manager.port, status.get("mode", "off")))
    return server


def setup(app):
    manager = make_companions(asset_dir=app.app_dir, app=app)

    @app.boot
    async def start_companions():
        await start_web(manager)

    return manager
