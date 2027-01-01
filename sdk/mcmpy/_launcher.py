"""Built-in station launcher on the manager port while apps are running.

The launcher is a small read-only springboard alongside enabled apps.  It
lists successfully started apps and links to the ones with a declared web
port.  Manager mode remains exclusive: when manager mode is active it owns the
port and the launcher is not started.
"""

import os

from . import _core_assets
from . import clock
from . import http
from . import system as _system
from . import web
from ._constants import API_VERSION, CORE_WEB_PORT, VERSION

LAUNCHER_PORT = CORE_WEB_PORT
MAX_BODY = 65536
_MISSING_LAUNCHER_HTML = (
    b"<!doctype html><title>mcmpy launcher</title>"
    b"<h1>mcmpy launcher UI missing</h1>"
)
_LAUNCHER_PAGE = None


def _boot_id():
    try:
        return bytes(os.urandom(4)).hex()
    except Exception:
        return "%08x" % (int(clock.now_ms()) & 0xFFFFFFFF)


def _app_descriptor(item):
    if isinstance(item, dict):
        app_id = item.get("id")
        name = item.get("name") or app_id
        version = item.get("version") or ""
        description = item.get("description") or ""
        port = item.get("port")
    else:
        app_id = getattr(item, "id", None)
        name = getattr(item, "name", app_id)
        version = getattr(item, "version", "")
        description = getattr(item, "description", "")
        port = getattr(item, "port", None)
    if port is not None:
        try:
            port = int(port)
        except Exception:
            port = None
    return {
        "id": str(app_id or ""),
        "name": str(name or app_id or ""),
        "version": str(version or ""),
        "description": str(description or ""),
        "port": port,
    }


def _page_assets():
    global _LAUNCHER_PAGE
    if _LAUNCHER_PAGE is None:
        _LAUNCHER_PAGE = _core_assets.page_assets(
            "_launcher_assets",
            "launcher",
            globals().get("__file__"),
            _MISSING_LAUNCHER_HTML,
            b"launcher UI missing",
        )
    return _LAUNCHER_PAGE


class LauncherService(web.WebApp):
    """Read-only launcher HTTP service sharing the device web auth."""

    def __init__(self, apps=(), port=LAUNCHER_PORT, reset_fn=None):
        self.app = None
        self.apps = [_app_descriptor(item) for item in (apps or ())]
        self.init_web(reset_fn=reset_fn, port=port)
        self._static = _page_assets()
        self.boot_id = _boot_id()

    def snapshot(self):
        specs = _system.board_info(radio_status={})
        device = dict(specs)
        device.update({
            "version": VERSION,
            "api_version": API_VERSION,
            "uptime_s": int(clock.uptime_seconds()),
            "epoch": int(clock.now_seconds()),
            "now_iso": clock.iso(),
            "boot_id": self.boot_id,
        })
        return self.with_auth({
            "ok": True,
            "app": {
                "id": "launcher",
                "name": "Launcher",
                "version": VERSION,
                "port": self.port,
            },
            "device": device,
            "wifi": _system.network_snapshot(),
            "apps": self.apps,
        })


def make_launcher(apps=(), port=LAUNCHER_PORT, reset_fn=None):
    return LauncherService(apps=apps, port=port, reset_fn=reset_fn)


async def handle_client(service, reader, writer):
    await web.app_client(service, reader, writer, max_body=MAX_BODY)


async def start_launcher(service):
    return await web.start_web("Launcher", service, handle_client)
