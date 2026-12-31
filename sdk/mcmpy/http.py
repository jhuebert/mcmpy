"""Small HTTP server and request helpers for connected app UIs.

An app supplies a dispatcher ``dispatch(method, path, body, headers)`` returning
``(status, content_type, body_bytes)`` or a four-item tuple with response
headers.  This module handles request parsing, response writing, JSON
validation, authentication, static assets and Server-Sent Events, so the app
only keeps its routes and data shaping::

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
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

try:
    import hashlib
except ImportError:  # pragma: no cover - minimal ports without hashlib
    hashlib = None

from . import storage as _storage
from .util import _sleep_ms

MAX_BODY = 131072
CHUNK_SIZE = 4096

REASONS = {
    200: "OK",
    204: "No Content",
    304: "Not Modified",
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
    "woff2": "font/woff2",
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


def json_response(status, doc, headers=None):
    """Return a JSON response tuple, with headers as a fourth item when given."""
    body = json.dumps(doc).encode()
    if headers is not None:
        return status, "application/json", body, headers
    return status, "application/json", body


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


def header(headers, name):
    """Return one request header value case-insensitively, or None."""
    if not headers or not name:
        return None
    wanted = str(name).lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return value
    return None


def bearer_token(headers):
    """Return the token from an ``Authorization: Bearer <token>`` header."""
    value = str(header(headers, "authorization") or "")
    if len(value) < 7 or value[:7].lower() != "bearer ":
        return ""
    return value[7:].strip()


def cookie(headers, name):
    """Return one cookie value from request headers, or an empty string."""
    raw = str(header(headers, "cookie") or "")
    if not raw or not name:
        return ""
    for part in raw.split(";"):
        key, sep, value = part.strip().partition("=")
        if sep and key.strip() == name:
            return value.strip()
    return ""


def set_cookie_header(
    name, value, max_age=None, path="/", http_only=True, same_site="Strict"
):
    """Build a Set-Cookie header value for a shared device session cookie."""
    parts = ["%s=%s" % (name, value)]
    if path:
        parts.append("Path=%s" % path)
    if max_age is not None:
        parts.append("Max-Age=%d" % int(max_age))
    if http_only:
        parts.append("HttpOnly")
    if same_site:
        parts.append("SameSite=%s" % same_site)
    return "; ".join(parts)


def clear_cookie_header(name, path="/"):
    """Build a Set-Cookie header value that expires a cookie in the browser."""
    return set_cookie_header(name, "", max_age=0, path=path)


# -- static files / SSE -------------------------------------------------------


def content_type(filename):
    name = str(filename or "")
    if "." not in name:
        return "application/octet-stream"
    ext = name.rsplit(".", 1)[-1].lower()
    return CONTENT_TYPES.get(ext, "application/octet-stream")


class FileBody:
    """File-backed response body streamed by ``write_response``."""

    __slots__ = ("path", "size")

    def __init__(self, path, size):
        self.path = path
        self.size = int(size)

    def read(self):
        return _storage.read_file(self.path)


def etag_bytes(data):
    """Return a strong content ETag for an in-memory response body."""
    data = bytes(data or b"")
    if hashlib is not None:
        try:
            digest = hashlib.sha256(data).digest()
            return '"' + binascii.hexlify(digest).decode() + '"'
        except Exception:
            pass
    crc32 = getattr(binascii, "crc32", None)
    if crc32 is not None:
        try:
            return '"crc-%x-%x"' % (len(data), crc32(data) & 0xFFFFFFFF)
        except Exception:
            pass
    return '"len-%x"' % len(data)


def _etag_file(path):
    if hashlib is not None:
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    digest.update(chunk)
            return '"' + binascii.hexlify(digest.digest()).decode() + '"'
        except Exception:
            pass
    try:
        st = os.stat(path)
        mtime = int(st[8]) if len(st) > 8 else 0
        return '"stat-%x-%x"' % (int(st[6]), mtime)
    except Exception:
        return '"missing"'


def etag_matches(headers, etag):
    """Return True when ``If-None-Match`` matches ``etag``."""
    if not etag:
        return False
    value = header(headers, "if-none-match")
    if value is None:
        return False
    value = str(value).strip()
    if value == "*":
        return True
    for candidate in value.split(","):
        candidate = candidate.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


def static_headers(etag, encoding=None):
    """Build cache and ETag headers for a static asset response."""
    headers = {"ETag": etag, "Cache-Control": "public, no-cache"}
    if encoding:
        headers["Content-Encoding"] = encoding
    return headers


def _manifest_files(root):
    """Build a static file map from ``<root>/app.json`` manifest files."""
    path = (root or "").rstrip("/") + "/app.json"
    try:
        doc = json.loads(_storage.read_file(path).decode())
    except Exception:
        return {}
    items = doc.get("files") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        return {}
    files = {}
    for item in items:
        name = item.get("path") if isinstance(item, dict) else item
        if not isinstance(name, str) or not name or name.startswith("/"):
            continue
        if name.endswith(".py") or name.endswith(".mpy") or name == "app.json":
            continue
        files["/" + name] = (name, content_type(name))
    if "/index.html" in files:
        files["/"] = ("index.html", "text/html")
    if "/favicon.svg" in files and "/favicon.ico" not in files:
        files["/favicon.ico"] = ("favicon.svg", "image/svg+xml")
    return files


class StaticFiles:
    """Whitelisted static file map served from a directory.

    ``files`` maps request paths to a filename or a ``(filename, content_type)``
    pair. When ``files`` is omitted, the map is derived from the ``app.json``
    manifest in ``root``: every non-Python listed file is served at
    ``/<path>``, with ``/`` and ``/favicon.ico`` aliases when available.
    ``response(method, path, headers=None)`` returns a response tuple for
    matching ``GET`` or ``HEAD`` requests and ``None`` otherwise. A sibling
    ``<filename>.gz`` is preferred when present and served with
    ``Content-Encoding: gzip``.
    """

    def __init__(self, root, files=None, cache=False):
        self.root = (root or "").rstrip("/")
        self.cache = bool(cache)
        if files is None:
            files = _manifest_files(self.root)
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
        self._etags = {}
        self._resolved = {}

    def _resolve(self, name):
        resolved = self._resolved.get(name)
        if resolved is not None:
            return resolved
        paths = (
            (self.root + "/" + name + ".gz" if self.root else name + ".gz", "gzip"),
            (self.root + "/" + name if self.root else name, None),
        )
        for path, encoding in paths:
            try:
                path_is_dir, size = _storage.stat_info(path)
            except OSError:
                continue
            if path_is_dir:
                continue
            resolved = (path, encoding, size)
            self._resolved[name] = resolved
            return resolved
        return None

    def _etag(self, path):
        tag = self._etags.get(path)
        if tag is None:
            tag = _etag_file(path)
            self._etags[path] = tag
        return tag

    def _read_cached(self, path):
        if path in self._cache:
            return self._cache[path]
        data = _storage.read_file(path)
        self._cache[path] = data
        return data

    def response(self, method, path, headers=None):
        if method not in ("GET", "HEAD"):
            return None
        entry = self.files.get(path)
        if entry is None:
            return None
        name, ctype = entry
        resolved = self._resolve(name)
        if resolved is None:
            return None
        file_path, encoding, size = resolved
        try:
            if self.cache:
                data = self._read_cached(file_path)
                etag = self._etags.get(file_path)
                if etag is None:
                    etag = etag_bytes(data)
                    self._etags[file_path] = etag
                payload = data
            else:
                etag = self._etag(file_path)
                payload = FileBody(file_path, size)
        except OSError:
            return None
        base_headers = static_headers(etag)
        if etag_matches(headers, etag):
            return 304, ctype, b"", base_headers
        return 200, ctype, payload, static_headers(etag, encoding)


def sse_event(event):
    """Format one event dict as a Server-Sent Events frame."""
    return "id: %d\nevent: %s\ndata: %s\n\n" % (
        int(event.get("seq", 0)),
        str(event.get("type", "message")),
        json.dumps(event.get("data", {})),
    )


def _touch_network():
    try:
        from . import net

        net.touch_activity()
    except Exception:
        pass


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
    _touch_network()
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
        _touch_network()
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


async def write_response(
    writer, status, ctype, payload=b"", head=False, headers=None
):
    """Write one complete HTTP response and drain it to the client."""
    file_body = isinstance(payload, FileBody)
    if file_body:
        length = payload.size
        body = b""
    else:
        payload = bytes(payload or b"")
        length = len(payload)
        body = payload
    reason = REASONS.get(status, "OK")
    no_body = status in (204, 304)
    lines = ["HTTP/1.1 %d %s\r\n" % (status, reason)]
    if not no_body:
        lines.append("Content-Type: %s\r\n" % ctype)
        lines.append("Content-Length: %d\r\n" % length)
    has_cache_control = False
    for key, value in (headers or {}).items():
        lower = str(key).lower()
        if lower == "cache-control":
            has_cache_control = True
        if lower in ("content-type", "content-length"):
            continue
        lines.append("%s: %s\r\n" % (key, value))
    if not has_cache_control:
        lines.append("Cache-Control: no-store\r\n")
    lines.append("Connection: close\r\n")
    lines.append("\r\n")
    writer.write("".join(lines).encode())
    if head or no_body:
        await writer.drain()
        return
    if file_body:
        with open(payload.path, "rb") as f:
            while True:
                chunk = f.read(CHUNK_SIZE)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        if length == 0:
            await writer.drain()
        return
    for off in range(0, len(body), CHUNK_SIZE):
        writer.write(body[off : off + CHUNK_SIZE])
        await writer.drain()
    if not body:
        await writer.drain()


async def handle_client(
    dispatch,
    reader,
    writer,
    max_body=MAX_BODY,
    stream=None,
    on_close=None,
):
    """Serve one HTTP request from ``reader``/``writer`` and close the socket.

    ``dispatch`` is called as ``dispatch(method, path, body, headers)`` and
    returns ``(status, content_type, body)``.  When provided, ``stream`` is
    awaited as ``stream(method, path, headers, writer)`` before the body read
    and can return True after handling a long-lived response itself.  ``on_close``
    runs after the socket closes (used for reboot hooks).
    """
    _touch_network()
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
        result = dispatch(dispatch_method, path, body, headers)
        if len(result) == 4:
            status, ctype, payload, extra_headers = result
        else:
            status, ctype, payload = result
            extra_headers = None
        await write_response(
            writer,
            status,
            ctype,
            payload,
            head=(method == "HEAD"),
            headers=extra_headers,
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
            on_close=on_close,
        )

    kwargs = {}
    if ssl is not None:
        kwargs["ssl"] = ssl
    return await asyncio.start_server(_client, host, int(port), **kwargs)
