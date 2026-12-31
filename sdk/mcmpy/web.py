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