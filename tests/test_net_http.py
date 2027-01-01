import asyncio
import json
import unittest

from mcmpy import net


class NetHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []

        async def handle(reader, writer):
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                raw += chunk
            head, _, rest = raw.partition(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            method, path, _version = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" in line:
                    key, value = line.split(":", 1)
                    headers[key.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0"))
            while len(rest) < length:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                rest += chunk
            body = rest[:length]
            self.requests.append((method, path, headers, body))
            if path == "/chunked":
                payload = b'{"ok":true,"n":3}'
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                )
                writer.write(b"%x\r\n" % len(payload) + payload + b"\r\n0\r\n\r\n")
            elif path == "/json":
                payload = b'{"hello":"world"}'
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(payload)
                    + payload
                )
            elif path == "/status":
                writer.write(
                    b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 4\r\n"
                    b"Connection: close\r\n\r\nbusy"
                )
            elif path == "/large":
                payload = b"x" * 200
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 200\r\n"
                    b"Connection: close\r\n\r\n" + payload
                )
            elif path == "/echo":
                payload = json.dumps({
                    "method": method,
                    "path": path,
                    "test": headers.get("x-test", ""),
                    "user_agent": headers.get("user-agent", ""),
                    "accept_encoding": headers.get("accept-encoding", ""),
                    "connection": headers.get("connection", ""),
                    "body": body.decode(),
                }).encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(payload)
                    + payload
                )
            elif path == "/slow":
                await asyncio.sleep(0.2)
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                    b"Connection: close\r\n\r\nok"
                )
            else:
                writer.write(
                    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n"
                    b"Connection: close\r\n\r\n"
                )
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.base = "http://127.0.0.1:%d" % self.port

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def test_get_json_content_length_and_chunked(self):
        self.assertEqual(
            await net.http_get_json(self.base + "/json", headers={"X-Test": "yes"}),
            {"hello": "world"},
        )
        self.assertEqual(
            await net.http_get_json(self.base + "/chunked"),
            {"ok": True, "n": 3},
        )
        req = self.requests[0]
        self.assertEqual(req[0], "GET")
        self.assertEqual(req[2].get("x-test"), "yes")
        self.assertEqual(req[2].get("accept-encoding"), "identity")
        self.assertEqual(req[2].get("connection"), "close")

    async def test_post_request_and_headers(self):
        status, body = await net.http_request(
            "POST",
            self.base + "/echo",
            headers={"X-Test": "post"},
            body=b"payload",
        )
        self.assertEqual(status, 200)
        doc = json.loads(body)
        self.assertEqual(doc["method"], "POST")
        self.assertEqual(doc["test"], "post")
        self.assertEqual(doc["body"], "payload")
        self.assertEqual(doc["connection"], "close")
        self.assertTrue(doc["user_agent"].startswith("mcmpy/"))

    async def test_errors_limits_and_timeout(self):
        with self.assertRaises(OSError) as ctx:
            await net.http_get_json(self.base + "/status")
        self.assertIn("503", str(ctx.exception))
        with self.assertRaises(OSError) as ctx:
            await net.http_request("GET", self.base + "/large", max_bytes=16)
        self.assertIn("too large", str(ctx.exception))
        with self.assertRaises(Exception):
            await net.http_request("GET", self.base + "/slow", timeout_ms=20)
        with self.assertRaises(ValueError):
            await net.http_request("GET", "ftp://example")
        with self.assertRaises(ValueError):
            await net.http_request("GET", "http://example:99999/")
        self.assertEqual(
            net.parse_http_url("https://example.com:8443/v1/chat"),
            (True, "example.com", 8443, "/v1/chat"),
        )
        self.assertEqual(
            net.parse_http_url("http://example.com"),
            (False, "example.com", 80, "/"),
        )


if __name__ == "__main__":
    unittest.main()
