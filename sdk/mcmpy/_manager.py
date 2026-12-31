"""Built-in manager mode: file/app/WiFi API, HTTP server and boot runner.

Manager mode is a separate recovery/provisioning surface.  It never runs at
the same time as an installed app, owns the HTTP server itself, and requires a
setup password before any file or app operation.  The UI source lives as
regular files in manager/ (index.html, style.css, app.js).  Firmware builds
embed them as a generated frozen asset module.
"""

import binascii
import hashlib
import os

from . import _apps
from . import _ota
from . import auth as _auth
from . import clock as _clock
from . import http
from . import storage as _storage
from ._config import ManagerConfig
from ._constants import API_VERSION, VERSION
from .util import _b64e, _elapsed, _mono_ms, _run_until_complete, _sleep_ms

MANAGER_PORT = 80
MAX_CHUNK = 16384
MAX_BODY = http.MAX_BODY
UPLOAD_SUFFIX = ".uploading"
_STATIC_ASSETS = {
    "/": ("index", "text/html; charset=utf-8"),
    "/index.html": ("index", "text/html; charset=utf-8"),
    "/style.css": ("css", "text/css"),
    "/app.js": ("js", "application/javascript"),
    "/favicon.svg": ("favicon", "image/svg+xml"),
    "/favicon.ico": ("favicon", "image/svg+xml"),
}
_MISSING_MANAGER_HTML = (
    b"<!doctype html><title>mcmpy manager</title>"
    b"<h1>mcmpy manager UI missing</h1>"
)
_MANAGER_ASSETS = None


# -- small helpers -------------------------------------------------------------

_join = _storage._join


def _b64d(text):
    if not isinstance(text, str):
        raise ValueError("data_b64 must be a string")
    try:
        return binascii.a2b_base64(text.encode())
    except Exception:
        raise ValueError("data_b64 is not valid base64")


def _sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1024)
                if not chunk:
                    break
                h.update(chunk)
        return h.digest().hex()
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
    raw = None
    try:
        from . import _manager_assets

        raw = {
            "index": (_manager_assets.INDEX, "gzip"),
            "css": (_manager_assets.CSS, "gzip"),
            "js": (_manager_assets.JS, "gzip"),
            "favicon": (_manager_assets.FAVICON, None),
        }
    except Exception:
        pass
    if raw is None:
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
            raw = {
                "index": (_storage.read_file(_join(manager_dir, "index.html")), None),
                "css": (_storage.read_file(_join(manager_dir, "style.css")), None),
                "js": (_storage.read_file(_join(manager_dir, "app.js")), None),
                "favicon": (_storage.read_file(_join(manager_dir, "favicon.svg")), None),
            }
        except Exception:
            return None
    assets = {}
    for key, item in raw.items():
        payload, encoding = item
        if not isinstance(payload, (bytes, bytearray)):
            payload = str(payload).encode()
        payload = bytes(payload)
        assets[key] = (payload, encoding, http.etag_bytes(payload))
    _MANAGER_ASSETS = assets
    return assets


def _radio_view():
    try:
        from . import radio

        cfg = radio.config()
        st = radio.status()
        return {
            "freq_khz": int(cfg.freq_khz.get()),
            "freq_mhz": int(cfg.freq_khz.get()) / 1000.0,
            "bw_hz": int(cfg.bw_hz.get()),
            "bw_khz": int(cfg.bw_hz.get()) / 1000.0,
            "sf": int(cfg.sf.get()),
            "cr": int(cfg.cr.get()),
            "tx_power": int(cfg.tx_power.get()),
            "preamble": int(cfg.preamble.get()),
            "preamble_effective": int(st.get("preamble", 0) or 0),
            "preamble_auto": bool(st.get("preamble_auto", True)),
            "tx_duty_cycle": float(cfg.tx_duty_cycle.get()),
            "cad_enabled": bool(cfg.cad_enabled.get()),
            "int_thresh": int(cfg.int_thresh.get()),
            "agc_reset_interval": int(cfg.agc_reset_interval.get()),
            "rx_power_saving": str(cfg.rx_power_saving.get()),
            "rx_power_saving_rx_us": int(st.get("rx_power_saving_rx_us", 0) or 0),
            "rx_power_saving_sleep_us": int(st.get("rx_power_saving_sleep_us", 0) or 0),
            "rx_power_saving_error": str(st.get("rx_power_saving_error", "") or ""),
            "rx_boosted_gain": bool(cfg.rx_boosted_gain.get()),
            "initialized": bool(st.get("initialized", False)),
            "apply_error": str(st.get("apply_error", "") or ""),
            "board": str(st.get("board", "") or ""),
        }
    except Exception as exc:
        return {
            "error": str(exc) or type(exc).__name__,
            "initialized": False,
            "apply_error": str(exc) or type(exc).__name__,
        }


class ManagerService:
    """Pure request dispatcher for the manager HTTP API."""

    def __init__(
        self,
        root="/",
        reset_fn=None,
        manager_port=MANAGER_PORT,
        config=None,
        ota=None,
    ):
        self.root = "/" if root in ("", "/", None) else root.rstrip("/")
        self.reset_fn = reset_fn or _default_reset
        self.manager_port = int(manager_port)
        self.pending_reboot = False
        self._config = config
        self._firmware_ota = ota
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self._activity_ms = 0

    # -- config ---------------------------------------------------------------

    def config(self):
        if self._config is None:
            self._config = ManagerConfig("manager")
        return self._config

    def initialized(self):
        return _auth.required()

    def _session_headers(self, token):
        if not token:
            return {}
        return {
            "Set-Cookie": http.set_cookie_header(
                _auth.cookie_name, token, max_age=_auth.session_ttl_s
            )
        }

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

    def _transfer_paths(self, src, dst, overwrite, action):
        src_v = self.virtual_path(src, allow_root=False)
        dst_v = self.virtual_path(dst, allow_root=False)
        src_a = self.actual(src_v)
        dst_a = self.actual(dst_v)
        if not _storage._exists(src_a):
            raise KeyError("path not found: %s" % src_v)
        if _storage._exists(dst_a) and not overwrite:
            raise ValueError("destination already exists: %s" % dst_v)
        if _apps._is_dir(src_a) and dst_v.startswith(src_v.rstrip("/") + "/"):
            raise ValueError("cannot %s a folder inside itself" % action)
        return src_v, dst_v, src_a, dst_a

    def rename(self, src, dst, overwrite=False):
        src_v, dst_v, src_a, dst_a = self._transfer_paths(
            src, dst, overwrite, "move"
        )
        if src_v == dst_v:
            return {"ok": True, "from": src_v, "to": dst_v}
        _storage.ensure_parent(dst_a)
        _apps._move_path(src_a, dst_a)
        return {"ok": True, "from": src_v, "to": dst_v}

    def copy(self, src, dst, overwrite=False):
        src_v, dst_v, src_a, dst_a = self._transfer_paths(
            src, dst, overwrite, "copy"
        )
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
        return {
            "ok": True,
            "apps": _apps.list_apps(self._apps_dir()),
            "enabled": _apps.enabled_app_ids(self._apps_dir()),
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
        )
        enabled = _apps.enabled_app_ids(self._apps_dir())
        return {
            "ok": True,
            "id": app_id,
            "manifest": manifest,
            "enabled": enabled,
            "reboot_required": bool(app_id in enabled),
        }

    def set_app_enabled(self, app_id, enabled):
        enabled_ids = _apps.set_app_enabled(app_id, bool(enabled), self._apps_dir())
        return {
            "ok": True,
            "id": app_id,
            "enabled": app_id in enabled_ids,
            "enabled_apps": enabled_ids,
            "reboot_required": True,
        }

    def enable_app(self, app_id):
        return self.set_app_enabled(app_id, True)

    def disable_app(self, app_id):
        return self.set_app_enabled(app_id, False)

    def uninstall_app(self, app_id, delete_configs=False):
        _apps.uninstall_app(
            app_id,
            self._apps_dir(),
            self._config_apps_dir(),
            delete_configs=bool(delete_configs),
        )
        return {"ok": True, "enabled": _apps.enabled_app_ids(self._apps_dir())}

    def rollback_app(self, app_id):
        manifest = _apps.rollback_app(app_id, self._apps_dir())
        enabled = _apps.enabled_app_ids(self._apps_dir())
        return {
            "ok": True,
            "id": app_id,
            "manifest": manifest,
            "enabled": enabled,
            "reboot_required": bool(app_id in enabled),
        }

    # -- firmware OTA ---------------------------------------------------------

    def firmware_ota(self):
        if self._firmware_ota is None:
            self._firmware_ota = _ota.FirmwareOta()
        return self._firmware_ota

    def firmware_status(self):
        return self.firmware_ota().status()

    def firmware_begin(self, header):
        return self.firmware_ota().begin(header)

    def firmware_write(self, offset, data):
        return self.firmware_ota().write_chunk(offset, data)

    def firmware_abort(self):
        return self.firmware_ota().abort()

    def firmware_rollback(self):
        return self.firmware_ota().rollback()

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
                "configured_mode": None,
                "fallback": False,
            }

    def info(self, authenticated=False):
        board = _board_info()
        try:
            used_kb, total_kb = _storage.statvfs_kb(self.actual("/"))
        except Exception:
            used_kb, total_kb = 0, 0
        mode = ""
        try:
            from . import net

            cfg = net.config()
            mode = net.normalize_mode(cfg.mode.get())
            sta_ssid = cfg.sta_ssid.get()
            sta_hostname = cfg.sta_hostname.get()
            ap_ssid = cfg.ap_ssid.get()
            sta_set = bool(cfg.sta_password.get())
            ap_set = bool(cfg.ap_password.get())
            wifi_pm = str(cfg.wifi_pm.get())
            wifi_tx_power = float(cfg.wifi_tx_power.get())
            net_error = ""
        except Exception as exc:
            sta_ssid = ""
            sta_hostname = ""
            ap_ssid = ""
            sta_set = False
            ap_set = False
            wifi_pm = "default"
            wifi_tx_power = 0.0
            net_error = str(exc)
        doc = {
            "ok": True,
            "initialized": self.initialized(),
            "auth_required": self.initialized(),
            "authenticated": bool(authenticated),
            "device": board,
            "storage": {"used_kb": used_kb, "total_kb": total_kb},
            "memory": _memory_info(),
            "network": {"status": self._network_status()},
            "manager_port": self.manager_port,
        }
        if authenticated:
            doc["network"].update({
                "mode": mode,
                "ap_ssid": ap_ssid,
                "sta_ssid": sta_ssid,
                "sta_hostname": sta_hostname,
                "sta_password_set": sta_set,
                "ap_password_set": ap_set,
                "wifi_pm": wifi_pm,
                "wifi_tx_power": wifi_tx_power,
                "error": net_error,
            })
            doc["enabled_apps"] = _apps.enabled_app_ids(self._apps_dir())
            doc["apps_root"] = "/apps"
            doc["radio"] = _radio_view()
            doc["power"] = self._power_view()
        return doc

    def _power_view(self):
        try:
            from . import power

            st = dict(power.status())
        except Exception as exc:
            return {
                "error": str(exc) or type(exc).__name__,
                "wifi_auto_stop": False,
                "network_required": [],
            }
        st["network_required"] = _apps.network_required_apps(self._apps_dir())
        try:
            from . import power

            st["presets"] = power.presets()
        except Exception:
            st["presets"] = []
        return st

    def save_power(self, data):
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        try:
            from . import power
        except Exception as exc:
            raise ValueError(str(exc) or "power support unavailable")
        updates = {}
        for key in ("wifi_auto_stop", "cpu_light_sleep", "ble_sleep"):
            if key in data:
                updates[key] = http.want_bool(data, key)
        for key, lo, hi in (
            ("cpu_max_mhz", 80, 240),
            ("cpu_min_mhz", 80, 240),
            ("idle_tick_ms", 1, 1000),
            ("ble_adv_ms", 20, 10240),
            ("ble_tx_dbm", -12, 9),
            ("ble_conn_ms", 0, 2000),
            ("ble_lat", 0, 9),
            ("ble_sync_ms", 0, 1000),
            ("ble_quiet_s", 1, 3600),
        ):
            value = http.want_int(data, key, min=lo, max=hi)
            if value is not None:
                updates[key] = value
        if not updates and data:
            raise ValueError("no recognized power settings")
        if not updates:
            return {"ok": True, "power": self._power_view()}
        try:
            power.save_config(updates, apply=True)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(str(exc) or "power support unavailable")
        return {"ok": True, "power": self._power_view()}

    def save_wifi(self, data):
        try:
            from . import net
        except Exception as exc:
            raise ValueError("WiFi support unavailable: %s" % (exc,))
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        cfg = net.config()
        updates = {}
        if "mode" in data:
            value = http.want_str(data, "mode", max_len=16, allow_empty=False)
            updates["mode"] = net.normalize_mode(value)
        if "sta_ssid" in data:
            value = http.want_str(data, "sta_ssid", max_len=64)
            updates["sta_ssid"] = value or ""
        if "sta_password" in data:
            value = http.want_str(data, "sta_password", max_len=64)
            if value != "***":
                updates["sta_password"] = value or ""
        if "sta_hostname" in data:
            updates["sta_hostname"] = http.want_str(
                data, "sta_hostname", max_len=63, allow_empty=False
            )
        if "ap_ssid" in data:
            updates["ap_ssid"] = http.want_str(
                data, "ap_ssid", max_len=31, allow_empty=False
            )
        if "ap_password" in data:
            value = http.want_str(data, "ap_password", max_len=64)
            if value != "***":
                if len(value) < 8:
                    raise ValueError("ap_password must be at least 8 characters")
                updates["ap_password"] = value
        if "wifi_pm" in data:
            updates["wifi_pm"] = http.want_str(
                data, "wifi_pm", max_len=16, allow_empty=False
            )
        txp = http.want_float(data, "wifi_tx_power", min=0.0, max=20.0)
        if txp is not None:
            updates["wifi_tx_power"] = txp
        final_mode = updates.get("mode", cfg.mode.get())
        try:
            final_mode = net.normalize_mode(final_mode)
        except ValueError:
            pass
        if final_mode == net.MODE_STA:
            final_sta = updates.get("sta_ssid", cfg.sta_ssid.get())
            if not final_sta:
                raise ValueError("sta_ssid is required for sta mode")
        if updates:
            try:
                net.update_config(updates)
            except (TypeError, ValueError, OSError) as exc:
                raise ValueError(str(exc) or "invalid network settings")
            try:
                net.apply_wifi_settings()
            except Exception:
                pass
        reboot_required = any(
            key not in ("wifi_pm", "wifi_tx_power") for key in updates
        )
        return {"ok": True, "reboot_required": reboot_required}

    def scan_wifi(self):
        try:
            from . import net

            networks = net.scan_wifi()
        except Exception as exc:
            raise ValueError("WiFi scan unavailable: %s" % (exc,))
        return {"ok": True, "networks": networks[:32]}

    def save_radio(self, data):
        try:
            from . import radio
        except Exception as exc:
            raise ValueError("radio support unavailable: %s" % (exc,))
        if not isinstance(data, dict):
            raise ValueError("request body must be a JSON object")
        updates = {}
        if "freq_mhz" in data:
            freq_mhz = http.want_float(data, "freq_mhz", min=150.0, max=2500.0)
            if freq_mhz is not None:
                updates["freq_khz"] = int(round(freq_mhz * 1000))
        elif "freq_khz" in data:
            freq_khz = http.want_int(data, "freq_khz", min=150000, max=2500000)
            if freq_khz is not None:
                updates["freq_khz"] = freq_khz
        if "bw_khz" in data:
            bw_khz = http.want_float(data, "bw_khz", min=7.0, max=500.0)
            if bw_khz is not None:
                updates["bw_hz"] = int(round(bw_khz * 1000))
        elif "bw_hz" in data:
            bw_hz = http.want_int(data, "bw_hz", min=7000, max=500000)
            if bw_hz is not None:
                updates["bw_hz"] = bw_hz
        for key, lo, hi in (
            ("sf", 5, 12),
            ("cr", 5, 8),
            ("tx_power", -9, 22),
            ("preamble", 0, 65535),
            ("int_thresh", 0, 255),
            ("agc_reset_interval", 0, 1020),
        ):
            value = http.want_int(data, key, min=lo, max=hi)
            if value is not None:
                updates[key] = value
        duty = http.want_float(data, "tx_duty_cycle", min=1.0, max=100.0)
        if duty is not None:
            updates["tx_duty_cycle"] = duty
        cad = http.want_bool(data, "cad_enabled")
        if cad is not None:
            updates["cad_enabled"] = cad
        rxps = http.want_str(data, "rx_power_saving", max_len=16, allow_empty=False)
        if rxps is not None:
            updates["rx_power_saving"] = rxps
        rx_boost = http.want_bool(data, "rx_boosted_gain")
        if rx_boost is not None:
            updates["rx_boosted_gain"] = rx_boost
        try:
            # Manager mode parks the radio in sleep; reinitialize it from the
            # active profile before applying live tuning changes.
            if getattr(radio, "_initialized", False) and getattr(radio, "_profile", None) is not None:
                radio.init(profile=radio._profile)
        except Exception:
            pass
        try:
            result = radio.update_config(updates, strict_save=True)
        except (TypeError, ValueError, OSError) as exc:
            raise ValueError(str(exc) or "invalid radio settings")
        try:
            if result.get("applied"):
                radio.sleep(True)
        except Exception:
            pass
        return {
            "ok": True,
            "applied": bool(result.get("applied")),
            "error": str(result.get("error", "") or ""),
            "radio": _radio_view(),
        }

    def change_password(self, data):
        current = http.want_str(data, "current", max_len=64, required=True)
        if not _auth.verify_password(current):
            raise ValueError("current password is incorrect")
        new = http.want_str(data, "new_password", max_len=64, required=True)
        if len(new) < _auth.min_password_len:
            raise ValueError(
                "new password must be at least %d characters" % _auth.min_password_len
            )
        try:
            _auth.set_password(new)
        except OSError as exc:
            raise ValueError("could not save password: %s" % (exc,))
        return {"ok": True, "token": _auth.issue_session()}

    # -- session / dispatch ----------------------------------------------------

    def _authed(self, headers):
        token = http.cookie(headers, _auth.cookie_name) or http._header(
            headers, "x-mcmpy-session"
        ) or ""
        return bool(token and _auth.verify_session(token))

    def _authorized(self, headers):
        if not self.initialized():
            return False
        return self._authed(headers)

    def session_status(self, headers=None):
        required = self.initialized()
        return {
            "ok": True,
            "auth_required": required,
            "authenticated": (not required) or self._authorized(headers),
            "open_access": not required,
            "manager_managed": True,
            "expires_in_s": _auth.session_ttl_s if required else 0,
        }

    def session_login(self, data):
        if not self.initialized():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(_clock.now_seconds())
        if now < self._auth_blocked_until:
            raise ValueError(
                "Too many attempts. Try again in %d seconds."
                % ((self._auth_blocked_until - now + 999) // 1000)
            )
        supplied = data.get("password") if isinstance(data, dict) else None
        if not _auth.verify_password(supplied):
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = int(_clock.now_seconds()) + 30
                raise ValueError("Too many attempts. Try again in 30 seconds.")
            raise ValueError("Incorrect password")
        self._auth_failures = 0
        self._auth_blocked_until = 0
        token = _auth.issue_session()
        return {"ok": True, "token": token, "expires_in_s": _auth.session_ttl_s}

    def session_logout(self):
        return {"ok": True}

    def _dispatch(self, method, path, body=b"", headers=None):
        method = (method or "GET").upper()
        path_only, query = http.split_path(path)
        # Public surface: static UI assets, setup state, first-run password setup.
        if method in ("GET", "HEAD") and path_only in _STATIC_ASSETS:
            key, ctype = _STATIC_ASSETS[path_only]
            assets = _load_assets()
            if assets:
                payload, encoding, etag = assets[key]
                if http.etag_matches(headers, etag):
                    return 304, ctype, b"", http.static_headers(etag)
                headers_out = http.static_headers(etag, encoding)
                return 200, ctype, b"" if method == "HEAD" else payload, headers_out
            if key == "index":
                return 200, ctype, b"" if method == "HEAD" else _MISSING_MANAGER_HTML
            return 404, "text/plain", b"manager UI missing"
        if method in ("GET", "HEAD") and path_only == "/api/info":
            authenticated = self.initialized() and self._authorized(headers)
            return http.json_response(200, self.info(authenticated=authenticated))
        if method in ("GET", "HEAD") and path_only == "/api/session":
            return http.json_response(200, self.session_status(headers))
        if method == "DELETE" and path_only == "/api/session":
            headers_out = {"Set-Cookie": http.clear_cookie_header(_auth.cookie_name)}
            return http.json_response(200, self.session_logout(), headers=headers_out)
        if method == "POST" and path_only == "/api/session":
            try:
                data = http.parse_json_body(body)
                result = self.session_login(data)
                headers_out = self._session_headers(result.get("token"))
                return http.json_response(200, result, headers=headers_out)
            except ValueError as exc:
                return http.json_response(
                    401, {"error": str(exc), "auth": "required"}
                )
        try:
            if method == "POST" and path_only == "/api/setup":
                if self.initialized():
                    raise ValueError("manager is already initialized; sign in to change the password")
                data = http.parse_json_body(body)
                password = http.want_str(data, "password", max_len=64, required=True)
                if len(password) < _auth.min_password_len:
                    raise ValueError(
                        "password must be at least %d characters" % _auth.min_password_len
                    )
                _auth.set_password(password)
                token = _auth.issue_session()
                return http.json_response(
                    200,
                    {"ok": True, "initialized": True, "token": token},
                    headers=self._session_headers(token),
                )
            if not self.initialized():
                return http.json_response(401, {"error": "setup required", "initialized": False})
            if not self._authorized(headers):
                return http.json_response(401, {"error": "unauthorized", "authenticated": False})
            if method in ("GET", "HEAD") and path_only == "/api/state":
                return http.json_response(200, self.info(authenticated=True))
            if method in ("GET", "HEAD") and path_only == "/api/apps":
                return http.json_response(200, self.list_apps())
            if method in ("GET", "HEAD") and path_only == "/api/files/list":
                path = query.get("path", "/")
                return http.json_response(200, {"ok": True, "path": self.virtual_path(path), "entries": self.list_dir(path)})
            if method in ("GET", "HEAD") and path_only == "/api/files/stat":
                path = query.get("path", "")
                vpath = self.virtual_path(path)
                return http.json_response(200, {"ok": True, "entry": self._entry_info(vpath)})
            if method in ("GET", "HEAD") and path_only == "/api/files/read":
                path = query.get("path", "")
                try:
                    offset = int(query.get("offset", "0") or 0)
                    length = int(query.get("length", str(MAX_CHUNK)) or MAX_CHUNK)
                except Exception:
                    raise ValueError("offset and length must be integers")
                data, size, off, eof = self.read_chunk(path, offset, length)
                return http.json_response(200, {
                    "ok": True,
                    "path": self.virtual_path(path, allow_root=False),
                    "offset": off,
                    "length": len(data),
                    "size": size,
                    "eof": eof,
                    "data_b64": _b64e(data),
                })
            if method in ("GET", "HEAD") and path_only == "/api/wifi/scan":
                return http.json_response(200, self.scan_wifi())
            if method in ("GET", "HEAD") and path_only == "/api/firmware":
                return http.json_response(200, self.firmware_status())
            if method != "POST":
                return http.json_response(404, {"error": "not found: " + path_only})
            data = http.parse_json_body(body)
            if path_only == "/api/firmware/begin":
                header = _b64d(data.get("header_b64", ""))
                return http.json_response(200, self.firmware_begin(header))
            if path_only == "/api/firmware/write":
                offset = http.want_int(data, "offset", default=0)
                chunk = _b64d(data.get("data_b64", ""))
                return http.json_response(200, self.firmware_write(offset, chunk))
            if path_only == "/api/firmware/abort":
                return http.json_response(200, self.firmware_abort())
            if path_only == "/api/firmware/rollback":
                return http.json_response(200, self.firmware_rollback())
            if path_only == "/api/apps/stage":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.stage_app(app_id, bool(data.get("restore_configs"))))
            if path_only == "/api/apps/install":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.install_app(app_id, bool(data.get("restore_configs"))))
            if path_only == "/api/apps/enable":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.enable_app(app_id))
            if path_only == "/api/apps/disable":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.disable_app(app_id))
            if path_only == "/api/apps/uninstall":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.uninstall_app(app_id, bool(data.get("delete_configs"))))
            if path_only == "/api/apps/rollback":
                app_id = _apps.validate_app_id(data.get("id"))
                return http.json_response(200, self.rollback_app(app_id))
            if path_only == "/api/files/mkdir":
                return http.json_response(200, self.mkdir(data.get("path")))
            if path_only == "/api/files/rename":
                overwrite = http.want_bool(data, "overwrite", default=False)
                return http.json_response(200, self.rename(data.get("from"), data.get("to"), overwrite))
            if path_only == "/api/files/copy":
                overwrite = http.want_bool(data, "overwrite", default=False)
                return http.json_response(200, self.copy(data.get("from"), data.get("to"), overwrite))
            if path_only == "/api/files/delete":
                paths = data.get("paths")
                if paths is None and "path" in data:
                    paths = [data.get("path")]
                return http.json_response(200, self.delete_paths(paths))
            if path_only == "/api/files/write":
                path = data.get("path")
                offset = http.want_int(data, "offset", default=0)
                total = http.want_int(data, "total_size", default=0)
                sha = data.get("sha256") or None
                chunk = _b64d(data.get("data_b64", ""))
                return http.json_response(200, self.write_chunk(path, offset, chunk, total, sha))
            if path_only == "/api/security":
                result = self.change_password(data)
                return http.json_response(
                    200, result, headers=self._session_headers(result.get("token"))
                )
            if path_only == "/api/wifi":
                return http.json_response(200, self.save_wifi(data))
            if path_only == "/api/power":
                return http.json_response(200, self.save_power(data))
            if path_only == "/api/radio":
                return http.json_response(200, self.save_radio(data))
            if path_only == "/api/reboot":
                self.pending_reboot = True
                return http.json_response(200, {"ok": True, "reboot": True})
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except OSError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def loop_tick_ms(self):
        """Return manager loop tick, staying fast briefly after a request."""
        from . import power

        tick = power.manager_tick_ms()
        if self._activity_ms and _elapsed(self._activity_ms, _mono_ms()) < 2000:
            return 10 if tick > 10 else tick
        return tick

    def dispatch(self, method, path, body=b"", headers=None):
        self._activity_ms = _mono_ms()
        result = self._dispatch(method, path, body, headers)
        token = http.cookie(headers or {}, _auth.cookie_name)
        fresh = _auth.refresh_session(token) if self.initialized() and token else None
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

    def reboot_now(self):
        if self.pending_reboot:
            self.pending_reboot = False
        return self.reset_fn()


# -- HTTP server -----------------------------------------------------------------


async def start_manager_http(service, host="0.0.0.0", port=None):
    if port is None:
        port = service.manager_port

    async def _after_close():
        if service.pending_reboot:
            try:
                await _sleep_ms(500)
            except Exception:
                pass
            service.reboot_now()

    return await http.start_server(
        service.dispatch,
        host,
        int(port),
        max_body=MAX_BODY,
        auth_realm="mcmpy manager",
        on_close=_after_close,
    )


async def run_manager(service=None):
    """Run manager mode until the device reboots (async)."""
    service = service or ManagerService()
    try:
        from . import power

        power.boot(manager=True)
        tickless = power.install_tickless()
    except Exception:
        tickless = False
    try:
        from . import net

        await net.start_saved()
    except Exception as exc:
        print("mcmpy manager: WiFi start failed (%s)" % (exc,))
    try:
        from . import radio

        if not radio._ensure_init():
            print("mcmpy manager: radio hardware unavailable")
        else:
            radio.sleep(True)
    except Exception as exc:
        print("mcmpy manager: radio init failed (%s)" % (exc,))
    try:
        await start_manager_http(service)
        print("mcmpy manager: HTTP UI on port %d" % service.manager_port)
    except Exception as exc:
        print("mcmpy manager: HTTP server failed (%s)" % (exc,))
    while True:
        try:
            from . import power

            power.update_idle_guards()
            wait_ms = max(5, service.loop_tick_ms())
        except Exception:
            wait_ms = 200
        if tickless:
            await _sleep_ms(wait_ms)
            continue
        try:
            woke = power.wait_ms(wait_ms)
        except Exception:
            woke = None
        if woke is None:
            await _sleep_ms(wait_ms)
        elif woke:
            await _sleep_ms(1)
        else:
            await _sleep_ms(0)


def run_manager_blocking(service=None):
    _run_until_complete(run_manager(service))
