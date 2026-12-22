#!/usr/bin/env python3
"""Regenerate documentation screenshots from local fixtures.

The screenshots are rendered against deterministic fixture API responses, not
a physical device. The real manager/ and apps/webui/ assets are loaded into a
local HTTP server, with a small bootstrap script selecting the view to capture.

Requires Chrome or Chromium. Set CHROME_BIN to choose a browser binary.

Usage:
    tools/build_docs_screenshots.py
    tools/build_docs_screenshots.py --only manager/apps webui/overview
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
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANAGER_DIR = os.path.join(ROOT, "manager")
WEBUI_DIR = os.path.join(ROOT, "apps", "webui")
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
        "name": "webui/overview",
        "kind": "webui",
        "query": {"tab": "overview"},
        "width": 1440,
        "height": 960,
        "budget": 16000,
    },
    {
        "name": "webui/repeater",
        "kind": "webui",
        "query": {"tab": "repeater"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "webui/conversations",
        "kind": "webui",
        "query": {"tab": "conversations", "click": "weather-channel"},
        "width": 1440,
        "height": 900,
    },
    {
        "name": "webui/monitor",
        "kind": "webui",
        "query": {"tab": "monitor", "click": "packet-row"},
        "width": 1440,
        "height": 960,
    },
    {
        "name": "webui/companions",
        "kind": "webui",
        "query": {"tab": "companions"},
        "width": 1440,
        "height": 900,
    },
)

MANAGER_VIEWS = ("apps", "files", "device")
WEBUI_TABS = (
    "overview",
    "repeater",
    "radio",
    "mesh",
    "conversations",
    "monitor",
    "diagnostics",
    "companions",
    "terminal",
    "network",
)
WEBUI_CLICK_TARGETS = {
    "packet-row": "#pktBody tr[data-packet-seq]",
    "weather-channel": '.conv-item[data-conv="repeater|channel:#weather"]',
}


def load_fixture(kind):
    name = "manager.json" if kind == "manager" else "webui.json"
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
  try { localStorage.setItem("mcmpy_manager_password", "fixture-password"); } catch (e) {}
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


def _webui_bootstrap(tab, click):
    if tab not in WEBUI_TABS:
        tab = "overview"
    click_selector = WEBUI_CLICK_TARGETS.get(click, "")
    return """
<script>
(function(){
  var tab = %s;
  var clickSelector = %s;
  var tabClicked = false;
  var targetClicked = false;
  var timer = setInterval(function(){
    if (!tabClicked) {
      var btn = document.querySelector('.tab[data-tab="' + tab + '"]');
      if (!btn) return;
      if (btn.click) btn.click();
      tabClicked = true;
    }
    if (clickSelector && !targetClicked) {
      var target = document.querySelector(clickSelector);
      if (!target) return;
      target.click();
      targetClicked = true;
    }
    clearInterval(timer);
  }, 60);
})();
</script>
""" % (json.dumps(tab), json.dumps(click_selector))


def webui_page(index_html, query):
    tab = (query.get("tab") or ["overview"])[0]
    click = (query.get("click") or [""])[0]
    marker = '<script src="/app.js"></script>'
    if marker not in index_html:
        raise RuntimeError("apps/webui/index.html is missing app.js script tag")
    bootstrap = _webui_bootstrap(tab, click)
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


def make_manager_handler(fixture):
    state = fixture["state"]
    apps = fixture["apps"]
    files = fixture["files"]
    scan = fixture.get("wifi_scan") or {"ok": True, "networks": []}

    class ManagerHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _route(self, head_only=False):
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                html = manager_page(
                    read_text(os.path.join(MANAGER_DIR, "index.html")), query
                ).encode()
                _http_send(self, 200, "text/html; charset=utf-8", html, head_only)
                return
            if path == "/style.css":
                payload = read_text(os.path.join(MANAGER_DIR, "style.css")).encode()
                _http_send(self, 200, "text/css", payload, head_only)
                return
            if path == "/app.js":
                payload = read_text(os.path.join(MANAGER_DIR, "app.js")).encode()
                _http_send(self, 200, "application/javascript", payload, head_only)
                return
            if path in ("/favicon.svg", "/favicon.ico"):
                payload = read_text(os.path.join(MANAGER_DIR, "favicon.svg")).encode()
                _http_send(self, 200, "image/svg+xml", payload, head_only)
                return
            if path in ("/api/info", "/api/state"):
                _http_send(self, 200, "application/json", _json_payload(state), head_only)
                return
            if path == "/api/apps":
                _http_send(self, 200, "application/json", _json_payload(apps), head_only)
                return
            if path == "/api/files/list":
                vpath = (query.get("path") or ["/"])[0]
                doc = files.get(vpath)
                if doc is None:
                    status, body = 404, _json_payload({"error": "path not found: " + vpath})
                else:
                    status, body = 200, _json_payload(doc)
                _http_send(self, status, "application/json", body, head_only)
                return
            if path == "/api/wifi/scan":
                _http_send(self, 200, "application/json", _json_payload(scan), head_only)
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

    return ManagerHandler


def make_webui_handler(fixture):
    state = fixture["state"]
    messages = fixture["messages"]
    packets = fixture["packets"]
    pending = fixture.get("pending_inbox") or {}

    class WebUIHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _route(self, head_only=False):
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                html = webui_page(
                    read_text(os.path.join(WEBUI_DIR, "index.html")), query
                ).encode()
                _http_send(self, 200, "text/html; charset=utf-8", html, head_only)
                return
            if path == "/style.css":
                payload = read_text(os.path.join(WEBUI_DIR, "style.css")).encode()
                _http_send(self, 200, "text/css", payload, head_only)
                return
            if path == "/app.js":
                payload = read_text(os.path.join(WEBUI_DIR, "app.js")).encode()
                _http_send(self, 200, "application/javascript", payload, head_only)
                return
            if path in ("/favicon.svg", "/favicon.ico"):
                payload = read_text(os.path.join(WEBUI_DIR, "favicon.svg")).encode()
                _http_send(self, 200, "image/svg+xml", payload, head_only)
                return
            if path == "/api/state":
                _http_send(self, 200, "application/json", _json_payload(state), head_only)
                return
            if path == "/api/messages":
                doc = {
                    "ok": True,
                    "messages": messages,
                    "pending_inbox": pending,
                }
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return
            if path == "/api/packets":
                doc = {"ok": True, "packets": packets}
                _http_send(self, 200, "application/json", _json_payload(doc), head_only)
                return
            if path == "/api/events":
                _http_send(self, 200, "text/event-stream", b": fixture\n\n", head_only)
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

    return WebUIHandler


class FixtureServer:
    def __init__(self, kind, fixture):
        if kind == "manager":
            handler = make_manager_handler(fixture)
        else:
            handler = make_webui_handler(fixture)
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
    fixtures = {}
    servers = {}
    try:
        for shot in selected:
            kind = shot["kind"]
            if kind not in servers:
                fixture = fixtures.setdefault(kind, load_fixture(kind))
                server = FixtureServer(kind, fixture)
                server.__enter__()
                servers[kind] = server
            query = shot.get("query") or {}
            url = servers[kind].url
            if query:
                from urllib.parse import urlencode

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
