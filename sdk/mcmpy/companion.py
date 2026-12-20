"""Transport-agnostic companion service (native JSON-lines protocol).

A CompanionSession turns a Runtime into a remote endpoint over any line-oriented
transport (TCP stream, BLE UART, in-memory pipe). The session layer is
independent of the transport and of the C kernel, so MeshCore-companion binary
framing can be added as another protocol front-end later.

Each request is one JSON line:
    {"id": 1, "cmd": "stats"}
Response:
    {"id": 1, "ok": true, "result": {...}}
Events (after subscribe):
    {"event": "packet", "kind": "rx", "data": {...}}
"""

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

try:
    import binascii

    def _hex(data):
        return binascii.hexlify(bytes(data)).decode()

    def _unhex(text):
        return binascii.unhexlify(text)

except ImportError:  # pragma: no cover
    def _hex(data):
        return bytes(data).hex()

    def _unhex(text):
        return bytes.fromhex(text)


from ._constants import API_VERSION, FLOOD, RAW_CUSTOM, VERSION
from ._model import Packet


def _dumps(obj):
    return json.dumps(obj).encode()


def _create_task(coro):
    try:
        return asyncio.create_task(coro)
    except AttributeError:  # pragma: no cover
        return asyncio.ensure_future(coro)


async def _sleep_ms(ms):
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


class StreamTransport:
    """Line transport over asyncio StreamReader/StreamWriter (CPython/MicroPython)."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    async def read_line(self):
        line = await self.reader.readline()
        if not line:
            return None
        if line.endswith(b"\n"):
            line = line[:-1]
        if line.endswith(b"\r"):
            line = line[:-1]
        return line

    async def write_line(self, line):
        self.writer.write(line + b"\n")
        await self.writer.drain()

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass


class MemoryTransport:
    """In-memory transport pair for tests and embedding (no sockets needed)."""

    def __init__(self, q_in, q_out):
        self._q_in = q_in
        self._q_out = q_out

    @staticmethod
    def pair():
        q1 = asyncio.Queue()
        q2 = asyncio.Queue()
        return MemoryTransport(q1, q2), MemoryTransport(q2, q1)

    async def read_line(self):
        line = await self._q_in.get()
        return line

    async def write_line(self, line):
        await self._q_out.put(line)

    def close(self):
        try:
            self._q_out.put_nowait(None)
        except Exception:
            pass


class CompanionSession:
    """One companion client session bound to a Runtime and a transport."""

    def __init__(self, runtime, transport, admin=False, max_queue=64):
        self.runtime = runtime
        self.transport = transport
        self.admin = admin
        self.max_queue = max_queue
        self.subscriptions = set()
        self._outbox = []
        self._closing = False
        self._writer_task = None
        self.dropped_events = 0

    # -- output -----------------------------------------------------------

    def _enqueue(self, line, drop_oldest=False):
        if drop_oldest and len(self._outbox) >= self.max_queue:
            self._outbox.pop(0)
            self.dropped_events += 1
        self._outbox.append(line)

    async def _writer_loop(self):
        while not self._closing:
            if self._outbox:
                line = self._outbox.pop(0)
                try:
                    await self.transport.write_line(line)
                except Exception:
                    self._closing = True
                    break
            else:
                await _sleep_ms(2)

    def _on_runtime_event(self, kind, pkt):
        if kind not in self.subscriptions:
            return
        data = {
            "raw": _hex(pkt.raw),
            "payload": _hex(pkt.payload),
            "route": pkt.route,
            "type": pkt.payload_type,
            "path": _hex(pkt.path),
            "path_hash_size": pkt.path_hash_size,
            "snr": pkt.snr,
            "rssi": pkt.rssi,
            "timestamp_ms": pkt.timestamp_ms,
            "flags": pkt.flags,
            "detail": pkt.detail,
        }
        try:
            self._enqueue(_dumps({"event": "packet", "kind": kind, "data": data}), drop_oldest=True)
        except Exception:
            self.dropped_events += 1

    # -- request handling -------------------------------------------------

    def _ok(self, req_id, result):
        return {"id": req_id, "ok": True, "result": result}

    def _err(self, req_id, message):
        return {"id": req_id, "ok": False, "error": str(message)}

    def _handle_request(self, req):
        req_id = req.get("id")
        cmd = req.get("cmd")
        args = req.get("args") or {}
        if not isinstance(args, dict):
            return self._err(req_id, "args must be an object")
        try:
            if cmd == "ping":
                return self._ok(req_id, {"pong": True})
            if cmd == "hello":
                return self._ok(
                    req_id,
                    {
                        "name": self.runtime.name,
                        "pubkey": _hex(self.runtime.pubkey),
                        "version": VERSION,
                        "api_version": API_VERSION,
                        "admin": self.admin,
                        "commands": sorted(self.runtime._commands.keys()),
                    },
                )
            if cmd == "stats":
                return self._ok(req_id, self.runtime.stats())
            if cmd == "config.schema":
                out = []
                for app_name in sorted(self.runtime._configs):
                    cfg = self.runtime._configs[app_name]
                    fields = []
                    for key, meta in cfg.schema().items():
                        bound = cfg._fields[key]
                        fields.append(
                            {
                                "key": key,
                                "kind": meta["kind"],
                                "default": meta["default_text"],
                                "value": bound.definition.format(bound.get()),
                                "help": meta["help"],
                            }
                        )
                    out.append({"app": app_name, "fields": fields})
                return self._ok(req_id, out)
            if cmd == "config.get":
                app_name = args.get("app")
                key = args.get("key")
                cfg = self.runtime._configs.get(app_name)
                if cfg is None:
                    return self._err(req_id, "unknown app")
                if key not in cfg._fields:
                    return self._err(req_id, "unknown config key")
                bound = cfg._fields[key]
                return self._ok(req_id, str(bound.get()))
            if cmd == "config.set":
                app_name = args.get("app")
                key = args.get("key")
                cfg = self.runtime._configs.get(app_name)
                if cfg is None:
                    return self._err(req_id, "unknown app")
                if key not in cfg._fields:
                    return self._err(req_id, "unknown config key")
                value = cfg._fields[key]._set_from_cli(args.get("value"))
                return self._ok(req_id, str(value))
            if cmd == "command":
                line = args.get("line", "")
                return self._ok(
                    req_id,
                    self.runtime.run_command(
                        line, admin=self.admin, role=getattr(self, "role", None) or ("admin" if self.admin else "client")
                    ),
                )
            if cmd == "contacts.list":
                return self._ok(
                    req_id,
                    [
                        {
                            "pubkey": _hex(c.pubkey),
                            "name": c.name,
                            "type": c.type,
                            "flags": c.flags,
                            "last_seen": c.last_seen,
                        }
                        for c in self.runtime.contacts()
                    ],
                )
            if cmd == "contacts.add":
                pubkey = _unhex(args["pubkey"])
                rc = self.runtime.add_contact(
                    pubkey, args.get("name", ""), args.get("type", 0), args.get("flags", 0)
                )
                return self._ok(req_id, rc)
            if cmd == "contacts.remove":
                return self._ok(req_id, self.runtime.remove_contact(_unhex(args["prefix"])))
            if cmd == "channels.list":
                return self._ok(
                    req_id, [{"name": c.name, "hash": c.hash} for c in self.runtime.channels()]
                )
            if cmd == "channels.add":
                psk = _unhex(args["psk"]) if args.get("psk") else None
                ch = self.runtime.add_channel(args["name"], psk=psk, hash=args.get("hash"))
                return self._ok(req_id, {"name": ch.name, "hash": ch.hash})
            if cmd == "channels.remove":
                return self._ok(req_id, self.runtime.remove_channel(args["name"]))
            if cmd == "send":
                payload = _unhex(args.get("payload", ""))
                path = _unhex(args.get("path", ""))
                rc = self.runtime.send(
                    payload,
                    route=args.get("route", FLOOD),
                    payload_type=args.get("type", RAW_CUSTOM),
                    path=path,
                    path_hash_size=args.get("path_hash_size", 1),
                    delay_ms=args.get("delay_ms", 0),
                )
                return self._ok(req_id, rc)
            if cmd == "reply":
                pkt = Packet(_unhex(args["packet"]))
                payload = _unhex(args.get("payload", ""))
                rc = self.runtime.reply(
                    pkt,
                    payload,
                    payload_type=args.get("type", RAW_CUSTOM),
                    delay_ms=args.get("delay_ms", 0),
                )
                return self._ok(req_id, rc)
            if cmd == "subscribe":
                events = args.get("events", [])
                if "packet" in events:
                    events = ["rx", "tx"]
                self.subscriptions = set(e for e in events if e in ("rx", "tx"))
                return self._ok(req_id, sorted(self.subscriptions))
            if cmd == "snapshot":
                if not self.admin:
                    return self._err(req_id, "admin required")
                data = self.runtime.snapshot()
                return self._ok(req_id, _hex(data) if data is not None else None)
            if cmd == "restore":
                if not self.admin:
                    return self._err(req_id, "admin required")
                return self._ok(req_id, self.runtime.restore(_unhex(args["data"])))
            if cmd == "apps.list":
                sup = getattr(self.runtime, "supervisor", None)
                if sup is None:
                    return self._err(req_id, "supervisor not attached")
                return self._ok(req_id, sup.status())
            if cmd in ("apps.reload", "apps.enable", "apps.disable"):
                if not self.admin:
                    return self._err(req_id, "admin required")
                sup = getattr(self.runtime, "supervisor", None)
                if sup is None:
                    return self._err(req_id, "supervisor not attached")
                name = args.get("name")
                if cmd == "apps.reload":
                    result = sup.reload_app(name)
                elif cmd == "apps.enable":
                    result = sup.enable_app(name)
                else:
                    result = sup.disable_app(name)
                return self._ok(req_id, result)
            return self._err(req_id, "unknown command %r" % (cmd,))
        except Exception as exc:
            return self._err(req_id, repr(exc))

    def handle_line(self, line):
        """Process one request line and return a response dict (or None)."""
        if not line:
            return None
        try:
            req = json.loads(line.decode() if isinstance(line, (bytes, bytearray)) else line)
        except Exception:
            return self._err(None, "invalid json")
        if not isinstance(req, dict):
            return self._err(None, "request must be a JSON object")
        return self._handle_request(req)

    async def run(self):
        self.runtime.add_event_listener(self._on_runtime_event)
        self._writer_task = _create_task(self._writer_loop())
        try:
            while True:
                line = await self.transport.read_line()
                if line is None:
                    break
                resp = self.handle_line(line)
                if resp is not None:
                    self._enqueue(_dumps(resp))
        finally:
            self.runtime.remove_event_listener(self._on_runtime_event)
            self._closing = True
            if self._writer_task is not None:
                try:
                    await self._writer_task
                except Exception:
                    pass
            try:
                self.transport.close()
            except Exception:
                pass


async def start_tcp_server(runtime, host="0.0.0.0", port=5000, admin=False, on_session=None):
    """Start a TCP companion endpoint and return the asyncio Server."""

    async def _client(reader, writer):
        transport = StreamTransport(reader, writer)
        session = CompanionSession(runtime, transport, admin=admin)
        if on_session is not None:
            try:
                on_session(session)
            except Exception:
                pass
        try:
            await session.run()
        except Exception:
            try:
                transport.close()
            except Exception:
                pass

    return await asyncio.start_server(_client, host, port)
