# mcmpy Stats app: read-only device and kernel diagnostics dashboard.
#
# Owns no node and writes no config. Aggregates system, radio, network,
# storage, heap, traffic and kernel diagnostics serving a local web UI on the
# app's port. Shared WiFi, the web password and node lifecycle stay in manager
# mode and the other apps.
import mcmpy as mesh
from mcmpy import auth, battery, clock, filtering as flt, http, power, radio, system, web

APP_ID = "stats"
APP_NAME = "Stats"
APP_VERSION = "1.0.0"
STATS_PORT = 8500
MAX_BODY = 65536
ASSET_DIR = "/stats"


# -- manager -------------------------------------------------------------------


class StatsManager:
    """Read-only diagnostics snapshot and HTTP dispatcher for the Stats app."""

    def __init__(self, reset_fn=None, port=STATS_PORT, asset_dir=None, app=None):
        self.app = app
        self.reset_fn = reset_fn or system.reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir)
        self.pending_reboot = False
        self.pending_manager = False
        self.web_session = web.SessionGate()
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
            errors = system.recent_errors(self.app)
        except Exception:
            errors = []
        try:
            radio_info = dict(radio.status())
        except Exception:
            radio_info = {}
        device = system.board_info(radio_status=radio_info)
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
            "memory": system.memory_info(),
            "storage": system.storage_info(),
            "radio": radio_info,
            "wifi": system.wifi_info(),
            "power": power.status(),
            "diagnostics": diagnostics,
            "traffic": traffic,
            "errors": errors,
            "webui_auth": auth.required(),
            "manager_managed_auth": True,
        }

    # -- HTTP dispatch -----------------------------------------------------

    def _dispatch(self, method, path, body=b"", headers=None):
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
            if method == "POST" and path_only == "/api/manager":
                self.pending_reboot = True
                self.pending_manager = True
                return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
            return http.json_response(404, {"error": "not found: " + path_only})
        except web.AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        return self.web_session.refresh(result, headers)

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        if to_manager:
            system.request_manager_boot(reset=False)
        self.reset_fn()


def make_stats(reset_fn=None, port=STATS_PORT, asset_dir=None, app=None):
    return StatsManager(
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
    )


# -- HTTP server and app lifecycle ---------------------------------------------


async def handle_client(manager, reader, writer):
    await web.app_client(manager, reader, writer, max_body=MAX_BODY)


async def start_web(manager):
    return await web.start_web(APP_NAME, manager, handle_client)


def setup(app):
    manager = make_stats(asset_dir=app.app_dir, app=app)
    app.listen(flt.Events.DEVICE_RX)(lambda ctx: manager.record(ctx.source, "rx"))
    app.listen(flt.Events.DEVICE_TX)(lambda ctx: manager.record(ctx.source, "tx"))

    @app.boot
    async def start_stats():
        await start_web(manager)

    return manager