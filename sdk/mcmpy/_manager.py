"""Built-in manager mode: file/app/WiFi API, HTTP server and boot runner.

Manager mode is a separate recovery/provisioning surface.  It never runs at
the same time as an installed app, owns BLE/HTTP itself, and requires a setup
password before any file or app operation.  The UI source lives as regular
files in manager/ (index.html, style.css, app.js).  Firmware builds embed them
as a generated frozen asset module; release tooling also inlines them into a
single offline mcmpy-manager.html for BLE-only boards.
"""

import binascii
import hashlib
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

from . import _apps
from . import storage as _storage
from ._config import ManagerConfig
from ._constants import API_VERSION, VERSION
from .util import _run_until_complete, _sleep_ms, _spawn

MANAGER_PORT = 80
MAX_CHUNK = 16384
MAX_BODY = 131072
UPLOAD_SUFFIX = ".uploading"
TEXT_TYPES = ("application/json", "text/html; charset=utf-8")
_MANAGER_ASSETS = None


# -- small helpers -------------------------------------------------------------


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def _b64e(data):
    return binascii.b2a_base64(bytes(data)).decode().strip()


def _b64d(text):
    if not isinstance(text, str):
        raise ValueError("data_b64 must be a string")
    try:
        return binascii.a2b_base64(text.encode())
    except Exception:
        raise ValueError("data_b64 is not valid base64")


def _unquote(text):
    text = text.replace("+", " ")
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "%" and i + 2 < n:
            try:
                out.append(chr(int(text[i + 1 : i + 3], 16)))
                i += 3
                continue
            except Exception:
                pass
        out.append(ch)
        i += 1
    return "".join(out)


def _split_path(path):
    if "?" in path:
        path, query_text = path.split("?", 1)
    else:
        query_text = ""
    query = {}
    if query_text:
        for part in query_text.split("&"):
            if not part:
                continue
            if "=" in part:
                key, value = part.split("=", 1)
            else:
                key, value = part, ""
            query[_unquote(key)] = _unquote(value)
    return path, query


def _json_response(status, doc):
    return status, "application/json", json.dumps(doc).encode()


def _want_str(data, key, max_len=256, required=False, allow_empty=True):
    if key not in data:
        if required:
            raise ValueError("%s is required" % key)
        return None
    value = data[key]
    if value is None:
        raise ValueError("%s must be a string" % key)
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % key)
    if len(value) > max_len:
        raise ValueError("%s is too long" % key)
    if not allow_empty and not value:
        raise ValueError("%s must not be empty" % key)
    return value


def _want_int(data, key, minimum=None, maximum=None, default=None):
    if key not in data:
        if default is not None:
            return default
        raise ValueError("%s is required" % key)
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % key)
    if minimum is not None and value < minimum:
        raise ValueError("%s is below minimum %d" % (key, minimum))
    if maximum is not None and value > maximum:
        raise ValueError("%s is above maximum %d" % (key, maximum))
    return value


def _want_bool(data, key, default=False):
    value = data.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean" % key)
    return value


def _sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _default_reset():
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


def _board_info():
    board = ""
    profile = None
    try:
        from . import radio

        board = radio.status().get("board") or ""
    except Exception:
        pass
    try:
        from . import boards

        profile = boards.embedded_profile()
        if profile and not board:
            board = profile.get("id", "")
    except Exception:
        pass
    machine_name = ""
    try:
        machine_name = os.uname().machine  # noqa: B018 - MicroPython uname
    except Exception:
        pass
    flash_mb = int(profile.get("flash_mb") or 0) if profile else 0
    ram_kb = int(profile.get("ram_kb") or 0) if profile else 0
    psram_mb = int(profile.get("psram_mb") or 0) if profile else 0
    try:
        import esp

        detected_mb = int(esp.flash_size()) // (1024 * 1024)
        if detected_mb > 0:
            flash_mb = detected_mb
    except Exception:
        pass
    return {
        "board": board,
        "machine": machine_name,
        "version": VERSION,
        "api_version": API_VERSION,
        "flash_mb": flash_mb,
        "ram_kb": ram_kb,
        "psram_mb": psram_mb,
    }


def _memory_info():
    free = None
    used = None
    try:
        import gc

        free = int(gc.mem_free())
        if hasattr(gc, "mem_alloc"):
            used = int(gc.mem_alloc())
    except Exception:
        pass
    total = free + used if free is not None and used is not None else None
    return {"free_bytes": free, "used_bytes": used, "total_bytes": total}


def _load_assets():
    global _MANAGER_ASSETS
    if _MANAGER_ASSETS is not None:
        return _MANAGER_ASSETS
    try:
        from . import _manager_assets

        _MANAGER_ASSETS = {
            "index": _manager_assets.INDEX,
            "css": _manager_assets.CSS,
            "js": _manager_assets.JS,
            "favicon": _manager_assets.FAVICON,
        }
        return _MANAGER_ASSETS
    except Exception:
        pass
    try:
        # CPython/tests and non-frozen runs read the canonical files in
        # manager/.  Avoid os.path so this also works on MicroPython unix tests.
        here = globals().get("__file__", "")
        base = here.rsplit("/", 1)[0] if "/" in here else ""
        for _ in range(2):
            if not base:
                break
            base = base.rsplit("/", 1)[0] if "/" in base else ""
        manager_dir = base.rstrip("/") + "/manager" if base else "manager"
        assets = {
            "index": _storage.read_file(_join(manager_dir, "index.html")).decode(),
            "css": _storage.read_file(_join(manager_dir, "style.css")).decode(),
            "js": _storage.read_file(_join(manager_dir, "app.js")).decode(),
            "favicon": _storage.read_file(_join(manager_dir, "favicon.svg")).decode(),
        }
        _MANAGER_ASSETS = assets
        return assets
    except Exception:
        return None


class ManagerService:
    """Pure request dispatcher shared by HTTP and BLE manager transports."""

    def __init__(
        self,
        root="/",
        features=None,
        reset_fn=None,
        manager_port=MANAGER_PORT,
        config=None,
    ):
        self.root = "/" if root in ("", "/", None) else root.rstrip("/")
        self.features = dict(features) if features is not None else _apps.detect_features()
        self.reset_fn = reset_fn or _default_reset
        self.manager_port = int(manager_port)
        self.pending_reboot = False
        self._config = config

    # -- config ---------------------------------------------------------------

    def config(self):
        if self._config is None:
            self._config = ManagerConfig("manager")
        return self._config

    def password(self):
        return self.config().password.get() or ""

    def initialized(self):
        return bool(self.password())

    # -- paths / files --------------------------------------------------------

    def virtual_path(self, path, allow_root=True):
        if not isinstance(path, str) or not path:
            raise ValueError("path is required")
        if "\x00" in path or "\\" in path:
            raise ValueError("path contains an invalid character")
        if not path.startswith("/"):
            path = "/" + path
        parts = []
        for part in path.split("/"):
            if part in ("", "."):
                continue
            if part == "..":
                raise ValueError("path traversal is not allowed")
            parts.append(part)
        out = "/" + "/".join(parts)
        if out == "/" and not allow_root:
            raise ValueError("the filesystem root cannot be modified")
        return out

    def actual(self, vpath):
        if self.root == "/":
            return vpath
        return self.root + vpath

    def _apps_dir(self):
        return self.actual("/apps")

    def _config_apps_dir(self):
        return self.actual("/config/apps")

    def _join_virtual(self, base, name):
        if base == "/":
            return "/" + name
        return base.rstrip("/") + "/" + name

    def _entry_info(self, vpath):
        actual = self.actual(vpath)
        if not _storage._exists(actual):
            raise KeyError("path not found: %s" % vpath)
        is_dir = _apps._is_dir(actual)
        return {
            "name": vpath.rsplit("/", 1)[-1] or "/",
            "path": vpath,
            "type": "dir" if is_dir else "file",
            "size": 0 if is_dir else _storage.file_size(actual),
        }

    def list_dir(self, path):
        vpath = self.virtual_path(path)
        actual = self.actual(vpath)
        if not _storage._exists(actual):
            raise KeyError("path not found: %s" % vpath)
        if not _apps._is_dir(actual):
            raise ValueError("not a directory: %s" % vpath)
        entries = []
        try:
            names = os.listdir(actual)
        except OSError as exc:
            raise ValueError("cannot list directory: %s" % (exc,))
        for name in names:
            child_v = self._join_virtual(vpath, name)
            child_a = self.actual(child_v)
            try:
                is_dir = _apps._is_dir(child_a)
                size = 0 if is_dir else _storage.file_size(child_a)
            except Exception:
                continue
            entries.append({
                "name": name,
                "path": child_v,
                "type": "dir" if is_dir else "file",
                "size": size,
            })
        entries.sort(key=lambda e: (0 if e["type"] == "dir" else 1, e["name"].lower()))
        return entries

    def read_chunk(self, path, offset, length):
        vpath = self.virtual_path(path, allow_root=False)
        actual = self.actual(vpath)
        if not _storage._exists(actual):
            raise KeyError("file not found: %s" % vpath)
        if _apps._is_dir(actual):
            raise ValueError("cannot read a directory")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if length < 1:
            raise ValueError("length must be >= 1")
        if length > MAX_CHUNK:
            length = MAX_CHUNK
        size = _storage.file_size(actual)
        if offset >= size:
            return (b"", size, offset, True)
        with open(actual, "rb") as f:
            try:
                f.seek(offset)
            except Exception:
                pass
            data = f.read(min(length, size - offset))
        data = bytes(data or b"")
        return (data, size, offset, offset + len(data) >= size)

    def write_chunk(self, path, offset, data, total_size, sha256=None):
        vpath = self.virtual_path(path, allow_root=False)
        actual = self.actual(vpath)
        if _storage._exists(actual) and _apps._is_dir(actual):
            raise ValueError("cannot write a file over a directory: %s" % vpath)
        _storage.ensure_parent(actual)
        temp = actual + UPLOAD_SUFFIX
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if total_size < 0:
            raise ValueError("total_size must be >= 0")
        if offset + len(data) > total_size:
            raise ValueError("chunk exceeds total_size")
        if offset == 0:
            if _storage._exists(temp):
                try:
                    os.remove(temp)
                except OSError:
                    pass
            mode = "wb"
            seek_needed = False
        else:
            if not _storage._exists(temp):
                raise ValueError("upload was not started at offset 0")
            if _storage.file_size(temp) != offset:
                raise ValueError("upload offset mismatch")
            mode = "r+b"
            seek_needed = True
        with open(temp, mode) as f:
            if seek_needed:
                try:
                    f.seek(offset)
                except Exception:
                    pass
            f.write(data)
        new_size = offset + len(data)
        result = {"ok": True, "path": vpath, "size": new_size, "final": False, "sha256": ""}
        if new_size == total_size:
            digest = _sha256_file(temp)
            if sha256:
                if not isinstance(sha256, str) or digest.lower() != sha256.lower():
                    try:
                        os.remove(temp)
                    except OSError:
                        pass
                    raise ValueError("file checksum mismatch")
            _apps._move_path(temp, actual)
            result["final"] = True
            result["sha256"] = digest
        return result

    def mkdir(self, path):
        vpath = self.virtual_path(path, allow_root=False)
        actual = self.actual(vpath)
        if _storage._exists(actual):
            raise ValueError("path already exists: %s" % vpath)
        _storage.ensure_parent(actual)
        try:
            os.mkdir(actual)
        except OSError as exc:
            raise ValueError("cannot create folder: %s" % (exc,))
        return {"ok": True, "path": vpath}

    def rename(self, src, dst, overwrite=False):
        src_v = self.virtual_path(src, allow_root=False)
        dst_v = self.virtual_path(dst, allow_root=False)
        src_a = self.actual(src_v)
        dst_a = self.actual(dst_v)
        if not _storage._exists(src_a):
            raise KeyError("path not found: %s" % src_v)
        if _storage._exists(dst_a) and not overwrite:
            raise ValueError("destination already exists: %s" % dst_v)
        if src_v == dst_v:
            return {"ok": True, "from": src_v, "to": dst_v}
        if _apps._is_dir(src_a) and dst_v.startswith(src_v.rstrip("/") + "/"):
            raise ValueError("cannot move a folder inside itself")
        _storage.ensure_parent(dst_a)
        _apps._move_path(src_a, dst_a)
        return {"ok": True, "from": src_v, "to": dst_v}

    def copy(self, src, dst, overwrite=False):
        src_v = self.virtual_path(src, allow_root=False)
        dst_v = self.virtual_path(dst, allow_root=False)
        src_a = self.actual(src_v)
        dst_a = self.actual(dst_v)
        if not _storage._exists(src_a):
            raise KeyError("path not found: %s" % src_v)
        if _storage._exists(dst_a) and not overwrite:
            raise ValueError("destination already exists: %s" % dst_v)
        if _apps._is_dir(src_a) and dst_v.startswith(src_v.rstrip("/") + "/"):
            raise ValueError("cannot copy a folder inside itself")
        if _storage._exists(dst_a):
            _apps._remove_tree(dst_a)
        _apps._copy_tree(src_a, dst_a)
        return {"ok": True, "from": src_v, "to": dst_v}

    def delete_paths(self, paths):
        if not isinstance(paths, list) or not paths:
            raise ValueError("paths must be a non-empty list")
        removed = []
        for raw in paths:
            vpath = self.virtual_path(raw, allow_root=False)
            actual = self.actual(vpath)
            if _apps._remove_tree(actual):
                removed.append(vpath)
        return {"ok": True, "removed": removed}

    # -- apps -----------------------------------------------------------------

    def list_apps(self):
        apps = _apps.list_apps(self._apps_dir())
        for app in apps:
            if app.get("valid"):
                try:
                    _apps.validate_manifest(app["manifest"], app["id"], self.features)
                    app["compatible"] = True
                    app["compatibility_error"] = ""
                except Exception as exc:
                    app["compatible"] = False
                    app["compatibility_error"] = str(exc)
        return {
            "ok": True,
            "apps": apps,
            "active": _apps.active_app_id(self._apps_dir()),
            "features": dict(self.features),
            "api_version": API_VERSION,
        }

    def stage_app(self, app_id, restore_configs=False):
        paths = _apps.stage_app(
            app_id,
            self._apps_dir(),
            self._config_apps_dir(),
            restore_configs=restore_configs,
        )
        result = {"ok": True, "id": app_id, "app_dir": "/apps/.staging/" + app_id}
        if restore_configs:
            result["config_dir"] = "/config/apps/.staging/" + app_id
        return result

    def install_app(self, app_id, restore_configs=False):
        manifest = _apps.install_staged(
            app_id,
            self._apps_dir(),
            self._config_apps_dir(),
            restore_configs=restore_configs,
            features=self.features,
        )
        active = _apps.active_app_id(self._apps_dir())
        return {
            "ok": True,
            "id": app_id,
            "manifest": manifest,
            "active": active,
            "reboot_required": bool(active == app_id),
        }

    def activate_app(self, app_id):
        active = _apps.set_active_app(app_id, self._apps_dir())
        _apps.clear_boot_record()
        return {"ok": True, "active": active, "reboot_required": True}

    def uninstall_app(self, app_id, delete_configs=False):
        _apps.uninstall_app(
            app_id,
            self._apps_dir(),
            self._config_apps_dir(),
            delete_configs=bool(delete_configs),
        )
        return {"ok": True, "active": _apps.active_app_id(self._apps_dir())}

    def rollback_app(self, app_id):
        manifest = _apps.rollback_app(app_id, self._apps_dir(), features=self.features)
        active = _apps.active_app_id(self._apps_dir())
        return {
            "ok": True,
            "id": app_id,
            "manifest": manifest,
            "active": active,
            "reboot_required": bool(active == app_id),
        }

    # -- wifi / security / info -----------------------------------------------

    def _network_status(self):
        try:
            from . import net

            return net.wifi_status()
        except Exception:
            return {
                "mode": "unavailable",
                "sta": {"present": False, "active": False, "ip": ""},
                "ap": {"present": False, "active": False, "ip": ""},
            }

    def info(self, authenticated=False):
        board = _board_info()
        try:
            used_kb, total_kb = _storage.statvfs_kb(self.actual("/"))
        except Exception:
            used_kb, total_kb = 0, 0
        try:
            from . import net

            cfg = net.config()
            sta_ssid = cfg.sta_ssid.get()
            sta_hostname = cfg.sta_hostname.get()
            ap_ssid = cfg.ap_ssid.get()
            sta_set = bool(cfg.sta_password.get())
            ap_set = bool(cfg.ap_password.get())
            net_error = ""
        except Exception as exc:
            sta_ssid = ""
            sta_hostname = ""
            ap_ssid = ""
            sta_set = False
            ap_set = False
            net_error = str(exc)
        doc = {
            "ok": True,
            "initialized": self.initialized(),
            "auth_required": self.initialized(),
            "authenticated": bool(authenticated),
            "device": board,
            "features": dict(self.features),
            "storage": {"used_kb": used_kb, "total_kb": total_kb},
            "memory": _memory_info(),
            "network": {"status": self._network_status()},
            "manager_port": self.manager_port,
        }
        if authenticated:
            doc["network"].update({
                "ap_ssid": ap_ssid,
                "sta_ssid": sta_ssid,
                "sta_hostname": sta_hostname,
                "sta_password_set": sta_set,
                "ap_password_set": ap_set,
                "error": net_error,
            })
            doc["active_app"] = _apps.active_app_id(self._apps_dir())
            doc["apps_root"] = "/apps"
        return doc

    def save_wifi(self, data):
        try:
            from . import net
        except Exception as exc:
            raise ValueError("WiFi support unavailable: %s" % (exc,))
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        cfg = net.config()
        updates = {}
        if "sta_ssid" in data:
            value = _want_str(data, "sta_ssid", max_len=64)
            updates["sta_ssid"] = value or ""
        if "sta_password" in data:
            value = _want_str(data, "sta_password", max_len=64)
            if value == "***":
                pass
            elif value == "":
                updates["sta_password"] = ""
            elif value:
                updates["sta_password"] = value
            else:
                updates["sta_password"] = ""
        if "sta_hostname" in data:
            updates["sta_hostname"] = _want_str(
                data, "sta_hostname", max_len=63, allow_empty=False
            )
        if "ap_ssid" in data:
            updates["ap_ssid"] = _want_str(
                data, "ap_ssid", max_len=31, allow_empty=False
            )
        if "ap_password" in data:
            value = _want_str(data, "ap_password", max_len=64)
            if value != "***":
                if len(value) < 8:
                    raise ValueError("ap_password must be at least 8 characters")
                updates["ap_password"] = value
        for key, value in updates.items():
            getattr(cfg, key).set(value)
        if updates:
            try:
                cfg.save()
            except OSError as exc:
                raise ValueError("could not save network config: %s" % (exc,))
        return {"ok": True, "reboot_required": True}

    def scan_wifi(self):
        try:
            from . import net

            networks = net.scan_wifi()
        except Exception as exc:
            raise ValueError("WiFi scan unavailable: %s" % (exc,))
        return {"ok": True, "networks": networks[:32]}

    def change_password(self, data):
        current = _want_str(data, "current", max_len=64, required=True)
        if current != self.password():
            raise ValueError("current password is incorrect")
        new = _want_str(data, "new_password", max_len=64, required=True)
        if len(new) < 8:
            raise ValueError("new password must be at least 8 characters")
        cfg = self.config()
        cfg.password.set(new)
        try:
            cfg.save()
        except OSError as exc:
            raise ValueError("could not save password: %s" % (exc,))
        return {"ok": True}

    # -- auth / dispatch -------------------------------------------------------

    def _authorized(self, headers):
        password = self.password()
        if not password:
            return False
        headers = headers or {}
        given = ""
        for key, value in headers.items():
            if key.lower() == "x-mcmpy-password":
                given = value or ""
                break
        if not given:
            for key, value in headers.items():
                if key.lower() != "authorization":
                    continue
                auth = value or ""
                if not auth.lower().startswith("basic "):
                    continue
                try:
                    decoded = binascii.a2b_base64(auth[6:].strip().encode()).decode()
                except Exception:
                    decoded = ""
                _user, _sep, password_part = decoded.partition(":")
                if _sep:
                    given = password_part
                break
        return given == password

    def _body_json(self, body):
        if not body:
            return {}
        if isinstance(body, str):
            body = body.encode()
        try:
            doc = json.loads(bytes(body).decode())
        except Exception:
            raise ValueError("request body must be valid JSON")
        if not isinstance(doc, dict):
            raise ValueError("request body must be a JSON object")
        return doc

    def dispatch(self, method, path, body=b"", headers=None):
        method = (method or "GET").upper()
        path_only, query = _split_path(path)
        # Public surface: static UI assets, setup state, first-run password setup.
        if method in ("GET", "HEAD") and path_only in ("/", "/index.html", "/manager.html"):
            assets = _load_assets()
            html = assets["index"].encode() if assets else b"<!doctype html><title>mcmpy manager</title><h1>mcmpy manager UI missing</h1>"
            return 200, "text/html; charset=utf-8", b"" if method == "HEAD" else html
        if method in ("GET", "HEAD") and path_only == "/style.css":
            assets = _load_assets()
            if not assets:
                return 404, "text/plain", b"manager UI missing"
            return 200, "text/css", b"" if method == "HEAD" else assets["css"].encode()
        if method in ("GET", "HEAD") and path_only == "/app.js":
            assets = _load_assets()
            if not assets:
                return 404, "text/plain", b"manager UI missing"
            return 200, "application/javascript", b"" if method == "HEAD" else assets["js"].encode()
        if method in ("GET", "HEAD") and path_only in ("/favicon.svg", "/favicon.ico"):
            assets = _load_assets()
            if not assets:
                return 404, "text/plain", b"manager UI missing"
            payload = assets["favicon"].encode()
            return 200, "image/svg+xml", b"" if method == "HEAD" else payload
        if method in ("GET", "HEAD") and path_only == "/api/info":
            return _json_response(200, self.info(authenticated=False))
        try:
            if method == "POST" and path_only == "/api/setup":
                if self.initialized():
                    raise ValueError("manager is already initialized; sign in to change the password")
                data = self._body_json(body)
                password = _want_str(data, "password", max_len=64, required=True)
                if len(password) < 8:
                    raise ValueError("password must be at least 8 characters")
                cfg = self.config()
                cfg.password.set(password)
                cfg.save()
                return _json_response(200, {"ok": True, "initialized": True})
            if not self.initialized():
                return _json_response(401, {"error": "setup required", "initialized": False})
            if not self._authorized(headers):
                return _json_response(401, {"error": "unauthorized", "authenticated": False})
            if method in ("GET", "HEAD") and path_only == "/api/info":
                return _json_response(200, self.info(authenticated=True))
            if method in ("GET", "HEAD") and path_only == "/api/state":
                return _json_response(200, self.info(authenticated=True))
            if method in ("GET", "HEAD") and path_only == "/api/apps":
                return _json_response(200, self.list_apps())
            if method in ("GET", "HEAD") and path_only == "/api/files/list":
                path = query.get("path", "/")
                return _json_response(200, {"ok": True, "path": self.virtual_path(path), "entries": self.list_dir(path)})
            if method in ("GET", "HEAD") and path_only == "/api/files/stat":
                path = query.get("path", "")
                vpath = self.virtual_path(path)
                return _json_response(200, {"ok": True, "entry": self._entry_info(vpath)})
            if method in ("GET", "HEAD") and path_only == "/api/files/read":
                path = query.get("path", "")
                try:
                    offset = int(query.get("offset", "0") or 0)
                    length = int(query.get("length", str(MAX_CHUNK)) or MAX_CHUNK)
                except Exception:
                    raise ValueError("offset and length must be integers")
                data, size, off, eof = self.read_chunk(path, offset, length)
                return _json_response(200, {
                    "ok": True,
                    "path": self.virtual_path(path, allow_root=False),
                    "offset": off,
                    "length": len(data),
                    "size": size,
                    "eof": eof,
                    "data_b64": _b64e(data),
                })
            if method in ("GET", "HEAD") and path_only == "/api/wifi/scan":
                return _json_response(200, self.scan_wifi())
            if method != "POST":
                return _json_response(404, {"error": "not found: " + path_only})
            data = self._body_json(body)
            if path_only == "/api/apps/stage":
                app_id = _apps.validate_app_id(data.get("id"))
                return _json_response(200, self.stage_app(app_id, bool(data.get("restore_configs"))))
            if path_only == "/api/apps/install":
                app_id = _apps.validate_app_id(data.get("id"))
                return _json_response(200, self.install_app(app_id, bool(data.get("restore_configs"))))
            if path_only == "/api/apps/activate":
                app_id = _apps.validate_app_id(data.get("id"))
                return _json_response(200, self.activate_app(app_id))
            if path_only == "/api/apps/uninstall":
                app_id = _apps.validate_app_id(data.get("id"))
                return _json_response(200, self.uninstall_app(app_id, bool(data.get("delete_configs"))))
            if path_only == "/api/apps/rollback":
                app_id = _apps.validate_app_id(data.get("id"))
                return _json_response(200, self.rollback_app(app_id))
            if path_only == "/api/files/mkdir":
                return _json_response(200, self.mkdir(data.get("path")))
            if path_only == "/api/files/rename":
                overwrite = _want_bool(data, "overwrite", False)
                return _json_response(200, self.rename(data.get("from"), data.get("to"), overwrite))
            if path_only == "/api/files/copy":
                overwrite = _want_bool(data, "overwrite", False)
                return _json_response(200, self.copy(data.get("from"), data.get("to"), overwrite))
            if path_only == "/api/files/delete":
                paths = data.get("paths")
                if paths is None and "path" in data:
                    paths = [data.get("path")]
                return _json_response(200, self.delete_paths(paths))
            if path_only == "/api/files/write":
                path = data.get("path")
                offset = _want_int(data, "offset", 0)
                total = _want_int(data, "total_size", 0)
                sha = data.get("sha256") or None
                chunk = _b64d(data.get("data_b64", ""))
                return _json_response(200, self.write_chunk(path, offset, chunk, total, sha))
            if path_only == "/api/security":
                return _json_response(200, self.change_password(data))
            if path_only == "/api/wifi":
                return _json_response(200, self.save_wifi(data))
            if path_only == "/api/reboot":
                self.pending_reboot = True
                return _json_response(200, {"ok": True, "reboot": True})
            return _json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return _json_response(404, {"error": str(exc).strip("'") or "not found"})
        except ValueError as exc:
            return _json_response(400, {"error": str(exc)})
        except OSError as exc:
            return _json_response(400, {"error": str(exc)})
        except Exception as exc:
            return _json_response(500, {"error": "internal error: %s" % (exc,)})

    def reboot_now(self):
        if self.pending_reboot:
            self.pending_reboot = False
        return self.reset_fn()


# -- HTTP server -----------------------------------------------------------------


_HTTP_REASONS = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    500: "Internal Server Error",
}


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


def _close_writer(writer):
    try:
        writer.close()
    except Exception:
        pass
    sock = getattr(writer, "s", None)
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


async def handle_client(service, reader, writer):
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
            if ":" not in text:
                continue
            key, value = text.split(":", 1)
            key = key.strip().lower()
            headers[key] = value.strip()
            if key == "content-length":
                try:
                    content_length = int(value.strip())
                except ValueError:
                    content_length = 0
        body = b""
        if content_length > 0:
            if content_length > MAX_BODY:
                payload = b'{"error":"request body too large"}'
                writer.write(
                    (
                        "HTTP/1.1 400 Bad Request\r\nContent-Type: application/json\r\n"
                        "Content-Length: %d\r\nConnection: close\r\n\r\n" % len(payload)
                    ).encode()
                )
                writer.write(payload)
                await writer.drain()
                return
            body = await _read_exact(reader, content_length)
        dispatch_method = "GET" if method == "HEAD" else method
        status, ctype, payload = service.dispatch(dispatch_method, path, body, headers)
        reason = _HTTP_REASONS.get(status, "OK")
        writer.write(
            (
                "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
                "Cache-Control: no-store\r\nConnection: close\r\n"
                % (status, reason, ctype, len(payload))
            ).encode()
        )
        if status == 401:
            writer.write(b'WWW-Authenticate: Basic realm="mcmpy manager"\r\n')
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
        if service.pending_reboot:
            try:
                await _sleep_ms(500)
            except Exception:
                pass
            service.reboot_now()


async def start_manager_http(service, host="0.0.0.0", port=None):
    if asyncio is None:
        raise RuntimeError("asyncio is unavailable on this port")
    if port is None:
        port = service.manager_port
    server = await asyncio.start_server(
        lambda r, w: handle_client(service, r, w), host, int(port)
    )
    return server


async def _connect_saved_sta(service):
    try:
        from . import net

        cfg = net.config()
        ssid = cfg.sta_ssid.get()
        if not ssid:
            return
        try:
            ip = await net.start_sta(
                ssid,
                cfg.sta_password.get() or None,
                cfg.sta_hostname.get() or None,
                timeout_ms=15000,
                sync_ntp=True,
            )
            print("mcmpy manager: WiFi STA connected, IP %s" % (ip or "?"))
        except Exception as exc:
            print("mcmpy manager: WiFi STA failed (%s); setup AP remains active" % (exc,))
    except Exception:
        pass


def _setup_ap():
    try:
        from . import net

        cfg = net.config()
        ssid = cfg.ap_ssid.get() or "mcmpy-manager"
        password = cfg.ap_password.get() or "mcmpy-setup"
        ip = net.start_ap(ssid, password)
        print("mcmpy manager: AP %r ready at http://%s/ (WPA2 password %s)" % (ssid, ip or "192.168.4.1", password))
        return ip
    except Exception as exc:
        print("mcmpy manager: setup AP failed (%s)" % (exc,))
        return ""


async def run_manager(service=None, start_http=True, start_ble=True):
    """Run manager mode until the device reboots (async)."""
    service = service or ManagerService()
    _apps.clear_boot_record()
    if service.features.get("wifi"):
        _setup_ap()
        _spawn(_connect_saved_sta(service))
        if start_http:
            try:
                await start_manager_http(service)
                print("mcmpy manager: HTTP UI on port %d" % service.manager_port)
            except Exception as exc:
                print("mcmpy manager: HTTP server failed (%s)" % (exc,))
    if service.features.get("ble") and start_ble:
        try:
            from .ble_manager import BleManagerService

            ble = BleManagerService(service)
            _spawn(ble.run())
            print("mcmpy manager: BLE service advertising")
        except Exception as exc:
            print("mcmpy manager: BLE service failed (%s)" % (exc,))
    while True:
        await _sleep_ms(1000)


def run_manager_blocking(service=None):
    _run_until_complete(run_manager(service))
