"""BLE companion transport for the MeshCore companion frame protocol.

Exposes the Nordic UART / MeshCore companion GATT service over MicroPython's
``ubluetooth`` (ESP32, nRF52840, etc.) and feeds the same
``MeshCoreCompanionSession`` used by the TCP endpoint:

    Service UUID: 6E400001-B5A3-F393-E0A9-E50E24DCCA9E
    RX  (write):  6E400002-B5A3-F393-E0A9-E50E24DCCA9E  (app -> radio)
    TX  (notify): 6E400003-B5A3-F393-E0A9-E50E24DCCA9E  (radio -> app)

The transport is also testable on CPython/MicroPython by passing a fake BLE
object and UUID factory. Writes are reassembled across arbitrary BLE MTU
chunks; notifications are chunked to fit the default 20-byte ATT payload.
"""

import struct

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

SERVICE_UUID_STR = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
RX_CHAR_UUID_STR = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_CHAR_UUID_STR = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

DEFAULT_MTU = 23
MAX_RX_BUFFER = 1024


async def _sleep_ms(ms):
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


def _load_bt_module():
    try:
        import bluetooth as bt
        return bt
    except ImportError:
        import ubluetooth as bt
        return bt


class BleByteTransport:
    """Byte transport over a MeshCore/NUS-style BLE GATT service."""

    def __init__(self, ble=None, name="mcmpy", uuid_cls=None, bt_module=None):
        self._bt = bt_module
        if self._bt is None and (ble is None or uuid_cls is None):
            self._bt = _load_bt_module()
        if ble is None:
            ble = self._bt.BLE()
        self.ble = ble
        if uuid_cls is None:
            uuid_cls = self._bt.UUID
        self._uuid_cls = uuid_cls
        self.name = name
        self.service_uuid = uuid_cls(SERVICE_UUID_STR)
        self.rx_uuid = uuid_cls(RX_CHAR_UUID_STR)
        self.tx_uuid = uuid_cls(TX_CHAR_UUID_STR)
        self._bt = bt_module if bt_module is not None else getattr(self, "_bt", None)

        self._irq_connect = getattr(self._bt, "_IRQ_CENTRAL_CONNECT", 1) if self._bt else 1
        self._irq_disconnect = getattr(self._bt, "_IRQ_CENTRAL_DISCONNECT", 2) if self._bt else 2
        self._irq_write = getattr(self._bt, "_IRQ_GATTS_WRITE", 3) if self._bt else 3
        self._irq_mtu = getattr(self._bt, "_IRQ_MTU_EXCHANGED", None) if self._bt else None
        self._flag_write = getattr(self._bt, "FLAG_WRITE", 0x0008) if self._bt else 0x0008
        self._flag_write_nr = getattr(self._bt, "FLAG_WRITE_NO_RESPONSE", 0x0004) if self._bt else 0x0004
        self._flag_notify = getattr(self._bt, "FLAG_NOTIFY", 0x0010) if self._bt else 0x0010

        self._rx_handle = None
        self._tx_handle = None
        self._registered = False
        self._adv_running = False
        self._conn_handle = None
        self._rx = bytearray()
        self._closing = False
        self._stopped = False
        self.mtu = DEFAULT_MTU
        self.max_rx_buffer = MAX_RX_BUFFER
        self.dropped_notifies = 0
        self.connect_count = 0
        self.disconnect_count = 0
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.on_connect = None
        self.on_disconnect = None
        self.on_write = None

    # -- setup / lifecycle -------------------------------------------------

    def _register(self):
        if self._registered:
            return
        rx_flags = self._flag_write | self._flag_write_nr
        services = (
            (
                self.service_uuid,
                (
                    (self.rx_uuid, rx_flags),
                    (self.tx_uuid, self._flag_notify),
                ),
            ),
        )
        handles = self.ble.gatts_register_services(services)
        if handles and isinstance(handles[0], (tuple, list)):
            handles = handles[0]
        self._rx_handle = handles[0]
        self._tx_handle = handles[1]
        self._registered = True

    def _adv_payload(self):
        adv_fn = getattr(self._bt, "advertising_payload", None) if self._bt else None
        if adv_fn is not None:
            try:
                return adv_fn(name=self.name, services=[self.service_uuid])
            except Exception:
                try:
                    return adv_fn(name=self.name)
                except Exception:
                    pass
        name = self.name.encode("utf-8")[:20]
        return bytes((0x02, 0x01, 0x06, len(name) + 1, 0x09)) + name

    def start(self):
        """Register the GATT service, install the IRQ handler and advertise."""
        self._closing = False
        self._stopped = False
        self._register()
        self.ble.irq(self._irq)
        self._advertise()
        return self

    def reset(self):
        """Prepare for a new connection after the previous session ended."""
        self._closing = False
        self._stopped = False
        self._conn_handle = None
        self._rx = bytearray()
        self._register()
        self.ble.irq(self._irq)
        self._advertise()
        return self

    def _advertise(self):
        adv_data = self._adv_payload()
        try:
            self.ble.gap_advertise(100000, adv_data=adv_data)
            self._adv_running = True
        except Exception:
            self._adv_running = False
        return self._adv_running

    def stop_advertising(self):
        if self._adv_running:
            try:
                self.ble.gap_advertise(None)
            except Exception:
                pass
            self._adv_running = False

    # -- IRQ ---------------------------------------------------------------

    def _irq(self, event, data):
        if event == self._irq_connect:
            conn_handle = data[0]
            self._conn_handle = conn_handle
            self._closing = False
            self._rx = bytearray()
            self.connect_count += 1
            # Advertising stops automatically on connect; track it.
            self._adv_running = False
            if self.on_connect is not None:
                try:
                    self.on_connect(conn_handle)
                except Exception:
                    pass
            return
        if event == self._irq_disconnect:
            self._conn_handle = None
            self.disconnect_count += 1
            self._closing = True
            if self.on_disconnect is not None:
                try:
                    self.on_disconnect()
                except Exception:
                    pass
            return
        if event == self._irq_write:
            conn_handle, attr_handle = data[0], data[1]
            if attr_handle != self._rx_handle:
                return
            try:
                chunk = self.ble.gatts_read(attr_handle)
            except Exception:
                return
            if not chunk:
                return
            if len(self._rx) + len(chunk) > self.max_rx_buffer:
                # Malformed/runaway client: drop the connection.
                self._rx = bytearray()
                self._disconnect(conn_handle)
                return
            self._rx.extend(chunk)
            self.rx_bytes += len(chunk)
            if self.on_write is not None:
                try:
                    self.on_write(chunk)
                except Exception:
                    pass
            return
        if self._irq_mtu is not None and event == self._irq_mtu:
            try:
                self.mtu = int(data[1])
            except Exception:
                pass
            return

    def _disconnect(self, conn_handle=None):
        if conn_handle is None:
            conn_handle = self._conn_handle
        if conn_handle is None:
            return
        gap_disconnect = getattr(self.ble, "gap_disconnect", None)
        if gap_disconnect is not None:
            try:
                gap_disconnect(conn_handle)
            except Exception:
                pass
        self._conn_handle = None
        self._closing = True

    # -- byte transport API ------------------------------------------------

    async def read_exact(self, n):
        if n == 0:
            return b""
        while len(self._rx) < n:
            if self._closing or self._stopped:
                return None
            await _sleep_ms(5)
        out = bytes(self._rx[:n])
        self._rx = self._rx[n:]
        return out

    async def write(self, data):
        data = bytes(data)
        if self._conn_handle is None:
            self.dropped_notifies += 1
            raise OSError("BLE not connected")
        chunk_size = self.mtu - 3
        if chunk_size < 1:
            chunk_size = 20
        for i in range(0, len(data), chunk_size):
            chunk = data[i : i + chunk_size]
            try:
                self.ble.gatts_notify(self._conn_handle, self._tx_handle, chunk)
            except Exception:
                self.dropped_notifies += 1
                self._closing = True
                raise
            self.tx_bytes += len(chunk)

    def close(self):
        self._closing = True
        self.stop_advertising()
        # Session ended: disconnect the active client if it is still attached
        # (e.g. server-initiated shutdown). Client-initiated disconnects have
        # already cleared _conn_handle.
        if self._conn_handle is not None and not self._stopped:
            self._disconnect(self._conn_handle)
        self._stopped = True


class BleCompanionService:
    """Runs MeshCore companion sessions over a BLE transport, re-advertising."""

    def __init__(self, runtime, transport, admin=False, on_session=None, acl=None, role=None, idle_timeout=None):
        self.runtime = runtime
        self.transport = transport
        self.admin = admin
        self.on_session = on_session
        self.acl = acl
        self.role = role
        self.idle_timeout = idle_timeout
        self._stopped = False
        self._task = None
        self._current_session = None
        self.sessions = 0

    async def run(self):
        from .meshcore_companion import MeshCoreCompanionSession

        self._stopped = False
        while not self._stopped:
            if self.runtime.has_companion():
                # One companion connection total: another transport (e.g.
                # TCP) owns the slot, so stay dormant instead of advertising
                # into a session that would be refused.
                await _sleep_ms(100)
                continue
            self.transport.reset()
            session = MeshCoreCompanionSession(
                self.runtime,
                self.transport,
                admin=self.admin,
                acl=self.acl,
                role=self.role,
                idle_timeout=self.idle_timeout,
            )
            self._current_session = session
            self.sessions += 1
            if self.on_session is not None:
                try:
                    self.on_session(session)
                except Exception:
                    pass
            try:
                await session.run()
            except Exception:
                try:
                    self.transport.close()
                except Exception:
                    pass
            if self._stopped:
                break
            await _sleep_ms(20)
        self._current_session = None

    def stop(self):
        self._stopped = True
        try:
            self.transport.close()
        except Exception:
            pass
