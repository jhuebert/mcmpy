#!/usr/bin/env python3
"""Regenerate documentation screenshots from local fixtures.

The screenshots are rendered against deterministic fixture API responses, not
a physical device. The real manager/, apps/repeater/ and apps/companions/
assets are loaded into a local HTTP server, with a small bootstrap script
selecting the view to capture.

Requires Chrome or Chromium. Set CHROME_BIN to choose a browser binary.

Usage:
    tools/build_docs_screenshots.py
    tools/build_docs_screenshots.py --only manager/apps repeater/home
    tools/build_docs_screenshots.py --list
"""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANAGER_DIR = os.path.join(ROOT, "manager")
REPEATER_DIR = os.path.join(ROOT, "apps", "repeater")
COMPANIONS_DIR = os.path.join(ROOT, "apps", "companions")
ASSET_DIRS = {
    "manager": MANAGER_DIR,
    "repeater": REPEATER_DIR,
    "companions": COMPANIONS_DIR,
}
FIXTURE_DIR = os.path.join(ROOT, "tests", "fixtures", "screenshots")
DEFAULT_OUTPUT_DIR = os.path.join(ROOT, "docs", "images")

SHOTS = (
    {
        "name": "manager/apps",
        "kind": "manager",
        "query": {"view": "apps"},
        "width": 1440,
        "height": 900,
    },
    {
        "name": "manager/files",
        "kind": "manager",
        "query": {"view": "files"},
        "width": 1440,
        "height": 900,
    },
    {
        "name": "manager/device-wifi",
        "kind": "manager",
        "query": {"view": "device", "scroll": "wifiCard"},
        "width": 1440,
        "height": 900,
    },
    {
        "name": "companions/home",
        "kind": "companions",
        "query": {"view": "home"},
        "width": 1440,
        "height": 960,
        "budget": 16000,
    },
    {
        "name": "companions/network",
        "kind": "companions",
        "query": {"view": "network", "node": "c1", "click": "contacts-tab"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "companions/messages",
        "kind": "companions",
        "query": {"view": "messages", "node": "c1", "click": "weather-channel"},
        "width": 1440,
        "height": 900,
    },
    {
        "name": "companions/configure",
        "kind": "companions",
        "query": {"view": "configure-companions"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "repeater/home",
        "kind": "repeater",
        "query": {"view": "home"},
        "width": 1440,
        "height": 960,
        "budget": 16000,
    },
    {
        "name": "repeater/traffic",
        "kind": "repeater",
        "query": {"view": "traffic", "click": "packet-row"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "repeater/configure",
        "kind": "repeater",
        "query": {"view": "configure-repeater"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "repeater/filters",
        "kind": "repeater",
        "query": {"view": "configure-filters"},
        "width": 1440,
        "height": 960,
    },
)

MANAGER_VIEWS = ("apps", "files", "device")
APP_VIEWS = {
    "companions": {
        "home": "#/home",
        "network": "#/network/contacts",
        "network-neighbors": "#/network/neighbors",
        "network-channels": "#/network/channels",
        "network-regions": "#/network/regions",
        "network-routes": "#/network/routes",
        "messages": "#/messages",
        "configure": "#/configure/radio",
        "configure-radio": "#/configure/radio",
        "configure-companions": "#/configure/companions",
        "configure-console": "#/configure/console",
        "configure-wifi": "#/configure/wifi",
        "configure-security": "#/configure/security",
        "configure-backup": "#/configure/backup",
        "configure-power": "#/configure/power",
    },
    "repeater": {
        "home": "#/home",
        "network": "#/network/contacts",
        "network-contacts": "#/network/contacts",
        "network-neighbors": "#/network/neighbors",
        "network-regions": "#/network/regions",
        "network-acl": "#/network/acl",
        "network-routes": "#/network/routes",
        "traffic": "#/traffic",
        "configure": "#/configure/radio",
        "configure-radio": "#/configure/radio",
        "configure-repeater": "#/configure/repeater",
        "configure-filters": "#/configure/filters",
        "configure-console": "#/configure/console",
        "configure-wifi": "#/configure/wifi",
        "configure-security": "#/configure/security",
        "configure-backup": "#/configure/backup",
        "configure-power": "#/configure/power",
    },
}
CLICK_TARGETS = {
    "packet-row": ".packet-row[data-packet-seq]",
    "weather-channel": '.conv-row[data-conv="c1|channel:#weather"]',
    "contacts-tab": '.page-tab[href="#/network/contacts"]',
}


def load_fixture(kind):
    name = "manager.json" if kind == "manager" else kind + ".json"
    with open(os.path.join(FIXTURE_DIR, name), "r") as f:
        return json.load(f)


def read_text(path):
    with open(path, "r") as f:
        return f.read()


def _manager_bootstrap(view, scroll):
    if view not in MANAGER_VIEWS:
        view = "apps"
    scroll_selector = "#wifiCard" if scroll == "wifiCard" else ""
    return """
<script>
(function(){
  var view = %s;
  var scrollSelector = %s;
  var shellSeen = false;
  var timer = setInterval(function(){
    var shell = document.getElementById("appShell");
    if (!shell || shell.classList.contains("hidden")) return;
    if (!shellSeen) {
      shellSeen = true;
      var nav = document.querySelector('[data-nav="' + view + '"]');
      if (nav) nav.click();
      return;
    }
    if (scrollSelector) {
      var el = document.querySelector(scrollSelector);
      if (el) {
        clearInterval(timer);
        el.scrollIntoView({block: "start"});
      }
    } else {
      clearInterval(timer);
    }
  }, 40);
})();
</script>
""" % (json.dumps(view), json.dumps(scroll_selector))


def manager_page(index_html, query):
    view = (query.get("view") or ["apps"])[0]
    scroll = (query.get("scroll") or [""])[0]
    marker = '<script src="app.js"></script>'
    if marker not in index_html:
        raise RuntimeError("manager/index.html is missing app.js script tag")
    bootstrap = _manager_bootstrap(view, scroll)
    return index_html.replace(marker, bootstrap + marker, 1)


def _app_bootstrap(kind, view, click, node_id):
    target_hash = APP_VIEWS[kind].get(view, "#/home")
    click_selector = CLICK_TARGETS.get(click, "")
    return """
<script>
(function(){
  var targetHash = %s;
  var nodeId = %s;
  var clickSelector = %s;
  var routeSent = false;
  var timer = setInterval(function(){
    var app = document.getElementById("app");
    if (!app || app.hidden) return;
    if (!routeSent) {
      if (location.hash !== targetHash) location.hash = targetHash;
      routeSent = true;
      return;
    }
    if (nodeId) {
      var scope = document.getElementById("globalNodeSel");
      if (!scope || scope.value !== nodeId) {
        if (!scope) return;
        scope.value = nodeId;
        scope.dispatchEvent(new Event("change", { bubbles: true }));
        return;
      }
    }
    if (clickSelector) {
      var target = document.querySelector(clickSelector);
      if (!target) return;
      target.click();
    }
    clearInterval(timer);
  }, 60);
})();
</script>
""" % (json.dumps(target_hash), json.dumps(node_id), json.dumps(click_selector))


def app_page(kind, index_html, query):
    view = (query.get("view") or ["home"])[0]
    click = (query.get("click") or [""])[0]
    node_id = (query.get("node") or [""])[0]
    marker = '<script src="/app.js"></script>'
    if marker not in index_html:
        raise RuntimeError("apps/%s/index.html is missing app.js script tag" % kind)
    bootstrap = _app_bootstrap(kind, view, click, node_id)
    return index_html.replace(marker, bootstrap + marker, 1)

def _http_send(handler, status, ctype, payload, head_only=False):
    handler.send_response(status)
    handler.send_header("Content-Type", ctype)
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "close")
    handler.end_headers()
    if not head_only:
        handler.wfile.write(payload)


def _json_payload(doc):
    return json.dumps(doc).encode()


def _route_static(handler, root, path, query, head_only, page):
    if path in ("/", "/index.html"):
        html = page(read_text(os.path.join(root, "index.html")), query).encode()
        _http_send(handler, 200, "text/html; charset=utf-8", html, head_only)
        return True
    for route, filename, ctype in (
        ("/style.css", "style.css", "text/css"),
        ("/app.js", "app.js", "application/javascript"),
    ):
        if path == route:
            payload = read_text(os.path.join(root, filename)).encode()
            _http_send(handler, 200, ctype, payload, head_only)
            return True
    if path in ("/favicon.svg", "/favicon.ico"):
        payload = read_text(os.path.join(root, "favicon.svg")).encode()
        _http_send(handler, 200, "image/svg+xml", payload, head_only)
        return True
    if path.startswith("/fonts/"):
        fonts_dir = os.path.join(root, "fonts")
        full = os.path.normpath(os.path.join(fonts_dir, path[len("/fonts/"):]))
        if full.startswith(fonts_dir + os.sep) and os.path.isfile(full):
            with open(full, "rb") as f:
                payload = f.read()
            ctype = "font/woff2" if full.endswith(".woff2") else "text/plain"
            _http_send(handler, 200, ctype, payload, head_only)
            return True
    return False


class _FixtureHandler(BaseHTTPRequestHandler):
    asset_root = ""
    page_builder = None

    def log_message(self, fmt, *args):
        return

    def _api_route(self, path, query, head_only):
        return False

    def _route(self, head_only=False):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        if _route_static(self, self.asset_root, path, query, head_only, self.page_builder):
            return
        if self._api_route(path, query, head_only):
            return
        _http_send(
            self,
            404,
            "application/json",
            _json_payload({"error": "not found: " + path}),
            head_only,
        )

    def do_GET(self):
        self._route(False)

    def do_HEAD(self):
        self._route(True)


def make_manager_handler(fixture):
    state = fixture["state"]
    apps = fixture["apps"]
    files = fixture["files"]
    firmware = fixture.get("firmware") or {"ok": True, "supported": False}
    scan = fixture.get("wifi_scan") or {"ok": True, "networks": []}

    class ManagerHandler(_FixtureHandler):
        asset_root = MANAGER_DIR
        page_builder = staticmethod(manager_page)

        def _api_route(self, path, query, head_only):
            if path in ("/api/info", "/api/state"):
                _http_send(self, 200, "application/json", _json_payload(state), head_only)
                return True
            if path == "/api/session":
                doc = {
                    "ok": True,
                    "auth_required": True,
                    "authenticated": True,
                    "open_access": False,
                    "manager_managed": True,
                    "expires_in_s": 43200,
                }
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return True
            if path == "/api/apps":
                _http_send(self, 200, "application/json", _json_payload(apps), head_only)
                return True
            if path == "/api/files/list":
                vpath = (query.get("path") or ["/"])[0]
                doc = files.get(vpath)
                if doc is None:
                    status, body = 404, _json_payload({"error": "path not found: " + vpath})
                else:
                    status, body = 200, _json_payload(doc)
                _http_send(self, status, "application/json", body, head_only)
                return True
            if path == "/api/wifi/scan":
                _http_send(self, 200, "application/json", _json_payload(scan), head_only)
                return True
            if path == "/api/firmware":
                _http_send(self, 200, "application/json", _json_payload(firmware), head_only)
                return True
            return False

    return ManagerHandler


def make_app_handler(kind, fixture):
    state = fixture["state"]
    messages = fixture.get("messages") or []
    packets = fixture.get("packets") or []
    pending = fixture.get("pending_inbox") or {}
    filters = fixture.get("filters")

    class AppHandler(_FixtureHandler):
        asset_root = ASSET_DIRS[kind]

        page_builder = staticmethod(
            lambda index_html, query, _kind=kind: app_page(_kind, index_html, query)
        )

        def _api_route(self, path, query, head_only):
            if path == "/api/state":
                _http_send(self, 200, "application/json", _json_payload(state), head_only)
                return True
            if path == "/api/messages":
                doc = {
                    "ok": True,
                    "messages": messages,
                    "pending_inbox": pending,
                }
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return True
            if path == "/api/packets":
                doc = {"ok": True, "packets": packets}
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return True
            if path == "/api/filters" and filters is not None:
                _http_send(self, 200, "application/json", _json_payload(filters), head_only)
                return True
            if path == "/api/session":
                doc = {
                    "ok": True,
                    "auth_required": True,
                    "authenticated": True,
                    "open_access": False,
                    "manager_managed": True,
                    "expires_in_s": 43200,
                }
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return True
            if path == "/api/events":
                if head_only:
                    _http_send(self, 200, "text/event-stream", b": fixture\n\n", True)
                    return True
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    import time

                    self.wfile.write(b": fixture\n\n")
                    self.wfile.flush()
                    for _ in range(80):
                        time.sleep(0.5)
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                except Exception:
                    pass
                return True
            return False

    return AppHandler

class FixtureServer:
    def __init__(self, kind, fixture):
        if kind == "manager":
            handler = make_manager_handler(fixture)
        else:
            handler = make_app_handler(kind, fixture)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address[:2]
        return "http://%s:%d/" % (host, port)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        return False


def find_chrome():
    env = os.environ.get("CHROME_BIN")
    if env:
        return env
    for name in (
        "google-chrome-stable",
        "google-chrome",
        "chromium",
        "chromium-browser",
        "chrome",
    ):
        path = shutil.which(name)
        if path:
            return path
    raise SystemExit(
        "Chrome or Chromium not found. Install Chrome/Chromium or set CHROME_BIN."
    )


def _optimize_png(path):
    tool = shutil.which("magick") or shutil.which("convert")
    if not tool:
        return
    temp = path + ".opt.png"
    cmd = [
        tool,
        path,
        "-strip",
        "-colors",
        "256",
        "-define",
        "png:compression-level=9",
        temp,
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        os.replace(temp, path)
    except Exception:
        try:
            os.remove(temp)
        except OSError:
            pass


def capture(chrome, url, output_path, width, height, budget=3500):
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mcmpy-screenshot-") as profile:
        cmd = [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--no-first-run",
            "--no-default-browser-check",
            "--force-device-scale-factor=1",
            "--user-data-dir=" + profile,
            "--window-size=%d,%d" % (width, height),
            "--virtual-time-budget=%d" % budget,
            "--run-all-compositor-stages-before-draw",
            "--screenshot=" + output_path,
            url,
        ]
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45
        )
        if proc.returncode != 0 or not os.path.exists(output_path):
            detail = proc.stderr.decode("utf-8", "replace").strip()
            raise SystemExit(
                "Chrome screenshot failed for %s (exit %d): %s"
                % (url, proc.returncode, detail or "no output file")
            )
    _optimize_png(output_path)


def build(output_dir, only=None, verbose=True):
    selected = []
    for shot in SHOTS:
        if only and shot["name"] not in only:
            continue
        selected.append(shot)
    if not selected:
        raise SystemExit("no screenshots selected")
    chrome = find_chrome()
    servers = {}
    try:
        for shot in selected:
            kind = shot["kind"]
            if kind not in servers:
                server = FixtureServer(kind, load_fixture(kind))
                server.__enter__()
                servers[kind] = server
            query = shot.get("query") or {}
            url = servers[kind].url
            if query:
                url += "?" + urlencode(query)
            out = os.path.join(output_dir, shot["name"] + ".png")
            if verbose:
                print("capturing %s -> %s" % (shot["name"], out))
            capture(
                chrome,
                url,
                out,
                shot["width"],
                shot["height"],
                budget=shot.get(
                    "budget", 3500 if shot["kind"] == "manager" else 16000
                ),
            )
    finally:
        for server in servers.values():
            server.__exit__(None, None, None)
    return selected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR,
        help="directory for generated PNGs (default: docs/images)",
    )
    parser.add_argument(
        "--only",
        action="append",
        help="capture only this screenshot name (repeatable)",
    )
    parser.add_argument("--list", action="store_true", help="list screenshot names")
    args = parser.parse_args(argv)
    if args.list:
        for shot in SHOTS:
            print(shot["name"])
        return 0
    only = None
    if args.only:
        only = set()
        for value in args.only:
            only.update(part for part in value.split(",") if part)
    build(os.path.abspath(args.output_dir), only=only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
