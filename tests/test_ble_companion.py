import asyncio
import os
import struct
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh  # noqa: E402
from mcmpy.ble_companion import (  # noqa: E402
    RX_CHAR_UUID_STR,
    SERVICE_UUID_STR,
    TX_CHAR_UUID_STR,
    BleByteTransport,
    BleCompanionService,
)
from mcmpy.meshcore_companion import (  # noqa: E402
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_CONTACTS,
    CMD_GET_CHANNEL,
    CMD_RUN_CLI_COMMAND,
    RESP_CODE_CONTACTS_START,
    RESP_CODE_CHANNEL_INFO,
    RESP_CODE_DEVICE_INFO,
    RESP_CODE_END_OF_CONTACTS,
    RESP_CODE_SELF_INFO,
    MemoryByteTransport,
    MeshCoreCompanionSession,
)

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


def frame(payload):
    return b"<" + struct.pack("<H", len(payload)) + payload


class FakeBLE:
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010
    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3
    _IRQ_MTU_EXCHANGED = 21

    def __init__(self):
        self.irq_fn = None
        self.services = None
        self.adv_calls = []
        self.notifications = []
        self.pending_reads = {}
        self.disconnects = []
        self.conn_handle = None
        self._next_handle = 10
        self.rx_handle = None
        self.tx_handle = None
        self.auto_disconnect = True

    def irq(self, fn):
        self.irq_fn = fn

    def gatts_register_services(self, services):
        self.services = services
        handles = []
        for _svc, chars in services:
            svc_handles = []
            for _uuid, _flags in chars:
                svc_handles.append(self._next_handle)
                self._next_handle += 1
            handles.append(tuple(svc_handles))
        self.rx_handle, self.tx_handle = handles[0]
        return tuple(handles)

    def gatts_read(self, handle):
        data = self.pending_reads.pop(handle, b"")
        return data

    def gatts_notify(self, conn_handle, value_handle, data):
        self.notifications.append((conn_handle, value_handle, bytes(data)))

    def gap_advertise(self, interval_us, adv_data=None):
        self.adv_calls.append((interval_us, adv_data))

    def gap_disconnect(self, conn_handle):
        self.disconnects.append(conn_handle)
        if self.auto_disconnect and conn_handle == self.conn_handle:
            self.conn_handle = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (conn_handle,))

    # Test helpers
    def connect(self, conn_handle=1):
        self.conn_handle = conn_handle
        self.irq_fn(self._IRQ_CENTRAL_CONNECT, (conn_handle, 0, 0, 0))

    def disconnect(self):
        if self.conn_handle is not None:
            ch = self.conn_handle
            self.conn_handle = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (ch,))

    def client_write(self, data, conn_handle=None):
        if conn_handle is None:
            conn_handle = self.conn_handle
        self.pending_reads[self.rx_handle] = bytes(data)
        self.irq_fn(self._IRQ_GATTS_WRITE, (conn_handle, self.rx_handle))

    def outbound_bytes(self):
        return b"".join(data for _conn, _h, data in self.notifications)


def parse_frames(data):
    frames = []
    i = 0
    while i + 3 <= len(data):
        assert data[i] == 0x3E, data[i : i + 1]
        n = struct.unpack_from("<H", data, i + 1)[0]
        if i + 3 + n > len(data):
            break
        frames.append(data[i + 3 : i + 3 + n])
        i += 3 + n
    return frames, data[i:]


async def wait_for(predicate, timeout=2.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while not predicate():
        if asyncio.get_event_loop().time() >= deadline:
            raise AssertionError("timeout waiting for condition")
        await asyncio.sleep(0.005)


class BleTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_registration_and_byte_transport(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, name="mcmpy-test", uuid_cls=lambda s: s)
        transport.start()
        self.assertEqual(ble.services[0][0], SERVICE_UUID_STR)
        chars = ble.services[0][1]
        self.assertEqual(chars[0][0], RX_CHAR_UUID_STR)
        self.assertEqual(chars[1][0], TX_CHAR_UUID_STR)
        self.assertTrue(chars[0][1] & FakeBLE.FLAG_WRITE)
        self.assertTrue(chars[1][1] & FakeBLE.FLAG_NOTIFY)
        self.assertTrue(ble.adv_calls and ble.adv_calls[-1][0] == 100000)
        self.assertEqual(transport._rx_handle, ble.rx_handle)
        self.assertEqual(transport._tx_handle, ble.tx_handle)

        ble.connect(7)
        # Feed chunks; read_exact reassembles across writes.
        ble.client_write(b"\x3c\x00")
        ble.client_write(b"\x05abc")
        self.assertEqual(await asyncio.wait_for(transport.read_exact(6), timeout=1), b"\x3c\x00\x05abc")
        # Write splits notifications into <=20 byte ATT payload chunks.
        await transport.write(bytes(range(50)))
        self.assertEqual(len(ble.notifications), 3)
        for conn, handle, data in ble.notifications:
            self.assertEqual(conn, 7)
            self.assertEqual(handle, ble.tx_handle)
            self.assertLessEqual(len(data), 20)
        self.assertEqual(b"".join(d for _, _, d in ble.notifications), bytes(range(50)))
        self.assertEqual(transport.rx_bytes, 6)
        self.assertEqual(transport.tx_bytes, 50)

        # Disconnect wakes read_exact with None.
        ble.disconnect()
        self.assertIsNone(await asyncio.wait_for(transport.read_exact(4), timeout=1))

    async def test_overflow_disconnects(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        transport.max_rx_buffer = 32
        transport.start()
        ble.connect()
        ble.client_write(b"x" * 20)
        ble.client_write(b"y" * 20)
        self.assertIn(1, ble.disconnects)
        self.assertEqual(transport.disconnect_count, 1)

    async def test_session_over_ble_with_chunking(self):
        rt = mesh.Runtime(name="ble-node", lib_path=LIB)
        rt.set_radio_params(869525, 62500, 8, 5)
        rt.add_channel("home", psk=b"secret")
        rt.add_contact(b"\x11" * 32, "alice", 1, 0, last_seen=100)
        rt.start(0)
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, name="ble-node", uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport, admin=True)
        task = asyncio.create_task(service.run())
        try:
            await wait_for(lambda: len(ble.adv_calls) >= 1)
            ble.connect()
            # Split one APP_START frame across 1-byte writes.
            wire = frame(bytes((CMD_APP_START, 3)))
            for b in wire:
                ble.client_write(bytes((b,)))
            await wait_for(lambda: len(parse_frames(ble.outbound_bytes())[0]) >= 1)
            frames, rest = parse_frames(ble.outbound_bytes())
            self.assertEqual(rest, b"")
            self.assertEqual(frames[0][0], RESP_CODE_SELF_INFO)
            self.assertEqual(frames[0][4:36], rt.pubkey)
            # Every notification chunk respects the default ATT payload limit.
            for _conn, _h, data in ble.notifications:
                self.assertLessEqual(len(data), 20)
            self.assertEqual(transport.rx_bytes, len(wire))

            # Concatenated frames in one write + multi-frame contact response.
            ble.notifications.clear()
            ble.client_write(frame(bytes((CMD_DEVICE_QUERY, 3))) + frame(bytes((CMD_GET_CHANNEL, 0))))
            await wait_for(lambda: len(parse_frames(ble.outbound_bytes())[0]) >= 2)
            frames, _ = parse_frames(ble.outbound_bytes())
            self.assertEqual(frames[0][0], RESP_CODE_DEVICE_INFO)
            self.assertEqual(frames[1][0], RESP_CODE_CHANNEL_INFO)

            ble.notifications.clear()
            ble.client_write(frame(bytes((CMD_GET_CONTACTS,)) + b"\x00\x00\x00\x00"))
            await wait_for(lambda: len(parse_frames(ble.outbound_bytes())[0]) >= 3)
            frames, _ = parse_frames(ble.outbound_bytes())
            self.assertEqual(
                [f[0] for f in frames],
                [RESP_CODE_CONTACTS_START, 3, RESP_CODE_END_OF_CONTACTS],
            )
            self.assertEqual(frames[1][100:132].rstrip(b"\x00"), b"alice")

            # CLI command extension over BLE.
            ble.notifications.clear()
            ble.client_write(frame(bytes((CMD_RUN_CLI_COMMAND,)) + b"stats"))
            await wait_for(lambda: len(parse_frames(ble.outbound_bytes())[0]) >= 1)
            f = parse_frames(ble.outbound_bytes())[0][0]
            self.assertEqual(f[0], 29)
            self.assertIn(b"rx_total=", f[1:])

            # Client disconnect -> session ends, service re-advertises.
            adv_before = len(ble.adv_calls)
            ble.disconnect()
            await wait_for(lambda: service.sessions >= 2 and len(ble.adv_calls) > adv_before)
        finally:
            service.stop()
            try:
                await asyncio.wait_for(task, timeout=2)
            except Exception:
                task.cancel()

    async def test_ble_dormant_while_tcp_companion_active(self):
        # One companion connection total: while a TCP-side session holds the
        # runtime slot, the BLE service must not advertise; once it frees the
        # slot, BLE advertising starts and sessions work normally.
        rt = mesh.Runtime(name="ble-dormant", lib_path=LIB)
        rt.start(0)
        srv_t, cli_t = MemoryByteTransport.pair()
        holder = MeshCoreCompanionSession(rt, srv_t)
        holder_task = asyncio.create_task(holder.run())
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport)
        task = asyncio.create_task(service.run())
        try:
            await wait_for(lambda: rt.has_companion() and rt.active_companion() is holder)
            await asyncio.sleep(0.3)
            self.assertEqual(ble.adv_calls, [])  # dormant: not advertising

            cli_t.close()  # TCP-side companion disconnects, freeing the slot
            await wait_for(lambda: len(ble.adv_calls) >= 1)
            ble.connect()
            ble.client_write(frame(bytes((CMD_APP_START, 3))))
            await wait_for(lambda: len(parse_frames(ble.outbound_bytes())[0]) >= 1)
            frames, rest = parse_frames(ble.outbound_bytes())
            self.assertEqual(rest, b"")
            self.assertEqual(frames[0][0], RESP_CODE_SELF_INFO)
        finally:
            service.stop()
            cli_t.close()
            for t in (task, holder_task):
                try:
                    await asyncio.wait_for(t, timeout=2)
                except Exception:
                    t.cancel()

    async def test_service_stop_disconnects_client(self):
        rt = mesh.Runtime(name="ble-stop", lib_path=LIB)
        rt.start(0)
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport)
        task = asyncio.create_task(service.run())
        await wait_for(lambda: len(ble.adv_calls) >= 1)
        ble.connect(3)
        await asyncio.sleep(0.02)
        service.stop()
        await asyncio.wait_for(task, timeout=2)
        self.assertIn(3, ble.disconnects)


if __name__ == "__main__":
    unittest.main()
