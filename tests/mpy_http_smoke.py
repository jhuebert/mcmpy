# MicroPython unix-port smoke test for the public mcmpy.http helpers.
import asyncio
import json
import os
import sys

sys.path.insert(0, "sdk")

from _helpers import start_on_free_port  # noqa: E402
from mcmpy import http  # noqa: E402

path, query = http.split_path("/api/state?compact=1&name=a+b#frag")
assert path == "/api/state" and query == {"compact": "1", "name": "a b"}
assert http.split_path("") == ("/", {})

status, ctype, body = http.json_response(200, {"ok": True})
assert status == 200 and ctype == "application/json"
assert http.parse_json_body(body) == {"ok": True}
try:
    http.parse_json_body(b"[1]")
    raise AssertionError("list body accepted")
except ValueError:
    pass

data = {"name": "hilltop", "count": 3, "flag": True}
assert http.want_str(data, "name", max_len=10) == "hilltop"
assert http.want_int(data, "count", min=1, max=5) == 3
assert http.want_float(data, "count") == 3.0
assert http.want_bool(data, "flag") is True
assert http.want_int(data, "missing", default=0) == 0
for call in (
    lambda: http.want_int(data, "flag"),
    lambda: http.want_bool(data, "count"),
    lambda: http.want_str(data, "missing", required=True),
    lambda: http.want_int(data, "count", min=4),
):
    try:
        call()
        raise AssertionError("strict validation accepted")
    except ValueError:
        pass

assert http.header({"X-Test": "yes"}, "x-test") == "yes"
assert http.header({}, "x-test") is None
assert http.bearer_token({"Authorization": "Bearer tok"}) == "tok"
assert http.bearer_token({"authorization": "Basic abc"}) == ""
assert http.cookie({"Cookie": "a=1; session=abc"}, "session") == "abc"
assert http.cookie({}, "session") == ""
cookie_header = http.set_cookie_header("session", "tok", max_age=60)
assert "session=tok" in cookie_header and "HttpOnly" in cookie_header and "Path=/" in cookie_header
assert "Max-Age=0" in http.clear_cookie_header("session")
status4, ctype4, body4, headers4 = http.json_response(200, {"ok": True}, headers={"Set-Cookie": cookie_header})
assert status4 == 200 and headers4["Set-Cookie"] == cookie_header and json.loads(body4) == {"ok": True}

root = "/tmp/mcmpy-mpy-http"
try:
    os.mkdir(root)
except OSError:
    pass
with open(root + "/index.html", "wb") as f:
    f.write(b"<h1>ok</h1>")
with open(root + "/app.json", "w") as f:
    f.write('{"id":"demo","files":[{"path":"__init__.py"},{"path":"main.py"},{"path":"index.html","compress":true},{"path":"favicon.svg"}]}')
with open(root + "/favicon.svg", "wb") as f:
    f.write(b"<svg></svg>")
manifest_statics = http.StaticFiles(root)
assert manifest_statics.response("GET", "/")[0] == 200
assert manifest_statics.response("GET", "/index.html")[1] == "text/html"
assert manifest_statics.response("GET", "/favicon.ico")[1] == "image/svg+xml"
assert manifest_statics.response("GET", "/main.py") is None
statics = http.StaticFiles(
    root,
    {"/": ("index.html", "text/html"), "/static": ("index.html", "text/html")},
)
status, ctype, body, headers = statics.response("GET", "/")
assert status == 200 and ctype == "text/html"
assert isinstance(body, http.FileBody) and body.read() == b"<h1>ok</h1>"
assert headers["Cache-Control"] == "public, no-cache"
assert headers["ETag"].startswith('"')
status, ctype, body, headers304 = statics.response(
    "GET", "/", {"if-none-match": headers["ETag"]}
)
assert status == 304 and body == b"" and headers304["ETag"] == headers["ETag"]
assert statics.response("POST", "/") is None
assert statics.response("GET", "/missing") is None
assert http.sse_event({"seq": 2, "type": "packet", "data": {}}) == (
    "id: 2\nevent: packet\ndata: {}\n\n"
)


def dispatch(method, path, body, headers):
    path, query = http.split_path(path)
    if method == "GET" and path == "/hello":
        return http.json_response(200, {"ok": True})
    if method == "GET" and path == "/static":
        return statics.response(method, path, headers)
    if method == "POST" and path == "/echo":
        return 200, "text/plain", body
    return http.json_response(404, {"error": "not found"})


async def exchange(port, raw):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    status_line = await reader.readline()
    length = 0
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip())
    payload = await reader.readexactly(length) if length else b""
    writer.close()
    return status_line, payload


async def test_server():
    server, port = await start_on_free_port(
        lambda host, port: http.start_server(dispatch, host, port),
        "127.0.0.1",
        54323,
    )
    try:
        status_line, payload = await exchange(
            port, b"GET /hello HTTP/1.1\r\nHost: x\r\n\r\n"
        )
        assert b"200 OK" in status_line and b'"ok": true' in payload, (status_line, payload)
        status_line, payload = await exchange(
            port,
            b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\nhello",
        )
        assert b"200 OK" in status_line and payload == b"hello", (status_line, payload)
        status_line, payload = await exchange(
            port,
            b"GET /static HTTP/1.1\r\nHost: x\r\n\r\n",
        )
        assert b"200 OK" in status_line and payload == b"<h1>ok</h1>", (
            status_line,
            payload,
        )
    finally:
        server.close()
        try:
            await server.wait_closed()
        except Exception:
            pass


asyncio.run(test_server())
print("MicroPython HTTP smoke test: OK")
