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
messages are acknowledged minimally with PUBACK/PUBREC/PUBCOMP).  It avoids
the blocking ``umqtt`` API so it can share the device event loop with radio
and companion work.
"""

import struct

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import time
except ImportError:  # pragma: no cover
    time = None

_X = 0


def _next_id():
    global _X
    _X = (_X + 1) & 0xFFFF
    if _X == 0:
        _X = 1
    return _X


def _now_ms():
    if time is None:
        return 0
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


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


def parse_url(url):
    """Return (host, port, use_tls) for mqtt:// or mqtts:// URLs."""
    if "://" not in url:
        url = "mqtt://" + url
    scheme, rest = url.split("://", 1)
    scheme = scheme.lower()
    if scheme not in ("mqtt", "mqtts"):
        raise ValueError("unsupported MQTT URL scheme %r" % (scheme,))
    if "/" in rest:
        rest = rest.split("/", 1)[0]
    host = rest
    port = 1883 if scheme == "mqtt" else 8883
    if rest.startswith("["):
        end = rest.find("]")
        if end < 0:
            raise ValueError("invalid IPv6 MQTT URL")
        host = rest[1:end]
        tail = rest[end + 1 :]
        if tail.startswith(":"):
            port = int(tail[1:])
    elif ":" in rest:
        host, port_s = rest.rsplit(":", 1)
        if port_s:
            port = int(port_s)
    if not host:
        raise ValueError("MQTT URL missing host")
    return host, port, scheme == "mqtts"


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
    ):
        self.url = url
        self.host, self.port, self.use_tls = parse_url(url)
        self.client_id = client_id or ("mcmpy-%08x" % (_now_ms() & 0xFFFFFFFF))
        self.username = username
        self.password = password
        self.keepalive = int(keepalive)
        self.ssl = ssl
        self.clean_session = bool(clean_session)
        self._reader = None
        self._writer = None
        self.connected = False
        self._messages = []
        self._last_tx = 0
        self._pending_subacks = {}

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

    async def connect(self, timeout_ms=None):
        if asyncio is None:
            raise RuntimeError("asyncio is required for MQTT")
        kwargs = {}
        if self.use_tls:
            ssl_arg = self.ssl
            if ssl_arg is None or ssl_arg is True:
                try:
                    import ssl as _ssl

                    if hasattr(_ssl, "create_default_context"):
                        ssl_arg = _ssl.create_default_context()
                    else:
                        ssl_arg = True
                except Exception:
                    ssl_arg = True
            kwargs["ssl"] = ssl_arg
        coro = asyncio.open_connection(self.host, self.port, **kwargs)
        if timeout_ms is not None and hasattr(asyncio, "wait_for"):
            self._reader, self._writer = await asyncio.wait_for(coro, timeout_ms / 1000.0)
        else:
            self._reader, self._writer = await coro
        try:
            self._writer.write(self._build_connect())
            await self._writer.drain()
            self._last_tx = _now_ms()
            pkt_type, _flags, body = await self._read_packet()
            if pkt_type != 2 or len(body) < 2:
                raise OSError("invalid MQTT CONNACK")
            if body[1] != 0:
                raise OSError("MQTT connection refused (code %d)" % body[1])
            self.connected = True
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

    # -- publish / subscribe ----------------------------------------------

    def _queue_publish_packet(self, topic, payload, retain):
        self._write(self._build_publish(topic, payload, retain))

    def publish(self, topic, payload=b"", retain=False):
        """Queue a QoS 0 PUBLISH; call ``await client.drain()`` afterwards."""
        self._queue_publish_packet(topic, payload, retain)
        return True

    async def publish_async(self, topic, payload=b"", retain=False):
        self._queue_publish_packet(topic, payload, retain)
        await self.drain()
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
                idle = _now_ms() - self._last_tx
                if hasattr(time, "ticks_diff"):
                    idle = time.ticks_diff(_now_ms(), self._last_tx)
                if idle > (self.keepalive * 500):
                    self._writer.write(b"\xc0\x00")
                    self._last_tx = _now_ms()
            coro = self._read_packet()
            try:
                if timeout_ms is not None and hasattr(asyncio, "wait_for"):
                    pkt_type, flags, body = await asyncio.wait_for(coro, timeout_ms / 1000.0)
                else:
                    pkt_type, flags, body = await coro
            except Exception as exc:
                if timeout_ms is not None and type(exc).__name__ in ("TimeoutError", "CancelledError"):
                    return None
                if timeout_ms is not None and "timeout" in str(exc).lower():
                    return None
                raise
            self._handle_packet(pkt_type, flags, body)
            if self._messages:
                return self._messages.pop(0)
