# mcmpy Stats app: read-only device and kernel diagnostics dashboard.
#
# Owns no node and writes no config. Aggregates system, radio, network,
# storage, heap, traffic and kernel diagnostics serving a local web UI on the
# app's port. Shared WiFi, the web password and node lifecycle stay in manager
# mode and the other apps.
import os

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

import mcmpy as mesh
from mcmpy import auth, battery, clock, filtering as flt, http, net, power, radio, storage

APP_ID = "stats"
APP_NAME = "Stats"
APP_VERSION = "1.0.0"
STATS_PORT = 8500
MAX_BODY = 65536
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
ASSET_DIR = "/stats"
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
    pass


# -- device info helpers -------------------------------------------------------


def _text(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:
            return ""
    return str(value or "")


def _error_dicts(errors):
    out = []
    for err in errors or []:
        if isinstance(err, (list, tuple)) and len(err) >= 2:
            out.append({"where": str(err[0]), "error": str(err[1])})
        else:
            out.append({"where": "error", "error": str(err)})
    return out[-16:]


def _board_info():
    st = {}
    try:
        st = radio.status() or {}
    except Exception:
        st = {}
    profile = None
    try:
        from mcmpy import boards

        profile = boards.embedded_profile()
    except Exception:
        profile = None
    board = st.get("board") or ""
    if not board and isinstance(profile, dict):
        board = profile.get("id") or ""
    machine_name = ""
    try:
        machine_name = os.uname().machine  # noqa: B018 - MicroPython uname
    except Exception:
        pass
    flash_mb = int(profile.get("flash_mb") or 0) if isinstance(profile, dict) else 0
    try:
        import esp

        detected = int(esp.flash_size()) // (1024 * 1024)
        if detected > 0:
            flash_mb = detected
    except Exception:
        pass
    info = {
        "board": board,
        "board_name": (profile.get("name") if isinstance(profile, dict) else "") or board,
        "mcu": (profile.get("mcu") if isinstance(profile, dict) else "") or "",
        "machine": machine_name,
        "flash_mb": flash_mb,
        "ram_kb": int(profile.get("ram_kb") or 0) if isinstance(profile, dict) else 0,
        "psram": bool(profile.get("psram")) if isinstance(profile, dict) else False,
        "psram_mb": int(profile.get("psram_mb") or 0) if isinstance(profile, dict) else 0,
    }
    try:
        import machine

        freq = machine.freq()
        info["cpu_freq_hz"] = int(freq)
    except Exception:
        info["cpu_freq_hz"] = None
    try:
        import machine

        code = int(machine.reset_cause())
        names = (
            ("PWRON_RESET", "Power on"),
            ("HARD_RESET", "Hard reset"),
            ("WDT_RESET", "Watchdog reset"),
            ("DEEPSLEEP_RESET", "Deep sleep wake"),
            ("SOFT_RESET", "Soft reset"),
        )
        label = "Cause %d" % code
        for attr, text in names:
            value = getattr(machine, attr, None)
            if value is not None and int(value) == code:
                label = text
                break
        info["reset_cause"] = label
    except Exception:
        info["reset_cause"] = None
    return info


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


def _storage_info():
    used_kb, total_kb = storage.statvfs_kb("/")
    free_kb = max(0, total_kb - used_kb) if total_kb else 0
    return {
        "used_kb": used_kb,
        "total_kb": total_kb,
        "free_kb": free_kb,
    }


def _wifi_info():
    try:
        status = net.wifi_status() or {}
    except Exception:
        status = {}
    wifi = {
        "mode": status.get("mode") or "unavailable",
        "configured_mode": status.get("configured_mode"),
        "fallback": bool(status.get("fallback")),
        "sta": dict(status.get("sta") or {}),
        "ap": dict(status.get("ap") or {}),
    }
    try:
        cfg = net.config()
        wifi["pm"] = str(cfg.wifi_pm.get())
        wifi["tx_power"] = float(cfg.wifi_tx_power.get())
    except Exception:
        pass
    try:
        import network

        iface = network.WLAN(network.STA_IF)
        connected = False
        try:
            connected = bool(iface.active() and iface.isconnected())
        except Exception:
            connected = False
        if connected:
            wifi["sta"]["connected"] = True
            try:
                wifi["sta"]["rssi"] = int(iface.status("rssi"))
            except Exception:
                pass
            try:
                ssid = iface.config("essid")
                if ssid:
                    wifi["sta"]["ssid"] = _text(ssid)
            except Exception:
                pass
    except Exception:
        pass
    return wifi


# -- manager -------------------------------------------------------------------


class StatsManager:
    """Read-only diagnostics snapshot and HTTP dispatcher for the Stats app."""

    def __init__(self, reset_fn=None, port=STATS_PORT, asset_dir=None, app=None):
        self.app = app
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        self.pending_reboot = False
        self.pending_manager = False
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self._started_uptime = int(clock.uptime_seconds())
        self._traffic = {
            "rx_frames": 0,
            "rx_bytes": 0,
            "tx_frames": 0,
            "tx_bytes": 0,
        }

    def record(self, packet, direction):
        try:
            size = len(packet.raw)
        except Exception:
            size = 0
        if direction == "tx":
            self._traffic["tx_frames"] += 1
            self._traffic["tx_bytes"] += size
        else:
            self._traffic["rx_frames"] += 1
            self._traffic["rx_bytes"] += size

    def snapshot(self):
        now_uptime = int(clock.uptime_seconds())
        elapsed = max(0, now_uptime - self._started_uptime)
        traffic = dict(self._traffic)
        traffic["elapsed_s"] = elapsed
        try:
            diagnostics = mesh.get_device().diagnostics()
        except Exception:
            diagnostics = {}
        try:
            errors = _error_dicts(
                self.app.errors() if self.app is not None else mesh.get_device().errors()
            )
        except Exception:
            errors = []
        try:
            radio_info = dict(radio.status())
        except Exception:
            radio_info = {}
        device = _board_info()
        device.update({
            "version": mesh.VERSION,
            "api_version": mesh.API_VERSION,
            "build_epoch": mesh.build_epoch(),
            "battery_mv": battery.voltage_mv(),
            "uptime_s": now_uptime,
            "epoch": int(clock.now_seconds()),
            "now_iso": clock.iso(),
        })
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
                "port": self.port,
            },
            "device": device,
            "memory": _memory_info(),
            "storage": _storage_info(),
            "radio": radio_info,
            "wifi": _wifi_info(),
            "power": power.status(),
            "diagnostics": diagnostics,
            "traffic": traffic,
            "errors": errors,
            "webui_auth": auth.required(),
            "manager_managed_auth": True,
        }

    # -- auth and HTTP dispatch --------------------------------------------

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
                % max(1, self._auth_blocked_until - now)
            )
        supplied = data.get("password") if isinstance(data, dict) else None
        if not auth.verify_password(supplied):
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = now + 30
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
        method = (method or "GET").upper()
        path_only, _query = http.split_path(path)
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
                        200,
                        result,
                        headers=self._session_headers(result.get("token")),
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
                return http.json_response(200, self.snapshot())
            if method == "POST" and path_only == "/api/manager":
                self.pending_reboot = True
                self.pending_manager = True
                return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
            return http.json_response(404, {"error": "not found: " + path_only})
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

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        if to_manager:
            from mcmpy import _apps

            _apps.request_manager_boot(reset=False)
        self.reset_fn()


def _default_reset():
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


def make_stats(reset_fn=None, port=STATS_PORT, asset_dir=None, app=None):
    return StatsManager(
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
    )


# -- HTTP server and app lifecycle ---------------------------------------------


async def handle_client(manager, reader, writer):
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
        on_close=_on_close,
    )


async def start_web(manager):
    if asyncio is None:
        print("mcmpy Stats: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Stats: WiFi start failed (%s)" % (exc,))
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
    print(
        "mcmpy Stats ready: http://%s:%d/ (WiFi %s)"
        % (shown_ip, manager.port, status.get("mode", "off"))
    )
    return server


def setup(app):
    manager = make_stats(asset_dir=app.app_dir, app=app)
    app.listen(flt.Events.DEVICE_RX)(lambda ctx: manager.record(ctx.source, "rx"))
    app.listen(flt.Events.DEVICE_TX)(lambda ctx: manager.record(ctx.source, "tx"))

    @app.boot
    async def start_stats():
        await start_web(manager)

    return manager