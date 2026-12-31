import asyncio
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_ADD_UPDATE_CONTACT,
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_CHANNEL,
    CMD_GET_CONTACTS,
    CMD_GET_DEVICE_TIME,
    CMD_GET_STATS,
    CMD_REMOVE_CONTACT,
    CMD_RESET_PATH,
    CMD_RUN_CLI_COMMAND,
    CMD_SEND_CHANNEL_DATA,
    CMD_SEND_CHANNEL_TXT_MSG,
    CMD_SEND_RAW_DATA,
    CMD_SEND_RAW_PACKET,
    CMD_SEND_SELF_ADVERT,
    CMD_SEND_TXT_MSG,
    CMD_SET_ADVERT_LATLON,
    CMD_SET_ADVERT_NAME,
    CMD_SET_CHANNEL,
    CMD_SET_CUSTOM_VAR,
    CMD_SET_DEVICE_TIME,
    CMD_SET_RADIO_PARAMS,
    CMD_SET_RADIO_TX_POWER,
    ERR_CODE_UNSUPPORTED_CMD,
    MAX_CHANNELS,
    RESP_CODE_CHANNEL_INFO,
    RESP_CODE_CONTACTS_START,
    RESP_CODE_CURR_TIME,
    RESP_CODE_DEVICE_INFO,
    RESP_CODE_ERR,
    RESP_CODE_NO_MORE_MESSAGES,
    RESP_CODE_SELF_INFO,
    RESP_CODE_STATS,
    MemoryByteTransport,
    MeshCoreCompanionSession,
    SessionACL,
    StreamByteTransport,
    create_tls_context,
    start_meshcore_tcp_server,
)
from mcmpy._model import build_packet  # noqa: E402

from _helpers import frame

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def make_rt(name="acl-node"):
    rt = Runtime(name=name, lib_path=LIB)
    rt.add_channel("home", psk=b"secret")
    rt.add_contact(b"\x11" * 32, "alice", 1, 0, last_seen=100)
    rt.start(0)
    return rt


async def read_frame(reader):
    prefix = await asyncio.wait_for(reader.readexactly(1), timeout=2)
    assert prefix == b">", prefix
    n = struct.unpack("<H", await asyncio.wait_for(reader.readexactly(2), timeout=2))[0]
    return await asyncio.wait_for(reader.readexactly(n), timeout=2)


class SessionACLTests(unittest.TestCase):
    def setUp(self):
        self.rt = make_rt()

    def test_read_only_denies_mutations_and_cli(self):
        acl = SessionACL(admin=True, read_only=True)
        s = MeshCoreCompanionSession(self.rt, None, acl=acl)
        mutating = [
            (CMD_SET_DEVICE_TIME, struct.pack("<I", 123)),
            (CMD_SET_ADVERT_NAME, b"x\x00"),
            (CMD_ADD_UPDATE_CONTACT, b"\x22" * 32 + b"\x01\x00\xff" + b"\x00" * 96),
            (CMD_SET_RADIO_PARAMS, struct.pack("<IIBB", 915000, 125000, 9, 6)),
            (CMD_SET_RADIO_TX_POWER, bytes((10,))),
            (CMD_RESET_PATH, b"\x11" * 32),
            (CMD_SET_ADVERT_LATLON, struct.pack("<ii", 1, 2)),
            (CMD_REMOVE_CONTACT, b"\x11" * 32),
            (CMD_SEND_RAW_DATA, b"\x00" + b"abcd"),
            (CMD_SET_CHANNEL, bytes((1,)) + b"x" + b"\x00" * 31 + b"\x01" * 16),
            (CMD_SEND_SELF_ADVERT, b"\x01"),
            (CMD_SEND_TXT_MSG, bytes((0, 0)) + struct.pack("<I", 1) + b"\x11" * 6 + b"hi"),
            (CMD_SEND_CHANNEL_TXT_MSG, bytes((0, 0)) + struct.pack("<I", 1) + b"hi"),
            (CMD_SEND_CHANNEL_DATA, bytes((0, 0xFF, 1, 0, 1))),
            (CMD_SET_CUSTOM_VAR, b"foo:bar"),
            (CMD_SEND_RAW_PACKET, b"\x00" + build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x")),
            (CMD_RUN_CLI_COMMAND, b"stats"),
        ]
        for cmd, data in mutating:
            f = s.handle_payload(bytes((cmd,)) + data)[0]
            self.assertEqual(f[0], RESP_CODE_ERR, (cmd, f))
            self.assertEqual(f[1], ERR_CODE_UNSUPPORTED_CMD, (cmd, f))
        # Identity/state unchanged.
        self.assertEqual(self.rt.name, "acl-node")
        self.assertEqual(len(self.rt.contacts()), 1)
        self.assertEqual(self.rt.freq_khz, 869618)

        # Read commands still work.
        self.assertEqual(s.handle_payload(bytes((CMD_GET_DEVICE_TIME,)))[0][0], RESP_CODE_CURR_TIME)
        self.assertEqual(s.handle_payload(bytes((CMD_GET_CONTACTS,)))[0][0], RESP_CODE_CONTACTS_START)
        self.assertEqual(s.handle_payload(bytes((CMD_GET_CHANNEL, 0)))[0][0], RESP_CODE_CHANNEL_INFO)
        self.assertEqual(s.handle_payload(bytes((CMD_GET_STATS, 2)))[0][0], RESP_CODE_STATS)
        self.assertEqual(s.handle_payload(bytes((CMD_APP_START, 3)) + b"\x00" * 6)[0][0], RESP_CODE_SELF_INFO)
        self.assertEqual(s.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0][0], RESP_CODE_DEVICE_INFO)
        self.assertEqual(s.handle_payload(bytes((10,)))[0][0], RESP_CODE_NO_MORE_MESSAGES)

    def test_secret_masking_and_fine_grained_acl(self):
        acl = SessionACL(admin=False, allow_secrets=False, allow_radio_write=False)
        s = MeshCoreCompanionSession(self.rt, None, acl=acl)
        f = s.handle_payload(bytes((CMD_GET_CHANNEL, 0)))[0]
        self.assertEqual(f[0], RESP_CODE_CHANNEL_INFO)
        self.assertEqual(f[2:34].rstrip(b"\x00"), b"home")
        self.assertEqual(f[34:50], b"\x00" * 16)
        frames = s.handle_payload(bytes((CMD_GET_CHANNEL,)))
        self.assertEqual(len(frames), MAX_CHANNELS)
        self.assertEqual(frames[0][34:50], b"\x00" * 16)
        # Radio writes denied but contact/config writes still allowed.
        self.assertEqual(
            s.handle_payload(bytes((CMD_SET_RADIO_PARAMS,)) + struct.pack("<IIBB", 915000, 125000, 9, 6))[0][0],
            RESP_CODE_ERR,
        )
        self.assertEqual(
            s.handle_payload(bytes((CMD_SET_ADVERT_NAME,)) + b"newname\x00")[0],
            b"\x00",
        )
        self.assertEqual(self.rt.name, "newname")
        # CLI denied for non-admin.
        self.assertEqual(
            s.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"stats")[0][1],
            ERR_CODE_UNSUPPORTED_CMD,
        )

    def test_admin_acl_allows_cli_and_secrets(self):
        s = MeshCoreCompanionSession(self.rt, None, admin=True)
        f = s.handle_payload(bytes((CMD_GET_CHANNEL, 0)))[0]
        self.assertEqual(f[34:50], b"secret" + b"\x00" * 10)
        f = s.handle_payload(bytes((CMD_RUN_CLI_COMMAND,)) + b"identity")[0]
        self.assertEqual(f[0], 29)
        self.assertIn(b"sign=yes", f[1:])


class TcpLimitsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        pass

    async def test_single_connection_evicts_previous_client(self):
        # OpenHop-style: a new connection on the same listener evicts the
        # previous client, so reconnecting clients reclaim the slot.
        rt = make_rt("tcp-limit")
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        r1, w1 = await asyncio.open_connection("127.0.0.1", port)
        try:
            for _ in range(100):
                if server.active_count() == 1:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 1)
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            try:
                data = await asyncio.wait_for(r1.read(1), timeout=2)
                self.assertEqual(data, b"")  # previous client evicted
                w2.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
                await w2.drain()
                self.assertEqual((await read_frame(r2))[0], RESP_CODE_SELF_INFO)
            finally:
                w2.close()
                try:
                    await w2.wait_closed()
                except Exception:
                    pass
            self.assertEqual(server.rejected, 0)
            for _ in range(100):
                if server.active_count() == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 0)
            w1.close()
            try:
                await w1.wait_closed()
            except Exception:
                pass
            for _ in range(100):
                if server.active_count() == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 0)
            # Slot is free again.
            r3, w3 = await asyncio.open_connection("127.0.0.1", port)
            try:
                w3.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
                await w3.drain()
                self.assertEqual((await read_frame(r3))[0], RESP_CODE_SELF_INFO)
            finally:
                w3.close()
                try:
                    await w3.wait_closed()
                except Exception:
                    pass
        finally:
            server.close()
            await server.wait_closed()

    async def test_tcp_evicts_other_transport_session(self):
        # Newest client wins across transports: a TCP connection evicts a
        # session running over an in-memory transport.
        rt = make_rt("tcp-evict-xport")
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        a, _b = MemoryByteTransport.pair()
        mem_session = MeshCoreCompanionSession(rt, a)
        task = asyncio.create_task(mem_session.run())
        r = w = None
        try:
            for _ in range(100):
                if rt.has_companion():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(rt.has_companion())
            r, w = await asyncio.open_connection("127.0.0.1", port)
            w.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w.drain()
            self.assertEqual((await read_frame(r))[0], RESP_CODE_SELF_INFO)
            await asyncio.wait_for(task, timeout=2)
            self.assertIs(rt.active_companion(), server.sessions[0])
        finally:
            if w is not None:
                w.close()
                try:
                    await w.wait_closed()
                except Exception:
                    pass
            if not task.done():
                task.cancel()
            server.close()
            await server.wait_closed()

    async def test_tcp_heartbeat_curr_time(self):
        # OpenHop heartbeat: unsolicited CURR_TIME frame after idle.
        rt = make_rt("tcp-heartbeat")
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0, heartbeat_interval_s=0.05)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            w.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w.drain()
            self.assertEqual((await read_frame(r))[0], RESP_CODE_SELF_INFO)
            hb = await read_frame(r)
            self.assertEqual(hb[0], RESP_CODE_CURR_TIME)
            self.assertEqual(len(hb), 5)
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()

    async def test_tcp_socket_options_and_close_drops_client(self):
        rt = make_rt("tcp-sockopts")
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        r1, w1 = await asyncio.open_connection("127.0.0.1", port)
        try:
            for _ in range(100):
                if server.active_count() == 1:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 1)
            sock = server.sessions[0].transport.writer.get_extra_info("socket")
            self.assertEqual(sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 1)
            # Closing the server drops the active client, freeing the slot.
            server.close()
            data = await asyncio.wait_for(r1.read(1), timeout=2)
            self.assertEqual(data, b"")
            await asyncio.wait_for(server.wait_closed(), timeout=2)
            for _ in range(100):
                if server.active_count() == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 0)
        finally:
            w1.close()
            try:
                await w1.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()

    async def test_stream_transport_close_closes_socket(self):
        # MicroPython's Stream.close() is a no-op, so the transport must
        # close the underlying socket itself (eviction depends on it).
        class FakeSocket:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        class FakeWriter:
            # MicroPython asyncio Stream: socket is .s, extra_info has
            # only "peername", and close() is a no-op.
            def __init__(self, sock):
                self.s = sock
                self.close_called = False

            def close(self):
                self.close_called = True  # no-op, like MicroPython

            def get_extra_info(self, name):
                raise KeyError(name)

        sock = FakeSocket()
        writer = FakeWriter(sock)
        transport = StreamByteTransport(None, writer)
        transport.close()
        self.assertTrue(writer.close_called)
        self.assertTrue(sock.closed)

    async def test_idle_writer_waits_for_events_without_polling(self):
        import mcmpy.meshcore_companion as companion_mod

        class RecordingTransport:
            def __init__(self):
                self.frames = []
                self.closed = False

            async def write(self, data):
                self.frames.append(bytes(data))

            def close(self):
                self.closed = True

        transport = RecordingTransport()
        session = MeshCoreCompanionSession(make_rt("idle-writer"), transport, heartbeat_interval_s=0)
        session._write_event = asyncio.Event()
        original = companion_mod._sleep_ms
        sleeps = [0]

        async def counting_sleep(ms):
            sleeps[0] += 1
            await original(ms)

        companion_mod._sleep_ms = counting_sleep
        task = asyncio.create_task(session._writer_loop())
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(sleeps[0], 0)
            session._enqueue(b"\x01")
            await asyncio.sleep(0.01)
            self.assertEqual(len(transport.frames), 1)
            self.assertEqual(transport.frames[0][3:], b"\x01")
            self.assertEqual(sleeps[0], 0)
        finally:
            companion_mod._sleep_ms = original
            session._closing = True
            session._write_event.set()
            await asyncio.wait_for(task, timeout=1)

    async def test_writer_drops_oversize_frame_instead_of_truncating(self):
        class RecordingTransport:
            def __init__(self):
                self.frames = []

            async def write(self, data):
                self.frames.append(bytes(data))

            def close(self):
                pass

        transport = RecordingTransport()
        session = MeshCoreCompanionSession(make_rt("oversize"), transport, heartbeat_interval_s=0)
        session._write_event = asyncio.Event()
        task = asyncio.create_task(session._writer_loop())
        try:
            session._enqueue(b"x" * 177)
            session._enqueue(b"y" * 176)
            await asyncio.sleep(0.02)
            self.assertEqual(len(transport.frames), 1)
            self.assertEqual(len(transport.frames[0]), 3 + 176)
            self.assertEqual(transport.frames[0][3:], b"y" * 176)
            self.assertEqual(session.dropped_frames, 1)
        finally:
            session._closing = True
            session._write_event.set()
            await asyncio.wait_for(task, timeout=1)

    async def test_writer_failure_ends_session(self):
        # A transport write failure must close the transport so the
        # reader blocked on the next frame wakes and the session ends.
        class FailingWriterTransport:
            def __init__(self, incoming):
                self._buf = bytearray(incoming)
                self.closed = False
                self._wake = asyncio.Event()

            async def read_exact(self, n):
                while len(self._buf) < n:
                    await self._wake.wait()
                    if self.closed:
                        return None
                out = bytes(self._buf[:n])
                self._buf = self._buf[n:]
                return out

            async def write(self, data):
                raise OSError("boom")

            def close(self):
                self.closed = True
                self._wake.set()

        rt = make_rt("tcp-writer-fail")
        transport = FailingWriterTransport(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
        session = MeshCoreCompanionSession(rt, transport)
        await asyncio.wait_for(session.run(), timeout=2)
        self.assertTrue(transport.closed)
        self.assertFalse(rt.has_companion())

    async def test_two_listeners_share_single_slot(self):
        # Multiple companion listeners on different ports may exist, but
        # only one connection total is served: a new connection on port 2
        # evicts the port 1 client (newest client wins across listeners,
        # OpenHop-style), and port 2 serves the new client.
        rt = make_rt("tcp-two-ports")
        s1 = await start_meshcore_tcp_server(rt, "127.0.0.1", 0)
        s2 = await start_meshcore_tcp_server(rt, "127.0.0.1", 0)
        p1 = s1.sockets[0].getsockname()[1]
        p2 = s2.sockets[0].getsockname()[1]
        self.assertNotEqual(p1, p2)
        r1 = w1 = r2 = w2 = None
        try:
            r1, w1 = await asyncio.open_connection("127.0.0.1", p1)
            w1.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w1.drain()
            self.assertEqual((await read_frame(r1))[0], RESP_CODE_SELF_INFO)
            self.assertTrue(rt.has_companion())

            r2, w2 = await asyncio.open_connection("127.0.0.1", p2)
            data = await asyncio.wait_for(r1.read(1), timeout=2)
            self.assertEqual(data, b"")  # port 1 client evicted by port 2
            w2.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w2.drain()
            self.assertEqual((await read_frame(r2))[0], RESP_CODE_SELF_INFO)
            self.assertEqual(s2.rejected, 0)
            for _ in range(100):
                if s1.active_count() == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(s1.active_count(), 0)
            self.assertEqual(s2.active_count(), 1)

            # Disconnect frees the slot again.
            w2.close()
            await w2.wait_closed()
            w2 = None
            for _ in range(100):
                if not rt.has_companion():
                    break
                await asyncio.sleep(0.01)
            self.assertFalse(rt.has_companion())
        finally:
            for w in (w1, w2):
                if w is not None:
                    w.close()
                    try:
                        await w.wait_closed()
                    except Exception:
                        pass
            s1.close()
            s2.close()
            await s1.wait_closed()
            await s2.wait_closed()

    async def test_idle_timeout_and_activity_keepalive(self):
        rt = make_rt("tcp-idle")
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0, idle_timeout=0.25)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            w.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w.drain()
            self.assertEqual((await read_frame(r))[0], RESP_CODE_SELF_INFO)
            # Keep active across > timeout with requests every 0.12s.
            for _ in range(3):
                await asyncio.sleep(0.12)
                w.write(frame(bytes((CMD_DEVICE_QUERY, 3))))
                await w.drain()
                self.assertEqual((await read_frame(r))[0], RESP_CODE_DEVICE_INFO)
            # Now go idle and expect server-initiated close.
            data = await asyncio.wait_for(r.read(1), timeout=2)
            self.assertEqual(data, b"")
            for _ in range(100):
                if server.active_count() == 0:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(server.active_count(), 0)
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()

    async def test_tls_tcp_roundtrip(self):
        if not shutil.which("openssl"):
            self.skipTest("openssl CLI not available")
        tmp = tempfile.mkdtemp(prefix="mcmpy-tls-")
        cert = os.path.join(tmp, "cert.pem")
        key = os.path.join(tmp, "key.pem")
        try:
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-keyout",
                    key,
                    "-out",
                    cert,
                    "-days",
                    "1",
                    "-nodes",
                    "-subj",
                    "/CN=localhost",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            server_ctx = create_tls_context(cert, key)
            rt = make_rt("tcp-tls")
            server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0, ssl=server_ctx)
            port = server.sockets[0].getsockname()[1]
            client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client_ctx.check_hostname = False
            client_ctx.verify_mode = ssl.CERT_NONE
            try:
                r, w = await asyncio.open_connection("127.0.0.1", port, ssl=client_ctx)
                try:
                    w.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
                    await w.drain()
                    f = await read_frame(r)
                    self.assertEqual(f[0], RESP_CODE_SELF_INFO)
                    self.assertEqual(f[4:36], rt.pubkey)
                finally:
                    w.close()
                    try:
                        await w.wait_closed()
                    except Exception:
                        pass
                # Plaintext client cannot talk to the TLS endpoint.
                try:
                    r2, w2 = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", port), timeout=1
                    )
                    w2.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
                    await w2.drain()
                    data = await asyncio.wait_for(r2.read(1), timeout=0.5)
                    self.assertNotEqual(data[:1], b">")
                    w2.close()
                except Exception:
                    pass
            finally:
                server.close()
                await server.wait_closed()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def test_read_only_acl_over_tcp(self):
        rt = make_rt("tcp-acl")
        acl = SessionACL(read_only=True, allow_secrets=False)
        server = await start_meshcore_tcp_server(rt, "127.0.0.1", 0, acl=acl)
        port = server.sockets[0].getsockname()[1]
        r, w = await asyncio.open_connection("127.0.0.1", port)
        try:
            w.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
            await w.drain()
            self.assertEqual((await read_frame(r))[0], RESP_CODE_SELF_INFO)
            w.write(frame(bytes((CMD_SET_ADVERT_NAME,)) + b"hacked\x00"))
            await w.drain()
            f = await read_frame(r)
            self.assertEqual((f[0], f[1]), (RESP_CODE_ERR, ERR_CODE_UNSUPPORTED_CMD))
            self.assertEqual(rt.name, "tcp-acl")
            w.write(frame(bytes((CMD_GET_CHANNEL, 0))))
            await w.drain()
            f = await read_frame(r)
            self.assertEqual(f[0], RESP_CODE_CHANNEL_INFO)
            self.assertEqual(f[34:50], b"\x00" * 16)
        finally:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
