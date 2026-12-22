"""Small HTTP server and request helpers for connected app UIs.

An app supplies a dispatcher ``dispatch(method, path, body, headers)`` returning
``(status, content_type, body_bytes)``.  This module handles request parsing,
response writing, JSON validation, authentication, static assets and
Server-Sent Events, so the app only keeps its routes and data shaping::

    from mcmpy import http

    def dispatch(method, path, body, headers):
        path, query = http.split_path(path)
        if method == "GET" and path == "/api/status":
            return http.json_response(200, {"ok": True})
        return http.json_response(404, {"error": "not found"})

    @mesh.boot
    async def start_web():
        await http.start_server(dispatch, port=80)
"""

import binascii

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

from . import storage as _storage
from .util import _sleep_ms

MAX_BODY = 131072
CHUNK_SIZE = 4096
AUTH_HEADER = "x-mcmpy-password"

REASONS = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    500: "Internal Server Error",
}

CONTENT_TYPES = {
    "html": "text/html",
    "css": "text/css",
    "js": "application/javascript",
    "json": "application/json",
    "svg": "image/svg+xml",
    "txt": "text/plain",
    "ico": "image/x-icon",
}


# -- request parsing / validation ---------------------------------------------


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


def split_path(path):
    """Return ``(path_only, query_dict)`` for a request target."""
    path = path or "/"
    if "#" in path:
        path = path.split("#", 1)[0]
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
    return path or "/", query


def parse_json_body(body):
    """Decode a JSON object request body; empty bodies become ``{}``."""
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


def json_response(status, doc):
    """Return a ``(status, content_type, body)`` JSON response tuple."""
    return status, "application/json", json.dumps(doc).encode()


def want_str(data, key, default=None, max_len=None, allow_empty=True, required=False):
    if key not in data:
        if required:
            raise ValueError("%s is required" % key)
        return default
    value = data[key]
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % key)
    if max_len is not None and len(value) > max_len:
        raise ValueError("%s is too long (max %d characters)" % (key, max_len))
    if not allow_empty and not value.strip():
        raise ValueError("%s must not be empty" % key)
    return value


def want_int(data, key, default=None, min=None, max=None, required=False):
    if key not in data:
        if required:
            raise ValueError("%s is required" % key)
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % key)
    if min is not None and value < min:
        raise ValueError("%s must be >= %d" % (key, min))
    if max is not None and value > max:
        raise ValueError("%s must be <= %d" % (key, max))
    return value


def want_float(data, key, default=None, min=None, max=None, required=False):
    if key not in data:
        if required:
            raise ValueError("%s is required" % key)
        return default
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number" % key)
    value = float(value)
    if min is not None and value < min:
        raise ValueError("%s must be >= %s" % (key, min))
    if max is not None and value > max:
        raise ValueError("%s must be <= %s" % (key, max))
    return value


def want_bool(data, key, default=None, required=False):
    if key not in data:
        if required:
            raise ValueError("%s is required" % key)
        return default
    value = data[key]
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean" % key)
    return value


def check_auth(headers, password, header=AUTH_HEADER):
    """Check HTTP Basic auth or the manager ``X-Mcmpy-Password`` header."""
    if not password:
        return False
    headers = headers or {}
    header = (header or "").lower()
    given = ""
    for key, value in headers.items():
        if str(key).lower() == header:
            given = value or ""
            break
    if not given:
        for key, value in headers.items():
            if str(key).lower() != "authorization":
                continue
            auth = str(value or "")
            if not auth.lower().startswith("basic "):
                continue
            try:
                decoded = binascii.a2b_base64(auth[6:].strip().encode()).decode()
            except Exception:
                decoded = ""
            _user, sep, password_part = decoded.partition(":")
            if sep:
                given = password_part
            break
    return given == password


# -- static files / SSE -------------------------------------------------------


def content_type(filename):
    name = str(filename or "")
    if "." not in name:
        return "application/octet-stream"
    ext = name.rsplit(".", 1)[-1].lower()
    return CONTENT_TYPES.get(ext, "application/octet-stream")


class StaticFiles:
    """Whitelisted static file map served from a directory.

    ``files`` maps request paths to a filename or a ``(filename, content_type)``
    pair.  ``response(method, path)`` returns a response tuple for matching
    ``GET`` or ``HEAD`` requests and ``None`` otherwise.
    """

    def __init__(self, root, files, cache=False):
        self.root = (root or "").rstrip("/")
        self.cache = bool(cache)
        self.files = {}
        for path, entry in files.items():
            if isinstance(entry, (list, tuple)):
                name = entry[0]
                ctype = entry[1] if len(entry) > 1 and entry[1] else content_type(name)
            else:
                name = entry
                ctype = content_type(name)
            self.files[path] = (name, ctype)
        self._cache = {}

    def _read(self, name):
        if self.cache and name in self._cache:
            return self._cache[name]
        path = self.root + "/" + name if self.root else name
        data = _storage.read_file(path)
        if self.cache:
            self._cache[name] = data
        return data

    def response(self, method, path):
        if method not in ("GET", "HEAD"):
            return None
        entry = self.files.get(path)
        if entry is None:
            return None
        name, ctype = entry
        try:
            data = self._read(name)
        except OSError:
            return None
        return 200, ctype, data


def sse_event(event):
    """Format one event dict as a Server-Sent Events frame."""
    return "id: %d\nevent: %s\ndata: %s\n\n" % (
        int(event.get("seq", 0)),
        str(event.get("type", "message")),
        json.dumps(event.get("data", {})),
    )


async def stream_events(
    writer,
    events_after,
    since=0,
    limit=64,
    interval_ms=500,
    ping_polls=30,
):
    """Write an SSE response and stream ``events_after(since, limit)`` forever.

    Sends a keepalive comment every ``ping_polls`` idle polls and stops when
    the stream transport reports itself closed.
    """
    try:
        since = int(since or 0)
    except Exception:
        since = 0
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        b"Cache-Control: no-cache\r\nConnection: keep-alive\r\n\r\n"
    )
    await writer.drain()
    idle_loops = 0
    while True:
        transport = getattr(writer, "transport", None)
        if transport is not None:
            try:
                if transport.is_closing():
                    break
            except Exception:
                pass
        events = events_after(since, limit)
        if events:
            for event in events:
                since = int(event.get("seq", since))
                writer.write(sse_event(event).encode())
            await writer.drain()
            idle_loops = 0
            continue
        idle_loops += 1
        if ping_polls and idle_loops % ping_polls == 0:
            writer.write(b": ping\n\n")
            await writer.drain()
        await _sleep_ms(interval_ms)


# -- HTTP server --------------------------------------------------------------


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
    # MicroPython's Stream.close() is a no-op; the socket lives on .s.
    sock = getattr(writer, "s", None)
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


async def write_response(writer, status, ctype, payload=b"", head=False, auth_realm=None):
    """Write one complete HTTP response and drain it to the client."""
    payload = bytes(payload or b"")
    reason = REASONS.get(status, "OK")
    lines = [
        "HTTP/1.1 %d %s\r\n" % (status, reason),
        "Content-Type: %s\r\n" % ctype,
        "Content-Length: %d\r\n" % len(payload),
        "Cache-Control: no-store\r\n",
        "Connection: close\r\n",
    ]
    if status == 401 and auth_realm:
        lines.append('WWW-Authenticate: Basic realm="%s"\r\n' % auth_realm)
    lines.append("\r\n")
    writer.write("".join(lines).encode())
    if head:
        await writer.drain()
        return
    for off in range(0, len(payload), CHUNK_SIZE):
        writer.write(payload[off : off + CHUNK_SIZE])
        await writer.drain()
    if not payload:
        await writer.drain()


async def handle_client(
    dispatch,
    reader,
    writer,
    max_body=MAX_BODY,
    stream=None,
    auth_realm=None,
    on_close=None,
):
    """Serve one HTTP request from ``reader``/``writer`` and close the socket.

    ``dispatch`` is called as ``dispatch(method, path, body, headers)`` and
    returns ``(status, content_type, body)``.  When provided, ``stream`` is
    awaited as ``stream(method, path, headers, writer)`` before the body read
    and can return True after handling a long-lived response itself.  ``on_close``
    runs after the socket closes (used for reboot hooks).
    """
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
        if stream is not None:
            if await stream(method, path, headers, writer):
                return
        body = b""
        if content_length > 0:
            if max_body is not None and content_length > max_body:
                await write_response(
                    writer,
                    400,
                    "application/json",
                    b'{"error":"request body too large"}',
                    head=(method == "HEAD"),
                )
                return
            body = await _read_exact(reader, content_length)
        dispatch_method = "GET" if method == "HEAD" else method
        status, ctype, payload = dispatch(dispatch_method, path, body, headers)
        await write_response(
            writer,
            status,
            ctype,
            payload,
            head=(method == "HEAD"),
            auth_realm=auth_realm,
        )
    except Exception:
        pass
    finally:
        _close_writer(writer)
        if on_close is not None:
            try:
                await on_close()
            except Exception:
                pass


async def start_server(
    dispatch,
    host="0.0.0.0",
    port=80,
    max_body=MAX_BODY,
    stream=None,
    auth_realm=None,
    on_close=None,
    ssl=None,
):
    """Start an ``asyncio`` HTTP server for ``dispatch`` and return it."""
    if asyncio is None:
        raise RuntimeError("asyncio is unavailable on this port")

    async def _client(reader, writer):
        await handle_client(
            dispatch,
            reader,
            writer,
            max_body=max_body,
            stream=stream,
            auth_realm=auth_realm,
            on_close=on_close,
        )

    kwargs = {}
    if ssl is not None:
        kwargs["ssl"] = ssl
    return await asyncio.start_server(_client, host, int(port), **kwargs)
