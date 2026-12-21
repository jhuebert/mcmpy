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


async def wait_for(pred):
    for _ in range(200):
        if pred():
            return
        await asyncio.sleep_ms(5)
    raise AssertionError("timeout")


class UUUID:
    def __init__(self, value):
        self.value = value


class UCharacteristic:
    ATTR_CCCD = 1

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


class UService:
    def __init__(self, uuid):
        self.uuid = uuid
        self.handle = 0x10
        self.next_handle = 0x11
        self.chars = []

    def addCharacteristic(self, char):
        char.handle = self.next_handle
        self.next_handle += 1
        if char.attrs & UCharacteristic.ATTR_CCCD:
            char.cccd_handle = self.next_handle
            self.next_handle += 1
        self.chars.append(char)


UPERIPHS = []


class UPeripheral:
    def __init__(self):
        self.handler = None
        self.services = []
        self.adv_calls = []
        self.advertise_stop_calls = 0
        self.disconnect_calls = 0
        self.conn = None
        UPERIPHS.append(self)

    def setConnectionHandler(self, fn):
        self.handler = fn

    def addService(self, service):
        self.services.append(service)

    def advertise(self, device_name=None, services=None, data=None, connectable=None):
        self.adv_calls.append((device_name, services))

    def advertise_stop(self):
        self.advertise_stop_calls += 1

    def disconnect(self):
        self.disconnect_calls += 1

    def connect(self, conn=1):
        self.conn = conn
        self.handler(16, conn, None)

    def disconnect_event(self):
        ch = self.conn
        self.conn = None
        self.handler(17, ch, None)

    def write_handle(self, handle, data):
        self.handler(80, handle, bytearray(data))


class UConstants:
    EVT_GAP_CONNECTED = 16
    EVT_GAP_DISCONNECTED = 17
    EVT_GATTS_WRITE = 80


class FakeUbluepy:
    UUID = UUUID
    Characteristic = UCharacteristic
    Service = UService
    Peripheral = UPeripheral
    constants = UConstants


async def main():
    rt = Runtime(name="mpy-ble")
    rt.add_channel("home", psk=b"secret")
    rt.start(0)
    ble = FakeBLE()
    transport = BleByteTransport(ble=ble, name="mpy-ble", uuid_cls=lambda s: s)
    service = BleCompanionService(rt, transport, admin=True)
    task = asyncio.create_task(service.run())
    await wait_for(lambda: len(ble.adv) >= 1)
    assert ble.active() and ble.active_calls == [True], ble.active_calls
    assert ble.buffer_calls == [(ble.rx_handle, 176, False)], ble.buffer_calls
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
    ble.disconnect()
    await wait_for(lambda: len(ble.adv) >= 2)
    ble.connect()
    await wait_for(lambda: service.sessions >= 2)
    service.stop()
    await task

    # nRF52840 ubluepy fallback path (T1000-E) with fake ubluepy objects.
    rt2 = Runtime(name="mpy-ubluepy")
    rt2.start(0)
    upy = FakeUbluepy()
    transport2 = BleByteTransport(bt_module=upy, name="mcmpy")
    service2 = BleCompanionService(rt2, transport2, admin=True)
    task2 = asyncio.create_task(service2.run())
    await wait_for(lambda: len(UPERIPHS) == 1 and len(UPERIPHS[0].adv_calls) >= 1)
    periph = UPERIPHS[0]
    periph.connect(2)
    rx_char, tx_char = periph.services[0].chars
    # CCCD enable write must be ignored before RX data.
    periph.write_handle(tx_char.cccd_handle, b"\x01\x00")
    periph.write_handle(rx_char.handle, bytes((1, 3)) + b"\x00" * 6)
    await wait_for(lambda: len(b"".join(tx_char.writes)) >= 5)
    f2 = b"".join(tx_char.writes)
    assert f2[0] == 5 and f2[4:36] == rt2.pubkey, f2
    assert periph.adv_calls[-1][0] == "mcmpy"
    periph.disconnect_event()
    await wait_for(lambda: len(periph.adv_calls) >= 2)
    periph.connect(3)
    await wait_for(lambda: service2.sessions >= 2)
    service2.stop()
    await task2
    print("MicroPython BLE smoke test: OK")


asyncio.run(main())
