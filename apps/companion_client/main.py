# mcmpy Companion Client app: browser companion client over local companions.
#
# The app owns no mesh node and stores no client state. Its backend lists
# locally exposed companions and relays framed bytes between a browser tab and
# an in-process companion session. Contacts, messages, channels, settings and
# client preferences live in browser memory only.
import binascii
import os

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover
    import ujson as json

import mcmpy as mesh
from mcmpy import clock, http, web

APP_ID = "companion_client"
APP_NAME = "Companion Client"
APP_VERSION = "1.0.0"
COMPANION_CLIENT_PORT = 8700
MAX_BODY = 65536
MAX_FRAMES_PER_SEND = 16
BRIDGE_BUFFER = 128
BRIDGE_GRACE_S = 15
MAX_PAYLOAD = 176
ASSET_DIR = "/companion_client"


# -- helpers -----------------------------------------------------------------


def _b64(data):
    return binascii.b2a_base64(bytes(data)).decode().strip()


def _unb64(text):
    if not isinstance(text, str):
        raise ValueError("frame must be a base64 string")
    try:
        return binascii.a2b_base64(text.encode())
    except Exception:
        raise ValueError("frame is not valid base64")


def _token():
    try:
        return binascii.hexlify(os.urandom(16)).decode()
    except Exception:
        now = int(clock.now_seconds()) & 0xFFFFFFFF
        return "%08x%08x%08x%08x" % (now, now ^ 0x5A5A5A5A, now + 1, now * 2654435761 & 0xFFFFFFFF)


def _json_bytes(doc):
    return json.dumps(doc).encode()


def _sse_event(kind, data, event_id=None):
    out = ""
    if event_id is not None:
        out += "id: %d\n" % int(event_id)
    return out + "event: %s\ndata: %s\n\n" % (kind, json.dumps(data))


def _bridge_route(path_only):
    parts = path_only.split("/")
    if len(parts) == 5 and parts[1] == "api" and parts[2] == "bridge":
        return parts[3], parts[4]
    if len(parts) == 4 and parts[1] == "api" and parts[2] == "bridge":
        return parts[3], ""
    return None, None


async def _wait_event(event, timeout_s):
    if asyncio is None:
        return False
    wait_for_ms = getattr(asyncio, "wait_for_ms", None)
    if wait_for_ms is not None:
        try:
            await wait_for_ms(event.wait(), int(timeout_s * 1000))
            return True
        except Exception:
            return False
    wait_for = getattr(asyncio, "wait_for", None)
    if wait_for is not None:
        try:
            await wait_for(event.wait(), timeout_s)
            return True
        except Exception:
            return False
    try:
        await asyncio.sleep(timeout_s)
    except Exception:
        pass
    return False


def _touch_network():
    try:
        from mcmpy import net

        net.touch_activity()
    except Exception:
        pass


class BridgeError(Exception):
    def __init__(self, status, message):
        self.status = int(status)
        self.message = str(message)

    def __str__(self):
        return self.message


# -- bridge ------------------------------------------------------------------


class CompanionBridge:
    """One ephemeral browser-to-companion bridge. No state survives restart."""

    def __init__(self, token, target, manager):
        self.token = token
        self.target = dict(target)
        self.pubkey = target["pubkey"]
        self.manager = manager
        self.connection = None
        self.opened = False
        self.opening = False
        self.attached = False
        self.stream_id = 0
        self.closed = False
        self.reason = ""
        self.generation = 0
        self.frames = []
        self.next_seq = 1
        self.event = asyncio.Event() if asyncio is not None else None

    def notify(self):
        event = self.event
        if event is not None:
            event.set()

    def add_frame(self, payload):
        if self.closed:
            return False
        if len(self.frames) >= BRIDGE_BUFFER:
            self.close("Client buffer overflow")
            return False
        seq = self.next_seq
        self.next_seq += 1
        self.frames.append((seq, bytes(payload)))
        self.notify()
        return True

    def frames_after(self, since):
        return [(seq, payload) for seq, payload in self.frames if seq > since]

    def close(self, reason):
        if self.closed:
            return
        self.closed = True
        self.reason = str(reason or "Disconnected")
        connection = self.connection
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
        self.notify()
        self.manager._forget(self)

    def status(self):
        return {
            "opened": self.opened,
            "closed": self.closed,
            "reason": self.reason,
            "buffered": len(self.frames),
            "attached": self.attached,
        }


class CompanionClientManager(web.WebApp):
    """Serves the Companion Client UI and manages ephemeral bridge sessions."""

    def __init__(
        self,
        port=COMPANION_CLIENT_PORT,
        asset_dir=None,
        app=None,
        reset_fn=None,
        version=APP_VERSION,
    ):
        self.app = app
        self.version = version
        self.asset_dir = asset_dir or web.default_asset_dir(
            ASSET_DIR, globals().get("__file__"), extra=("/apps/companion_client",)
        )
        self.init_web(reset_fn=reset_fn, port=port)
        self._static = http.StaticFiles(self.asset_dir)
        self.bridges = {}

    # -- bridge lifecycle ---------------------------------------------------

    def descriptors(self):
        try:
            return list(mesh.local_companions())
        except Exception:
            return []

    def _target(self, pubkey):
        wanted = str(pubkey or "").lower()
        for entry in self.descriptors():
            if entry.get("pubkey") == wanted:
                return entry
        raise BridgeError(404, "Local companion not found or no longer available")

    def _forget(self, bridge):
        current = self.bridges.get(bridge.token)
        if current is bridge:
            del self.bridges[bridge.token]

    def _arm_expiry(self, bridge, delay):
        bridge.generation += 1
        generation = bridge.generation
        if asyncio is None or self.app is None:
            return

        async def expire():
            try:
                await asyncio.sleep(delay)
            except Exception:
                return
            if bridge.generation != generation or bridge.attached:
                return
            bridge.close("Disconnected")

        self.app.create_task(expire())

    def create_bridge(self, pubkey):
        target = self._target(pubkey)
        token = _token()
        bridge = CompanionBridge(token, target, self)
        self.bridges[token] = bridge
        self._arm_expiry(bridge, BRIDGE_GRACE_S)
        return bridge

    def bridge(self, token):
        bridge = self.bridges.get(str(token or ""))
        if bridge is None:
            raise BridgeError(404, "Bridge session not found")
        return bridge

    def close_bridge(self, token, reason="Disconnected"):
        bridge = self.bridge(token)
        bridge.close(reason)

    def close_all(self):
        for bridge in list(self.bridges.values()):
            bridge.close("App stopped")

    async def open_bridge(self, bridge):
        if bridge.closed:
            raise BridgeError(410, bridge.reason or "Bridge closed")
        if bridge.opened:
            return bridge
        if bridge.opening:
            raise BridgeError(409, "Bridge is already opening")
        bridge.opening = True
        try:
            target = self._target(bridge.pubkey)
            connection = await mesh.open_local_companion(bridge.pubkey)
            if bridge.closed:
                try:
                    connection.close()
                except Exception:
                    pass
                raise BridgeError(410, "Bridge closed while connecting")
            bridge.connection = connection
            bridge.target = dict(target)
            bridge.opened = True
            coro = self._read_bridge(bridge)
            if self.app is not None:
                self.app.create_task(coro)
            else:
                asyncio.create_task(coro)
            return bridge
        except BridgeError:
            raise
        except ValueError as exc:
            bridge.close("Companion unavailable")
            raise BridgeError(404, str(exc) or "Companion unavailable")
        except Exception as exc:
            bridge.close("Companion unavailable")
            raise BridgeError(409, str(exc) or "Companion unavailable")
        finally:
            bridge.opening = False

    async def _read_bridge(self, bridge):
        connection = bridge.connection
        try:
            while not bridge.closed:
                payload = await connection.read_frame()
                if payload is None:
                    break
                if not bridge.add_frame(payload):
                    return
        except Exception:
            pass
        finally:
            bridge.close("Companion session closed")

    def send_frames(self, token, frames):
        bridge = self.bridge(token)
        if bridge.closed:
            raise BridgeError(410, bridge.reason or "Bridge closed")
        if not bridge.opened or bridge.connection is None:
            raise BridgeError(409, "Companion is not connected yet")
        if not isinstance(frames, list) or not frames:
            raise BridgeError(400, "frames must be a non-empty list")
        if len(frames) > MAX_FRAMES_PER_SEND:
            raise BridgeError(400, "Too many frames in one request")
        payloads = []
        for text in frames:
            payload = _unb64(text)
            if not payload or len(payload) > MAX_PAYLOAD:
                raise BridgeError(400, "Companion payload must be 1..%d bytes" % MAX_PAYLOAD)
            payloads.append(payload)
        for payload in payloads:
            try:
                bridge.connection.send(payload)
            except Exception as exc:
                bridge.close("Companion session closed")
                raise BridgeError(410, str(exc) or "Bridge closed")
        _touch_network()
        return len(payloads)

    # -- snapshot and HTTP dispatch -----------------------------------------

    def snapshot(self):
        return self.with_auth(
            {
                "ok": True,
                "app": {
                    "id": APP_ID,
                    "name": APP_NAME,
                    "version": self.version,
                    "port": self.port,
                },
                "companions": self.descriptors(),
                "bridge": {
                    "grace_s": BRIDGE_GRACE_S,
                    "buffer_frames": BRIDGE_BUFFER,
                },
            }
        )

    def error_status(self, exc):
        if isinstance(exc, BridgeError):
            return exc.status
        return None

    def handle_api(self, method, path_only, query, body, headers):
        if method == "GET" and path_only == "/api/companions":
            return http.json_response(
                200, {"ok": True, "companions": self.descriptors()}
            )
        if method == "POST" and path_only == "/api/bridge":
            data = http.parse_json_body(body)
            bridge = self.create_bridge(data.get("pubkey"))
            return http.json_response(
                200, self.bridge_doc(bridge, include_token=True)
            )
        token, leaf = _bridge_route(path_only)
        if token is not None:
            if leaf == "" and method == "DELETE":
                self.close_bridge(token)
                return http.json_response(200, {"ok": True})
            if leaf == "send" and method == "POST":
                data = http.parse_json_body(body)
                count = self.send_frames(token, data.get("frames"))
                return http.json_response(200, {"ok": True, "queued": count})
            if leaf == "events":
                return http.json_response(
                    405, {"error": "event streams require GET on the stream handler"}
                )
        return http.json_response(404, {"error": "not found: " + path_only})

    def bridge_doc(self, bridge, include_token=False):
        doc = {
            "ok": True,
            "pubkey": bridge.pubkey,
            "companion": dict(bridge.target),
            "grace_s": BRIDGE_GRACE_S,
            "status": bridge.status(),
        }
        if include_token:
            doc["token"] = bridge.token
        return doc

    # -- SSE stream ---------------------------------------------------------

    async def stream_request(self, method, path, headers, writer):
        path_only, query = http.split_path(path)
        token, leaf = _bridge_route(path_only)
        if leaf != "events" or method != "GET":
            return False
        if not self.web_session.authorized(headers):
            await http.write_response(
                writer, 401, "application/json", web.UNAUTHORIZED_BODY
            )
            return True
        try:
            since = int(query.get("since", 0) or 0)
        except Exception:
            since = 0
        bridge = self.bridges.get(str(token or ""))
        if bridge is None:
            await http.write_response(
                writer, 404, "application/json", _json_bytes({"error": "Bridge session not found"})
            )
            return True
        if bridge.closed:
            await http.write_response(
                writer, 410, "application/json", _json_bytes({"error": bridge.reason or "Bridge closed"})
            )
            return True
        if bridge.opening:
            await http.write_response(
                writer, 409, "application/json", _json_bytes({"error": "Bridge is still opening"})
            )
            return True
        # A reconnecting browser can supersede an old stream whose socket the
        # server has not noticed is closed yet. The newest stream owns output.
        bridge.stream_id += 1
        stream_id = bridge.stream_id
        bridge.attached = True
        bridge.generation += 1
        bridge.notify()
        try:
            if not bridge.opened:
                await self.open_bridge(bridge)
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream\r\n"
                b"Cache-Control: no-store\r\n"
                b"Connection: close\r\n\r\n"
            )
            await writer.drain()
            writer.write(
                _sse_event(
                    "ready",
                    {
                        "opened": True,
                        "companion": dict(bridge.target),
                        "buffer_frames": BRIDGE_BUFFER,
                    },
                ).encode()
            )
            await writer.drain()
            while True:
                if bridge.stream_id != stream_id:
                    return True
                _touch_network()
                event = bridge.event
                if event is not None:
                    event.clear()
                batch = bridge.frames_after(since)
                if batch:
                    for seq, payload in batch:
                        writer.write(
                            _sse_event(
                                "frame",
                                {"seq": seq, "data": _b64(payload)},
                                event_id=seq,
                            ).encode()
                        )
                        since = seq
                    await writer.drain()
                    continue
                if bridge.closed:
                    writer.write(
                        _sse_event("closed", {"reason": bridge.reason or "Disconnected"}).encode()
                    )
                    await writer.drain()
                    return True
                transport = getattr(writer, "transport", None)
                if transport is not None:
                    try:
                        if transport.is_closing():
                            return True
                    except Exception:
                        pass
                if event is not None:
                    woken = await _wait_event(event, 10.0)
                    if woken:
                        continue
                else:
                    await asyncio.sleep(0.2)
                writer.write(b": ping\n\n")
                await writer.drain()
        except BridgeError as exc:
            try:
                await http.write_response(
                    writer, exc.status, "application/json", _json_bytes({"error": str(exc)})
                )
            except Exception:
                pass
            return True
        except Exception:
            return True
        finally:
            if bridge.stream_id == stream_id:
                bridge.attached = False
                if bridge.closed:
                    self._forget(bridge)
                else:
                    self._arm_expiry(bridge, BRIDGE_GRACE_S)



def make_companion_client(
    reset_fn=None,
    port=COMPANION_CLIENT_PORT,
    asset_dir=None,
    app=None,
    version=APP_VERSION,
):
    return CompanionClientManager(
        port=port,
        asset_dir=asset_dir,
        app=app,
        reset_fn=reset_fn,
        version=version,
    )


# -- HTTP server and app lifecycle -------------------------------------------


async def handle_client(manager, reader, writer):
    async def stream(method, path, headers, out):
        return await manager.stream_request(method, path, headers, out)

    async def on_close():
        if getattr(manager, "pending_reboot", False):
            if asyncio is not None:
                try:
                    await asyncio.sleep(0.6)
                except Exception:
                    pass
            manager.reboot_now()

    await http.handle_client(
        manager.dispatch,
        reader,
        writer,
        max_body=MAX_BODY,
        stream=stream,
        on_close=on_close,
    )


async def start_web(manager):
    return await web.start_web(APP_NAME, manager, handle_client)


def setup(app):
    manager = make_companion_client(
        asset_dir=app.app_dir,
        app=app,
        port=app.port or COMPANION_CLIENT_PORT,
        version=getattr(app, "version", APP_VERSION),
    )

    @app.boot
    async def start_companion_client():
        await start_web(manager)

    @app.shutdown
    def stop_companion_client():
        manager.close_all()

    return manager