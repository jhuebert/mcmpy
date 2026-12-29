# mcmpy Repeater app: one device repeater with radio, traffic and policies.
#
# Serves a styled, fully offline web UI (index.html, style.css, app.js in
# this app directory, installed under /apps/repeater/) plus a JSON API on
# REPEATER_PORT (8000). The app always owns the device's single Repeater node
# while enabled. It covers repeater identity, forwarding and advert settings,
# network/ACL/regions/routes, live traffic diagnostics, per-node filtering and
# policies, radio settings, console, backup and restart/return to manager.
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

APP_ID = "repeater"
APP_NAME = "Repeater"
APP_VERSION = "1.0.0"
REPEATER_PORT = 8000
MAX_BODY = 65536
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
AUTH_RETRY_MS = 30000
STATE_VERSION = 1
MAX_PACKETS = 96
MAX_ADVERTS = 48
MAX_EVENTS = 128
MAX_HISTORY = 72
MAX_TRACES = 32
MAX_CONTACTS_SHOWN = 256
ASSET_DIR = "/repeater"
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
    return "/config/apps/repeater/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "setup_done": False,
        "repeater": {"config_name": "repeater"},
    }


def _normalize_state(doc):
    """Merge a persisted or imported document over the current defaults."""
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    for key in ("version", "setup_done"):
        if key in doc:
            state[key] = doc[key]
    rpt = doc.get("repeater")
    if isinstance(rpt, dict) and isinstance(rpt.get("config_name"), str) and rpt.get("config_name"):
        state["repeater"]["config_name"] = rpt["config_name"]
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
    for cand in (ASSET_DIR, here, "/apps/repeater", "."):
        if not cand:
            continue
        base = cand.rstrip("/")
        if storage.exists(base + "/index.html") or storage.exists(base + "/index.html.gz"):
            return base
    return ASSET_DIR


# -- validation helpers ----------------------------------------------------------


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


class RepeaterManager:
    """Owns the repeater node, observers, rings and HTTP dispatch."""

    def __init__(self, state, state_path, reset_fn=None, port=REPEATER_PORT, asset_dir=None, app=None):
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

    def build_nodes(self):
        """Create the live repeater node (call once at boot)."""
        self.repeater = None
        self.nodes = {}
        rpt_cfg = self.state.get("repeater") or {}
        config_name = rpt_cfg.get("config_name") or "repeater"
        if self.app is not None:
            self.repeater = self.app.Repeater(config_name)
        else:
            self.repeater = mesh.Repeater(config_name)
        self.nodes["repeater"] = self.repeater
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
        if self.repeater is not None:
            return [("repeater", self.repeater, "repeater", self.state.get("repeater") or {})]
        return []

    def node_by_id(self, node_id):
        node_id = str(node_id or "")
        if node_id != "repeater" or self.repeater is None:
            raise KeyError("unknown node %r" % (node_id,))
        return "repeater", self.repeater, "repeater", self.state.get("repeater") or {}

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
            def on_path(ctx, _id=node_id):
                self._emit_event("path", {"node_id": _id, "peer": _hex((ctx.source or {}).get("peer"))})

            def on_response(ctx, _id=node_id):
                self._capture_response(_id, ctx.source)

            def on_trace(ctx, _id=node_id):
                self._capture_trace(_id, ctx.source)

            for event, fn in (
                (flt.Events.PATH, on_path),
                (flt.Events.RESPONSE, on_response),
                (flt.Events.TRACE, on_trace),
            ):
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
                "kind": "repeater",
                "config_name": entry.get("config_name") or node_id,
                "name": "",
                "pubkey": "",
                "live": False,
                "pending": False,
                "status": "unavailable",
                "stats": {},
                "errors": [],
            }
            if not compact:
                snap["regions"] = []
                snap["neighbors"] = []
                snap["acl_clients"] = []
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
        if not compact:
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
        regions = []
        if not compact:
            try:
                regions = [{"name": r[0]} for r in node.regions_list]
            except Exception:
                regions = []
        pos = node.position()
        snap = {
            "id": node_id,
            "kind": "repeater",
            "config_name": entry.get("config_name") or "",
            "name": node.name(),
            "pubkey": _hex(node.pubkey),
            "live": True,
            "pending": False,
            "position": list(pos),
            "latitude": pos[0],
            "longitude": pos[1],
            "status": "repeater core",
            "stats": self._stats_dict(node),
            "errors": _error_dicts(node.errors()),
            "repeat": bool(node.repeat()) if hasattr(node, "repeat") else False,
            "owner_info": node.owner_info() or "",
            "guest_password": node.guest_password() or "",
            "read_only_password": node.read_only_password() or "",
            "allow_read_only": bool(node.allow_read_only()),
            "advert_loc_policy": int(node.advert_loc_policy()),
            "path_hash_mode": int(node.path_hash_mode()),
            "multi_acks": bool(node.multi_acks()),
        }
        if not compact:
            snap["regions"] = regions
            snap["neighbors"] = neighbors
            snap["acl_clients"] = acl
            snap["contacts"] = contacts
        try:
            snap["advert_interval_s"] = int(node.advert_interval())
            snap["flood_advert_interval_s"] = int(node.flood_advert_interval())
        except Exception:
            snap["advert_interval_s"] = 0
            snap["flood_advert_interval_s"] = 0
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
        rpt_entry = self.state.get("repeater") or {}
        repeater_snap = self._node_snapshot(
            "repeater", self.repeater, "repeater", rpt_entry, compact
        )
        repeater_snap["enabled"] = repeater_snap.get("live", False)
        try:
            device_errors = _error_dicts(
                self.app.errors() if self.app is not None else mesh.get_device().errors()
            )
        except Exception:
            device_errors = []
        needs_setup = (
            not bool(self.state.get("setup_done"))
            and repeater_snap.get("name") in ("", rpt_entry.get("config_name") or "repeater")
        )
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
            "nodes": [repeater_snap],
            "counts": {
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

    def apply_repeater(self, data):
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
        return {"ok": True, "reboot_required": False}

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
            "format": "mcmpy-repeater-state",
            "version": STATE_VERSION,
            "exported_at": clock.iso(),
            "include_secrets": bool(include_secrets),
            "state": doc,
        }

    def backup_import(self, data):
        doc = data.get("state") if isinstance(data.get("state"), dict) else data
        if not isinstance(doc, dict) or not isinstance(doc.get("repeater"), dict):
            raise ValueError("backup must be a Repeater app state object")
        self.state = _normalize_state(doc)
        self.state["setup_done"] = bool(doc.get("setup_done", True))
        self.save()
        self.reboot_required = True
        return {"ok": True, "reboot_required": True}

    def apply_setup(self, data):
        result = {"ok": True, "reboot_required": False}
        repeater_data = data.get("repeater") if isinstance(data.get("repeater"), dict) else data
        if repeater_data:
            result = self.apply_repeater(dict(repeater_data))
        if any(k in data for k in ("freq_mhz", "freq_khz", "bw_hz", "sf", "cr", "tx_power", "preamble")):
            self.apply_radio(data)
        self.state["setup_done"] = True
        self.save()
        result["ok"] = True
        return result

    # -- mutations: per-node mesh -------------------------------------------------------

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
        _nid, node, _kind, _e = self.node_by_id(node_id)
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
        if method != "POST":
            return http.json_response(404, {"error": "not found: " + path})
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "nodes":
            node_id, action = parts[2], parts[3]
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
            if action == "trace":
                return http.json_response(200, self._node_trace(node_id, data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "neighbors" and parts[4] == "remove":
            return http.json_response(200, self._node_neighbor_remove(parts[2], data))
        if len(parts) == 5 and parts[0] == "api" and parts[1] == "nodes" and parts[3] == "acl" and parts[4] == "remove":
            return http.json_response(200, self._node_acl_remove(parts[2], data))
        routes = {
            "/api/repeater": self.apply_repeater,
            "/api/radio": self.apply_radio,
            "/api/clock/sync": lambda d: self.sync_clock(),
            "/api/setup": self.apply_setup,
            "/api/advert": self.send_advert,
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


def make_repeater(state_path=None, reset_fn=None, port=REPEATER_PORT, asset_dir=None, app=None):
    """Load desired state and build the live repeater node."""
    path = state_path or _state_path(app)
    manager = RepeaterManager(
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
        print("mcmpy Repeater: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Repeater: WiFi start failed (%s)" % (exc,))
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
    print("mcmpy Repeater ready: http://%s:%d/ (WiFi %s)" % (shown_ip, manager.port, status.get("mode", "off")))
    return server


def setup(app):
    manager = make_repeater(asset_dir=app.app_dir, app=app)

    @app.boot
    async def start_repeater():
        await start_web(manager)

    return manager
