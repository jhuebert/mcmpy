# mcmpy WebUI app: repeater + companions on one device.
#
# Serves a styled, fully offline web UI (index.html, style.css, app.js in
# this app directory, installed under /apps/webui/) plus a JSON API on
# WEBUI_PORT. From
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
#   * set an optional WebUI password, export or import the desired topology
#     backup, and reboot
#
# Desired topology (repeater on/off, companion list, BLE pick) is kept in
# /config/apps/webui/state.json and applied on boot. Companion add/remove and
# BLE changes therefore save and require a reboot: the C kernel owns a fixed
# pool of node slots, so nodes are created fresh each boot instead of being
# created/destroyed live. Repeater, radio, channel, region and contact
# changes apply immediately to the running nodes. The page makes this
# explicit with a reboot banner.
#
# WiFi credentials and mode come from the shared device NetworkConfig at
# /config/network/config.json, configured in manager mode. This app does not
# duplicate WiFi provisioning. net.start_saved() applies the saved mode:
# STA-only keeps the setup AP available while the home network is unavailable
# and turns it off after joining, so the UI stays reachable at
# http://192.168.4.1:8080/ when needed.
#
# Install as an app: zip this directory (app.json + main.py + assets) and
# upload it from manager mode. Developers can also deploy the files manually.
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
from mcmpy import battery, clock, filtering as flt, http, net, radio, storage

HOSTNAME = "mcmpy-webui"
WEBUI_PORT = 8080
WEBUI_PASSWORD = ""  # optional shared password; "" = open access
MAX_BODY = 65536
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
SESSION_TTL_MS = 12 * 60 * 60 * 1000
MAX_SESSIONS = 12
AUTH_RETRY_MS = 30000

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


COMPANION_ADV_TYPE = 1
COMPANION_IDLE_TIMEOUT_S = 28800
COMPANION_HEARTBEAT_S = 15


# -- state -------------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/webui/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "next_seq": 1,
        "setup_done": False,
        "repeater": {"enabled": False, "config_name": "repeater"},
        "companions": [],
        "ble_id": None,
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
    for cand in (ASSET_DIR, here, "/apps/webui", "."):
        if not cand:
            continue
        base = cand.rstrip("/")
        if storage.exists(base + "/index.html") or storage.exists(base + "/index.html.gz"):
            return base
    return ASSET_DIR


# -- validation helpers ----------------------------------------------------------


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


class WebUIManager:
    """Owns desired state, live nodes, observers, rings and HTTP dispatch."""

    def __init__(self, state, state_path, reset_fn=None, webui_port=WEBUI_PORT, asset_dir=None, app=None):
        self.state = state
        self.state_path = state_path
        self.app = app
        root = state_path.rsplit("/", 1)[0] if "/" in state_path else ""
        self.config_root = app.config_dir() if app is not None else (root + "/" if root else "/")
        self.reset_fn = reset_fn or _default_reset
        self.webui_port = int(webui_port)
        self.asset_dir = asset_dir or _default_asset_dir()
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        self.repeater = None
        self.nodes = {}
        self.pending_reboot = False
        self.pending_manager = False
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
        self._sessions = {}
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self.reboot_required = False
        self._filter_handles = {}
        self._filter_services = {}
        self._filter_errors = {}

    # -- persistence / boot ----------------------------------------------------

    def save(self):
        _save_state(self.state_path, self.state)

    def effective_wifi(self):
        try:
            cfg = net.config()
            return cfg.sta_ssid.get() or "", cfg.sta_password.get() or ""
        except Exception:
            return "", ""

    def webui_password(self):
        return self.state.get("webui_password") or WEBUI_PASSWORD or ""

    def build_nodes(self):
        """Create live nodes from desired state (call once at boot)."""
        self.repeater = None
        self.nodes = {}
        rpt_cfg = self.state.get("repeater") or {}
        if rpt_cfg.get("enabled"):
            if self.app is not None:
                self.repeater = self.app.Repeater(rpt_cfg.get("config_name") or "repeater")
            else:
                self.repeater = mesh.Repeater(rpt_cfg.get("config_name") or "repeater")
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            make_companion = self.app.Companion if self.app is not None else mesh.Companion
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
            want_name = entry.get("name") or ""
            if want_name and want_name != node.name():
                node.name(want_name)
            self.nodes[entry["id"]] = node
        self._register_observers()
        self._apply_all_filters()
        return self

    # -- filtering policies ----------------------------------------------------

    def _filter_path(self, node_id):
        return self.config_root + "filters/" + str(node_id) + ".json"

    def _filter_store(self, node_id):
        return flt.FilterFile(
            self._filter_path(node_id),
            "filters.node",
            flt.NodeFilterDocument,
        )

    def _load_filter_document(self, node_id):
        store = self._filter_store(node_id)
        try:
            doc = store.load()
            self._filter_errors.pop(node_id, None)
            return doc
        except Exception as exc:
            self._filter_errors[node_id] = str(exc)
            return flt.NodeFilterDocument()

    def _build_relay_policy(self, document, dead_pair=None):
        settings = document.settings or {}
        adaptive = []
        advert = settings.get("advert_limiter") or {}
        if advert.get("enabled"):
            adaptive.append((
                "advert_limiter",
                flt.AdvertLimiter(
                    limit=int(advert.get("limit", 4)),
                    window_ms=int(advert.get("window_ms", 60000)),
                    name="advert_limiter",
                ),
            ))
        spam = settings.get("spam") or {}
        if spam.get("enabled"):
            sf = flt.SpamFilter(
                threshold=spam.get("threshold", 100),
                window_ms=int(spam.get("window_ms", 60000)),
                warmup_ms=int(spam.get("warmup_ms", 5000)),
                name="spam",
                enforce=bool(spam.get("enforce", False)),
            )
            signals = spam.get("signals") or [{"name": "repeat", "weight": 20, "cap": 100}]
            for sig in signals:
                sf.add_signal(sig["name"], sig.get("weight", 0), sig.get("cap", 0))
            adaptive.append(("spam", sf))
        if dead_pair is not None:
            adaptive.append(("dead_pair", dead_pair))
        relay = flt.RelayPolicy(
            operator=("user", document.relay),
            adaptive=adaptive,
            mode=document.relay.mode,
            default=document.relay.default,
        )
        relay.validate_for(flt.Stages.RELAY)
        return relay

    def _apply_all_filters(self):
        for node_id, node, _kind, _entry in self._all_nodes():
            self._apply_node_filters(node_id, node, self._load_filter_document(node_id))

    def _apply_node_filters(self, node_id, node, document):
        handles = self._filter_handles.get(node_id) or {}
        old_relay = handles.get("relay")
        if old_relay is not None:
            try:
                old_relay.close()
            except Exception:
                pass
        for old in handles.get("responders", []):
            try:
                old.close()
            except Exception:
                pass
        settings = document.settings or {}
        dead = settings.get("dead_pair") or {}
        dead_pair = None
        if dead.get("enabled"):
            dead_pair = flt.DeadPairFilter(
                ttl_ms=int(dead.get("ttl_ms", 30000)),
                probe_interval_ms=int(dead.get("probe_interval_ms", 5000)),
            )
        relay_policy = self._build_relay_policy(document, dead_pair)
        has_relay = (
            document.relay.rules
            or relay_policy.adaptive
            or document.relay.default != flt.DefaultAction.FORWARD
        )
        new_relay = None
        if has_relay:
            new_relay = node.set_policy(flt.Stages.RELAY, relay_policy)
        else:
            try:
                node.remove_policy(flt.Stages.RELAY)
            except Exception:
                pass
        responder_handles = []
        for name, policy in document.responders:
            responder_handles.append(node.add_responder(name=name, policy=policy))
        self._filter_handles[node_id] = {
            "relay": new_relay,
            "responders": responder_handles,
        }
        self._filter_services[node_id] = {"dead_pair": dead_pair}
        return new_relay

    def filter_snapshot(self, node_id=None):
        catalog = flt.export_catalog()
        nodes = []
        for nid, node, kind, _entry in self._all_nodes():
            if node_id is not None and nid != node_id:
                continue
            doc = self._load_filter_document(nid)
            services = self._filter_services.get(nid) or {}
            dead = services.get("dead_pair")
            nodes.append({
                "id": nid,
                "kind": kind,
                "name": node.name(),
                "revision": node.stage_revision(flt.Stages.RELAY),
                "document": doc.to_dict(),
                "responders": node.responders(),
                "decisions": node.decision_dicts(32),
                "dead_pair": dead.stats() if dead is not None else None,
                "error": self._filter_errors.get(nid),
            })
        return {"ok": True, "catalog": catalog, "nodes": nodes}

    def get_filter_node(self, node_id):
        self.node_by_id(node_id)
        return self.filter_snapshot(node_id)

    def _filter_result(self, node_id, node, document):
        return {
            "ok": True,
            "id": node_id,
            "revision": node.stage_revision(flt.Stages.RELAY),
            "document": document.to_dict(),
        }

    def set_filter_node(self, node_id, data):
        _nid, node, _kind, _entry = self.node_by_id(node_id)
        if not isinstance(data, dict):
            raise TypeError("filter update must be an object")
        expected = data.get("revision")
        if expected is not None:
            try:
                expected = int(expected)
            except Exception:
                raise ValueError("revision must be an integer")
            if expected != node.stage_revision(flt.Stages.RELAY):
                raise ValueError("stale filter revision")
        raw_doc = data.get("document", data)
        document = flt.NodeFilterDocument.from_dict(raw_doc)
        # Compile before replacing the file or active plan.
        self._build_relay_policy(document)
        for _name, policy in document.responders:
            policy.validate_for(flt.Events.MESSAGE, effects=(flt.ActionKind.REPLY,))
        self._filter_store(node_id).save(document)
        self._apply_node_filters(node_id, node, document)
        self._filter_errors.pop(node_id, None)
        return self._filter_result(node_id, node, document)

    def clear_filter_node(self, node_id):
        _nid, node, _kind, _entry = self.node_by_id(node_id)
        document = flt.NodeFilterDocument()
        self._filter_store(node_id).save(document)
        self._apply_node_filters(node_id, node, document)
        return self._filter_result(node_id, node, document)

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
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        self.reboot_required = False
        self._sessions = {}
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

            events = (
                (flt.Events.MESSAGE, on_message),
                (flt.Events.ACK, on_ack),
                (flt.Events.PATH, on_path),
                (flt.Events.RESPONSE, on_response),
                (flt.Events.TRACE, on_trace),
            )
            for event, fn in events:
                if kind != "companion" and event in (flt.Events.MESSAGE, flt.Events.ACK):
                    continue
                try:
                    node.listen(event, fn)
                except Exception:
                    pass
        register = self.app.listen if self.app is not None else mesh.listen
        every = self.app.every if self.app is not None else mesh.every
        try:
            register(flt.Events.DEVICE_RX, lambda ctx: self._capture_packet(ctx.source, "rx"))
            register(flt.Events.DEVICE_TX, lambda ctx: self._capture_packet(ctx.source, "tx"))
            register(flt.Events.DEVICE_ADVERT, lambda ctx: self._capture_advert(ctx.source))
        except Exception:
            pass
        try:
            every(5, self.sample_history)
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
                "path": mesh.format_path(getattr(pkt, "path", b""), getattr(pkt, "path_hash_size", 1)),
                "path_hex": _hex(getattr(pkt, "path", b"")),
                "path_hash_size": int(getattr(pkt, "path_hash_size", 1) or 1),
                "channel_hash": getattr(pkt, "channel_hash", None),
                "src_hash": getattr(pkt, "src_hash", None),
                "packet_hash": _hex(getattr(pkt, "packet_hash", b""))[:16],
                "flags": int(getattr(pkt, "flags", 0) or 0),
                "forwarded": bool(getattr(pkt, "forwarded", False)),
                "dropped": bool(getattr(pkt, "dropped", False)),
                "timestamp_ms": int(clock.now_seconds()) * 1000,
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
            "out_path": mesh.format_path(contact.out_path, hash_size),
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
                "role": "admin" if entry.get("admin", True) else "client",
                "tls": False,
                "stats": {},
                "errors": [],
                "pending_inbox": 0,
                "status": "pending reboot",
            }
            if not compact:
                snap["regions"] = []
                snap["neighbors"] = []
                snap["acl_clients"] = []
                if kind == "companion":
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
        if kind == "companion" and not compact:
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
            "tls": bool(getattr(node, "tls_cert", "") or getattr(node, "tls_key", "")),
            "status": node.status() if kind == "companion" else "repeater core",
            "stats": self._stats_dict(node),
            "errors": _error_dicts(node.errors()),
            "pending_inbox": int(node.pending_messages()) if kind == "companion" else 0,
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
            snap["regions"] = regions
            snap["neighbors"] = neighbors
            snap["acl_clients"] = acl
            if kind == "companion":
                snap["channels"] = channels
                snap["contacts"] = contacts
        if kind == "repeater":
            try:
                snap["advert_interval_s"] = int(node.advert_interval())
                snap["flood_advert_interval_s"] = int(node.flood_advert_interval())
            except Exception:
                snap["advert_interval_s"] = 0
                snap["flood_advert_interval_s"] = 0
            snap["enabled"] = bool(entry.get("enabled", True))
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
            repeater_snap["enabled"] = bool(rpt_entry.get("enabled"))
            nodes.append(repeater_snap)
        else:
            repeater_snap = self._node_snapshot("repeater", None, "repeater", rpt_entry, compact)
            repeater_snap["enabled"] = False
            repeater_snap["pending"] = False
            repeater_snap["status"] = "disabled"
            nodes.append(repeater_snap)
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            snap = self._node_snapshot(entry["id"], self.nodes.get(entry["id"]), "companion", entry, compact)
            snap["ble"] = bool(ble_id and entry["id"] == ble_id and snap["live"])
            nodes.append(snap)
        try:
            device_errors = _error_dicts(
                self.app.errors() if self.app is not None else mesh.get_device().errors()
            )
        except Exception:
            device_errors = []
        needs_setup = not bool(self.state.get("setup_done")) and (
            (
                bool(rpt_entry.get("enabled"))
                and repeater_snap.get("name") in ("", rpt_entry.get("config_name") or "repeater")
            )
            or (not rpt_entry.get("enabled") and not self.state.get("companions"))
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
        enabled = http.want_bool(data, "enabled")
        rpt_cfg = self.state.setdefault(
            "repeater", {"enabled": False, "config_name": "repeater"}
        )
        if enabled is not None and bool(enabled) != bool(rpt_cfg.get("enabled")):
            rpt_cfg["enabled"] = bool(enabled)
            self.save()
            reboot_required = True
            self.reboot_required = True
        if self.repeater is None:
            if rpt_cfg.get("enabled"):
                return {"ok": True, "reboot_required": True}
            if any(k in data for k in ("name", "latitude", "longitude", "admin_password")):
                raise ValueError("repeater is disabled; reboot to enable it first")
            return {"ok": True, "reboot_required": reboot_required}
        node = self.repeater
        name = http.want_str(data, "name", max_len=31, allow_empty=False)
        if name is not None:
            node.name(name)
        lat = http.want_float(data, "latitude", min=-90.0, max=90.0)
        lon = http.want_float(data, "longitude", min=-180.0, max=180.0)
        if lat is not None or lon is not None:
            cur_lat, cur_lon = node.position()
            node.set_position(lat if lat is not None else cur_lat, lon if lon is not None else cur_lon)
        for key, setter, max_len in (
            ("owner_info", node.owner_info, 120),
            ("guest_password", node.guest_password, 15),
            ("read_only_password", node.read_only_password, 15),
        ):
            value = http.want_str(data, key, max_len=max_len)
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
            value = http.want_bool(data, key) if kind == "bool" else http.want_int(data, key, min=lo, max=hi)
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
        return {
            "name": http.want_str(data, "name", max_len=31, allow_empty=False),
            "port": _check_port(http.want_int(data, "port", default=0), companions, webui_port=self.webui_port),
            "admin": bool(http.want_bool(data, "admin", default=True)),
            "read_only": bool(http.want_bool(data, "read_only", default=False)),
            "allow_secrets": bool(http.want_bool(data, "allow_secrets", default=True)),
        }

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
                exclude_id=comp_id, webui_port=self.webui_port,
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

    # -- mutations: security / backup / setup -------------------------------------------

    def set_security(self, data):
        password = http.want_str(data, "webui_password", default=None, max_len=64)
        if password is None:
            return {"ok": True, "reboot_required": False}
        if password and len(password) < 8:
            raise ValueError("webui_password must be at least 8 characters (or blank to clear)")
        self.state["webui_password"] = password
        self.save()
        self._invalidate_sessions()
        result = {"ok": True, "reboot_required": False, "password_set": bool(password)}
        if password:
            result["token"] = self._new_session()
        return result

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
        if doc.get("webui_password") == "***":
            raise ValueError("redacted backup cannot restore secrets; re-export with include_secrets")
        self.state = _normalize_state(doc)
        self.state["setup_done"] = bool(doc.get("setup_done", True))
        self.save()
        self.reboot_required = True
        self._invalidate_sessions()
        return {"ok": True, "reboot_required": True}

    def apply_setup(self, data):
        result = {"ok": True, "reboot_required": False}
        repeater_data = data.get("repeater") if isinstance(data.get("repeater"), dict) else data
        if repeater_data:
            result = self.apply_repeater(dict(repeater_data))
        if any(k in data for k in ("freq_mhz", "freq_khz", "bw_hz", "sf", "cr", "tx_power", "preamble")):
            self.apply_radio(data)
        if "webui_password" in data:
            security = self.set_security(data)
            if security.get("token"):
                result["token"] = security["token"]
            result["password_set"] = bool(security.get("password_set"))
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

    def _node_acl_remove(self, node_id, data):
        _nid, node, kind, _e = self.node_by_id(node_id)
        if kind != "repeater":
            raise ValueError("ACL clients are only available on the repeater")
        ref = data.get("pubkey") or data.get("ref")
        if ref is None:
            raise ValueError("pubkey is required")
        if not node.remove_acl_client(ref):
            raise KeyError("unknown ACL client %r" % (ref,))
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

    # -- HTTP dispatch ------------------------------------------------------------

    def _header(self, headers, name):
        return str(http._header(headers, name) or "")

    def _prune_sessions(self, now):
        for token in list(self._sessions.keys()):
            if self._sessions[token] <= now:
                del self._sessions[token]

    def _new_session(self):
        now = int(clock.now_ms())
        self._prune_sessions(now)
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = None
            for token, expiry in self._sessions.items():
                if oldest is None or expiry < self._sessions[oldest]:
                    oldest = token
            if oldest is None:
                break
            del self._sessions[oldest]
        try:
            token = bytes(os.urandom(18)).hex()
        except Exception:
            token = "%s%08x" % (self.boot_id, now)
        self._sessions[token] = now + SESSION_TTL_MS
        return token

    def _invalidate_sessions(self):
        self._sessions = {}

    def _authorized(self, headers):
        password = self.webui_password()
        if not password:
            return True
        token = self._header(headers, "x-mcmpy-session")
        if not token:
            return False
        now = int(clock.now_ms())
        expiry = self._sessions.get(token)
        if expiry is None or expiry <= now:
            if expiry is not None:
                del self._sessions[token]
            return False
        self._sessions[token] = now + SESSION_TTL_MS
        return True

    def session_status(self, headers=None):
        required = bool(self.webui_password())
        return {
            "ok": True,
            "auth_required": required,
            "authenticated": (not required) or self._authorized(headers),
            "expires_in_s": SESSION_TTL_MS // 1000 if required else 0,
        }

    def session_login(self, data):
        password = self.webui_password()
        if not password:
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(clock.now_ms())
        if now < self._auth_blocked_until:
            raise _AuthError("Too many attempts. Try again in %d seconds." % ((self._auth_blocked_until - now + 999) // 1000))
        supplied = data.get("password") if isinstance(data, dict) else None
        if not isinstance(supplied, str) or supplied != password:
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = now + AUTH_RETRY_MS
                raise _AuthError("Too many attempts. Try again in 30 seconds.")
            raise _AuthError("Incorrect password")
        self._auth_failures = 0
        self._auth_blocked_until = 0
        return {
            "ok": True,
            "token": self._new_session(),
            "expires_in_s": SESSION_TTL_MS // 1000,
        }

    def session_logout(self, headers):
        token = self._header(headers, "x-mcmpy-session")
        if token and token in self._sessions:
            del self._sessions[token]
        return {"ok": True}

    def dispatch(self, method, path, body=b"", headers=None):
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
                    return http.json_response(200, self.session_login(data))
                if method == "DELETE":
                    return http.json_response(200, self.session_logout(headers))
                return http.json_response(405, {"error": "method not allowed"})
            if not self._authorized(headers):
                return 401, "application/json", UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                compact = query.get("compact") in ("1", "true", "yes")
                return http.json_response(200, self.snapshot(compact))
            if method == "GET" and path_only == "/api/messages":
                return http.json_response(200, self._list_messages(query))
            if method == "GET" and path_only == "/api/packets":
                return http.json_response(200, self._list_packets(query))
            if method == "GET" and path_only == "/api/events":
                since = int(query.get("since", 0) or 0)
                payload = "".join(http.sse_event(e) for e in self.events_after(since, 128))
                return 200, "text/event-stream", payload.encode()
            if method == "GET" and path_only == "/api/filters":
                return http.json_response(200, self.filter_snapshot())
            if method == "GET" and path_only == "/api/filters/catalog":
                return http.json_response(200, flt.export_catalog())
            if method == "GET" and path_only.startswith("/api/filters/nodes/"):
                node_id = path_only[len("/api/filters/nodes/"):]
                return http.json_response(200, self.get_filter_node(node_id))
            if method == "GET" and path_only == "/api/backup":
                include = query.get("include_secrets") in ("1", "true", "yes")
                return http.json_response(200, self.backup_export(include))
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

    def _list_packets(self, query):
        try:
            limit = int(query.get("limit", MAX_PACKETS) or MAX_PACKETS)
        except Exception:
            limit = MAX_PACKETS
        limit = max(1, min(limit, MAX_PACKETS))
        return {"ok": True, "packets": list(self.packets[-limit:])}

    def _dispatch_post(self, method, path, data):
        parts = [p for p in path.strip("/").split("/") if p]
        if len(parts) == 4 and parts[:3] == ["api", "filters", "nodes"]:
            node_id = parts[3]
            if method in ("POST", "PUT", "PATCH"):
                return http.json_response(200, self.set_filter_node(node_id, data))
            if method == "DELETE":
                return http.json_response(200, self.clear_filter_node(node_id))
            return http.json_response(405, {"error": "method not allowed"})
        if len(parts) == 5 and parts[:3] == ["api", "filters", "nodes"] and parts[4] == "decisions":
            _nid, node, _kind, _entry = self.node_by_id(parts[3])
            if method == "DELETE":
                node.clear_decisions()
                return http.json_response(200, {"ok": True})
            return http.json_response(200, {"ok": True, "decisions": node.decision_dicts(32)})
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
            if action == "discover":
                return http.json_response(200, self._node_discover(node_id, data))
            if action == "path-discovery":
                return http.json_response(200, self._node_path_discovery(node_id, data))
            if action == "trace":
                return http.json_response(200, self._node_trace(node_id, data))
            if action == "ble-pin":
                return http.json_response(200, self.set_ble_pin(node_id, data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "neighbors" and parts[4] == "remove":
            return http.json_response(200, self._node_neighbor_remove(parts[2], data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "acl" and parts[4] == "remove":
            return http.json_response(200, self._node_acl_remove(parts[2], data))
        if len(parts) == 3 and parts[:2] == ["api", "companions"]:
            comp_id = parts[2]
            return http.json_response(200, self.edit_companion(comp_id, data))
        if len(parts) == 4 and parts[:2] == ["api", "companions"] and parts[3] == "delete":
            return http.json_response(200, self.remove_companion(parts[2]))
        routes = {
            "/api/repeater": self.apply_repeater,
            "/api/radio": self.apply_radio,
            "/api/companions": self.add_companion,
            "/api/ble": self.set_ble,
            "/api/security": self.set_security,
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


def make_webui(state_path=None, reset_fn=None, webui_port=WEBUI_PORT, asset_dir=None, app=None):
    """Load desired state and build live nodes from it."""
    path = state_path or _state_path(app)
    manager = WebUIManager(
        _load_state(path), path, reset_fn, webui_port, asset_dir=asset_dir, app=app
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
        print("mcmpy WebUI: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(hostname=HOSTNAME, timeout_ms=20000)
    except Exception as exc:
        print("mcmpy WebUI: WiFi start failed (%s)" % (exc,))
    handler = lambda r, w: handle_client(manager, r, w)
    if manager.app is not None:
        server = await manager.app.start_server("0.0.0.0", manager.webui_port, handler)
    else:
        server = await asyncio.start_server(handler, "0.0.0.0", manager.webui_port)
    status = net.wifi_status()
    sta = status.get("sta") or {}
    ap = status.get("ap") or {}
    shown_ip = (
        (sta.get("ip") if sta.get("connected") else "")
        or ap.get("ip")
        or sta.get("ip")
        or "?"
    )
    print("mcmpy WebUI ready: http://%s:%d/ (WiFi %s)" % (shown_ip, manager.webui_port, status["mode"]))
    return server


def setup(app):
    manager = make_webui(asset_dir=app.app_dir, app=app)

    @app.boot
    async def start_webui():
        await start_web(manager)

    return manager
