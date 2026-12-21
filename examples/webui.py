# OpenHop-style WebUI for a repeater + companions on one mcmpy device.
#
# Serves a styled single-page web UI (no external assets) plus a small JSON
# API on WEBUI_PORT. From the browser you can:
#   * view device/radio/repeater/companion status
#   * configure the repeater (name, position, passwords, adverts, repeat...)
#   * change radio settings (applied to hardware immediately)
#   * add/remove companions and pick which companion is exposed over BLE
#   * set WiFi STA credentials and an optional WebUI password, and reboot
#
# Desired topology (repeater on/off, companion list, BLE pick, WiFi) is kept
# in /config/webui/state.json and applied on boot. Companion add/remove and
# BLE changes therefore save and require a reboot: the C kernel owns a fixed
# pool of node slots, so nodes are created fresh each boot instead of being
# created/destroyed live. Repeater and radio field changes apply immediately
# to the running nodes. The page makes this explicit with a reboot banner.
#
# Copy to /main.py (or deploy with
# tools/deploy.sh xiao_s3_wio --main examples/webui.py --port /dev/ttyACM0).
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


# -- state -------------------------------------------------------------------


def _state_path():
    from mcmpy import _config as config_mod

    root = config_mod._CONFIG_ROOT.rstrip("/")
    return root + "/webui/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "next_seq": 3,
        "repeater": {"enabled": True, "config_name": "repeater"},
        "companions": [
            {
                "id": "c1",
                "config_name": "companion1",
                "name": "Companion 1",
                "port": 5000,
                "admin": True,
                "read_only": False,
            },
            {
                "id": "c2",
                "config_name": "companion2",
                "name": "Companion 2",
                "port": None,
                "admin": True,
                "read_only": False,
            },
        ],
        "ble_id": "c1",
        "wifi": {"ssid": "", "password": ""},
        "webui_password": "",
    }


def _load_state(path):
    state = _default_state()
    try:
        if not storage._exists(path):
            return state
        doc = json.loads(storage.read_file(path).decode())
    except Exception:
        return state
    if not isinstance(doc, dict):
        return state
    for key in ("version", "next_seq", "ble_id", "webui_password"):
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
            companions.append(
                {
                    "id": str(entry.get("id")),
                    "config_name": str(entry.get("config_name") or entry.get("id")),
                    "name": str(entry.get("name") or entry.get("id")),
                    "port": entry.get("port"),
                    "admin": bool(entry.get("admin", True)),
                    "read_only": bool(entry.get("read_only", False)),
                }
            )
        if companions:
            state["companions"] = companions
    return state


def _save_state(path, state):
    storage.atomic_write(path, json.dumps(state).encode() + b"\n")


# -- field validation helpers --------------------------------------------------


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


# -- manager -------------------------------------------------------------------


class WebUIManager:
    """Owns desired state, live nodes, and the HTTP dispatch table."""

    def __init__(self, state, state_path, reset_fn=None, webui_port=WEBUI_PORT):
        self.state = state
        self.state_path = state_path
        self.reset_fn = reset_fn or _default_reset
        self.webui_port = int(webui_port)
        self.repeater = None
        self.nodes = {}
        self.pending_reboot = False

    # -- persistence / boot ------------------------------------------------

    def save(self):
        _save_state(self.state_path, self.state)

    def effective_wifi(self):
        wifi = self.state.get("wifi") or {}
        if wifi.get("ssid"):
            return wifi.get("ssid") or "", wifi.get("password") or ""
        return WIFI_SSID, WIFI_PASSWORD

    def webui_password(self):
        return self.state.get("webui_password") or WEBUI_PASSWORD or ""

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
            )
            want_name = entry.get("name") or ""
            if want_name and want_name != node.name():
                node.name(want_name)
            self.nodes[entry["id"]] = node
        return self

    def reboot_now(self):
        self.pending_reboot = False
        self.reset_fn()

    # -- snapshot ------------------------------------------------------------

    def _repeater_snapshot(self):
        node = self.repeater
        rpt_cfg = self.state.get("repeater") or {}
        if node is None:
            return {
                "enabled": False,
                "config_name": rpt_cfg.get("config_name") or "repeater",
                "name": "",
                "pubkey": "",
                "latitude": 0.0,
                "longitude": 0.0,
                "repeat": False,
                "owner_info": "",
                "guest_password": "",
                "read_only_password": "",
                "allow_read_only": False,
                "advert_loc_policy": 2,
                "advert_interval_s": 0,
                "flood_advert_interval_s": 0,
                "path_hash_mode": 0,
                "multi_acks": False,
                "stats": {},
                "channels": [],
                "regions": [],
            }
        lat, lon = node.position()
        stats = node.stats()
        return {
            "enabled": True,
            "config_name": rpt_cfg.get("config_name") or "repeater",
            "name": node.name(),
            "pubkey": bytes(node.pubkey).hex().upper(),
            "latitude": lat,
            "longitude": lon,
            "repeat": bool(node.repeat()),
            "owner_info": node.owner_info() or "",
            "guest_password": node.guest_password() or "",
            "read_only_password": node.read_only_password() or "",
            "allow_read_only": bool(node.allow_read_only()),
            "advert_loc_policy": int(node.advert_loc_policy()),
            "advert_interval_s": int(node.advert_interval()),
            "flood_advert_interval_s": int(node.flood_advert_interval()),
            "path_hash_mode": int(node.path_hash_mode()),
            "multi_acks": bool(node.multi_acks()),
            "stats": {
                "rx_total": stats.get("rx_total", 0),
                "rx_forwarded": stats.get("rx_forwarded", 0),
                "tx_total": stats.get("tx_total", 0),
            },
            "channels": [c.name for c in node.channels()],
            "regions": [r[0] for r in node.regions_list],
        }

    def _companion_snapshot(self):
        out = []
        ble_id = self.state.get("ble_id")
        for entry in self.state.get("companions", []):
            node = self.nodes.get(entry["id"])
            out.append(
                {
                    "id": entry["id"],
                    "config_name": entry.get("config_name"),
                    "name": node.name() if node is not None else entry.get("name"),
                    "pubkey": bytes(node.pubkey).hex().upper() if node is not None else "",
                    "port": entry.get("port"),
                    "admin": bool(entry.get("admin", True)),
                    "read_only": bool(entry.get("read_only", False)),
                    "ble": bool(ble_id and entry["id"] == ble_id),
                    "pending": node is None,
                    "status": node.status() if node is not None else "pending reboot",
                }
            )
        return out

    def snapshot(self):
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
        return {
            "device": {
                "board": st.get("board") or "",
                "machine": machine_name,
                "version": mesh.VERSION,
                "battery_mv": battery.voltage_mv(),
                "uptime_s": clock.uptime_seconds(),
                "now_iso": clock.iso(),
                "storage_used_kb": used_kb,
                "storage_total_kb": total_kb,
                "webui_port": self.webui_port,
                "webui_auth": bool(self.webui_password()),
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
            },
            "repeater": self._repeater_snapshot(),
            "companions": self._companion_snapshot(),
            "ble_id": self.state.get("ble_id"),
        }

    # -- mutations -------------------------------------------------------------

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
            node.set_position(lat if lat is not None else cur_lat,
                              lon if lon is not None else cur_lon)
        owner = _want_str(data, "owner_info", max_len=120)
        if owner is not None:
            node.owner_info(owner)
        guest = _want_str(data, "guest_password", max_len=15)
        if guest is not None:
            node.guest_password(guest)
        ro_pw = _want_str(data, "read_only_password", max_len=15)
        if ro_pw is not None:
            node.read_only_password(ro_pw)
        allow_ro = _want_bool(data, "allow_read_only")
        if allow_ro is not None:
            node.allow_read_only(allow_ro)
        repeat = _want_bool(data, "repeat")
        if repeat is not None:
            node.repeat(repeat)
        loc_policy = _want_int(data, "advert_loc_policy", lo=0, hi=2)
        if loc_policy is not None:
            node.advert_loc_policy(loc_policy)
        adv_s = _want_int(data, "advert_interval_s", lo=0)
        if adv_s is not None:
            node.advert_interval(adv_s)
        flood_s = _want_int(data, "flood_advert_interval_s", lo=0)
        if flood_s is not None:
            node.flood_advert_interval(flood_s)
        phm = _want_int(data, "path_hash_mode", lo=0, hi=2)
        if phm is not None:
            node.path_hash_mode(phm)
        multi = _want_bool(data, "multi_acks")
        if multi is not None:
            node.multi_acks(multi)
        admin_pw = data.get("admin_password")
        if admin_pw:
            if not isinstance(admin_pw, str):
                raise ValueError("admin_password must be a string")
            node.admin_password(admin_pw)
        return {"ok": True, "reboot_required": reboot_required}

    def apply_radio(self, data):
        cfg = radio.config()
        freq_mhz = _want_float(data, "freq_mhz", lo=150.0, hi=2500.0)
        freq_khz = _want_int(data, "freq_khz", lo=150000, hi=2500000)
        if freq_mhz is not None:
            freq_khz = int(round(freq_mhz * 1000))
        if freq_khz is not None:
            cfg.freq_khz.set(freq_khz)
        bw = _want_int(data, "bw_hz", lo=7000, hi=500000)
        if bw is not None:
            cfg.bw_hz.set(bw)
        sf = _want_int(data, "sf", lo=5, hi=12)
        if sf is not None:
            cfg.sf.set(sf)
        cr = _want_int(data, "cr", lo=5, hi=8)
        if cr is not None:
            cfg.cr.set(cr)
        tx = _want_int(data, "tx_power", lo=-9, hi=22)
        if tx is not None:
            cfg.tx_power.set(tx)
        preamble = _want_int(data, "preamble", lo=0, hi=65535)
        if preamble is not None:
            cfg.preamble.set(preamble)
        return {"ok": True, "reboot_required": False}

    def add_companion(self, data):
        companions = self.state.setdefault("companions", [])
        if len(companions) >= MAX_COMPANIONS:
            raise ValueError("at most %d companions per device" % MAX_COMPANIONS)
        name = _want_str(data, "name", max_len=31, allow_empty=False)
        if name is None:
            name = "Companion %d" % (len(companions) + 1)
        port = _check_port(
            _want_int(data, "port", default=0), companions,
            webui_port=self.webui_port,
        )
        seq = int(self.state.get("next_seq") or 1)
        while True:
            comp_id = "c%d" % seq
            config_name = "companion%d" % seq
            seq += 1
            if self._find_companion(comp_id) is None and all(
                c.get("config_name") != config_name for c in companions
            ):
                break
        self.state["next_seq"] = seq
        entry = {
            "id": comp_id,
            "config_name": config_name,
            "name": name,
            "port": port,
            "admin": bool(_want_bool(data, "admin", default=True)),
            "read_only": bool(_want_bool(data, "read_only", default=False)),
        }
        companions.append(entry)
        self.save()
        return {"ok": True, "reboot_required": True, "companion": entry}

    def edit_companion(self, comp_id, data):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        reboot_required = False
        name = _want_str(data, "name", max_len=31, allow_empty=False)
        if name is not None and name != entry.get("name"):
            entry["name"] = name
            node = self.nodes.get(comp_id)
            if node is not None:
                node.name(name)  # display name applies live; rest waits for reboot
        if "port" in data:
            port = _check_port(
                _want_int(data, "port", default=0),
                self.state.get("companions", []),
                exclude_id=comp_id,
                webui_port=self.webui_port,
            )
            if port != entry.get("port"):
                entry["port"] = port
                reboot_required = True
        for key in ("admin", "read_only"):
            value = _want_bool(data, key)
            if value is not None and bool(value) != bool(entry.get(key)):
                entry[key] = bool(value)
                reboot_required = True
        self.save()
        return {"ok": True, "reboot_required": reboot_required, "companion": entry}

    def remove_companion(self, comp_id):
        entry = self._find_companion(comp_id)
        if entry is None:
            raise KeyError("unknown companion %r" % (comp_id,))
        self.state["companions"] = [
            c for c in self.state.get("companions", []) if c.get("id") != comp_id
        ]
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
        return {
            "ok": True,
            "ble_id": comp_id,
            "reboot_required": bool(changed),
        }

    def set_wifi(self, data):
        ssid = _want_str(data, "ssid", default="", max_len=32) or ""
        password = _want_str(data, "password", default="", max_len=64) or ""
        if "password_set" in data and password == "":
            wifi = self.state.setdefault("wifi", {"ssid": "", "password": ""})
            wifi["ssid"] = ssid
            self.save()
            return {"ok": True, "reboot_required": True}
        self.state["wifi"] = {"ssid": ssid, "password": password}
        self.save()
        return {"ok": True, "reboot_required": True}

    def set_security(self, data):
        password = _want_str(data, "webui_password", default=None, max_len=64)
        if password is None:
            return {"ok": True, "reboot_required": False}
        if password and len(password) < 8:
            raise ValueError("webui_password must be at least 8 characters (or blank to clear)")
        self.state["webui_password"] = password
        self.save()
        return {"ok": True, "reboot_required": False}

    def send_advert(self, data):
        target = data.get("target") or "repeater"
        if target == "repeater":
            node = self.repeater
            if node is None:
                raise ValueError("repeater is disabled")
        else:
            node = self.nodes.get(target)
            if node is None:
                if self._find_companion(target) is None:
                    raise ValueError("unknown companion %r" % (target,))
                raise ValueError("companion %r is pending reboot" % (target,))
        node.send_advert()
        return {"ok": True, "target": target}

    # -- HTTP dispatch -------------------------------------------------------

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
        path = (path or "/").split("?", 1)[0]
        if not self._authorized(headers):
            return (
                401,
                "application/json",
                b'{"error":"unauthorized","auth":"required"}',
            )
        data = {}
        try:
            if method == "GET" and path == "/":
                return 200, "text/html", PAGE.encode()
            if method == "GET" and path == "/api/state":
                return _json_response(200, self.snapshot())
            if method == "POST" and path.startswith("/api/"):
                data = _parse_body(body)
                if path == "/api/repeater":
                    return _json_response(200, self.apply_repeater(data))
                if path == "/api/radio":
                    return _json_response(200, self.apply_radio(data))
                if path == "/api/companions":
                    return _json_response(200, self.add_companion(data))
                if path == "/api/ble":
                    return _json_response(200, self.set_ble(data))
                if path == "/api/wifi":
                    return _json_response(200, self.set_wifi(data))
                if path == "/api/security":
                    return _json_response(200, self.set_security(data))
                if path == "/api/advert":
                    return _json_response(200, self.send_advert(data))
                if path == "/api/reboot":
                    self.pending_reboot = True
                    return _json_response(200, {"ok": True, "reboot": True})
                parts = path.strip("/").split("/")
                # /api/companions/<id>[/delete]
                if len(parts) >= 3 and parts[0] == "api" and parts[1] == "companions":
                    comp_id = parts[2]
                    if len(parts) == 4 and parts[3] == "delete":
                        return _json_response(200, self.remove_companion(comp_id))
                    if len(parts) == 3:
                        return _json_response(200, self.edit_companion(comp_id, data))
                return _json_response(404, {"error": "not found: " + path})
            if method == "DELETE" and path.startswith("/api/companions/"):
                comp_id = path.rstrip("/").split("/")[-1]
                return _json_response(200, self.remove_companion(comp_id))
            return _json_response(404, {"error": "not found: " + path})
        except KeyError as exc:
            return _json_response(404, {"error": str(exc).strip("'") or "not found"})
        except ValueError as exc:
            return _json_response(400, {"error": str(exc)})
        except Exception as exc:  # keep the device loop alive on a bad request
            return _json_response(500, {"error": "internal error: %s" % (exc,)})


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


def make_webui(state_path=None, reset_fn=None, webui_port=WEBUI_PORT):
    """Load desired state and build live nodes from it."""
    path = state_path or _state_path()
    manager = WebUIManager(_load_state(path), path, reset_fn, webui_port)
    manager.build_nodes()
    return manager


# -- HTTP server ---------------------------------------------------------------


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
        body = b""
        if content_length > 0:
            body = await _read_exact(reader, min(content_length, 16384))
        status, ctype, payload = manager.dispatch(method, path, body, headers)
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized",
                  404: "Not Found", 500: "Internal Server Error"}.get(status, "OK")
        writer.write((
            "HTTP/1.1 %d %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
            "Connection: close\r\n"
            % (status, reason, ctype, len(payload))
        ).encode())
        if status == 401:
            writer.write(b'WWW-Authenticate: Basic realm="mcmpy WebUI"\r\n')
        writer.write(b"\r\n")
        writer.write(payload)
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass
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


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>mcmpy WebUI: MeshCore repeater setup</title>
<style>
:root{--bg:#0a0e13;--panel:#121a23;--panel2:#16202b;--line:#243242;--text:#e9eff5;--muted:#8fa3b5;--accent:#ffb020;--accent-dk:#3a2a08;--teal:#2dd4bf;--red:#f87171;--green:#34d399}
*{box-sizing:border-box}html{scrollbar-color:#2b3b4d #0a0e13}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:radial-gradient(900px 420px at 85% -80px,#1b2a3d 0%,transparent 60%),radial-gradient(700px 380px at -10% 10%,#17261c 0%,transparent 55%),var(--bg);color:var(--text);min-height:100vh}
.topbar{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;padding:20px 24px 14px;border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:14px}
.brand .dot{width:16px;height:16px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 5px rgba(255,176,32,.16),0 0 18px rgba(255,176,32,.55);animation:pulse 2.6s infinite}
@keyframes pulse{0%,100%{transform:scale(1)}50%{transform:scale(1.12)}}
.brand h1{margin:0;font-size:22px;letter-spacing:.2px}.brand h1 span{color:var(--accent)}
.brand p{margin:2px 0 0;color:var(--muted);font-size:13px}
.pills{display:flex;gap:8px;flex-wrap:wrap}
.pill{font-size:12.5px;color:var(--muted);border:1px solid var(--line);background:rgba(18,26,35,.8);padding:6px 11px;border-radius:999px}
.pill b{color:var(--text);font-weight:600}
.tabs{display:flex;gap:4px;padding:12px 24px 0;flex-wrap:wrap}
.tab{background:none;border:1px solid transparent;color:var(--muted);font-size:14px;font-weight:600;padding:9px 15px;border-radius:10px 10px 0 0;cursor:pointer}
.tab:hover{color:var(--text)}
.tab.active{color:var(--accent);border-color:var(--line);border-bottom-color:var(--panel);background:var(--panel)}
main{padding:0 24px 40px;max-width:1180px;margin:0 auto}
.pane{display:none}.pane.active{display:block}
.card{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:16px;padding:20px;margin-top:18px;box-shadow:0 10px 30px rgba(0,0,0,.28)}
.card h2{margin:0 0 4px;font-size:16px}.card .sub{color:var(--muted);font-size:13px;margin:0 0 14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(245px,1fr));gap:16px}
.stat .label{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.stat .value{font-size:21px;font-weight:700;margin:6px 0 3px;word-break:break-all}
.stat .detail{font-size:12.5px;color:var(--muted);word-break:break-all}
.bar{height:8px;border-radius:99px;background:#0b1119;border:1px solid var(--line);overflow:hidden;margin-top:9px}
.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--teal),var(--accent));border-radius:99px}
form .cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:13px}
label.f{display:block;font-size:11.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--muted);margin-bottom:6px;font-weight:700}
input,select{width:100%;background:#0c131c;border:1px solid var(--line);color:var(--text);border-radius:10px;padding:10px 12px;font-size:14px;outline:none}
input:focus,select:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(255,176,32,.18)}
input[type=checkbox]{width:18px;height:18px;accent-color:var(--accent);vertical-align:-4px;margin-right:8px}
.check{display:flex;align-items:center;font-size:14px;color:var(--text);text-transform:none;letter-spacing:0;padding-top:26px}
.hint{font-size:12px;color:var(--muted);margin-top:6px}
.btn{border:1px solid var(--line);background:#1a2634;color:var(--text);font-weight:600;font-size:13.5px;padding:9px 16px;border-radius:10px;cursor:pointer}
.btn:hover{border-color:#3a5068}.btn.primary{background:var(--accent);border-color:var(--accent);color:#231603}
.btn.primary:hover{background:#ffc14d}.btn.danger{background:transparent;border-color:#5b2b2b;color:var(--red)}
.btn.danger:hover{background:rgba(248,113,113,.1)}.btn.small{padding:6px 11px;font-size:12.5px}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th{text-align:left;color:var(--muted);font-size:11px;letter-spacing:.1em;text-transform:uppercase;padding:9px 10px;border-bottom:1px solid var(--line)}
td{padding:11px 10px;border-bottom:1px solid rgba(36,50,66,.55);vertical-align:middle}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12.5px}
.badge{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.04em;padding:3px 9px;border-radius:999px;border:1px solid var(--line);color:var(--muted)}
.badge.ble{background:var(--accent-dk);border-color:#8a6420;color:var(--accent)}
.badge.tcp{background:rgba(45,212,191,.1);border-color:#1f5c53;color:var(--teal)}
.badge.pend{background:rgba(248,113,113,.1);border-color:#5b2b2b;color:var(--red)}
.rowbtns{display:flex;gap:7px;flex-wrap:wrap}
.kv{display:grid;grid-template-columns:210px 1fr;gap:7px 16px;font-size:13.5px}
.kv dt{color:var(--muted)}.kv dd{margin:0;word-break:break-all}
.reboot{margin:14px 24px 0;border:1px solid #8a6420;background:linear-gradient(90deg,rgba(255,176,32,.16),rgba(255,176,32,.05));border-radius:12px;padding:12px 16px;font-size:13.5px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.hidden{display:none!important}
#toast{position:fixed;left:50%;bottom:22px;transform:translate(-50%,16px);background:#1c2a3a;border:1px solid var(--line);color:var(--text);padding:11px 18px;border-radius:12px;font-size:13.5px;opacity:0;pointer-events:none;transition:.25s;max-width:88vw;text-align:center;box-shadow:0 14px 34px rgba(0,0,0,.4)}
#toast.show{opacity:1;transform:translate(-50%,0)}
#toast.err{border-color:#7a3434;color:#fecaca}
.foot{color:var(--muted);font-size:12px;text-align:center;padding:8px 16px 26px}
@media(max-width:640px){main{padding:0 14px 32px}.topbar,.tabs{padding-left:14px;padding-right:14px}.reboot{margin:12px 14px 0}.kv{grid-template-columns:1fr}}
</style></head>
<body>
<header class="topbar">
<div class="brand"><span class="dot"></span><div><h1>mcmpy <span>WebUI</span></h1><p>MeshCore repeater and companion setup</p></div></div>
<div class="pills"><span class="pill" id="pillIp">WiFi <b>...</b></span><span class="pill" id="pillBatt">Battery <b>...</b></span><span class="pill" id="pillUp">Uptime <b>...</b></span><span class="pill" id="pillAuth">Auth <b>...</b></span></div>
</header>
<div id="rebootBar" class="reboot hidden"><span><b>Saved.</b> Companion, BLE, or WiFi changes apply on reboot.</span><button class="btn primary" id="rebootBtn">Reboot device now</button><button class="btn" id="rebootLater">Later</button></div>
<nav class="tabs">
<button class="tab active" data-tab="overview">Overview</button><button class="tab" data-tab="repeater">Repeater</button><button class="tab" data-tab="radio">Radio</button><button class="tab" data-tab="companions">Companions</button><button class="tab" data-tab="network">Network</button>
</nav>
<main>
<section class="pane active" data-pane="overview">
<div class="grid" style="margin-top:18px">
<div class="card stat" style="margin-top:0"><div class="label">Repeater</div><div class="value" id="ovRptName">...</div><div class="detail mono" id="ovRptKey"></div><div class="detail" id="ovRptStats"></div></div>
<div class="card stat" style="margin-top:0"><div class="label">Radio</div><div class="value" id="ovRadio">...</div><div class="detail" id="ovRadio2"></div></div>
<div class="card stat" style="margin-top:0"><div class="label">Companions / BLE</div><div class="value" id="ovComp">...</div><div class="detail" id="ovBle"></div></div>
<div class="card stat" style="margin-top:0"><div class="label">Storage</div><div class="value" id="ovStore">...</div><div class="bar"><i id="ovStoreBar" style="width:0%"></i></div><div class="detail" id="ovStore2"></div></div>
</div>
<div class="card"><h2>Device</h2><p class="sub">Live status from the device. Repeater and radio changes apply immediately; companion topology changes need a reboot.</p><dl class="kv" id="devKv"></dl>
<div class="actions"><button class="btn" id="advRptBtn">Send repeater advert</button><button class="btn danger" id="rebootBtn2">Reboot device</button></div></div>
</section>
<section class="pane" data-pane="repeater">
<div class="card"><h2>Repeater identity</h2><p class="sub" id="rptInfo">Loading...</p>
<form id="rptForm"><div class="cols">
<div><label class="f" for="r_name">Node name</label><input id="r_name" maxlength="31"></div>
<div><label class="f" for="r_lat">Latitude</label><input id="r_lat" type="number" step="0.000001" min="-90" max="90"></div>
<div><label class="f" for="r_lon">Longitude</label><input id="r_lon" type="number" step="0.000001" min="-180" max="180"></div>
<div><label class="f" for="r_owner">Owner info</label><input id="r_owner" maxlength="120"></div>
<div><label class="f" for="r_guest">Guest password</label><input id="r_guest" maxlength="15"></div>
<div><label class="f" for="r_ropw">Read-only password</label><input id="r_ropw" maxlength="15"></div>
<div><label class="f" for="r_locpol">Advert location policy</label><select id="r_locpol"><option value="0">0: share none</option><option value="1">1: share</option><option value="2">2: share per prefs</option></select></div>
<div><label class="f" for="r_advint">Zero-hop advert (sec, 0=off)</label><input id="r_advint" type="number" min="0" step="1"></div>
<div><label class="f" for="r_floodint">Flood advert (sec, 0=off)</label><input id="r_floodint" type="number" min="0" step="1"></div>
<div><label class="f" for="r_phm">Path hash mode</label><select id="r_phm"><option value="0">0</option><option value="1">1</option><option value="2">2</option></select></div>
<div><label class="f" for="r_adminpw">New admin password</label><input id="r_adminpw" type="password" placeholder="blank = keep current" autocomplete="new-password"></div>
<div><label class="f check"><input type="checkbox" id="r_repeat">Repeat / forward packets</label></div>
<div><label class="f check"><input type="checkbox" id="r_allowro">Allow read-only logins</label></div>
<div><label class="f check"><input type="checkbox" id="r_multi">Multi-ACK direct messages</label></div>
<div><label class="f check"><input type="checkbox" id="r_enabled">Repeater enabled (reboot to apply)</label></div>
</div><div class="actions"><button class="btn primary" type="submit">Save repeater settings</button></div></form></div>
</section>
<section class="pane" data-pane="radio">
<div class="card"><h2>Radio settings</h2><p class="sub">Device-wide LoRa settings. Saved values apply to the hardware immediately. Defaults follow MeshCore: 869.618 MHz, BW 62.5 kHz, SF8, CR5, 22 dBm.</p>
<form id="radioForm"><div class="cols">
<div><label class="f" for="rad_freq">Frequency (MHz)</label><input id="rad_freq" type="number" step="0.001" min="150" max="2500"></div>
<div><label class="f" for="rad_bw">Bandwidth (Hz)</label><input id="rad_bw" type="number" step="100" min="7000" max="500000"><div class="hint">62,500 = 62.5 kHz preset; 125,000 and 250,000 are common.</div></div>
<div><label class="f" for="rad_sf">Spreading factor</label><select id="rad_sf"><option>5</option><option>6</option><option>7</option><option>8</option><option>9</option><option>10</option><option>11</option><option>12</option></select></div>
<div><label class="f" for="rad_cr">Coding rate (4/x)</label><select id="rad_cr"><option>5</option><option>6</option><option>7</option><option>8</option></select></div>
<div><label class="f" for="rad_tx">TX power (dBm)</label><input id="rad_tx" type="number" min="-9" max="22" step="1"></div>
<div><label class="f" for="rad_pre">Preamble symbols (0 = auto)</label><input id="rad_pre" type="number" min="0" max="65535" step="1"><div class="hint" id="radPreHint"></div></div>
</div><div class="actions"><button class="btn primary" type="submit">Save radio settings</button></div></form></div>
</section>
<section class="pane" data-pane="companions">
<div class="card"><h2>Companions</h2><p class="sub">Logical nodes sharing the one radio. TCP companions serve the MeshCore companion protocol on their port; headless companions have no endpoint. Add, remove, and BLE changes are saved and applied on reboot.</p>
<div style="overflow-x:auto"><table><thead><tr><th>Name</th><th>Public key</th><th>Endpoint</th><th>BLE</th><th>Admin</th><th>Actions</th></tr></thead><tbody id="compBody"></tbody></table></div></div>
<div class="card"><h2>BLE companion</h2><p class="sub">Exactly one companion can be exposed over BLE (or none). The BLE name is MeshCore-&lt;node name&gt;. Picking a different companion saves the choice; reboot to apply.</p>
<div class="cols" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:13px"><div><label class="f" for="bleSel">Companion exposed via BLE</label><select id="bleSel"></select></div></div>
<div class="actions"><button class="btn primary" id="bleSave">Save BLE selection</button></div></div>
<div class="card"><h2>Add companion</h2><p class="sub">A new identity and config are created on first boot. Use port 0 for a headless bot or sensor.</p>
<form id="addForm"><div class="cols">
<div><label class="f" for="c_name">Name</label><input id="c_name" maxlength="31" placeholder="My companion" required></div>
<div><label class="f" for="c_port">TCP port (0 = headless)</label><input id="c_port" type="number" min="0" max="65535" value="5000"></div>
<div><label class="f check"><input type="checkbox" id="c_admin" checked>Admin session</label></div>
</div><div class="actions"><button class="btn primary" type="submit">Add companion (then reboot)</button></div></form></div>
</section>
<section class="pane" data-pane="network">
<div class="card"><h2>WiFi (station)</h2><p class="sub">Saved to /config/webui/state.json and applied on reboot. Leave the password blank only for open networks. The device IP after reboot is shown in the header pills.</p>
<form id="wifiForm"><div class="cols">
<div><label class="f" for="w_ssid">SSID</label><input id="w_ssid" maxlength="32"></div>
<div><label class="f" for="w_pwd">Password</label><input id="w_pwd" type="password" autocomplete="new-password" placeholder="new WiFi password"></div>
</div><div class="actions"><button class="btn primary" type="submit">Save WiFi (then reboot)</button></div></form></div>
<div class="card"><h2>WebUI security</h2><p class="sub">Optional HTTP Basic password for this page (user name is ignored, use admin). Blank keeps the current value unless you clear it below. With no password set, anyone on the LAN can change settings: use only on a trusted network.</p>
<div class="cols" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:13px"><div><label class="f" for="s_pwd">New WebUI password (8+ chars)</label><input id="s_pwd" type="password" autocomplete="new-password"></div></div>
<div class="actions"><button class="btn" id="secSave">Set WebUI password</button><button class="btn danger" id="secClear">Clear password (open access)</button></div></div>
<div class="card"><h2>Device power</h2><p class="sub">Rebooting applies saved companion, BLE, and WiFi changes. Node identities and configs persist in /config.</p>
<div class="actions"><button class="btn danger" id="rebootBtn3">Reboot device now</button></div></div>
</section>
</main>
<div class="foot">mcmpy WebUI: changes are saved on the device. Companion and BLE topology applies after reboot.</div>
<div id="toast" role="status"></div>
<script>
(function(){
var S=null, needReboot=false, pollTimer=null;
function $(id){return document.getElementById(id)}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function toast(msg,err){var t=$("toast");t.textContent=msg;t.className="show"+(err?" err":"");clearTimeout(t._h);t._h=setTimeout(function(){t.className=""},3800)}
function api(path,body,method){
 return fetch(path,{method:method||"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body||{})})
 .then(function(r){return r.json().catch(function(){return {}}).then(function(d){if(!r.ok)throw new Error(d.error||("HTTP "+r.status));return d})});
}
function num(id,fallback){var v=parseFloat($(id).value);return isNaN(v)?fallback:v}
function int(id,fallback){var v=parseInt($(id).value,10);return isNaN(v)?fallback:v}
function maybeReboot(resp){if(resp&&resp.reboot_required){needReboot=true;$("rebootBar").classList.remove("hidden")}}
function fmtUp(s){s=Number(s||0);var h=Math.floor(s/3600),m=Math.floor((s%3600)/60);return h+"h "+m+"m"}
function ipOf(w){if(!w)return "...";if(w.sta&&w.sta.ip)return w.sta.ip;if(w.ap&&w.ap.ip)return w.ap.ip;return w.mode||"off"}
function render(){
 if(!S)return;
 $("pillIp").innerHTML="WiFi <b>"+esc(ipOf(S.wifi))+"</b> ("+esc(S.wifi.mode||"off")+")";
 $("pillBatt").innerHTML="Battery <b>"+(S.device.battery_mv==null?"n/a":S.device.battery_mv+" mV")+"</b>";
 $("pillUp").innerHTML="Uptime <b>"+fmtUp(S.device.uptime_s)+"</b>";
 $("pillAuth").innerHTML="Auth <b>"+(S.device.webui_auth?"on":"open")+"</b>";
 var r=S.repeater;
 $("ovRptName").textContent=r.enabled?r.name:"Disabled";
 $("ovRptKey").textContent=r.pubkey?r.pubkey.slice(0,16)+"...":"";
 $("ovRptStats").textContent=r.enabled?("RX "+r.stats.rx_total+" forwarded "+r.stats.rx_forwarded+" TX "+r.stats.tx_total):"Enable in the Repeater tab, then reboot";
 var rad=S.radio;
 $("ovRadio").textContent=(rad.freq_mhz).toFixed(3)+" MHz SF"+rad.sf;
 $("ovRadio2").textContent="BW "+rad.bw_hz+" Hz CR 4/"+rad.cr+" TX "+rad.tx_power+" dBm preamble "+rad.preamble+(rad.preamble_auto?" (auto)":"");
 var bleName="none selected";S.companions.forEach(function(c){if(c.ble)bleName=c.name});
 $("ovComp").textContent=S.companions.length+" companion"+(S.companions.length===1?"":"s");
 $("ovBle").textContent="BLE: "+bleName;
 var used=S.device.storage_used_kb,total=S.device.storage_total_kb;
 $("ovStore").textContent=total?Math.round(100*used/total)+"% used":"n/a";
 $("ovStoreBar").style.width=(total?Math.min(100,100*used/total):0)+"%";
 $("ovStore2").textContent=used+" / "+total+" KB";
 $("devKv").innerHTML="<dt>Board</dt><dd>"+esc(S.device.board||S.device.machine||"unknown")+"</dd><dt>Machine</dt><dd>"+esc(S.device.machine||"unknown")+"</dd><dt>Version</dt><dd>mcmpy "+esc(S.device.version)+"</dd><dt>Clock (UTC)</dt><dd>"+esc(S.device.now_iso)+"</dd><dt>WiFi IP</dt><dd class=mono>"+esc(ipOf(S.wifi))+":"+esc(S.device.webui_port)+"</dd><dt>Configured SSID</dt><dd>"+esc(S.wifi_configured_ssid||"(fallback AP)")+"</dd>";
 var ae=document.activeElement,typing=ae&&/INPUT|SELECT|TEXTAREA/.test(ae.tagName);
 if(!typing){
  $("r_name").value=r.name||"";$("r_lat").value=r.latitude;$("r_lon").value=r.longitude;$("r_owner").value=r.owner_info||"";
  $("r_guest").value=r.guest_password||"";$("r_ropw").value=r.read_only_password||"";
  $("r_locpol").value=String(r.advert_loc_policy);$("r_advint").value=r.advert_interval_s;$("r_floodint").value=r.flood_advert_interval_s;
  $("r_phm").value=String(r.path_hash_mode);$("r_repeat").checked=!!r.repeat;$("r_allowro").checked=!!r.allow_read_only;
  $("r_multi").checked=!!r.multi_acks;$("r_enabled").checked=!!r.enabled;
  $("rptInfo").textContent=r.enabled?("Config "+r.config_name+" | pubkey "+r.pubkey+" | channels "+(r.channels.join(", ")||"none")+" | regions "+(r.regions.join(", ")||"none")):"Repeater disabled. Tick enabled and save, then reboot. Existing repeater config is kept.";
  $("rad_freq").value=rad.freq_mhz;$("rad_bw").value=rad.bw_hz;$("rad_sf").value=String(rad.sf);$("rad_cr").value=String(rad.cr);
  $("rad_tx").value=rad.tx_power;$("rad_pre").value=rad.preamble_auto?0:rad.preamble;
  $("radPreHint").textContent=rad.preamble_auto?("Auto preamble now resolves to "+rad.preamble+" symbols."):"";
  $("w_ssid").value=S.wifi_configured_ssid||"";
 }
 var tb=$("compBody");tb.innerHTML="";
 S.companions.forEach(function(c){
  var tr=document.createElement("tr");
  var ep=c.port?("<span class=badge tcp>TCP "+c.port+"</span>"):"<span class=badge>headless</span>";
  if(c.pending)ep+=" <span class=badge pend>pending reboot</span>";
  var ble=c.ble?"<span class=badge ble>BLE</span>":"-";
  tr.innerHTML="<td><b>"+esc(c.name)+"</b><div class=hint>"+esc(c.config_name)+"</div></td>"+
   "<td class=mono>"+esc(c.pubkey?c.pubkey.slice(0,12)+"...":"pending")+"</td><td>"+ep+"</td><td>"+ble+"</td><td>"+(c.admin?"yes":"no")+"</td>"+
   "<td><div class=rowbtns><button class='btn small' data-adv="+esc(c.id)+">Advert</button><button class='btn small danger' data-del="+esc(c.id)+">Remove</button></div></td>";
  tb.appendChild(tr);
 });
 tb.querySelectorAll("[data-adv]").forEach(function(b){b.onclick=function(){api("/api/advert",{target:b.getAttribute("data-adv")}).then(function(){toast("Advert sent")}).catch(function(e){toast(e.message,true)})}});
 tb.querySelectorAll("[data-del]").forEach(function(b){b.onclick=function(){var id=b.getAttribute("data-del");if(!confirm("Remove companion "+id+"? Its saved config is kept on the device."))return;api("/api/companions/"+id+"/delete",{}).then(function(d){maybeReboot(d);toast("Removed. Reboot required.");load()}).catch(function(e){toast(e.message,true)})}});
 var sel=$("bleSel"),cur=sel.value||S.ble_id||"";
 sel.innerHTML="<option value=''>None (no BLE companion)</option>";
 S.companions.forEach(function(c){var o=document.createElement("option");o.value=c.id;o.textContent=c.name+" ("+c.id+")";sel.appendChild(o)});
 sel.value=S.ble_id||"";
}
function load(){
 return fetch("/api/state").then(function(r){if(!r.ok)throw new Error("state HTTP "+r.status);return r.json()}).then(function(d){S=d;render()}).catch(function(e){toast("Could not load state: "+e.message,true)});
}
function pollBack(){
 toast("Rebooting. Waiting for the device to return...");
 var tries=0;
 clearInterval(pollTimer);
 pollTimer=setInterval(function(){
  tries++;
  fetch("/api/state").then(function(r){if(!r.ok)throw new Error("x");return r.json()}).then(function(d){
   clearInterval(pollTimer);needReboot=false;$("rebootBar").classList.add("hidden");S=d;render();toast("Device is back online");
  }).catch(function(){if(tries>45){clearInterval(pollTimer);toast("Still offline. Check the device IP (it may have changed) and reload this page.",true)}});
 },2000);
}
function doReboot(){api("/api/reboot",{}).then(function(){pollBack()}).catch(function(e){toast(e.message,true)})}
document.querySelectorAll(".tab").forEach(function(t){t.onclick=function(){
 document.querySelectorAll(".tab").forEach(function(x){x.classList.remove("active")});t.classList.add("active");
 document.querySelectorAll(".pane").forEach(function(p){p.classList.toggle("active",p.getAttribute("data-pane")===t.getAttribute("data-tab"))});
}});
$("rptForm").addEventListener("submit",function(e){e.preventDefault();
 var body={enabled:$("r_enabled").checked,name:$("r_name").value,latitude:num("r_lat",0),longitude:num("r_lon",0),owner_info:$("r_owner").value,guest_password:$("r_guest").value,read_only_password:$("r_ropw").value,advert_loc_policy:int("r_locpol",2),advert_interval_s:int("r_advint",120),flood_advert_interval_s:int("r_floodint",0),path_hash_mode:int("r_phm",0),repeat:$("r_repeat").checked,allow_read_only:$("r_allowro").checked,multi_acks:$("r_multi").checked};
 var pw=$("r_adminpw").value;if(pw)body.admin_password=pw;
 api("/api/repeater",body).then(function(d){maybeReboot(d);$("r_adminpw").value="";toast(d.reboot_required?"Saved. Reboot required.":"Repeater settings saved");load()}).catch(function(err){toast(err.message,true)});
});
$("radioForm").addEventListener("submit",function(e){e.preventDefault();
 api("/api/radio",{freq_mhz:num("rad_freq",869.618),bw_hz:int("rad_bw",62500),sf:int("rad_sf",8),cr:int("rad_cr",5),tx_power:int("rad_tx",22),preamble:int("rad_pre",0)})
 .then(function(){toast("Radio settings saved and applied");load()}).catch(function(err){toast(err.message,true)});
});
$("addForm").addEventListener("submit",function(e){e.preventDefault();
 api("/api/companions",{name:$("c_name").value,port:int("c_port",0),admin:$("c_admin").checked})
 .then(function(d){maybeReboot(d);$("c_name").value="";toast("Companion added (saved). Reboot required.");load()}).catch(function(err){toast(err.message,true)});
});
$("bleSave").onclick=function(){var v=$("bleSel").value;api("/api/ble",{id:v||null}).then(function(d){maybeReboot(d);toast(d.reboot_required?"BLE selection saved. Reboot required.":"BLE selection unchanged");load()}).catch(function(err){toast(err.message,true)})};
$("wifiForm").addEventListener("submit",function(e){e.preventDefault();
 api("/api/wifi",{ssid:$("w_ssid").value,password:$("w_pwd").value}).then(function(d){maybeReboot(d);$("w_pwd").value="";toast("WiFi saved. Reboot required.");load()}).catch(function(err){toast(err.message,true)});
});
$("secSave").onclick=function(){api("/api/security",{webui_password:$("s_pwd").value}).then(function(){$("s_pwd").value="";toast("WebUI password set");load()}).catch(function(err){toast(err.message,true)})};
$("secClear").onclick=function(){if(!confirm("Clear the WebUI password? Anyone on the LAN will be able to change settings."))return;api("/api/security",{webui_password:""}).then(function(){toast("WebUI password cleared (open access)");load()}).catch(function(err){toast(err.message,true)})};
$("advRptBtn").onclick=function(){api("/api/advert",{target:"repeater"}).then(function(){toast("Repeater advert sent")}).catch(function(err){toast(err.message,true)})};
$("rebootBtn").onclick=doReboot;$("rebootBtn2").onclick=doReboot;$("rebootBtn3").onclick=doReboot;
$("rebootLater").onclick=function(){$("rebootBar").classList.add("hidden");toast("Reboot later from the Overview or Network tab")};
load();
setInterval(function(){if(!needReboot)load()},15000);
})();
</script>
</body></html>
"""

MANAGER = make_webui()


@mesh.boot
async def _boot_webui():
    await start_web(MANAGER)


mesh.run()
