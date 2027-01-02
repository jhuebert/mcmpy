# mcmpy Repeater app: filters and packet outcome log for the single repeater.
#
# Serves a small offline web UI (index.html, style.css, app.js in this app
# directory, installed under /apps/repeater/) plus a JSON API on
# REPEATER_PORT (8000). The app owns the device's single Repeater node while
# enabled. Standard repeater configuration (identity, forwarding, adverts,
# regions, neighbours, ACL, clock and passwords) belongs to MeshCore clients.
# This app owns relay filters, filter channel keys, automatic protections and
# the bounded RAM-only packet outcome log.
#
# WiFi credentials and mode come from the shared device NetworkConfig at
# /config/network/config.json, configured in manager mode. The shared web
# password and SSO session are owned by manager mode via mesh.auth.
import os

import mcmpy as mesh
from mcmpy import clock, filtering as flt, http, nodeadmin, system, util, web

APP_ID = "repeater"
APP_NAME = "Repeater"
APP_VERSION = "1.0.0"
REPEATER_PORT = 8000
MAX_BODY = 65536
MAX_PACKETS = 96
MAX_TEXT_CHARS = 160
ASSET_DIR = "/repeater"
FILTER_FILENAME = "filters.json"
FILTER_KIND = "repeater.filters"


def _boot_id():
    try:
        return bytes(os.urandom(4)).hex()
    except Exception:
        return "%08x" % (int(clock.now_ms()) & 0xFFFFFFFF)


def _clip_text(value, limit):
    text = str(value or "")
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _service_name(rule_id):
    if rule_id == "advert_limiter":
        return "Advert limiter"
    if rule_id == "dead_pair":
        return "Dead-pair backoff"
    return rule_id or "Filter"


class RepeaterManager(web.WebApp):
    """Owns the repeater node, filter document and packet outcome ring."""

    def __init__(self, config_root=None, reset_fn=None, port=REPEATER_PORT,
                 asset_dir=None, app=None):
        self.app = app
        if config_root is None:
            config_root = app.config_dir() if app is not None else "/config/apps/repeater/"
        if not config_root.endswith("/"):
            config_root += "/"
        self.config_root = config_root
        self.init_web(reset_fn=reset_fn, port=port)
        self.asset_dir = asset_dir or web.default_asset_dir(
            ASSET_DIR, globals().get("__file__"), extra=("/apps/repeater",)
        )
        self._static = http.StaticFiles(self.asset_dir)
        self.repeater = None
        self.boot_id = _boot_id()
        self.filter_store = flt.FilterFile(
            config_root + FILTER_FILENAME,
            FILTER_KIND,
            flt.RelayFilterDocument,
        )
        self.document = flt.RelayFilterDocument()
        self.filter_revision = 0
        self.filter_error = None
        self.packets = []
        self._packet_seq = 0
        self._relay_handle = None
        self._advert_limiter = None
        self._dead_pair = None
        self._rule_hits = {}
        self._service_hits = {"advert_limiter": 0, "dead_pair": 0}
        self._outcome_sub = None

    # -- boot / document application -----------------------------------------

    def build_nodes(self):
        """Create the live repeater node and apply saved filters."""
        if self.app is not None:
            self.repeater = self.app.Repeater("repeater")
        else:
            self.repeater = mesh.Repeater("repeater")
        self._register_outcome_listener()
        self._load_document()
        return self

    def _register_outcome_listener(self):
        if self._outcome_sub is not None:
            return
        register = self.app.listen if self.app is not None else mesh.listen
        try:
            self._outcome_sub = register(
                flt.Events.PACKET_OUTCOME,
                lambda ctx: self._capture_outcome(ctx.source),
            )
        except Exception:
            self._outcome_sub = None

    def _load_document(self):
        try:
            doc = self.filter_store.load()
            compiled = doc.compile()
            self.filter_error = None
        except Exception as exc:
            self.filter_error = str(exc) or type(exc).__name__
            doc = flt.RelayFilterDocument()
            compiled = doc.compile()
        self._install_document(doc, compiled)
        self.filter_revision += 1

    def _install_document(self, doc, compiled):
        self.document = doc
        if self.repeater is not None:
            self.repeater.runtime.set_filter_channels(compiled["channels"])
            old_handle = self._relay_handle
            if compiled["active"]:
                self._relay_handle = self.repeater.set_policy(
                    flt.Stages.RELAY, compiled["policy"]
                )
            else:
                self._relay_handle = None
                try:
                    self.repeater.remove_policy(flt.Stages.RELAY)
                except Exception:
                    pass
            if old_handle is not None:
                try:
                    old_handle.close()
                except Exception:
                    pass
            self._advert_limiter = compiled["advert_limiter"]
            self._dead_pair = compiled["dead_pair"]
        self._prune_counters()

    def _prune_counters(self):
        keep = {}
        for rule in self.document.rules:
            keep[rule.id] = int(self._rule_hits.get(rule.id, 0))
        self._rule_hits = keep

    def _check_revision(self, data):
        if "revision" not in data or data.get("revision") is None:
            return None
        revision = data.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise ValueError("revision must be an integer")
        if revision != self.filter_revision:
            raise ValueError("stale filter revision")
        return revision

    def _save_document(self, doc, revision=None):
        if revision is not None and revision != self.filter_revision:
            raise ValueError("stale filter revision")
        compiled = doc.compile()
        self.filter_store.save(doc)
        self._install_document(doc, compiled)
        self.filter_revision += 1
        self.filter_error = None
        return self.filter_snapshot()

    def _public_document(self):
        doc = self.document
        return {
            "version": flt.RELAY_FILTER_VERSION,
            "rules_enabled": doc.rules_enabled,
            "monitor": doc.monitor,
            "rules": [rule.to_dict() for rule in doc.rules],
            "services": {
                "advert_limiter": dict(doc.services["advert_limiter"]),
                "dead_pair": dict(doc.services["dead_pair"]),
            },
        }

    def filter_snapshot(self):
        doc = self.document
        now_ms = None
        if self.repeater is not None:
            now_ms = self.repeater.runtime.now_ms
        advert_state = {"tracked": 0}
        if self._advert_limiter is not None:
            try:
                advert_state = self._advert_limiter.stats(now_ms)
            except Exception:
                advert_state = {"tracked": 0}
        dead_state = None
        if self._dead_pair is not None:
            try:
                dead_state = self._dead_pair.stats(now_ms)
            except Exception:
                dead_state = None
        regions = []
        if self.repeater is not None:
            try:
                regions = [name for name, _key in self.repeater.regions_list]
            except Exception:
                regions = []
        return {
            "ok": True,
            "revision": self.filter_revision,
            "document": self._public_document(),
            "channels": [channel.public_dict() for channel in doc.channels],
            "stats": {
                "rules": {
                    rule.id: int(self._rule_hits.get(rule.id, 0))
                    for rule in doc.rules
                },
                "services": {
                    "advert_limiter": {
                        "drops": int(self._service_hits.get("advert_limiter", 0)),
                        "tracked": int(advert_state.get("tracked", 0) or 0),
                    },
                    "dead_pair": {
                        "drops": int(self._service_hits.get("dead_pair", 0)),
                        "state": dead_state,
                    },
                },
            },
            "regions": regions,
            "limits": {
                "rules": flt.MAX_RULES,
                "channels": flt.MAX_RELAY_CHANNELS,
            },
            "error": self.filter_error,
        }

    # -- mutations: filters ---------------------------------------------------

    def _document_from_request(self, data):
        raw = data.get("document")
        if not isinstance(raw, dict):
            raise TypeError("document must be an object")
        for key in raw:
            if key not in ("version", "rules_enabled", "monitor", "rules", "services"):
                raise ValueError("unknown filter document key: %s" % key)
        merged = {
            "version": raw.get("version", flt.RELAY_FILTER_VERSION),
            "rules_enabled": raw.get("rules_enabled", True),
            "monitor": raw.get("monitor", False),
            "rules": raw.get("rules", []),
            "services": raw.get("services", {}),
            "channels": [channel.to_dict() for channel in self.document.channels],
        }
        return flt.RelayFilterDocument.from_dict(merged)

    def set_filters(self, data):
        revision = self._check_revision(data)
        doc = self._document_from_request(data)
        return self._save_document(doc, revision)

    def reset_filters(self, data):
        revision = self._check_revision(data)
        self._save_document(flt.RelayFilterDocument(), revision)
        self._rule_hits = {}
        self._service_hits = {"advert_limiter": 0, "dead_pair": 0}
        return self.filter_snapshot()

    def reset_filter_stats(self, data):
        self._rule_hits = {rule.id: 0 for rule in self.document.rules}
        self._service_hits = {"advert_limiter": 0, "dead_pair": 0}
        return self.filter_snapshot()

    def add_filter_channel(self, data):
        revision = self._check_revision(data)
        channel = flt.RelayChannel.from_dict(
            {"name": data.get("name"), "key": data.get("key")}
        )
        channels = []
        replaced = False
        for existing in self.document.channels:
            if existing.name == channel.name:
                channels.append(channel)
                replaced = True
            else:
                channels.append(existing)
        if not replaced:
            channels.append(channel)
        doc = flt.RelayFilterDocument(
            self.document.rules_enabled,
            self.document.monitor,
            self.document.rules,
            self.document.services,
            channels,
        )
        return self._save_document(doc, revision)

    def remove_filter_channel(self, data):
        revision = self._check_revision(data)
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("channel name is required")
        channels = []
        found = False
        for channel in self.document.channels:
            if channel.name == name:
                found = True
            else:
                channels.append(channel)
        if not found:
            raise KeyError("unknown channel %r" % (name,))
        doc = flt.RelayFilterDocument(
            self.document.rules_enabled,
            self.document.monitor,
            self.document.rules,
            self.document.services,
            channels,
        )
        return self._save_document(doc, revision)

    # -- packet outcome log ---------------------------------------------------

    def _capture_outcome(self, record):
        try:
            if self.repeater is not None and record.get("node_pubkey"):
                if str(record.get("node_pubkey")) != util.hex_value(self.repeater.pubkey):
                    return
            self._packet_seq += 1
            rules = {rule.id: rule.name for rule in self.document.rules}
            decisions = []
            for item in record.get("decisions") or []:
                if not isinstance(item, dict):
                    continue
                rule_id = item.get("rule_id") or ""
                source = item.get("source") or ""
                stage = item.get("stage") or ""
                if not rule_id:
                    continue
                name = rules.get(rule_id)
                if name is not None:
                    self._rule_hits[rule_id] = int(self._rule_hits.get(rule_id, 0)) + 1
                elif source == "adaptive":
                    name = _service_name(rule_id)
                    if rule_id in self._service_hits:
                        self._service_hits[rule_id] = int(self._service_hits[rule_id]) + 1
                else:
                    name = rule_id
                decisions.append(
                    {
                        "stage": stage,
                        "rule_id": rule_id,
                        "name": name,
                        "kind": item.get("kind") or "",
                        "verdict": item.get("verdict") or "",
                        "source": source,
                        "enforce": bool(item.get("enforce", True)),
                        "reason": item.get("reason") or "",
                    }
                )
            item = {
                "seq": self._packet_seq,
                "time": record.get("time") or clock.iso(),
                "time_s": int(clock.now_seconds()),
                "type": int(record.get("payload_type", 0) or 0),
                "type_name": record.get("payload_type_name") or "",
                "route": record.get("route_name") or "",
                "hops": int(record.get("hops", 0) or 0),
                "snr": float(record.get("snr", 0.0) or 0.0),
                "rssi": int(record.get("rssi", 0) or 0),
                "length": int(record.get("length", 0) or 0),
                "channel": record.get("channel") or "",
                "sender": record.get("sender") or "",
                "text": _clip_text(record.get("text") or "", MAX_TEXT_CHARS),
                "outcome": record.get("outcome") or "local",
                "decisions": decisions,
            }
            util.ring_append(self.packets, item, MAX_PACKETS)
        except Exception:
            pass

    def _packet_snapshot(self, query):
        after_raw = query.get("after")
        after = None
        if after_raw is not None and after_raw != "":
            try:
                after = int(after_raw)
            except Exception:
                raise ValueError("after must be an integer")
        items = list(self.packets)
        if after is not None:
            items = [item for item in items if int(item.get("seq", 0)) > after]
        return {
            "ok": True,
            "seq": self._packet_seq,
            "packets": items,
        }

    # -- station summary ------------------------------------------------------

    def _admin_password_is_default(self):
        node = self.repeater
        if node is None:
            return False
        try:
            return bool(node.check_admin_password("password"))
        except Exception:
            return False

    def _repeater_summary(self):
        if self.repeater is None:
            return {
                "live": False,
                "name": "",
                "pubkey": "",
                "status": "unavailable",
                "errors": [],
                "stats": {},
                "admin_password_is_default": False,
            }
        node = self.repeater
        return {
            "live": True,
            "name": node.name(),
            "pubkey": util.hex_value(node.pubkey),
            "status": "repeater core",
            "errors": system.error_dicts(node.errors()),
            "stats": nodeadmin.stats_dict(node),
            "admin_password_is_default": self._admin_password_is_default(),
        }

    def apply_repeater(self, data):
        node = self.repeater
        if node is None:
            raise ValueError("repeater node is unavailable")
        if not isinstance(data, dict):
            raise TypeError("repeater update must be an object")
        for key in data:
            if key not in ("name", "admin_password"):
                raise ValueError("unknown repeater key: %s" % key)
        if not data:
            raise ValueError("no repeater fields to update")
        if "name" in data:
            name = http.want_str(data, "name", max_len=31, allow_empty=False)
            if name is None:
                raise ValueError("name is required")
            node.name(name)
        if "admin_password" in data:
            password = data.get("admin_password")
            if not isinstance(password, str) or not password:
                raise ValueError("admin password must be a non-empty string")
            if len(password) > 64:
                raise ValueError("admin password must be at most 64 characters")
            node.admin_password(password)
        return {
            "ok": True,
            "name": node.name(),
            "admin_password_is_default": self._admin_password_is_default(),
        }

    def send_advert(self, data):
        node = self.repeater
        if node is None:
            raise ValueError("repeater node is unavailable")
        if not isinstance(data, dict):
            raise TypeError("advert request must be an object")
        mode = str(data.get("mode") or "flood").lower()
        if mode in ("zero", "zero_hop", "zero-hop", "local"):
            flood = False
        elif mode in ("flood", ""):
            flood = True
        else:
            raise ValueError("mode must be zero or flood")
        result = node.send_advert(flood=flood)
        return {
            "ok": True,
            "flood": flood,
            "success": bool(getattr(result, "success", True)),
        }

    def snapshot(self):
        return {
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
                "port": self.port,
            },
            "device": self.auth_snapshot(
                reboot_required=False,
                uptime_s=clock.uptime_seconds(),
                epoch=int(clock.now_seconds()),
                boot_id=self.boot_id,
                port=self.port,
                webui_port=self.port,
            ),
            "repeater": self._repeater_summary(),
            "device_errors": system.recent_errors(self.app),
            "filter_error": self.filter_error,
            "packets": {"seq": self._packet_seq, "count": len(self.packets)},
        }

    def state_response(self, query):
        return self.snapshot()

    # -- HTTP dispatch ----------------------------------------------------------

    def handle_api(self, method, path_only, query, body, headers):
        try:
            return self._handle_api(method, path_only, query, body)
        except TypeError as exc:
            raise ValueError(str(exc))

    def _handle_api(self, method, path_only, query, body):
        if method == "GET" and path_only == "/api/packets":
            return http.json_response(200, self._packet_snapshot(query))
        if method == "GET" and path_only == "/api/filters":
            return http.json_response(200, self.filter_snapshot())
        if method == "POST" and path_only == "/api/repeater":
            data = http.parse_json_body(body)
            return http.json_response(200, self.apply_repeater(data))
        if method == "POST" and path_only == "/api/advert":
            data = http.parse_json_body(body) if body else {}
            return http.json_response(200, self.send_advert(data))
        if method == "PUT" and path_only == "/api/filters":
            data = http.parse_json_body(body)
            return http.json_response(200, self.set_filters(data))
        if method == "POST" and path_only == "/api/filters/reset":
            data = http.parse_json_body(body) if body else {}
            return http.json_response(200, self.reset_filters(data))
        if method == "POST" and path_only == "/api/filters/stats/reset":
            data = http.parse_json_body(body) if body else {}
            return http.json_response(200, self.reset_filter_stats(data))
        if method == "POST" and path_only == "/api/filters/channels":
            data = http.parse_json_body(body)
            return http.json_response(200, self.add_filter_channel(data))
        if method == "DELETE" and path_only == "/api/filters/channels":
            data = http.parse_json_body(body) if body else {}
            return http.json_response(200, self.remove_filter_channel(data))
        return http.json_response(404, {"error": "not found: " + path_only})


def make_repeater(config_root=None, reset_fn=None, port=REPEATER_PORT,
                  asset_dir=None, app=None):
    """Load filter state and build the live repeater node."""
    manager = RepeaterManager(
        config_root, reset_fn, port, asset_dir=asset_dir, app=app
    )
    manager.build_nodes()
    return manager


# -- HTTP server -------------------------------------------------------------------


async def handle_client(manager, reader, writer):
    await web.app_client(manager, reader, writer, max_body=MAX_BODY)


async def start_web(manager):
    return await web.start_web(APP_NAME, manager, handle_client)


def setup(app):
    manager = make_repeater(asset_dir=app.app_dir, app=app, port=app.port or REPEATER_PORT)

    @app.boot
    async def start_repeater():
        await start_web(manager)

    return manager
