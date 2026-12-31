# mcmpy Companions app: manage multiple companion nodes.
#
# Serves a small offline web UI (index.html, style.css, app.js in this app
# directory, installed under /apps/companions/) plus a JSON API on
# COMPANIONS_PORT (8100) and companion TCP endpoints in the app's port block
# 8101-8199. Day-to-day companion use belongs to TCP/BLE clients; this app only
# manages companion nodes, ports, BLE selection, adverts, BLE PINs and backups.
#
# WiFi credentials and mode come from the shared device NetworkConfig at
# /config/network/config.json, configured in manager mode. The shared web
# password and SSO session are owned by manager mode via mesh.auth.
import binascii
import os

import mcmpy as mesh
from mcmpy import auth, clock, http, storage, system, web

APP_ID = "companions"
APP_NAME = "Companions"
APP_VERSION = "1.0.0"
COMPANIONS_PORT = 8100
COMPANION_PORT_MIN = 8101
COMPANION_PORT_MAX = 8199
MAX_BODY = 262144
BACKUP_FORMAT = "mcmpy-companions-backup"
BACKUP_VERSION = 1
STATE_VERSION = 1
COMPANION_ADV_TYPE = 1
COMPANION_IDLE_TIMEOUT_S = 28800
COMPANION_HEARTBEAT_S = 15
ASSET_DIR = "/companions"


# -- state -------------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/companions/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "next_seq": 1,
        "companions": [],
        "ble_id": None,
    }


def _normalize_state(doc):
    """Merge a persisted or imported document over the current defaults."""
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    for key in ("version", "next_seq", "ble_id"):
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
                "port": entry.get("port") or None,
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


def _hex_bytes(value):
    try:
        return bytes(value or b"").hex().upper()
    except Exception:
        return ""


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
            raise ValueError(
                "port %d is already used by %s"
                % (port, entry.get("name") or "another companion")
            )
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


def _config_dir_name(comp_id, entry):
    name = (entry or {}).get("config_name") or comp_id
    if (
        not isinstance(name, str)
        or not name
        or "/" in name
        or "\\" in name
        or name in (".", "..")
    ):
        raise ValueError("invalid companion config name")
    return name


_B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/="


def _collect_backup_files(root):
    files = {}

    def walk(path, prefix):
        try:
            entries = storage.list_entries(path)
        except OSError:
            return
        for name, is_dir, _size in entries:
            if not name or name in (".", ".."):
                continue
            if name.endswith(".tmp") or name.endswith(".bak"):
                continue
            rel = prefix + "/" + name if prefix else name
            child = path.rstrip("/") + "/" + name
            if is_dir:
                walk(child, rel)
            elif rel != "state.json":
                try:
                    files[rel] = storage.read_file(child)
                except OSError:
                    continue

    walk(root, "")
    return files


def _validate_backup_path(path):
    if not isinstance(path, str) or not path:
        raise ValueError("backup file path is invalid")
    if path.startswith("/") or "\\" in path or "\x00" in path:
        raise ValueError("backup file path is invalid: %s" % path)
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise ValueError("backup file path is invalid: %s" % path)
        if part.endswith(".tmp") or part.endswith(".bak"):
            raise ValueError("backup file path is invalid: %s" % path)
    if path == "state.json":
        raise ValueError("backup files cannot override state.json")
    return path


def _decode_backup_files(raw):
    if not isinstance(raw, dict):
        raise ValueError("backup must include a files object")
    files = {}
    for path in raw:
        _validate_backup_path(path)
        text = raw[path]
        if not isinstance(text, str):
            raise ValueError("backup file data is invalid for %s" % path)
        text = text.strip()
        if len(text) % 4:
            raise ValueError("backup file data is invalid for %s" % path)
        for ch in text:
            if ch not in _B64_CHARS:
                raise ValueError("backup file data is invalid for %s" % path)
        try:
            files[path] = binascii.a2b_base64(text.encode())
        except Exception:
            raise ValueError("backup file data is invalid for %s" % path)
    return files


def _validate_backup_state(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("companions"), list):
        raise ValueError("backup must include Companions app state")
    for entry in doc["companions"]:
        if not isinstance(entry, dict) or not entry.get("id"):
            raise ValueError("backup companion entry is invalid")
    state = _normalize_state(doc)
    ids = {}
    configs = {}
    for entry in state["companions"]:
        comp_id = entry.get("id")
        if comp_id in ids:
            raise ValueError("duplicate companion in backup")
        ids[comp_id] = True
        config_name = _config_dir_name(comp_id, entry)
        if config_name in configs:
            raise ValueError("duplicate companion config directory in backup")
        configs[config_name] = True
    ble_id = state.get("ble_id")
    if ble_id is not None and ble_id not in ids:
        raise ValueError("backup BLE selection is not in the companion list")
    return state


def _encode_backup_files(files):
    encoded = {}
    for path in files:
        encoded[path] = binascii.b2a_base64(files[path]).decode().strip()
    return encoded


# -- manager -----------------------------------------------------------------------


class CompanionsManager:
    """Owns configured companion nodes and the manager HTTP API."""

    def __init__(self, state, state_path, reset_fn=None, port=COMPANIONS_PORT, asset_dir=None, app=None):
        self.state = state
        self.state_path = state_path
        self.app = app
        root = state_path.rsplit("/", 1)[0] if "/" in state_path else ""
        self.config_root = app.config_dir() if app is not None else (root + "/" if root else "/")
        self.reset_fn = reset_fn or system.reset
        self.port = int(port)
        self.webui_port = self.port
        self.asset_dir = asset_dir or web.default_asset_dir(
            ASSET_DIR, globals().get("__file__"), extra=("/apps/companions",)
        )
        self._static = http.StaticFiles(self.asset_dir)
        self.nodes = {}
        self.node_errors = {}
        self.pending_reboot = False
        self.pending_manager = False
        self.boot_id = _boot_id()
        self.web_session = web.SessionGate()
        self.reboot_required = False

    # -- persistence / boot ----------------------------------------------------

    def save(self):
        _save_state(self.state_path, self.state)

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
        return self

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
            label = entry.get("name") or "companion"
            if node_id in self.node_errors:
                raise ValueError("%s is unavailable: %s" % (label, self.node_errors[node_id]))
            raise ValueError("%s is pending reboot" % label)
        return node_id, node, "companion", entry

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        self.reboot_required = False
        if to_manager:
            system.request_manager_boot(reset=False)
        self.reset_fn()

    # -- snapshot ------------------------------------------------------------

    def _node_snapshot(self, node_id, node, entry):
        entry = entry or {}
        admin = bool(entry.get("admin", True))
        if node is None:
            error = self.node_errors.get(node_id) or ""
            return {
                "id": node_id,
                "kind": "companion",
                "config_name": entry.get("config_name") or node_id,
                "name": entry.get("name") or "",
                "pubkey": "",
                "live": False,
                "pending": not bool(error),
                "port": entry.get("port") or None,
                "ble": bool(self.state.get("ble_id") == node_id),
                "ble_name": "",
                "ble_pin": 0,
                "admin": admin,
                "read_only": bool(entry.get("read_only", False)),
                "allow_secrets": bool(entry.get("allow_secrets", True)),
                "role": "admin" if admin else "client",
                "tls": False,
                "status": ("unavailable: " + error) if error else "pending reboot",
                "capacity_error": error,
                "errors": [],
            }
        admin = bool(getattr(node, "admin", True))
        return {
            "id": node_id,
            "kind": "companion",
            "config_name": entry.get("config_name") or "",
            "name": node.name(),
            "pubkey": _hex_bytes(node.pubkey),
            "live": True,
            "pending": False,
            "port": getattr(node, "port", None),
            "ble": bool(self.state.get("ble_id") == node_id),
            "ble_name": getattr(node, "ble_name", "") or "",
            "ble_pin": node.ble_pin() if hasattr(node, "ble_pin") else 0,
            "admin": admin,
            "read_only": bool(getattr(node, "read_only", False)),
            "allow_secrets": bool(getattr(node, "allow_secrets", True)),
            "role": getattr(node, "role", "") or ("admin" if admin else "client"),
            "tls": bool(getattr(node, "tls_cert", "") or getattr(node, "tls_key", "")),
            "status": node.status(),
            "capacity_error": "",
            "errors": system.error_dicts(node.errors()),
        }

    def snapshot(self):
        nodes = []
        for entry in self.state.get("companions", []):
            nodes.append(self._node_snapshot(entry["id"], self.nodes.get(entry["id"]), entry))
        return {
            "app": {"id": APP_ID, "name": APP_NAME, "version": APP_VERSION, "port": self.port},
            "device": {
                "uptime_s": clock.uptime_seconds(),
                "epoch": int(clock.now_seconds()),
                "boot_id": self.boot_id,
                "port": self.port,
                "webui_port": self.port,
                "webui_auth": auth.required(),
                "manager_managed_auth": True,
                "reboot_required": bool(self.reboot_required or self.pending_reboot),
            },
            "nodes": nodes,
            "ble_id": self.state.get("ble_id"),
            "port_block": {
                "min": COMPANION_PORT_MIN,
                "max": COMPANION_PORT_MAX,
                "next_free": _next_free_port(self.state.get("companions", [])),
            },
            "device_errors": system.recent_errors(self.app),
        }

    # -- mutations: companions -------------------------------------------------------

    def _find_companion(self, comp_id):
        for entry in self.state.get("companions", []):
            if entry.get("id") == comp_id:
                return entry
        return None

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
                node.ble_pin(ble_pin)
        self.save()
        if reboot_required:
            self.reboot_required = True
        return {"ok": True, "reboot_required": reboot_required, "companion": entry}

    def _detach_node(self, node):
        try:
            node._dispose()
        except Exception:
            pass
        app = self.app
        if app is not None and hasattr(app, "_nodes"):
            try:
                app._nodes.remove(node)
            except ValueError:
                pass

    def _companion_config_dir(self, comp_id, entry):
        name = _config_dir_name(comp_id, entry)
        return self.config_root.rstrip("/") + "/" + name

    def remove_companion(self, comp_id):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        config_dir = self._companion_config_dir(comp_id, entry)
        node = self.nodes.pop(comp_id, None)
        self.node_errors.pop(comp_id, None)
        if node is not None:
            self._detach_node(node)
        if storage.exists(config_dir) and not storage.remove_tree(config_dir):
            raise RuntimeError("could not erase companion config directory")
        self.state["companions"] = [c for c in self.state.get("companions", []) if c.get("id") != comp_id]
        if self.state.get("ble_id") == comp_id:
            self.state["ble_id"] = None
        self.save()
        self.reboot_required = True
        return {"ok": True, "reboot_required": True, "removed": comp_id, "config_erased": True}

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
        node.ble_pin(pin)
        return {"ok": True, "reboot_required": False, "ble_pin": int(pin)}

    # -- backup / setup ----------------------------------------------------------------

    def backup_export(self):
        return {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "exported_at": clock.iso(),
            "state": _normalize_state(self.state),
            "files": _encode_backup_files(_collect_backup_files(self.config_root)),
        }

    def backup_import(self, data):
        if not isinstance(data, dict):
            raise ValueError("backup must be a Companions app backup object")
        if data.get("format") != BACKUP_FORMAT:
            raise ValueError("unsupported backup format")
        if data.get("version") != BACKUP_VERSION:
            raise ValueError("unsupported backup version")
        state = _validate_backup_state(data.get("state"))
        files = _decode_backup_files(data.get("files"))
        root = self.config_root.rstrip("/")
        if not root or root == "/":
            raise ValueError("invalid companion config root")
        for node in list(self.nodes.values()):
            self._detach_node(node)
        self.nodes = {}
        self.node_errors = {}
        try:
            entries = storage.list_entries(root)
        except OSError:
            entries = []
        for name, _is_dir, _size in entries:
            if not storage.remove_tree(root + "/" + name):
                raise RuntimeError("could not replace companion config")
        storage.ensure_dir(root)
        for path in sorted(files):
            storage.atomic_write(root + "/" + path, files[path])
        self.state = state
        self.save()
        self.reboot_required = True
        return {"ok": True, "reboot_required": True, "files_restored": len(files)}

    # -- adverts ---------------------------------------------------------------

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

    # -- HTTP dispatch ----------------------------------------------------------

    def _dispatch(self, method, path, body=b"", headers=None):
        """Route one request. Returns (status, content_type, body_bytes)."""
        method = (method or "GET").upper()
        path_only, _query = http.split_path(path)
        response = self._static.response(method, path_only, headers)
        if response is not None:
            return response
        try:
            session = self.web_session.session_route(
                method, path_only, body, headers
            )
            if session is not None:
                return session
            if not self.web_session.authorized(headers):
                return 401, "application/json", web.UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                return http.json_response(200, self.snapshot())
            if method == "GET" and path_only == "/api/backup":
                return http.json_response(200, self.backup_export())
            if method == "POST" and path_only == "/api/security":
                return http.json_response(
                    400, {"error": "the shared web password is managed in manager mode"}
                )
            if path_only.startswith("/api/"):
                data = http.parse_json_body(body) if method in ("POST", "PUT", "PATCH", "DELETE") else {}
                return self._dispatch_post(method, path_only, data)
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except web.AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        return self.web_session.refresh(result, headers)

    def _dispatch_post(self, method, path, data):
        parts = [p for p in path.strip("/").split("/") if p]
        if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "companions"]:
            return http.json_response(200, self.remove_companion(parts[2]))
        if method != "POST":
            return http.json_response(404, {"error": "not found: " + path})
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "nodes":
            node_id, action = parts[2], parts[3]
            if action == "advert":
                return http.json_response(200, self._node_advert(node_id, data))
            if action == "ble-pin":
                return http.json_response(200, self.set_ble_pin(node_id, data))
        if len(parts) == 3 and parts[:2] == ["api", "companions"]:
            return http.json_response(200, self.edit_companion(parts[2], data))
        routes = {
            "/api/companions": self.add_companion,
            "/api/ble": self.set_ble,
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
    await web.app_client(manager, reader, writer, max_body=MAX_BODY)


async def start_web(manager):
    return await web.start_web(APP_NAME, manager, handle_client)


def setup(app):
    manager = make_companions(asset_dir=app.app_dir, app=app)

    @app.boot
    async def start_companions():
        await start_web(manager)

    return manager