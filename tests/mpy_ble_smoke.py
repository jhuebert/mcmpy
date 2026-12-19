# MicroPython unix-port smoke test for the BLE companion byte transport.
import asyncio
import struct
import mcmpy as mesh
from mcmpy.ble_companion import BleByteTransport, BleCompanionService


class FakeBLE:
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010
    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3

    def __init__(self):
        self.irq_fn = None
        self.notifications = []
        self.pending = {}
        self.adv = []
        self.disconnects = []
        self.conn = None
        self.rx_handle = 10
        self.tx_handle = 11

    def irq(self, fn):
        self.irq_fn = fn

    def gatts_register_services(self, services):
        self.services = services
        return ((self.rx_handle, self.tx_handle),)

    def gatts_read(self, handle):
        return self.pending.pop(handle, b"")

    def gatts_notify(self, conn, handle, data):
        assert len(data) <= 20
        self.notifications.append(bytes(data))

    def gap_advertise(self, interval, adv_data=None):
        self.adv.append((interval, adv_data))

    def gap_disconnect(self, conn):
        self.disconnects.append(conn)
        if self.conn == conn:
            self.conn = None
            self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (conn,))

    def connect(self, conn=1):
        self.conn = conn
        self.irq_fn(self._IRQ_CENTRAL_CONNECT, (conn, 0, 0, 0))

    def disconnect(self):
        ch = self.conn
        self.conn = None
        self.irq_fn(self._IRQ_CENTRAL_DISCONNECT, (ch,))

    def client_write(self, data):
        self.pending[self.rx_handle] = bytes(data)
        self.irq_fn(self._IRQ_GATTS_WRITE, (self.conn, self.rx_handle))

    def outbound(self):
        return b"".join(self.notifications)


def frame(payload):
    return b"<" + struct.pack("<H", len(payload)) + payload


async def wait_for(pred):
    for _ in range(200):
        if pred():
            return
        await asyncio.sleep_ms(5)
    raise AssertionError("timeout")


async def main():
    rt = mesh.Runtime(name="mpy-ble")
    rt.add_channel("home", psk=b"secret")
    rt.start(0)
    ble = FakeBLE()
    transport = BleByteTransport(ble=ble, name="mpy-ble", uuid_cls=lambda s: s)
    service = BleCompanionService(rt, transport, admin=True)
    task = asyncio.create_task(service.run())
    await wait_for(lambda: len(ble.adv) >= 1)
    ble.connect()
    wire = frame(bytes((1, 3)))
    for b in wire:
        ble.client_write(bytes((b,)))
    await wait_for(lambda: len(ble.outbound()) >= 3 + 5)
    out = ble.outbound()
    assert out[0] == 0x3E
    n = struct.unpack("<H", out[1:3])[0]
    f = out[3 : 3 + n]
    assert f[0] == 5 and f[4:36] == rt.pubkey, f
    ble.disconnect()
    await wait_for(lambda: service.sessions >= 2 and len(ble.adv) >= 2)
    service.stop()
    await task
    print("MicroPython BLE smoke test: OK")


asyncio.run(main())
