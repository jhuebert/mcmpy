import asyncio
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

from mcmpy import http  # noqa: E402


class HttpHelperTests(unittest.TestCase):
    def test_split_path_query_and_fragment(self):
        path, query = http.split_path("/api/x?a=1&b=hello+world&c=%2F&flag#frag")
        self.assertEqual(path, "/api/x")
        self.assertEqual(query["a"], "1")
        self.assertEqual(query["b"], "hello world")
        self.assertEqual(query["c"], "/")
        self.assertEqual(query["flag"], "")
        self.assertEqual(http.split_path(""), ("/", {}))
        self.assertEqual(http.split_path("/x?bad=%ZZ"), ("/x", {"bad": "%ZZ"}))

    def test_json_helpers(self):
        status, ctype, body = http.json_response(200, {"ok": True})
        self.assertEqual((status, ctype), (200, "application/json"))
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertEqual(http.parse_json_body(b""), {})
        self.assertEqual(http.parse_json_body('{"a": 1}'), {"a": 1})
        with self.assertRaises(ValueError):
            http.parse_json_body(b"not json")
        with self.assertRaises(ValueError):
            http.parse_json_body(b"[1, 2]")

    def test_want_helpers_are_strict(self):
        data = {
            "name": "hilltop",
            "empty": "",
            "count": 3,
            "ratio": 1.5,
            "flag": True,
            "none": None,
        }
        self.assertEqual(http.want_str(data, "name", max_len=10), "hilltop")
        self.assertEqual(http.want_str(data, "missing", default="x"), "x")
        with self.assertRaises(ValueError):
            http.want_str(data, "missing", required=True)
        with self.assertRaises(ValueError):
            http.want_str(data, "name", max_len=3)
        with self.assertRaises(ValueError):
            http.want_str(data, "empty", allow_empty=False)
        with self.assertRaises(ValueError):
            http.want_str(data, "none")
        with self.assertRaises(ValueError):
            http.want_str(data, "count")

        self.assertEqual(http.want_int(data, "count", min=1, max=5), 3)
        self.assertEqual(http.want_int(data, "missing", default=0), 0)
        with self.assertRaises(ValueError):
            http.want_int(data, "count", min=4)
        with self.assertRaises(ValueError):
            http.want_int(data, "count", max=2)
        with self.assertRaises(ValueError):
            http.want_int(data, "flag")
        with self.assertRaises(ValueError):
            http.want_int(data, "ratio")
        with self.assertRaises(ValueError):
            http.want_int(data, "missing", required=True)

        self.assertEqual(http.want_float(data, "ratio", min=0.0, max=2.0), 1.5)
        with self.assertRaises(ValueError):
            http.want_float(data, "name")
        with self.assertRaises(ValueError):
            http.want_float(data, "flag")

        self.assertIs(http.want_bool(data, "flag"), True)
        self.assertIs(http.want_bool(data, "missing", default=False), False)
        with self.assertRaises(ValueError):
            http.want_bool(data, "count")
        with self.assertRaises(ValueError):
            http.want_bool(data, "missing", required=True)

    def test_header_bearer_and_cookie_helpers(self):
        self.assertEqual(
            http.header({"X-Test": "yes"}, "x-test"), "yes"
        )
        self.assertIsNone(http.header({}, "x-test"))
        self.assertEqual(
            http.bearer_token({"Authorization": "Bearer abc.def"}), "abc.def"
        )
        self.assertEqual(
            http.bearer_token({"authorization": "bearer token"}), "token"
        )
        self.assertEqual(http.bearer_token({"authorization": "Basic abc"}), "")
        self.assertEqual(http.bearer_token({}), "")
        self.assertEqual(http.cookie({"Cookie": "a=1; session=abc"}, "session"), "abc")
        self.assertEqual(http.cookie({}, "session"), "")

    def test_static_files_whitelist_and_cache(self):
        tmp = tempfile.mkdtemp(prefix="mcmpy-http-")
        try:
            with open(os.path.join(tmp, "index.html"), "wb") as f:
                f.write(b"<h1>hi</h1>")
            with open(os.path.join(tmp, "style.css"), "wb") as f:
                f.write(b"body{}")
            files = http.StaticFiles(
                tmp,
                {
                    "/": ("index.html", "text/html"),
                    "/style.css": "style.css",
                },
            )
            status, ctype, payload, headers = files.response("GET", "/")
            self.assertEqual((status, ctype), (200, "text/html"))
            self.assertIsInstance(payload, http.FileBody)
            self.assertEqual(payload.read(), b"<h1>hi</h1>")
            self.assertIn("ETag", headers)
            self.assertEqual(headers["Cache-Control"], "public, no-cache")
            self.assertNotIn("Content-Encoding", headers)

            status, ctype, payload, headers = files.response("HEAD", "/style.css")
            self.assertEqual((status, ctype), (200, "text/css"))
            self.assertEqual(payload.read(), b"body{}")
            etag = headers["ETag"]
            status, _ctype, payload, headers = files.response(
                "GET", "/style.css", {"if-none-match": etag}
            )
            self.assertEqual((status, payload), (304, b""))
            self.assertEqual(headers["ETag"], etag)
            self.assertNotIn("Content-Encoding", headers)
            status, _ctype, _payload, _headers = files.response(
                "GET", "/style.css", {"If-None-Match": 'W/' + etag + ', "other"'}
            )
            self.assertEqual(status, 304)
            status, _ctype, _payload, _headers = files.response(
                "GET", "/style.css", {"if-none-match": "*"}
            )
            self.assertEqual(status, 304)
            status, _ctype, _payload, _headers = files.response(
                "GET", "/style.css", {"if-none-match": '"other"'}
            )
            self.assertEqual(status, 200)
            self.assertIsNone(files.response("POST", "/"))
            self.assertIsNone(files.response("GET", "/missing.css"))
            self.assertIsNone(files.response("GET", "/../secret"))

            cached = http.StaticFiles(tmp, {"/": "index.html"}, cache=True)
            self.assertEqual(cached.response("GET", "/")[2], b"<h1>hi</h1>")
            with open(os.path.join(tmp, "index.html"), "wb") as f:
                f.write(b"changed")
            self.assertEqual(cached.response("GET", "/")[2], b"<h1>hi</h1>")
            with open(os.path.join(tmp, "only.txt"), "wb") as f:
                f.write(b"txt")
            self.assertEqual(
                http.StaticFiles(tmp, {"/": "only.txt"}).response("GET", "/")[1],
                "text/plain",
            )
            self.assertEqual(http.content_type("archive.bin"), "application/octet-stream")
            missing = http.StaticFiles(tmp, {"/gone": "gone.html"})
            self.assertIsNone(missing.response("GET", "/gone"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_static_files_from_manifest(self):
        tmp = tempfile.mkdtemp(prefix="mcmpy-http-manifest-")
        try:
            os.makedirs(os.path.join(tmp, "fonts"))
            with open(os.path.join(tmp, "app.json"), "w") as f:
                json.dump(
                    {
                        "id": "demo",
                        "abstract": True,
                        "files": [
                            {"path": "__init__.py"},
                            {"path": "main.py"},
                            {"path": "index.html", "compress": True},
                            {"path": "style.css", "compress": True},
                            {"path": "favicon.svg"},
                            {"path": "fonts/test.woff2"},
                            {"path": "fonts/LICENSE.txt"},
                        ],
                    },
                    f,
                )
            for name, data in (
                ("index.html", b"<h1>demo</h1>"),
                ("style.css", b"body{}"),
                ("favicon.svg", b"<svg></svg>"),
                ("fonts/test.woff2", b"wOF2"),
                ("fonts/LICENSE.txt", b"license"),
                ("main.py", b"def setup(app): pass"),
                ("__init__.py", b""),
            ):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(data)
            files = http.StaticFiles(tmp)
            self.assertEqual(files.response("GET", "/")[0], 200)
            self.assertEqual(files.response("GET", "/")[2].read(), b"<h1>demo</h1>")
            self.assertEqual(files.response("GET", "/index.html")[1], "text/html")
            self.assertEqual(files.response("GET", "/style.css")[1], "text/css")
            self.assertEqual(files.response("GET", "/favicon.svg")[1], "image/svg+xml")
            self.assertEqual(files.response("GET", "/favicon.ico")[1], "image/svg+xml")
            self.assertEqual(files.response("GET", "/fonts/test.woff2")[1], "font/woff2")
            self.assertEqual(files.response("GET", "/fonts/LICENSE.txt")[1], "text/plain")
            self.assertIsNone(files.response("GET", "/main.py"))
            self.assertIsNone(files.response("GET", "/app.json"))
            self.assertIsNone(files.response("GET", "/missing"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_static_files_caches_resolution_etag_and_size(self):
        tmp = tempfile.mkdtemp(prefix="mcmpy-http-static-cache-")
        try:
            raw = b"body{color:red}" * 100
            packed = gzip.compress(raw, mtime=0)
            with open(os.path.join(tmp, "style.css.gz"), "wb") as f:
                f.write(packed)
            files = http.StaticFiles(tmp, {"/style.css": "style.css"})
            with mock.patch.object(
                http._storage, "stat_info", wraps=http._storage.stat_info
            ) as stat_info:
                status, _ctype, payload, headers = files.response("GET", "/style.css")
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Encoding"], "gzip")
                self.assertEqual(payload.size, len(packed))
                etag = headers["ETag"]
                self.assertEqual(stat_info.call_count, 1)
                with mock.patch.object(
                    http, "_etag_file", side_effect=AssertionError("rehashed")
                ):
                    status, _ctype, payload, cached_headers = files.response(
                        "GET", "/style.css", {"if-none-match": etag}
                    )
                    self.assertEqual((status, payload), (304, b""))
                    self.assertEqual(cached_headers["ETag"], etag)
                    status, _ctype, payload, cached_headers = files.response(
                        "GET", "/style.css"
                    )
                    self.assertEqual(status, 200)
                    self.assertEqual(cached_headers["ETag"], etag)
                    self.assertEqual(payload.size, len(packed))
                    self.assertEqual(payload.read(), packed)
                self.assertEqual(stat_info.call_count, 1)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_static_files_gzip_and_etag_change(self):
        tmp = tempfile.mkdtemp(prefix="mcmpy-http-gz-")
        try:
            raw = b"body{color:red}" * 1000
            packed = gzip.compress(raw, mtime=0)
            with open(os.path.join(tmp, "style.css"), "wb") as f:
                f.write(b"stale plain")
            with open(os.path.join(tmp, "style.css.gz"), "wb") as f:
                f.write(packed)
            files = http.StaticFiles(tmp, {"/style.css": ("style.css", "text/css")})
            status, ctype, payload, headers = files.response("GET", "/style.css")
            self.assertEqual((status, ctype), (200, "text/css"))
            self.assertEqual(headers["Content-Encoding"], "gzip")
            self.assertEqual(payload.size, len(packed))
            self.assertEqual(payload.read(), packed)
            self.assertEqual(gzip.decompress(payload.read()), raw)
            etag = headers["ETag"]
            status, _ctype, payload, headers = files.response(
                "GET", "/style.css", {"if-none-match": etag}
            )
            self.assertEqual((status, payload), (304, b""))
            self.assertNotIn("Content-Encoding", headers)

            with open(os.path.join(tmp, "style.css.gz"), "wb") as f:
                f.write(gzip.compress(raw + b"x", mtime=0))
            changed = http.StaticFiles(tmp, {"/style.css": ("style.css", "text/css")})
            status, _ctype, _payload, headers = changed.response("GET", "/style.css")
            self.assertEqual(status, 200)
            self.assertNotEqual(headers["ETag"], etag)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_sse_event_and_stream(self):
        self.assertEqual(
            http.sse_event({"seq": 7, "type": "packet", "data": {"a": 1}}),
            'id: 7\nevent: packet\ndata: {"a": 1}\n\n',
        )

        class Transport:
            def __init__(self):
                self.closing = False

            def is_closing(self):
                return self.closing

        class Writer:
            def __init__(self):
                self.transport = Transport()
                self.data = bytearray()
                self.drains = 0

            def write(self, data):
                self.data.extend(data)

            async def drain(self):
                self.drains += 1

        async def run():
            writer = Writer()
            calls = []

            def events_after(since, limit):
                calls.append(since)
                if len(calls) == 1:
                    return [{"seq": 1, "type": "message", "data": {"x": 1}}]
                writer.transport.closing = True
                return []

            await http.stream_events(writer, events_after, since=0, ping_polls=1)
            return writer, calls

        writer, calls = asyncio.run(run())
        text = writer.data.decode()
        self.assertIn("HTTP/1.1 200 OK", text)
        self.assertIn("Content-Type: text/event-stream", text)
        self.assertIn("id: 1\nevent: message", text)
        self.assertIn(": ping\n\n", text)
        self.assertGreaterEqual(writer.drains, 2)
        self.assertEqual(len(calls), 2)

    def test_server_roundtrip_head_auth_limits_and_stream(self):
        calls = []
        closed = []

        def dispatch(method, path, body, headers):
            calls.append((method, path, body))
            path, query = http.split_path(path)
            if path == "/hello":
                return http.json_response(200, {"ok": True})
            if path == "/auth":
                return http.json_response(401, {"error": "unauthorized"})
            if path == "/echo" and method == "POST":
                return 200, "text/plain", body
            return http.json_response(404, {"error": "not found"})

        streamed = []

        async def stream(method, path, headers, writer):
            path_only, _query = http.split_path(path)
            if method == "GET" and path_only == "/hooked":
                await http.write_response(writer, 200, "text/plain", b"hooked")
                return True
            return False

        async def on_close():
            closed.append(1)

        async def run():
            server = await http.start_server(
                dispatch,
                "127.0.0.1",
                0,
                max_body=16,
                stream=stream,
                on_close=on_close,
            )
            port = server.sockets[0].getsockname()[1]
            try:
                async def exchange(raw):
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.write(raw)
                    await writer.drain()
                    data = await reader.read()
                    writer.close()
                    return data

                data = await exchange(b"GET /hello HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertIn(b'{"ok": true}', data)
                self.assertIn(b"Connection: close", data)

                data = await exchange(b"HEAD /hello HTTP/1.1\r\nHost: x\r\n\r\n")
                head, _, body = data.partition(b"\r\n\r\n")
                self.assertIn(b"200 OK", head)
                self.assertEqual(body, b"")

                data = await exchange(b"GET /auth HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"401 Unauthorized", data)
                self.assertNotIn(b"WWW-Authenticate", data)

                payload = b"hello"
                data = await exchange(
                    b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\n\r\n" + payload
                )
                self.assertIn(b"200 OK", data)
                self.assertTrue(data.endswith(b"hello"))

                data = await exchange(
                    b"POST /echo HTTP/1.1\r\nHost: x\r\nContent-Length: 17\r\n\r\n" + b"x" * 17
                )
                self.assertIn(b"400 Bad Request", data)
                self.assertIn(b"request body too large", data)

                data = await exchange(b"GET /hooked HTTP/1.1\r\nHost: x\r\n\r\n")
                self.assertIn(b"200 OK", data)
                self.assertTrue(data.endswith(b"hooked"))
                streamed.append(1)
                await asyncio.sleep(0.05)
            finally:
                server.close()
                try:
                    await asyncio.wait_for(server.wait_closed(), 3)
                except Exception:
                    pass

        asyncio.run(run())
        self.assertEqual(streamed, [1])
        self.assertGreaterEqual(len(closed), 6)
        self.assertFalse(any(path == "/hooked" for _method, path, _body in calls))

    def test_static_http_gzip_etag_and_stream(self):
        tmp = tempfile.mkdtemp(prefix="mcmpy-http-stream-")
        try:
            raw = (b"0123456789abcdef" * 700)
            packed = gzip.compress(raw, mtime=0)
            with open(os.path.join(tmp, "app.js.gz"), "wb") as f:
                f.write(packed)
            files = http.StaticFiles(tmp, {"/app.js": ("app.js", "application/javascript")})

            def dispatch(method, path, body, headers):
                result = files.response(method, path, headers)
                if result is None:
                    return http.json_response(404, {"error": "not found"})
                return result

            async def run():
                server = await http.start_server(dispatch, "127.0.0.1", 0)
                port = server.sockets[0].getsockname()[1]
                try:
                    async def request(raw_request):
                        reader, writer = await asyncio.open_connection("127.0.0.1", port)
                        writer.write(raw_request)
                        await writer.drain()
                        data = await reader.read()
                        writer.close()
                        return data

                    data = await request(
                        b"GET /app.js HTTP/1.1\r\nHost: x\r\n\r\n"
                    )
                    head, _, body = data.partition(b"\r\n\r\n")
                    self.assertIn(b"200 OK", head)
                    self.assertIn(b"Content-Encoding: gzip", head)
                    self.assertIn(b"Content-Length: " + str(len(packed)).encode(), head)
                    self.assertIn(b"Cache-Control: public, no-cache", head)
                    self.assertNotIn(b"Cache-Control: no-store", head)
                    self.assertIn(b"ETag: \"", head)
                    self.assertEqual(body, packed)
                    line = [line for line in head.split(b"\r\n") if line.startswith(b"ETag: ")][0]
                    etag = line.split(b": ", 1)[1].decode()

                    data = await request(
                        b"GET /app.js HTTP/1.1\r\nHost: x\r\nIf-None-Match: "
                        + etag.encode() + b"\r\n\r\n"
                    )
                    head, _, body = data.partition(b"\r\n\r\n")
                    self.assertIn(b"304 Not Modified", head)
                    self.assertIn(b"ETag: ", head)
                    self.assertNotIn(b"Content-Length", head)
                    self.assertNotIn(b"Content-Encoding", head)
                    self.assertEqual(body, b"")

                    data = await request(
                        b"HEAD /app.js HTTP/1.1\r\nHost: x\r\n\r\n"
                    )
                    head, _, body = data.partition(b"\r\n\r\n")
                    self.assertIn(b"200 OK", head)
                    self.assertIn(b"Content-Encoding: gzip", head)
                    self.assertIn(b"Content-Length: " + str(len(packed)).encode(), head)
                    self.assertEqual(body, b"")
                finally:
                    server.close()
                    try:
                        await asyncio.wait_for(server.wait_closed(), 3)
                    except Exception:
                        pass

            asyncio.run(run())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_streaming_helpers_on_unavailable_asyncio(self):
        old = http.asyncio
        http.asyncio = None
        try:
            async def run():
                with self.assertRaises(RuntimeError):
                    await http.start_server(lambda *a: None)
            asyncio.run(run())
        finally:
            http.asyncio = old


if __name__ == "__main__":
    unittest.main()
