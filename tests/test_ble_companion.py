import asyncio
import os
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy._runtime import Runtime  # noqa: E402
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
    CMD_EXPORT_PRIVATE_KEY,
    CMD_GET_CONTACTS,
    CMD_GET_CHANNEL,
    CMD_RUN_CLI_COMMAND,
    RESP_CODE_CONTACTS_START,
    RESP_CODE_CHANNEL_INFO,
    RESP_CODE_DEVICE_INFO,
    RESP_CODE_END_OF_CONTACTS,
    RESP_CODE_PRIVATE_KEY,
    RESP_CODE_SELF_INFO,
    MemoryByteTransport,
    MeshCoreCompanionSession,
)

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class FakeBLE:
    FLAG_READ = 0x0002
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010
    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3
    _IRQ_MTU_EXCHANGED = 21
    _IRQ_ENCRYPTION_UPDATE = 28
    _IRQ_GET_SECRET = 29
    _IRQ_SET_SECRET = 30
    _IRQ_PASSKEY_ACTION = 31

    def __init__(self):
        self.irq_fn = None
        self.services = None
        self.adv_calls = []
        self.notifications = []
        self.pending_reads = {}
        self.disconnects = []
        self.conn_handle = None
        self.active_state = False
        self.active_calls = []
        self.config_calls = []
        self.passkeys = []
        self.buffer_calls = []
        self.notify_failures = 0
        self._next_handle = 10
        self.rx_handle = None
        self.tx_handle = None
        self.auto_disconnect = True

    def active(self, enabled=None):
        if enabled is None:
            return self.active_state
        self.active_state = bool(enabled)
        self.active_calls.append(self.active_state)
        return self.active_state

    def config(self, **kwargs):
        self.config_calls.append(kwargs)

    def gap_passkey(self, conn_handle, action, passkey):
        self.passkeys.append((conn_handle, action, passkey))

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

    def gatts_set_buffer(self, handle, length, append):
        self.buffer_calls.append((handle, length, append))

    def gatts_notify(self, conn_handle, value_handle, data):
        if self.notify_failures > 0:
            self.notify_failures -= 1
            raise OSError("insufficient encryption")
        self.notifications.append((conn_handle, value_handle, bytes(data)))

    def gap_advertise(self, interval_us, adv_data=None, resp_data=None):
        self.adv_calls.append((interval_us, adv_data, resp_data))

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

class FakeUbluepy:
    """Minimal model of the nRF port's ubluepy module."""

    class UUID:
        def __init__(self, value):
            self.value = value

        def __repr__(self):
            return "UUID(%r)" % (self.value,)

    class Characteristic:
        ATTR_CCCD = 0x01

        def __init__(self, uuid=None, props=0, attrs=0):
            self.uuid = uuid
            self.props = props
            self.attrs = attrs
            self.handle = None
            self.cccd_handle = None
            self.writes = []

        def write(self, data):
            self.writes.append(bytes(data))

        def __repr__(self):
            return "Characteristic(handle: 0x%02x, conn_handle: 0xffff)" % (self.handle or 0)

    def __init__(self):
        self._next_handle = 0x10
        self.peripherals = []

        outer = self

        class Service:
            def __init__(self, uuid):
                self.uuid = uuid
                self.handle = outer._alloc_handle()
                self.chars = []

            def addCharacteristic(self, char):
                self.chars.append(char)
                outer._assign_handle(char)

            def __repr__(self):
                return "Service(handle: 0x%02x)" % self.handle

        class Peripheral:
            def __init__(self):
                self.handler = None
                self.services = []
                self.advertise_calls = []
                self.advertise_stop_calls = 0
                self.disconnect_calls = 0
                self.conn_handle = None
                outer.peripherals.append(self)

            def setConnectionHandler(self, fn):
                self.handler = fn

            def addService(self, service):
                self.services.append(service)

            def advertise(self, device_name=None, services=None, data=None, connectable=None):
                self.advertise_calls.append((device_name, services))

            def advertise_stop(self):
                self.advertise_stop_calls += 1

            def disconnect(self):
                self.disconnect_calls += 1

            def connect(self, conn_handle=1):
                self.conn_handle = conn_handle
                self.handler(16, conn_handle, None)

            def disconnect_event(self):
                handle = self.conn_handle
                self.conn_handle = None
                self.handler(17, handle, None)

            def write_handle(self, handle, data):
                self.handler(80, handle, bytearray(data))

        self.Service = Service
        self.Peripheral = Peripheral
        self.constants = type(
            "Constants",
            (),
            {
                "EVT_GAP_CONNECTED": 16,
                "EVT_GAP_DISCONNECTED": 17,
                "EVT_GATTS_WRITE": 80,
            },
        )()

    def _alloc_handle(self):
        handle = self._next_handle
        self._next_handle += 1
        return handle

    def _assign_handle(self, char):
        char.handle = self._alloc_handle()
        if char.attrs & self.Characteristic.ATTR_CCCD:
            char.cccd_handle = self._alloc_handle()


def notify_payloads(ble):
    # One notification per payload frame, with no stream header.
    return [data for _conn, _handle, data in ble.notifications]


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
        self.assertTrue(chars[1][1] & FakeBLE.FLAG_READ)
        # Characteristics require an encrypted, authenticated (MITM) link.
        self.assertTrue(chars[0][1] & (0x1000 | 0x2000))
        self.assertTrue(chars[1][1] & (0x0200 | 0x0400))
        self.assertTrue(ble.adv_calls and ble.adv_calls[-1][0] == 100000)
        adv = bytes(ble.adv_calls[-1][1])
        self.assertLessEqual(len(adv), 31)
        self.assertIn(bytes.fromhex("9ecadc240ee5a9e093f3a3b50100406e"), adv)
        self.assertIn(b"mcmpy-te", adv)
        rsp = bytes(ble.adv_calls[-1][2])
        self.assertIn(b"mcmpy-test", rsp)
        self.assertEqual(transport._rx_handle, ble.rx_handle)
        self.assertEqual(transport._tx_handle, ble.tx_handle)
        # RX GATT buffer is sized to the max payload so writes received
        # at a negotiated MTU are not truncated to the 20-byte default.
        self.assertEqual(ble.buffer_calls, [(ble.rx_handle, 176, False)])

        ble.connect(7)
        # Each write is one raw payload frame (no stream header), even
        # for the tiny DEVICE_QUERY the Android app sends first.
        ble.client_write(b"hello")
        self.assertEqual(
            await asyncio.wait_for(transport.read_exact(8), timeout=1), b"<\x05\x00hello"
        )
        ble.client_write(b"\x16\x03")
        self.assertEqual(
            await asyncio.wait_for(transport.read_exact(5), timeout=1), b"<\x02\x00\x16\x03"
        )
        self.assertEqual(transport.rx_bytes, 7)
        # Framed session bytes are notified as raw payload only.
        await transport.write(b">\x05\x00world")
        self.assertEqual(ble.notifications, [(7, ble.tx_handle, b"world")])
        # Payloads over the default MTU-3 chunk as a fallback.
        ble.notifications.clear()
        await transport.write(bytes(range(50)))
        self.assertEqual(len(ble.notifications), 3)
        for conn, handle, data in ble.notifications:
            self.assertEqual(conn, 7)
            self.assertEqual(handle, ble.tx_handle)
            self.assertLessEqual(len(data), 20)
        self.assertEqual(b"".join(d for _, _, d in ble.notifications), bytes(range(50)))
        self.assertEqual(transport.tx_bytes, 55)

        # Disconnect wakes read_exact with None.
        ble.disconnect()
        self.assertIsNone(await asyncio.wait_for(transport.read_exact(4), timeout=1))

    async def test_write_uses_negotiated_mtu_and_retries_notify(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        self.assertEqual(transport._irq_mtu, 21)
        transport.start()
        ble.connect(3)
        # Android negotiates MTU 256; a 50-byte payload then fits one notify.
        transport._irq(21, (3, 256))
        self.assertEqual(transport.mtu, 256)
        payload = bytes(range(50))
        await transport.write(b">\x32\x00" + payload)
        self.assertEqual(notify_payloads(ble), [payload])
        # A notify attempted before encryption completes is retried
        # instead of dropping the session.
        ble.notifications.clear()
        ble.notify_failures = 3
        await transport.write(b">\x05\x00world")
        self.assertEqual(notify_payloads(ble), [b"world"])
        self.assertFalse(transport._closing)

    async def test_start_activates_ble_radio(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        self.assertFalse(ble.active())
        transport.start()
        self.assertTrue(ble.active())
        self.assertEqual(ble.active_calls, [True])
        transport.start()
        self.assertEqual(ble.active_calls, [True])

    async def test_bonding_secret_store_and_passkey(self):
        ble = FakeBLE()
        transport = BleByteTransport(
            ble=ble, name="mcmpy-test", uuid_cls=lambda s: s, passkey=123456
        )
        transport.start()
        self.assertIn({"gap_name": b"mcmpy-test"}, ble.config_calls)
        self.assertIn(
            {"io": 0, "mitm": True, "le_secure": True, "bond": True},
            ble.config_calls,
        )
        transport._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 3, 0))
        self.assertEqual(ble.passkeys, [(5, 3, 123456)])
        key = b"\x01" * 7
        value = b"\x02" * 32
        self.assertTrue(transport._irq(FakeBLE._IRQ_SET_SECRET, (1, key, value)))
        self.assertEqual(transport._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, key)), value)
        self.assertIsNone(transport._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, b"\x09" * 7)))
        self.assertEqual(transport._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, None)), value)
        self.assertTrue(transport._irq(FakeBLE._IRQ_SET_SECRET, (1, key, None)))
        self.assertIsNone(transport._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, key)))

    async def test_bond_secrets_persist_across_reboot(self):
        # Bonds persist to flash so pairing (and the PIN prompt) does not
        # repeat after every reboot, matching upstream firmware.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ble_secrets.json")
            ble1 = FakeBLE()
            t1 = BleByteTransport(ble=ble1, uuid_cls=lambda s: s, secrets_path=path)
            t1.start()
            # Security is configured even with the default passkey of 0,
            # because the characteristics require an authenticated link.
            self.assertIn(
                {"io": 0, "mitm": True, "le_secure": True, "bond": True},
                ble1.config_calls,
            )
            t1._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 3, 999999))
            self.assertEqual(ble1.passkeys, [(5, 3, 0)])
            irk = b"\x07" * 16
            peer = b"\x01" * 7
            self.assertTrue(t1._irq(FakeBLE._IRQ_SET_SECRET, (10, b"irk", irk)))
            self.assertTrue(t1._irq(FakeBLE._IRQ_SET_SECRET, (1, peer, b"\x02" * 88)))
            self.assertTrue(t1._irq(FakeBLE._IRQ_SET_SECRET, (2, peer, b"\x03" * 88)))
            # Fill past the cap: the oldest bond entries go, our IRK stays.
            for i in range(40):
                t1._irq(FakeBLE._IRQ_SET_SECRET, (1, bytes((i,)) * 7, b"\x04" * 88))
            self.assertLessEqual(len(t1._secrets), 32)
            self.assertEqual(t1._irq(FakeBLE._IRQ_GET_SECRET, (10, 0, b"irk")), irk)

            # A new transport on the same path (simulated reboot) sees
            # the persisted secrets before it even starts.
            ble2 = FakeBLE()
            t2 = BleByteTransport(ble=ble2, uuid_cls=lambda s: s, secrets_path=path)
            self.assertEqual(t2._irq(FakeBLE._IRQ_GET_SECRET, (10, 0, b"irk")), irk)
            self.assertIsNotNone(t2._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, bytes((39,)) * 7)))
            # Deletes persist too.
            last_peer = bytes((39,)) * 7
            self.assertTrue(t2._irq(FakeBLE._IRQ_SET_SECRET, (1, last_peer, None)))
            t3 = BleByteTransport(ble=FakeBLE(), uuid_cls=lambda s: s, secrets_path=path)
            self.assertIsNone(t3._irq(FakeBLE._IRQ_GET_SECRET, (1, 0, last_peer)))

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

    async def test_session_over_ble_raw_payloads(self):
        rt = Runtime(name="ble-node", lib_path=LIB)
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
            # The Android app negotiates a large MTU, so each response
            # payload fits in a single notification.
            transport._irq(21, (ble.conn_handle, 256))
            sent = 0

            # One raw payload per write, starting with DEVICE_QUERY as
            # the official Android app sends it (no stream header).
            ble.client_write(b"\x16\x03")
            sent += 2
            await wait_for(lambda: len(ble.notifications) >= 1)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], RESP_CODE_DEVICE_INFO)

            ble.notifications.clear()
            app_start = bytes((CMD_APP_START, 3)) + b"\x00" * 6
            ble.client_write(app_start)
            sent += len(app_start)
            await wait_for(lambda: len(ble.notifications) >= 1)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], RESP_CODE_SELF_INFO)
            self.assertEqual(frames[0][4:36], rt.pubkey)
            self.assertEqual(transport.rx_bytes, sent)

            ble.notifications.clear()
            get_channel = bytes((CMD_GET_CHANNEL, 0))
            ble.client_write(get_channel)
            sent += len(get_channel)
            await wait_for(lambda: len(ble.notifications) >= 1)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], RESP_CODE_CHANNEL_INFO)

            ble.notifications.clear()
            get_contacts = bytes((CMD_GET_CONTACTS,)) + b"\x00\x00\x00\x00"
            ble.client_write(get_contacts)
            sent += len(get_contacts)
            await wait_for(lambda: len(ble.notifications) >= 3)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 3)
            self.assertEqual(
                [f[0] for f in frames],
                [RESP_CODE_CONTACTS_START, 3, RESP_CODE_END_OF_CONTACTS],
            )
            self.assertEqual(frames[1][100:132].rstrip(b"\x00"), b"alice")

            # CLI command extension over BLE.
            ble.notifications.clear()
            cli = bytes((CMD_RUN_CLI_COMMAND,)) + b"stats"
            ble.client_write(cli)
            sent += len(cli)
            await wait_for(lambda: len(ble.notifications) >= 1)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], 29)
            self.assertIn(b"rx_total=", frames[0][1:])
            self.assertEqual(transport.rx_bytes, sent)

            # Private key export over BLE: one payload notification.
            ble.notifications.clear()
            ble.client_write(bytes((CMD_EXPORT_PRIVATE_KEY,)))
            await wait_for(lambda: len(ble.notifications) >= 1)
            frames = notify_payloads(ble)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][0], RESP_CODE_PRIVATE_KEY)
            self.assertEqual(frames[0][1:], rt.export_private_key())

            # Client disconnect -> session ends, service re-advertises.
            adv_before = len(ble.adv_calls)
            ble.disconnect()
            await wait_for(lambda: len(ble.adv_calls) > adv_before)
            # Next connected client opens a new session.
            ble.connect()
            await wait_for(lambda: service.sessions >= 2)
        finally:
            service.stop()
            try:
                await asyncio.wait_for(task, timeout=2)
            except Exception:
                task.cancel()

    async def test_ble_dormant_while_tcp_companion_active(self):
        # One companion connection total: while a TCP-side session holds
        # the runtime slot, BLE still advertises (so a connecting central
        # can evict it, covered separately) but claims no session until a
        # client connects; once the slot frees, sessions work normally.
        rt = Runtime(name="ble-dormant", lib_path=LIB)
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
            await wait_for(lambda: len(ble.adv_calls) >= 1)
            await asyncio.sleep(0.2)
            self.assertEqual(service.sessions, 0)  # advertising, no session yet

            cli_t.close()  # TCP-side companion disconnects, freeing the slot
            await wait_for(lambda: not rt.has_companion())
            ble.connect()
            ble.client_write(bytes((CMD_APP_START, 3)) + b"\x00" * 6)
            await wait_for(lambda: len(ble.notifications) >= 1)
            payload = b"".join(notify_payloads(ble))
            self.assertEqual(payload[0], RESP_CODE_SELF_INFO)
        finally:
            service.stop()
            cli_t.close()
            for t in (task, holder_task):
                try:
                    await asyncio.wait_for(t, timeout=2)
                except Exception:
                    t.cancel()

    async def test_ble_connected_evicts_other_transport(self):
        # Newest client wins across transports: a BLE central connecting
        # while a memory/TCP-side session holds the slot evicts it.
        rt = Runtime(name="ble-evict", lib_path=LIB)
        rt.start(0)
        srv_t, cli_t = MemoryByteTransport.pair()
        holder = MeshCoreCompanionSession(rt, srv_t)
        holder_task = asyncio.create_task(holder.run())
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport)
        task = asyncio.create_task(service.run())
        try:
            await wait_for(lambda: rt.active_companion() is holder)
            ble.connect()
            await wait_for(lambda: service.sessions >= 1)
            ble.client_write(bytes((CMD_APP_START, 3)) + b"\x00" * 6)
            await wait_for(lambda: len(ble.notifications) >= 1)
            payload = b"".join(notify_payloads(ble))
            self.assertEqual(payload[0], RESP_CODE_SELF_INFO)
            await asyncio.wait_for(holder_task, timeout=2)
        finally:
            service.stop()
            cli_t.close()
            for t in (task, holder_task):
                try:
                    await asyncio.wait_for(t, timeout=2)
                except Exception:
                    t.cancel()

    async def test_ble_advertising_does_not_hold_companion_slot(self):
        # Idle BLE advertising must not claim the single companion slot, so a
        # TCP-side session can connect while BLE is waiting for a client.
        rt = Runtime(name="ble-idle", lib_path=LIB)
        rt.start(0)
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport)
        task = asyncio.create_task(service.run())
        srv_t, cli_t = MemoryByteTransport.pair()
        holder = MeshCoreCompanionSession(rt, srv_t)
        holder_task = None
        try:
            await wait_for(lambda: len(ble.adv_calls) >= 1)
            self.assertFalse(rt.has_companion())
            self.assertEqual(service.sessions, 0)
            holder_task = asyncio.create_task(holder.run())
            await wait_for(lambda: rt.active_companion() is holder)
        finally:
            service.stop()
            cli_t.close()
            for t in (task, holder_task):
                if t is None:
                    continue
                try:
                    await asyncio.wait_for(t, timeout=2)
                except Exception:
                    t.cancel()

    async def test_ubluepy_fallback_transport_and_session(self):
        upy = FakeUbluepy()
        ble = BleByteTransport(bt_module=upy, name="mcmpy-test")
        ble.start()
        periph = upy.peripherals[0]
        self.assertEqual(len(periph.services), 1)
        service = periph.services[0]
        self.assertEqual(service.uuid.value, SERVICE_UUID_STR)
        rx_char, tx_char = service.chars
        self.assertEqual(rx_char.uuid.value, RX_CHAR_UUID_STR)
        self.assertEqual(tx_char.uuid.value, TX_CHAR_UUID_STR)
        self.assertEqual(rx_char.handle, ble._rx_handle)
        self.assertEqual(tx_char.handle, ble._tx_handle)
        self.assertFalse(rx_char.attrs & FakeUbluepy.Characteristic.ATTR_CCCD)
        self.assertTrue(tx_char.attrs & FakeUbluepy.Characteristic.ATTR_CCCD)
        # 128-bit service UUID advertising leaves room for an 8-byte name.
        self.assertEqual(periph.advertise_calls[-1][0], "mcmpy-te")
        self.assertEqual(periph.advertise_calls[-1][1], [service])

        periph.connect(7)
        # CCCD enable write to the TX characteristic must be ignored.
        periph.write_handle(tx_char.cccd_handle, b"\x01\x00")
        # Each write is one raw payload frame.
        periph.write_handle(rx_char.handle, b"hello")
        self.assertEqual(
            await asyncio.wait_for(ble.read_exact(8), timeout=1),
            b"<\x05\x00hello",
        )
        periph.write_handle(rx_char.handle, b"\x16\x03")
        self.assertEqual(
            await asyncio.wait_for(ble.read_exact(5), timeout=1),
            b"<\x02\x00\x16\x03",
        )
        await ble.write(bytes(range(50)))
        self.assertEqual(len(tx_char.writes), 3)
        self.assertTrue(all(len(chunk) <= 20 for chunk in tx_char.writes))
        self.assertEqual(b"".join(tx_char.writes), bytes(range(50)))
        self.assertEqual(ble.rx_bytes, 7)
        self.assertEqual(ble.tx_bytes, 50)
        periph.disconnect_event()
        self.assertIsNone(await asyncio.wait_for(ble.read_exact(4), timeout=1))

    async def test_ubluepy_companion_service(self):
        rt = Runtime(name="ble-node", lib_path=LIB)
        rt.start(0)
        upy = FakeUbluepy()
        transport = BleByteTransport(bt_module=upy, name="ble-node")
        service = BleCompanionService(rt, transport, admin=True)
        task = asyncio.create_task(service.run())
        try:
            await wait_for(lambda: len(upy.peripherals[0].advertise_calls) >= 1)
            periph = upy.peripherals[0]
            periph.connect(2)
            rx_char, tx_char = periph.services[0].chars
            periph.write_handle(rx_char.handle, bytes((CMD_APP_START, 3)) + b"\x00" * 6)
            await wait_for(lambda: len(tx_char.writes) >= 1)
            payload = b"".join(tx_char.writes)
            self.assertEqual(payload[0], RESP_CODE_SELF_INFO)
            self.assertEqual(payload[4:36], rt.pubkey)

            adv_before = len(periph.advertise_calls)
            periph.disconnect_event()
            await wait_for(lambda: len(periph.advertise_calls) > adv_before)
            periph.connect(3)
            await wait_for(lambda: service.sessions >= 2)
        finally:
            service.stop()
            try:
                await asyncio.wait_for(task, timeout=2)
            except Exception:
                task.cancel()

    async def test_service_stop_disconnects_client(self):
        rt = Runtime(name="ble-stop", lib_path=LIB)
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
