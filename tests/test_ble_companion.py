import asyncio
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
import mcmpy.ble_companion as ble_companion  # noqa: E402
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


from _helpers import FakeBLE, frame  # noqa: E402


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
        self.assertEqual(
            adv,
            b"\x02\x01\x06\x11\x07"
            + bytes.fromhex("9ecadc240ee5a9e093f3a3b50100406e"),
        )
        self.assertNotIn(b"mcmpy", adv)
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

    async def test_idle_read_waits_for_events_without_polling(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        transport.start()
        ble.connect(1)
        transport._fast = False
        sleeps = []
        original = ble_companion._sleep_ms

        async def tracking_sleep(ms):
            sleeps.append(ms)
            await original(ms)

        with mock.patch.object(ble_companion, "_sleep_ms", tracking_sleep):
            task = asyncio.create_task(transport.read_exact(5))
            await asyncio.sleep(0.05)
            self.assertEqual(sleeps, [])
            ble.client_write(b"hi")
            self.assertEqual(
                await asyncio.wait_for(task, timeout=1), b"<\x02\x00hi"
            )

    async def test_advertising_service_waits_for_events_without_polling(self):
        rt = Runtime(name="ble-idle-wait", lib_path=LIB)
        rt.start(0)
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        service = BleCompanionService(rt, transport)
        sleeps = []
        original = ble_companion._sleep_ms

        async def tracking_sleep(ms):
            sleeps.append(ms)
            await original(ms)

        with mock.patch.object(ble_companion, "_sleep_ms", tracking_sleep):
            task = asyncio.create_task(service.run())
            try:
                await wait_for(lambda: len(ble.adv_calls) >= 1)
                await asyncio.sleep(0.05)
                self.assertEqual(sleeps, [])
            finally:
                service.stop()
                await asyncio.wait_for(task, timeout=2)

    async def test_auth_starts_fast_profile_without_bonded(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        values = {"ble_conn_ms": 60, "ble_lat": 1, "ble_sync_ms": 15, "ble_quiet_s": 2}
        transport._power_value = lambda name, default: values.get(name, default)
        calls = []

        def set_params(conn_handle, interval_ms, latency, timeout_ms):
            calls.append((conn_handle, interval_ms, latency, timeout_ms))
            return 0

        fake = types.SimpleNamespace(ble_set_conn_params=set_params)
        transport.start()
        with mock.patch.dict(sys.modules, {"_mcmpy": fake}), \
                mock.patch.object(ble_companion, "_mono_ms", return_value=1000):
            ble.connect(5, secured=False)
            transport._irq(FakeBLE._IRQ_ENCRYPTION_UPDATE, (5, 1, 1, 0, 16))
            transport._maybe_idle_profile()
        self.assertEqual(calls, [(5, 15, 0, 4000)])
        self.assertTrue(transport._fast)
        self.assertEqual(transport.last_conn_update_rc, 0)

    async def test_profile_update_retries_and_burst_promotes_back(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        values = {"ble_conn_ms": 60, "ble_lat": 1, "ble_sync_ms": 15, "ble_quiet_s": 2}
        transport._power_value = lambda name, default: values.get(name, default)
        calls = []
        results = [5, 0, 0, 0]

        def set_params(conn_handle, interval_ms, latency, timeout_ms):
            calls.append((conn_handle, interval_ms, latency, timeout_ms))
            return results.pop(0) if results else 0

        fake = types.SimpleNamespace(ble_set_conn_params=set_params)
        transport.start()
        now = [1000]

        def mono():
            return now[0]

        with mock.patch.dict(sys.modules, {"_mcmpy": fake}), \
                mock.patch.object(ble_companion, "_mono_ms", mono):
            ble.connect(5, secured=False)
            transport._irq(FakeBLE._IRQ_ENCRYPTION_UPDATE, (5, 1, 1, 0, 16))
            transport._maybe_idle_profile()
            self.assertTrue(transport._profile_pending)
            self.assertEqual(transport.last_conn_update_rc, 5)
            now[0] = 1050
            transport._maybe_idle_profile()
            self.assertEqual(len(calls), 1)
            now[0] = 1100
            transport._maybe_idle_profile()
            self.assertEqual(calls[-1], (5, 15, 0, 4000))
            self.assertFalse(transport._profile_pending)
            self.assertEqual(transport.last_conn_update_rc, 0)

            now[0] = 3100
            transport._maybe_idle_profile()
            self.assertEqual(calls[-1], (5, 60, 1, 4000))
            self.assertFalse(transport._fast)

            now[0] = 4000
            transport._note_activity()
            now[0] = 4100
            transport._note_activity()
            self.assertFalse(transport._fast)
            now[0] = 4200
            transport._note_activity()
            self.assertTrue(transport._fast)
            transport._maybe_idle_profile()
            self.assertEqual(calls[-1], (5, 15, 0, 4000))

    async def test_burst_write_uses_short_notification_spacing(self):
        ble = FakeBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        transport.start()
        ble.connect(1)
        sleeps = []

        async def fake_sleep(ms):
            sleeps.append(ms)

        transport._last_notify_ms = 1000
        with mock.patch.object(ble_companion, "_sleep_ms", fake_sleep), \
                mock.patch.object(ble_companion, "_mono_ms", return_value=1000):
            await transport.write(b"normal")
            await transport.write_burst(b"burst")
        self.assertEqual(sleeps, [15, 10])

    async def test_queued_independent_frames_use_burst_transport(self):
        rt = Runtime(name="ble-queued-burst", lib_path=LIB)
        rt.start(0)

        class RecordingTransport:
            def __init__(self):
                self.calls = []
                self.closed = False

            async def write(self, data):
                self.calls.append(("normal", bytes(data)))

            async def write_burst(self, data):
                self.calls.append(("burst", bytes(data)))

            def close(self):
                self.closed = True

        transport = RecordingTransport()
        session = MeshCoreCompanionSession(rt, transport, heartbeat_interval_s=0)
        session._write_event = asyncio.Event()
        task = asyncio.create_task(session._writer_loop())
        try:
            session._enqueue(b"\x01")
            session._enqueue(b"\x02")
            await wait_for(lambda: len(transport.calls) >= 2)
            self.assertEqual(
                [kind for kind, _ in transport.calls], ["normal", "burst"]
            )
        finally:
            session._closing = True
            session._write_event.set()
            await asyncio.wait_for(task, timeout=1)

    async def test_multi_frame_response_uses_burst_transport(self):
        rt = Runtime(name="ble-burst", lib_path=LIB)
        rt.start(0)

        class BurstTransport:
            def __init__(self, incoming):
                self._buf = bytearray(incoming)
                self._closed = False
                self._wake = asyncio.Event()
                self.calls = []

            async def read_exact(self, n):
                while len(self._buf) < n:
                    if self._closed:
                        return None
                    await self._wake.wait()
                out = bytes(self._buf[:n])
                self._buf = self._buf[n:]
                return out

            async def write(self, data):
                self.calls.append(("normal", bytes(data)))

            async def write_burst(self, data):
                self.calls.append(("burst", bytes(data)))

            def close(self):
                self._closed = True
                self._wake.set()

        transport = BurstTransport(frame(bytes((CMD_GET_CHANNEL,))))
        session = MeshCoreCompanionSession(rt, transport, admin=True)
        task = asyncio.create_task(session.run())
        try:
            await wait_for(lambda: len(transport.calls) >= 40)
            self.assertEqual(len(transport.calls), 40)
            self.assertEqual(transport.calls[0][0], "normal")
            self.assertTrue(all(kind == "burst" for kind, _ in transport.calls[1:]))
            self.assertTrue(all(data[3] == 18 for _, data in transport.calls))
        finally:
            transport.close()
            try:
                await asyncio.wait_for(task, timeout=2)
            except Exception:
                task.cancel()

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
        class OrderedBLE(FakeBLE):
            def __init__(self):
                FakeBLE.__init__(self)
                self.order = []

            def config(self, **kwargs):
                self.order.append(("config", sorted(kwargs)))
                return FakeBLE.config(self, **kwargs)

            def active(self, enabled=None):
                if enabled is not None:
                    self.order.append(("active", bool(enabled)))
                return FakeBLE.active(self, enabled)

        ble = OrderedBLE()
        transport = BleByteTransport(ble=ble, uuid_cls=lambda s: s)
        self.assertFalse(ble.active())
        transport.start()
        self.assertTrue(ble.active())
        self.assertEqual(ble.active_calls, [True])
        # Security must be configured before NimBLE starts so the first
        # pairing exchange uses it.
        names = [item[0] for item in ble.order]
        self.assertLess(names.index("config"), names.index("active"))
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
        # Display-only pairing shows the configured fixed PIN for the client
        # to enter instead of using numeric comparison.
        transport._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 3, 0))
        self.assertEqual(ble.passkeys, [(5, 3, 123456)])
        self.assertEqual(transport.passkey_actions, 1)
        self.assertEqual(transport.last_passkey_action, 3)
        self.assertEqual(transport.last_passkey, 123456)
        self.assertEqual(transport.last_passkey_error, "")
        transport._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 4, 123456))
        self.assertEqual(ble.passkeys[-1], (5, 4, 0))
        self.assertEqual(transport.passkey_actions, 2)
        self.assertEqual(transport.last_passkey_action, 4)
        self.assertEqual(transport.last_passkey, 0)
        ble.gap_passkey = lambda *args: (_ for _ in ()).throw(OSError("inject failed"))
        transport._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 4, 123456))
        self.assertEqual(transport.passkey_actions, 3)
        self.assertEqual(transport.last_passkey_action, 4)
        self.assertEqual(transport.last_passkey_error, "OSError('inject failed')")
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
            # Security is configured with the default passkey of 123456,
            # because the characteristics require an authenticated link.
            self.assertEqual(t1.passkey, 123456)
            self.assertIn(
                {"io": 0, "mitm": True, "le_secure": True, "bond": True},
                ble1.config_calls,
            )
            t1._irq(FakeBLE._IRQ_PASSKEY_ACTION, (5, 3, 999999))
            self.assertEqual(ble1.passkeys, [(5, 3, 123456)])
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

    async def test_set_name_updates_gap_name_and_advertising(self):
        ble = FakeBLE()
        transport = BleByteTransport(
            ble=ble, name="MeshCore-Old", uuid_cls=lambda s: s
        )
        transport.start()
        self.assertIn({"gap_name": b"MeshCore-Old"}, ble.config_calls)
        adv_before = len(ble.adv_calls)
        self.assertTrue(transport.set_name("MeshCore-New"))
        self.assertFalse(transport.set_name("MeshCore-New"))
        self.assertIn({"gap_name": b"MeshCore-New"}, ble.config_calls)
        self.assertGreater(len(ble.adv_calls), adv_before)
        adv = bytes(ble.adv_calls[-1][1])
        self.assertNotIn(b"MeshCore", adv)
        rsp = bytes(ble.adv_calls[-1][2])
        self.assertIn(b"MeshCore-New", rsp)
        self.assertNotIn(b"MeshCore-Old", rsp)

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
