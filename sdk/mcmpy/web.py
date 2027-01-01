"""Shared web-app helpers: session auth, SSE and reboot response logic.

Installed web apps share the device-wide password and session cookie owned by
manager mode through ``mesh.auth``.  This module centralizes the request-side
session gate so each app only supplies its own routes and data shaping.
"""

from . import auth as _auth
from . import clock as _clock
from . import http
from . import net as _net
from . import storage as _storage
from . import system as _system
from .util import _sleep_ms

try:
    import asyncio as _asyncio
except ImportError:  # pragma: no cover - minimal ports
    _asyncio = None

UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'


class AuthError(Exception):
    """Sign-in or session failure that maps to HTTP 401."""


def request_token(headers):
    """Return the session token from the shared cookie or Bearer header."""
    token = http.cookie(headers or {}, _auth.cookie_name)
    if token:
        return token
    return http.bearer_token(headers or {})


def authorized(headers):
    """Return True when the request may proceed under the shared password."""
    if not _auth.required():
        return True
    token = request_token(headers)
    return bool(token and _auth.verify_session(token))


def session_status(headers=None):
    """Return the shared auth status merged with request authentication."""
    required = _auth.required()
    status = _auth.status()
    status.update(
        {
            "ok": True,
            "authenticated": (not required) or authorized(headers),
        }
    )
    return status


class SessionGate:
    """Per-app login gate with lockout tracking and cookie refresh."""

    def __init__(self):
        self._failures = 0
        self._blocked_until = 0

    def authorized(self, headers):
        return authorized(headers)

    def status(self, headers=None):
        return session_status(headers)

    def login(self, data):
        if not _auth.required():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(_clock.now_seconds())
        if now < self._blocked_until:
            raise AuthError(
                "Too many attempts. Try again in %d seconds."
                % max(1, self._blocked_until - now)
            )
        supplied = data.get("password") if isinstance(data, dict) else None
        if not _auth.verify_password(supplied):
            self._failures += 1
            if self._failures >= 5:
                self._failures = 0
                self._blocked_until = now + 30
                raise AuthError("Too many attempts. Try again in 30 seconds.")
            raise AuthError("Incorrect password")
        self._failures = 0
        self._blocked_until = 0
        return {
            "ok": True,
            "token": _auth.issue_session(),
            "expires_in_s": _auth.session_ttl_s,
        }

    def logout(self, headers=None):
        return {"ok": True}

    def headers(self, token):
        if not token:
            return {}
        return {
            "Set-Cookie": http.set_cookie_header(
                _auth.cookie_name, token, max_age=_auth.session_ttl_s
            )
        }

    def session_route(self, method, path_only, body, headers):
        """Handle ``/api/session`` or return None for other paths."""
        if path_only != "/api/session":
            return None
        if method == "GET":
            return http.json_response(200, self.status(headers))
        if method == "POST":
            data = http.parse_json_body(body)
            result = self.login(data)
            return http.json_response(
                200, result, headers=self.headers(result.get("token"))
            )
        if method == "DELETE":
            headers_out = {
                "Set-Cookie": http.clear_cookie_header(_auth.cookie_name)
            }
            return http.json_response(
                200, self.logout(headers), headers=headers_out
            )
        return http.json_response(405, {"error": "method not allowed"})

    def refresh(self, result, headers):
        """Sliding-refresh a valid near-expiry session cookie on a response."""
        token = request_token(headers or {})
        fresh = _auth.refresh_session(token) if token and _auth.required() else None
        if not fresh:
            return result
        if len(result) == 4 and "Set-Cookie" in result[3]:
            return result
        extra = self.headers(fresh)
        if len(result) == 4:
            merged = dict(result[3])
            merged.update(extra)
            return result[0], result[1], result[2], merged
        return result[0], result[1], result[2], extra


def sse_payload(events_after, since=0, limit=128):
    """Return a buffered SSE response tuple for ``events_after``."""
    try:
        since = int(since or 0)
    except Exception:
        since = 0
    body = "".join(
        http.sse_event(event) for event in events_after(since, limit)
    )
    return 200, "text/event-stream", body.encode()


async def stream_events_request(
    gate, events_after, method, path, headers, writer
):
    """Serve an authenticated ``/api/events`` SSE request.

    Returns True when the path was handled, False for other requests.
    """
    path_only, query = http.split_path(path)
    if method != "GET" or path_only != "/api/events":
        return False
    if not gate.authorized(headers):
        await http.write_response(
            writer, 401, "application/json", UNAUTHORIZED_BODY
        )
        return True
    try:
        since = int(query.get("since", 0) or 0)
    except Exception:
        since = 0
    await http.stream_events(writer, events_after, since)
    return True


def default_asset_dir(asset_dir, module_file=None, extra=()):
    """Locate an app asset directory across installed and dev tree layouts."""
    here = ""
    if module_file and "/" in str(module_file):
        here = str(module_file).rsplit("/", 1)[0]
    candidates = [asset_dir, here]
    for item in extra:
        candidates.append(item)
    candidates.append(".")
    for candidate in candidates:
        if not candidate:
            continue
        base = str(candidate).rstrip("/")
        if _storage.exists(base + "/index.html") or _storage.exists(
            base + "/index.html.gz"
        ):
            return base
    return asset_dir


_SHARED_CACHE = {}


def _shared_asset(name):
    cached = _SHARED_CACHE.get(name)
    if cached is not None:
        return cached
    data = None
    encoding = None
    ctype = (
        "text/css"
        if name.endswith(".css")
        else ("image/svg+xml" if name.endswith(".svg") else "application/javascript")
    )
    try:
        from . import _webui_assets as assets

        if name.endswith(".css"):
            data = assets.CSS
            encoding = "gzip"
        elif name.endswith(".svg"):
            data = assets.ICONS
            encoding = None
        else:
            data = assets.JS
            encoding = "gzip"
    except Exception:
        data = None
    if data is None:
        here = str(globals().get("__file__") or "")
        candidates = []
        if "/" in here:
            here_dir = here.rsplit("/", 1)[0]
            candidates.append(here_dir + "/../../webui/" + name)
            parent = here_dir.rsplit("/", 1)[0]
            if "/" in parent:
                root = parent.rsplit("/", 1)[0]
                candidates.append((root + "/" if root else "") + "webui/" + name)
        candidates.append("webui/" + name)
        raw = None
        for path in candidates:
            try:
                raw = _storage.read_file(path)
                break
            except Exception:
                continue
        if raw is None:
            return None
        if name.endswith(".svg"):
            data = raw
            encoding = None
        else:
            try:
                import gzip

                data = gzip.compress(raw)
                encoding = "gzip"
            except Exception:
                data = raw
                encoding = None
    etag = http.etag_bytes(data)
    cached = (bytes(data), encoding, ctype, etag)
    _SHARED_CACHE[name] = cached
    return cached


def shared_asset_response(method, path, headers=None):
    """Serve the SDK shared app CSS, JS or icon sprite."""
    if path == "/mcmpy-ui.css":
        name = "mcmpy-ui.css"
    elif path == "/mcmpy-ui.js":
        name = "mcmpy-ui.js"
    elif path == "/mcmpy-icons.svg":
        name = "icon-sprite.svg"
    else:
        return None
    if method not in ("GET", "HEAD"):
        return None
    entry = _shared_asset(name)
    if entry is None:
        return None
    data, encoding, ctype, etag = entry
    base_headers = http.static_headers(etag)
    if http.etag_matches(headers, etag):
        return 304, ctype, b"", base_headers
    return 200, ctype, data, http.static_headers(etag, encoding)


class WebApp:
    """Shared HTTP lifecycle, session auth and asset serving for installed apps."""

    def init_web(self, reset_fn=None, port=None):
        self.web_session = SessionGate()
        self.pending_reboot = False
        self.pending_manager = False
        self.reset_fn = reset_fn or _system.reset
        if port is not None:
            self.port = int(port)
            self.webui_port = int(port)

    def auth_snapshot(self, reboot_required=None, open_access=False, **extra):
        required = _auth.required()
        if open_access:
            doc = {
                "open_access": not required,
                "password_set": required,
                "manager_managed_auth": True,
            }
        else:
            doc = {
                "webui_auth": required,
                "manager_managed_auth": True,
            }
        if reboot_required is not None:
            doc["reboot_required"] = bool(reboot_required or self.pending_reboot)
        if extra:
            doc.update(extra)
        return doc

    def with_auth(self, doc, reboot_required=None, open_access=False):
        doc.update(self.auth_snapshot(reboot_required, open_access))
        return doc

    def request_reboot(self, manager=False):
        self.pending_reboot = True
        self.pending_manager = bool(manager)
        body = {"ok": True, "reboot": True}
        if manager:
            body["manager"] = True
        return body

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        if hasattr(self, "reboot_required"):
            self.reboot_required = False
        if to_manager:
            try:
                _system.request_manager_boot(reset=False)
            except Exception:
                pass
        self.reset_fn()

    def state_response(self, query):
        return self.snapshot()

    def error_status(self, exc):
        return None

    def internal_error_response(self, exc):
        return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def _dispatch(self, method, path, body=b"", headers=None):
        method = (method or "GET").upper()
        path_only, query = http.split_path(path)
        response = None
        static = getattr(self, "_static", None)
        if static is not None:
            response = static.response(method, path_only, headers)
        if response is None:
            response = shared_asset_response(method, path_only, headers)
        if response is not None:
            return response
        try:
            session = self.web_session.session_route(
                method, path_only, body, headers
            )
            if session is not None:
                return session
            if not self.web_session.authorized(headers):
                return 401, "application/json", UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                return http.json_response(200, self.state_response(query))
            if method == "POST" and path_only == "/api/security":
                return http.json_response(
                    400, {"error": "the shared web password is managed in manager mode"}
                )
            if method == "POST" and path_only == "/api/manager":
                return http.json_response(200, self.request_reboot(True))
            if method == "POST" and path_only == "/api/reboot":
                return http.json_response(200, self.request_reboot(False))
            handler = getattr(self, "handle_api", None)
            if handler is not None:
                return handler(method, path_only, query, body, headers)
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            status = self.error_status(exc)
            if status:
                return http.json_response(status, {"error": str(exc)})
            return self.internal_error_response(exc)

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        return self.web_session.refresh(result, headers)


async def app_client(
    manager,
    reader,
    writer,
    max_body=http.MAX_BODY,
    events_after=None,
    reboot_delay_ms=1000,
):
    """Serve one app HTTP connection with SSE auth and delayed reboot close."""
    stream = None
    if events_after is not None:
        gate = manager.web_session
        events_fn = events_after

        async def _stream(method, path, headers, out):
            return await stream_events_request(
                gate, events_fn, method, path, headers, out
            )

        stream = _stream

    async def _on_close():
        if getattr(manager, "pending_reboot", False):
            if reboot_delay_ms:
                try:
                    await _sleep_ms(reboot_delay_ms)
                except Exception:
                    pass
            manager.reboot_now()

    await http.handle_client(
        manager.dispatch,
        reader,
        writer,
        max_body=max_body,
        stream=stream,
        on_close=_on_close,
    )


async def start_web(title, manager, handle_client_fn):
    """Start an app HTTP server on ``manager.port`` and print its URL."""
    if _asyncio is None:
        print("mcmpy %s: asyncio unavailable on this port" % title)
        return None
    try:
        await _net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy %s: WiFi start failed (%s)" % (title, exc))
    handler = lambda r, w: handle_client_fn(manager, r, w)
    if manager.app is not None:
        server = await manager.app.start_server("0.0.0.0", manager.port, handler)
    else:
        server = await _asyncio.start_server(handler, "0.0.0.0", manager.port)
    try:
        status = _net.wifi_status()
        sta = status.get("sta") or {}
        ap = status.get("ap") or {}
        shown_ip = (
            (sta.get("ip") if sta.get("connected") else "")
            or ap.get("ip")
            or sta.get("ip")
            or "?"
        )
        print(
            "mcmpy %s ready: http://%s:%d/ (WiFi %s)"
            % (title, shown_ip, manager.port, status.get("mode", "off"))
        )
    except Exception:
        print("mcmpy %s ready on port %d" % (title, manager.port))
    return server