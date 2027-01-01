# MicroPython unix-port smoke test for mcmpy.net HTTP client helpers.
import asyncio
import json
import sys

sys.path.insert(0, "sdk")

from _helpers import start_on_free_port
from mcmpy import net


async def handle(reader, writer):
    raw = b""
    while b"\r\n\r\n" not in raw:
        raw += await reader.read(1024)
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
        rest += await reader.read(1024)
    if path == "/json":
        payload = b'{"ok":true,"method":"%s"}' % method.encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )
        writer.write(b"%x\r\n" % len(payload) + payload + b"\r\n0\r\n\r\n")
    elif path == "/echo":
        payload = json.dumps({"body": rest[:length].decode(), "test": headers.get("x-test", "")}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: %d\r\nConnection: close\r\n\r\n" % len(payload)
            + payload
        )
    else:
        writer.write(
            b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n"
            b"Connection: close\r\n\r\n"
        )
    await writer.drain()
    writer.close()


async def main():
    async def start(host, port):
        return await asyncio.start_server(handle, host, port)

    server, port = await start_on_free_port(start, "127.0.0.1", 54331)
    base = "http://127.0.0.1:%d" % port
    try:
        doc = await net.http_get_json(base + "/json")
        assert doc["ok"] is True and doc["method"] == "GET", doc
        status, body = await net.http_request(
            "POST", base + "/echo", headers={"X-Test": "smoke"}, body=b"hello"
        )
        assert status == 200, status
        echoed = json.loads(body)
        assert echoed["body"] == "hello" and echoed["test"] == "smoke", echoed
        status, _body = await net.http_request("GET", base + "/status")
        assert status == 503, status
        try:
            await net.http_get_json(base + "/status")
            raise AssertionError("non-2xx accepted")
        except OSError:
            pass
    finally:
        server.close()
        try:
            await server.wait_closed()
        except Exception:
            pass


asyncio.run(main())
print("MicroPython net HTTP smoke test: OK")
