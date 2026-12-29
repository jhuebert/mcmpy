"""Minimal async MQTT 3.1.1 client for connected MicroPython images.

Designed for small non-blocking bridges inside the asyncio device loop::

    from mcmpy import mqtt
    client = mqtt.Client("mqtts://broker.example:8883",
                         client_id="node", username="mesh", password="secret")
    await client.connect()
    await client.subscribe("mesh/outbox")
    while True:
        msg = await client.next_message()
        print(msg.topic, msg.payload)
        client.publish("mesh/state", b"online")
        await client.drain()

Supports QoS 0 publish/subscribe and incoming PUBLISH of any QoS (QoS 1/2
messages are acknowledged minimally with PUBACK/PUBREC/PUBCOMP). MQTT can run
over TCP (``mqtt://``, ``mqtts://``) or WebSocket binary frames (``ws://``,
``wss://``) for brokers that require the MQTT WebSocket transport. It avoids
the blocking ``umqtt`` API so it can share the device event loop with radio and
companion work.
"""

import struct

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import binascii
except ImportError:  # pragma: no cover
    binascii = None

try:
    import hashlib
except ImportError:  # pragma: no cover
    hashlib = None

try:
    import os
except ImportError:  # pragma: no cover
    os = None

from .util import _elapsed, _mono_ms as _now_ms

_X = 0
_DEFAULT_PORTS = {"mqtt": 1883, "mqtts": 8883, "ws": 80, "wss": 443}
_WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_WS_MAX_FRAME = 1024 * 1024


def _next_id():
    global _X
    _X = (_X + 1) & 0xFFFF
    if _X == 0:
        _X = 1
    return _X


class Message:
    __slots__ = ("topic", "payload")

    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload

    def __repr__(self):
        return "Message(topic=%r, payload=%r)" % (self.topic, self.payload)


def _utf8(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    else:
        value = bytes(value)
    return struct.pack(">H", len(value)) + value


def _remaining_length(n):
    out = bytearray()
    while True:
        digit = n & 0x7F
        n >>= 7
        if n:
            digit |= 0x80
        out.append(digit)
        if not n:
            break
    return bytes(out)


def parse_endpoint(url):
    """Return endpoint details for an MQTT or MQTT-over-WebSocket URL.

    The result has ``host``, ``port``, ``tls``, ``websocket`` and ``path``.
    ``mqtt://`` and ``mqtts://`` use port 1883/8883; ``ws://`` and ``wss://``
    use 80/443 and default to the root WebSocket path.
    """
    if not isinstance(url, str):
        raise ValueError("MQTT URL must be a string")
    text = url.strip()
    if "://" not in text:
        text = "mqtt://" + text
    scheme, rest = text.split("://", 1)
    scheme = scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise ValueError("unsupported MQTT URL scheme %r" % (scheme,))
    websocket = scheme in ("ws", "wss")
    authority = rest
    path = "/"
    if "/" in rest:
        authority, tail = rest.split("/", 1)
        if websocket:
            path = "/" + tail
        elif tail:
            raise ValueError("TCP MQTT URLs must not include a path")
    if not authority:
        raise ValueError("MQTT URL missing host")
    host = authority
    port = _DEFAULT_PORTS[scheme]
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise ValueError("invalid IPv6 MQTT URL")
        host = authority[1:end]
        tail = authority[end + 1 :]
        if tail.startswith(":"):
            port_s = tail[1:]
            if not port_s.isdigit():
                raise ValueError("invalid MQTT URL port")
            port = int(port_s)
        elif tail:
            raise ValueError("invalid IPv6 MQTT URL")
    elif ":" in authority:
        host, port_s = authority.rsplit(":", 1)
        if not port_s.isdigit():
            raise ValueError("invalid MQTT URL port")
        port = int(port_s)
    if not host or any(ord(ch) <= 32 for ch in host):
        raise ValueError("invalid MQTT URL host")
    if port < 1 or port > 65535:
        raise ValueError("invalid MQTT URL port")
    if any(ord(ch) <= 32 for ch in path):
        raise ValueError("invalid MQTT WebSocket path")
    return {
        "host": host,
        "port": port,
        "tls": scheme in ("mqtts", "wss"),
        "websocket": websocket,
        "path": path,
    }


def parse_url(url):
    """Return (host, port, use_tls) for mqtt, mqtts, ws or wss URLs."""
    endpoint = parse_endpoint(url)
    return endpoint["host"], endpoint["port"], endpoint["tls"]


async def _read_exact(reader, n):
    if n == 0:
        return b""
    if hasattr(reader, "readexactly"):
        return await reader.readexactly(n)
    out = bytearray()
    while len(out) < n:
        chunk = await reader.read(n - len(out))
        if not chunk:
            raise OSError("connection closed")
        out.extend(chunk)
    return bytes(out)


def _random_bytes(count):
    if os is not None and hasattr(os, "urandom"):
        return bytes(os.urandom(count))
    # Ports without urandom still need unpredictable WebSocket mask and
    # handshake keys; mix the monotonic clock with a counter.
    global _X
    out = bytearray()
    while len(out) < count:
        _X = (_X * 1103515245 + 12345 + _now_ms()) & 0xFFFFFFFF
        out.append((_X >> 16) & 0xFF)
    return bytes(out)


def _b64_standard(data):
    return binascii.b2a_base64(data).strip().decode()


def _ws_frame(opcode, payload=b""):
    payload = bytes(payload or b"")
    n = len(payload)
    header = bytearray((0x80 | (opcode & 0x0F),))
    if n < 126:
        header.append(0x80 | n)
    elif n <= 0xFFFF:
        header.append(0x80 | 126)
        header.extend(struct.pack(">H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack(">Q", n))
    mask = _random_bytes(4)
    header.extend(mask)
    masked = bytearray(n)
    for i, value in enumerate(payload):
        masked[i] = value ^ mask[i & 3]
    return bytes(header) + bytes(masked)


class _WebSocketStream:
    """Byte stream over RFC 6455 binary frames for MQTT over WebSocket."""

    def __init__(self, reader, writer):
        self._reader = reader
        self._writer = writer
        self._buffer = bytearray()
        self._closed = False

    async def _send_control(self, opcode, payload=b""):
        if self._closed:
            return
        self._writer.write(_ws_frame(opcode, payload))
        try:
            await self._writer.drain()
        except Exception:
            pass

    async def _read_frame(self):
        head = await _read_exact(self._reader, 2)
        first, second = head[0], head[1]
        if second & 0x80:
            raise OSError("WebSocket server frame must not be masked")
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", await _read_exact(self._reader, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", await _read_exact(self._reader, 8))[0]
        if length > _WS_MAX_FRAME:
            raise OSError("WebSocket frame too large")
        if opcode >= 8:
            if not (first & 0x80) or length > 125:
                raise OSError("invalid WebSocket control frame")
        payload = await _read_exact(self._reader, length) if length else b""
        if opcode == 0x9:  # ping -> pong with the same payload
            await self._send_control(0xA, payload)
            return b""
        if opcode == 0xA:  # pong
            return b""
        if opcode == 0x8:  # close
            await self._send_control(0x8, payload[:2])
            self._closed = True
            raise OSError("WebSocket connection closed")
        if opcode not in (0x0, 0x1, 0x2):
            raise OSError("unsupported WebSocket opcode")
        return payload

    async def read(self, count):
        if count <= 0:
            return b""
        while not self._buffer:
            chunk = await self._read_frame()
            if chunk:
                self._buffer.extend(chunk)
        n = min(count, len(self._buffer))
        out = bytes(self._buffer[:n])
        del self._buffer[:n]
        return out

    def write(self, data):
        if self._closed:
            raise OSError("WebSocket connection closed")
        self._writer.write(_ws_frame(0x2, data))

    async def drain(self):
        await self._writer.drain()

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._writer.write(_ws_frame(0x8, b""))
            except Exception:
                pass
        try:
            self._writer.close()
        except Exception:
            pass

    async def wait_closed(self):
        wait = getattr(self._writer, "wait_closed", None)
        if wait is not None:
            await wait()


async def _ws_connect(reader, writer, host, port, path, default_port):
    key = _b64_standard(_random_bytes(16))
    host_header = host if default_port == port else "%s:%d" % (host, port)
    if ":" in host and not host.startswith("["):
        host_header = "[%s]" % host if default_port == port else "[%s]:%d" % (host, port)
    request = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Protocol: mqtt\r\n\r\n"
        % (path, host_header, key)
    )
    writer.write(request.encode())
    await writer.drain()
    raw = bytearray()
    while b"\r\n\r\n" not in raw:
        raw.extend(await _read_exact(reader, 1))
        if len(raw) > 8192:
            raise OSError("WebSocket handshake response too large")
    lines = bytes(raw).decode("utf-8", "replace").split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) < 2 or parts[0] not in ("HTTP/1.1", "HTTP/1.0") or parts[1] != "101":
        raise OSError("WebSocket upgrade refused: %s" % (lines[0],))
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
    if headers.get("upgrade", "").lower() != "websocket":
        raise OSError("WebSocket upgrade missing Upgrade header")
    if "upgrade" not in headers.get("connection", "").lower():
        raise OSError("WebSocket upgrade missing Connection header")
    protocol = headers.get("sec-websocket-protocol", "")
    if protocol and protocol.lower() != "mqtt":
        raise OSError("WebSocket broker selected unsupported protocol %r" % (protocol,))
    accept = headers.get("sec-websocket-accept", "")
    if not accept:
        raise OSError("WebSocket upgrade missing Sec-WebSocket-Accept")
    if hashlib is not None and hasattr(hashlib, "sha1"):
        expected = _b64_standard(hashlib.sha1((key + _WS_GUID.decode()).encode()).digest())
        if accept != expected:
            raise OSError("invalid WebSocket accept key")
    return _WebSocketStream(reader, writer)


def _ssl_argument(ssl_arg, verify_tls):
    if ssl_arg is not None and ssl_arg is not True:
        return ssl_arg
    try:
        import ssl as _ssl
    except Exception:
        return ssl_arg
    if verify_tls:
        if hasattr(_ssl, "create_default_context"):
            return _ssl.create_default_context()
        return True
    if hasattr(_ssl, "_create_unverified_context"):
        return _ssl._create_unverified_context()
    if hasattr(_ssl, "SSLContext"):
        protocol = getattr(_ssl, "PROTOCOL_TLS_CLIENT", None)
        if protocol is None:
            protocol = getattr(_ssl, "PROTOCOL_TLS", None)
        ctx = _ssl.SSLContext(protocol)
        if hasattr(ctx, "check_hostname"):
            ctx.check_hostname = False
        ctx.verify_mode = getattr(_ssl, "CERT_NONE", 0)
        return ctx
    return True


async def _await(coro, timeout_ms=None):
    """Await with a timeout, returning None when it expires."""
    if timeout_ms is None or not hasattr(asyncio, "wait_for"):
        return await coro
    try:
        return await asyncio.wait_for(coro, timeout_ms / 1000.0)
    except Exception as exc:
        if type(exc).__name__ in ("TimeoutError", "CancelledError"):
            return None
        if "timeout" in str(exc).lower():
            return None
        raise


class Client:
    """Async MQTT 3.1.1 client with QoS 0 publish/subscribe."""

    def __init__(
        self,
        url,
        client_id=None,
        username=None,
        password=None,
        keepalive=60,
        ssl=None,
        clean_session=True,
        verify_tls=True,
    ):
        self.url = url
        self._endpoint = parse_endpoint(url)
        self.host = self._endpoint["host"]
        self.port = self._endpoint["port"]
        self.use_tls = self._endpoint["tls"]
        self.use_ws = self._endpoint["websocket"]
        self.ws_path = self._endpoint["path"]
        self.client_id = client_id or ("mcmpy-%08x" % (_now_ms() & 0xFFFFFFFF))
        self.username = username
        self.password = password
        self.keepalive = int(keepalive)
        self.ssl = ssl
        self.verify_tls = bool(verify_tls)
        self.clean_session = bool(clean_session)
        self._reader = None
        self._writer = None
        self.connected = False
        self._messages = []
        self._last_tx = 0

    # -- wire helpers ------------------------------------------------------

    def _build_connect(self):
        flags = 0x02 if self.clean_session else 0x00
        payload = bytearray()
        payload.extend(_utf8(self.client_id))
        if self.username is not None:
            flags |= 0x80
            payload.extend(_utf8(self.username))
        if self.password is not None:
            flags |= 0x40
            payload.extend(_utf8(self.password))
        var = _utf8("MQTT") + bytes((4, flags)) + struct.pack(">H", self.keepalive)
        body = var + bytes(payload)
        return b"\x10" + _remaining_length(len(body)) + body

    def _build_publish(self, topic, payload, retain=False):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        else:
            payload = bytes(payload or b"")
        body = _utf8(topic) + payload
        first = 0x30 | (0x01 if retain else 0x00)
        return bytes((first,)) + _remaining_length(len(body)) + body

    def _write(self, data):
        if not self.connected or self._writer is None:
            raise OSError("MQTT client not connected")
        self._writer.write(data)
        self._last_tx = _now_ms()

    # -- connection lifecycle ---------------------------------------------

    async def _connect_once(self):
        kwargs = {}
        if self.use_tls:
            kwargs["ssl"] = _ssl_argument(self.ssl, self.verify_tls)
        reader, writer = await asyncio.open_connection(self.host, self.port, **kwargs)
        self._reader = reader
        self._writer = writer
        if self.use_ws:
            ws = await _ws_connect(
                reader,
                writer,
                self.host,
                self.port,
                self.ws_path,
                443 if self.use_tls else 80,
            )
            self._reader = ws
            self._writer = ws
        self._writer.write(self._build_connect())
        await self._writer.drain()
        self._last_tx = _now_ms()
        pkt_type, _flags, body = await self._read_packet()
        if pkt_type != 2 or len(body) < 2:
            raise OSError("invalid MQTT CONNACK")
        if body[1] != 0:
            raise OSError("MQTT connection refused (code %d)" % body[1])
        self.connected = True

    async def connect(self, timeout_ms=None):
        if asyncio is None:
            raise RuntimeError("asyncio is required for MQTT")
        try:
            coro = self._connect_once()
            if timeout_ms is not None and hasattr(asyncio, "wait_for"):
                await asyncio.wait_for(coro, timeout_ms / 1000.0)
            else:
                await coro
        except Exception:
            await self._close_transport()
            raise
        return True

    async def _close_transport(self):
        self.connected = False
        writer = self._writer
        self._writer = None
        self._reader = None
        if writer is not None:
            try:
                writer.close()
            except Exception:
                pass
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def disconnect(self):
        if self.connected:
            try:
                self._writer.write(b"\xe0\x00")
                await self._writer.drain()
            except Exception:
                pass
        await self._close_transport()

    async def _read_packet(self):
        head = await _read_exact(self._reader, 1)
        remaining = 0
        multiplier = 1
        for _ in range(4):
            b = (await _read_exact(self._reader, 1))[0]
            remaining += (b & 0x7F) * multiplier
            if not (b & 0x80):
                break
            multiplier <<= 7
        body = await _read_exact(self._reader, remaining)
        return head[0] >> 4, head[0] & 0x0F, body

    async def ping(self, timeout_ms=None):
        """Send PINGREQ and wait for PINGRESP, detecting a dead connection.

        The client must own its read loop: the call consumes and handles any
        incoming packets until the ping response arrives. On timeout or
        transport failure the connection is closed and ``OSError`` is raised.
        """
        if not self.connected or self._writer is None:
            raise OSError("MQTT client not connected")
        try:
            self._writer.write(b"\xc0\x00")
            await self._writer.drain()
            self._last_tx = _now_ms()
            while True:
                result = await _await(self._read_packet(), timeout_ms)
                if result is None:
                    raise OSError("MQTT ping timed out")
                pkt_type, flags, body = result
                if pkt_type == 13:
                    return True
                self._handle_packet(pkt_type, flags, body)
        except Exception:
            await self._close_transport()
            raise

    # -- publish / subscribe ----------------------------------------------

    def _queue_publish_packet(self, topic, payload, retain):
        self._write(self._build_publish(topic, payload, retain))

    def publish(self, topic, payload=b"", retain=False):
        """Queue a QoS 0 PUBLISH; call ``await client.drain()`` afterwards."""
        self._queue_publish_packet(topic, payload, retain)
        return True

    async def publish_async(self, topic, payload=b"", retain=False):
        self._queue_publish_packet(topic, payload, retain)
        try:
            await self.drain()
        except Exception:
            await self._close_transport()
            raise
        return True

    async def drain(self):
        if self._writer is not None:
            await self._writer.drain()

    async def _send(self, data):
        self._write(data)
        await self.drain()

    async def subscribe(self, topic, qos=0):
        if qos not in (0, 1):
            raise ValueError("only QoS 0/1 subscribe is supported")
        packet_id = _next_id()
        body = struct.pack(">H", packet_id) + _utf8(topic) + bytes((qos,))
        await self._send(b"\x82" + _remaining_length(len(body)) + body)
        while True:
            pkt_type, flags, payload = await self._read_packet()
            if pkt_type == 9:
                if len(payload) < 3:
                    raise OSError("invalid SUBACK")
                if struct.unpack(">H", payload[:2])[0] == packet_id:
                    granted = payload[2]
                    if granted == 0x80:
                        raise OSError("MQTT subscription refused")
                    return granted
                continue
            self._handle_packet(pkt_type, flags, payload)

    # -- incoming messages -------------------------------------------------

    def _handle_packet(self, pkt_type, flags, body):
        if pkt_type == 3:  # PUBLISH
            if len(body) < 2:
                raise OSError("truncated PUBLISH")
            tlen = struct.unpack(">H", body[:2])[0]
            if 2 + tlen > len(body):
                raise OSError("truncated PUBLISH topic")
            topic = body[2 : 2 + tlen].decode("utf-8", "replace")
            pos = 2 + tlen
            qos = (flags >> 1) & 3
            packet_id = None
            if qos > 0:
                if pos + 2 > len(body):
                    raise OSError("truncated PUBLISH id")
                packet_id = struct.unpack(">H", body[pos : pos + 2])[0]
                pos += 2
            payload = bytes(body[pos:])
            self._messages.append(Message(topic, payload))
            if qos == 1 and packet_id is not None:
                self._writer.write(b"\x40\x02" + struct.pack(">H", packet_id))
            elif qos == 2 and packet_id is not None:
                self._writer.write(b"\x50\x02" + struct.pack(">H", packet_id))
            return True
        if pkt_type == 6 and len(body) >= 2:  # PUBREL -> PUBCOMP
            self._writer.write(b"\x70\x02" + body[:2])
            return False
        if pkt_type == 13:  # PINGRESP
            return False
        return False

    async def next_message(self, timeout_ms=None):
        """Wait for the next PUBLISH and return a ``Message`` (or None)."""
        if self._messages:
            return self._messages.pop(0)
        while True:
            if self.keepalive and self._last_tx:
                idle = _elapsed(self._last_tx, _now_ms())
                if idle > (self.keepalive * 500):
                    self._writer.write(b"\xc0\x00")
                    self._last_tx = _now_ms()
            result = await _await(self._read_packet(), timeout_ms)
            if result is None:
                return None
            pkt_type, flags, body = result
            self._handle_packet(pkt_type, flags, body)
            if self._messages:
                return self._messages.pop(0)
