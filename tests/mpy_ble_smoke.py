# MicroPython unix-port smoke test for the BLE companion byte transport.
import asyncio
import os
import mcmpy as mesh
from mcmpy._runtime import Runtime
from mcmpy.ble_companion import BleByteTransport, BleCompanionService


class FakeBLE:
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010
    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3
    _IRQ_ENCRYPTION_UPDATE = 28

    def __init__(self):
        self.irq_fn = None
        self.notifications = []
        self.pending = {}
        self.adv = []
        self.disconnects = []
        self.conn = None
        self.active_state = False
        self.active_calls = []
        self.buffer_calls = []
        self.rx_handle = 10
        self.tx_handle = 11

    def active(self, enabled=None):
        if enabled is None:
            return self.active_state
        self.active_state = bool(enabled)
        self.active_calls.append(self.active_state)
        return self.active_state

    def irq(self, fn):
        self.irq_fn = fn

    def gatts_register_services(self, services):
        self.services = services
        return ((self.rx_handle, self.tx_handle),)

    def gatts_read(self, handle):
        return self.pending.pop(handle, b"")

    def gatts_set_buffer(self, handle, length, append):
        self.buffer_calls.append((handle, length, append))

    def gatts_notify(self, conn, handle, data):
        self.notifications.append(bytes(data))

    def gap_advertise(self, interval, adv_data=None, resp_data=None):
        self.adv.append((interval, adv_data, resp_data))

    def gap_disconnect(self, conn):
        self.disconnects.append(conn)
        if self.conn == conn:
            self.conn = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (conn,))

    def connect(self, conn=1, secured=True):
        self.conn = conn
        self.irq_fn(self._IRQ_CENTRAL_CONNECT, (conn, 0, 0, 0))
        if secured:
            self.irq_fn(self._IRQ_ENCRYPTION_UPDATE, (conn, 1, 1, 1, 16))

    def disconnect(self):
        ch = self.conn
        self.conn = None
        self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (ch,))

    def client_write(self, data):
        self.pending[self.rx_handle] = bytes(data)
        self.irq_fn(self._IRQ_GATTS_WRITE, (self.conn, self.rx_handle))

    def outbound(self):
        return b"".join(self.notifications)


async def wait_for(pred):
    for _ in range(200):
        if pred():
            return
        await asyncio.sleep_ms(5)
    raise AssertionError("timeout")


async def main():
    rt = Runtime(name="mpy-ble")
    rt.add_channel("home", psk=b"secret")
    rt.start(0)
    ble = FakeBLE()
    transport = BleByteTransport(ble=ble, name="MeshCore-mpy-ble", uuid_cls=lambda s: s)
    service = BleCompanionService(rt, transport, admin=True)
    task = asyncio.create_task(service.run())
    await wait_for(lambda: len(ble.adv) >= 1)
    assert ble.active() and ble.active_calls == [True], ble.active_calls
    assert ble.buffer_calls == [(ble.rx_handle, 176, False)], ble.buffer_calls
    assert transport.passkey == 123456
    adv = bytes(ble.adv[-1][1])
    assert b"mpy-ble" not in adv and b"\x11\x07" in adv, adv
    assert b"MeshCore-mpy-ble" in bytes(ble.adv[-1][2]), ble.adv[-1]
    assert transport.set_name("MeshCore-renamed") is True
    assert b"MeshCore-renamed" not in bytes(ble.adv[-1][1])
    assert b"MeshCore-renamed" in bytes(ble.adv[-1][2]), ble.adv[-1]
    assert transport._irq(30, (1, b"\x01" * 7, b"\x02" * 32)) is True
    assert transport._irq(29, (1, 0, b"\x01" * 7)) == b"\x02" * 32
    # Bond-secret persistence roundtrip (simulated reboot).
    pt = BleByteTransport(
        ble=FakeBLE(), name="mpy-ble", uuid_cls=lambda s: s, secrets_path="ble_smoke_secrets.json"
    )
    pt._irq(30, (10, b"irk", b"\x07" * 16))
    pt._irq(30, (1, b"\x01" * 7, b"\x02" * 88))
    pt._save_secrets()
    pt2 = BleByteTransport(
        ble=FakeBLE(), name="mpy-ble", uuid_cls=lambda s: s, secrets_path="ble_smoke_secrets.json"
    )
    assert pt2._irq(29, (10, 0, b"irk")) == b"\x07" * 16
    assert pt2._irq(29, (1, 0, b"\x01" * 7)) == b"\x02" * 88
    try:
        os.remove("ble_smoke_secrets.json")
    except Exception:
        pass
    ble.connect()
    transport._irq(21, (ble.conn, 179))
    # One raw payload per write, no stream header, like the Android app.
    ble.client_write(b"\x16\x03")
    await wait_for(lambda: len(ble.outbound()) >= 5)
    out = ble.outbound()
    assert out[0] == 13, out  # RESP_CODE_DEVICE_INFO, raw payload notify
    ble.notifications.clear()
    ble.client_write(bytes((1, 3)) + b"\x00" * 6)
    await wait_for(lambda: len(ble.outbound()) >= 5)
    f = ble.outbound()
    assert f[0] == 5 and f[4:36] == rt.pubkey, f
    adv_before = len(ble.adv)
    ble.disconnect()
    await wait_for(lambda: len(ble.adv) > adv_before)
    ble.connect()
    transport._irq(21, (ble.conn, 179))
    await wait_for(lambda: service.sessions >= 2)
    service.stop()
    await task

    print("MicroPython BLE smoke test: OK")


asyncio.run(main())
