"""BLE companion transport for the MeshCore companion frame protocol.

Exposes the Nordic UART / MeshCore companion GATT service over MicroPython's
``bluetooth``/``ubluetooth`` module or the nRF port's legacy ``ubluepy``
module, and feeds the same ``MeshCoreCompanionSession`` used by the TCP
endpoint:

    Service UUID: 6E400001-B5A3-F393-E0A9-E50E24DCCA9E
    RX  (write):  6E400002-B5A3-F393-E0A9-E50E24DCCA9E  (app -> radio)
    TX  (notify): 6E400003-B5A3-F393-E0A9-E50E24DCCA9E  (radio -> app)

The transport is also testable on CPython/MicroPython by passing a fake BLE
object and UUID factory. Like upstream MeshCore BLE interfaces, each write
carries one raw payload frame and each notification carries one raw payload
response, with no stream header; the transport adds/removes the 0x3C/0x3E
framing used by the session layer. Payloads larger than the negotiated
MTU-3 are chunked across notifications as a fallback.
"""

import binascii

try:
    import json
except ImportError:  # pragma: no cover
    import ujson as json

from .util import _sleep_ms

SERVICE_UUID_STR = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
RX_CHAR_UUID_STR = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_CHAR_UUID_STR = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
def uuid_le_bytes(uuid_str):
    """Convert a standard 128-bit UUID string to least-significant-first bytes."""
    raw = uuid_str.replace("-", "")
    data = bytes.fromhex(raw)
    return bytes(reversed(data))

DEFAULT_MTU = 23
MAX_RX_BUFFER = 1024
# Stream framing prefixes used between transports and the session layer
# (see meshcore_companion.py). BLE itself carries raw payloads, one frame
# per characteristic write/notification, as upstream MeshCore BLE does.
_STREAM_IN_PREFIX = 0x3C
_STREAM_OUT_PREFIX = 0x3E
MAX_BLE_PAYLOAD = 176
# Secret-store types used by the MicroPython NimBLE port (modbluetooth.h).
# Type 10 is our own IRK, loaded by the host at sync time; it must never
# be evicted, or peer identity resolution breaks across reboots.
_SECRET_TYPE_OUR_IRK = 10
MAX_SECRETS = 32


def _adv_name(adv_data):
    """Extract the local name from a raw BLE advertising payload."""
    data = bytes(adv_data or b"")
    i = 0
    while i + 1 < len(data):
        length = data[i]
        if length == 0 or i + 1 + length > len(data):
            break
        adv_type = data[i + 1]
        if adv_type in (0x08, 0x09):
            return bytes(data[i + 2 : i + 1 + length]).decode("utf-8")
        i += 1 + length
    return None


def _ubluepy_char_handle(char):
    """Read the assigned GATT value handle from a ubluepy Characteristic.

    ubluepy's prints show ``Characteristic(handle: 0x.., conn_handle: 0x..)``
    but the v1.29 nRF port does not expose ``getHandle()`` to Python.
    """
    for text in (repr(char), str(char)):
        marker = "handle: 0x"
        idx = text.find(marker)
        if idx >= 0:
            end = idx + len(marker)
            while end < len(text) and text[end] in "0123456789abcdefABCDEF":
                end += 1
            if end > idx + len(marker):
                return int(text[idx + len(marker) : end], 16)
    return None


class _UbluepyBle:
    """Adapter exposing the subset of the ``bluetooth.BLE`` API we use."""

    def __init__(self, ubluepy):
        self._py = ubluepy
        self._periph = ubluepy.Peripheral()
        self._service = None
        self._rx_char = None
        self._tx_char = None
        self._rx_handle = None
        self._tx_handle = None
        self._conn_handle = None
        self._irq_fn = None
        self._pending = {}
        constants = getattr(ubluepy, "constants", None)
        self._evt_connect = getattr(constants, "EVT_GAP_CONNECTED", 16)
        self._evt_disconnect = getattr(constants, "EVT_GAP_DISCONNECTED", 17)
        self._evt_write = getattr(constants, "EVT_GATTS_WRITE", 80)
        self._periph.setConnectionHandler(self._on_event)

    def irq(self, fn):
        self._irq_fn = fn
        self._periph.setConnectionHandler(self._on_event)

    def gatts_register_services(self, services):
        handles = []
        props_notify = 0x0010
        props_write = 0x0008 | 0x0004
        for svc_uuid, chars in services:
            service = self._py.Service(svc_uuid)
            pending = []
            for char_uuid, flags in chars:
                attrs = 0
                if flags & props_notify:
                    attrs = getattr(self._py.Characteristic, "ATTR_CCCD", 0)
                char = self._py.Characteristic(char_uuid, props=flags & 0x001F, attrs=attrs)
                service.addCharacteristic(char)
                pending.append((char, flags))
            # addService links p_char->p_service->p_periph, which the C
            # Characteristic print/getters dereference while reading handles.
            self._periph.addService(service)
            self._service = service
            svc_handles = []
            for char, flags in pending:
                handle = _ubluepy_char_handle(char)
                svc_handles.append(handle)
                if flags & props_write:
                    self._rx_char = char
                    self._rx_handle = handle
                if flags & props_notify:
                    self._tx_char = char
                    self._tx_handle = handle
            handles.append(tuple(svc_handles))
        return tuple(handles)

    def gatts_read(self, handle):
        return self._pending.pop(handle, b"")

    def gatts_notify(self, conn_handle, value_handle, data):
        if self._tx_char is None:
            raise OSError("BLE not connected")
        self._tx_char.write(bytes(data))

    def gap_advertise(self, interval_us, adv_data=None, resp_data=None):
        if adv_data is None:
            self._periph.advertise_stop()
            return
        name = _adv_name(adv_data) or "mcmpy"
        services = [self._service] if self._service is not None else None
        if services is not None:
            # flags (3) + 128-bit UUID AD (18) leave 10 bytes for the name AD.
            name_bytes = name.encode("utf-8")
            if len(name_bytes) > 8:
                name = name_bytes[:8].decode("utf-8", "ignore")
            self._periph.advertise(device_name=name, services=services)
        else:
            self._periph.advertise(device_name=name)

    def gap_disconnect(self, conn_handle):
        # ubluepy's disconnect() is a no-op in MicroPython v1.29, but keeping
        # the call matches the bluetooth API and works if the port adds it.
        try:
            self._periph.disconnect()
        except Exception:
            pass

    def _on_event(self, event_id, handle, data):
        if event_id == self._evt_connect:
            self._conn_handle = handle
            self._pending.clear()
            if self._irq_fn is not None:
                self._irq_fn(1, (handle,))
            return
        if event_id == self._evt_disconnect:
            self._conn_handle = None
            self._pending.clear()
            if self._irq_fn is not None:
                self._irq_fn(2, (handle,))
            return
        if event_id != self._evt_write or data is None:
            return
        chunk = bytes(data)
        if self._rx_handle is not None:
            if handle != self._rx_handle:
                # CCCD writes for the TX characteristic also arrive here.
                return
        elif len(chunk) == 2 and chunk in (b"\x01\x00", b"\x02\x00"):
            # Could not read the RX handle; ignore the common CCCD enable
            # writes before treating the handle as the RX characteristic.
            return
        else:
            self._rx_handle = handle
        self._pending[handle] = chunk
        if self._irq_fn is not None:
            conn_handle = self._conn_handle
            if conn_handle is None:
                conn_handle = 0xFFFF
            self._irq_fn(3, (conn_handle, handle))


class _UbluepyModule:
    """Adapter presenting the bluetooth module surface over ubluepy."""

    _IRQ_CENTRAL_CONNECT = 1
    _IRQ_CENTRAL_DISCONNECT = 2
    _IRQ_GATTS_WRITE = 3
    FLAG_WRITE = 0x0008
    FLAG_WRITE_NO_RESPONSE = 0x0004
    FLAG_NOTIFY = 0x0010

    def __init__(self, ubluepy):
        self._py = ubluepy
        self.UUID = ubluepy.UUID

    def BLE(self):
        return _UbluepyBle(self._py)


def _load_bt_module():
    try:
        import bluetooth as bt
        return bt
    except ImportError:
        pass
    try:
        import ubluetooth as bt
        return bt
    except ImportError:
        pass
    import ubluepy
    return _UbluepyModule(ubluepy)


class BleByteTransport:
    """Byte transport over a MeshCore/NUS-style BLE GATT service."""

    def __init__(
        self,
        ble=None,
        name="mcmpy",
        uuid_cls=None,
        bt_module=None,
        passkey=0,
        secrets_path=None,
        service_uuid=SERVICE_UUID_STR,
        rx_uuid=RX_CHAR_UUID_STR,
        tx_uuid=TX_CHAR_UUID_STR,
        framing=True,
        secure=True,
    ):
        self._bt = bt_module
        if self._bt is None and (ble is None or uuid_cls is None):
            self._bt = _load_bt_module()
        if self._bt is not None and not hasattr(self._bt, "BLE") and hasattr(self._bt, "Peripheral"):
            self._bt = _UbluepyModule(self._bt)
        if ble is None:
            ble = self._bt.BLE()
        self.ble = ble
        if uuid_cls is None:
            uuid_cls = self._bt.UUID
        self._uuid_cls = uuid_cls
        self.name = name
        self.service_uuid_str = service_uuid
        self.service_uuid = uuid_cls(service_uuid)
        self.rx_uuid = uuid_cls(rx_uuid)
        self.tx_uuid = uuid_cls(tx_uuid)
        self._framing = bool(framing)
        self._secure = bool(secure)
        self._bt = bt_module if bt_module is not None else getattr(self, "_bt", None)

        self._irq_connect = getattr(self._bt, "_IRQ_CENTRAL_CONNECT", 1) if self._bt else 1
        self._irq_disconnect = getattr(self._bt, "_IRQ_CENTRAL_DISCONNECT", 2) if self._bt else 2
        self._irq_write = getattr(self._bt, "_IRQ_GATTS_WRITE", 3) if self._bt else 3
        # The bluetooth module does not export IRQ constants, so fall back
        # to the numeric event ids from modbluetooth.h.
        self._irq_mtu = getattr(self._bt, "_IRQ_MTU_EXCHANGED", 21) if self._bt else 21
        self._irq_passkey = getattr(self._bt, "_IRQ_PASSKEY_ACTION", 31) if self._bt else 31
        self._irq_encryption = getattr(self._bt, "_IRQ_ENCRYPTION_UPDATE", 28) if self._bt else 28
        self._irq_get_secret = getattr(self._bt, "_IRQ_GET_SECRET", 29) if self._bt else 29
        self._irq_set_secret = getattr(self._bt, "_IRQ_SET_SECRET", 30) if self._bt else 30
        self.passkey = int(passkey or 0)
        self._security_configured = False
        self._secrets_path = secrets_path
        self._secrets = []
        self._secrets_dirty = False
        self._load_secrets()
        self._flag_read = getattr(self._bt, "FLAG_READ", 0x0002) if self._bt else 0x0002
        self._flag_write = getattr(self._bt, "FLAG_WRITE", 0x0008) if self._bt else 0x0008
        self._flag_write_nr = getattr(self._bt, "FLAG_WRITE_NO_RESPONSE", 0x0004) if self._bt else 0x0004
        self._flag_notify = getattr(self._bt, "FLAG_NOTIFY", 0x0010) if self._bt else 0x0010
        # NimBLE security flags match the MicroPython/NimBLE flag bit layout.
        self._flag_read_secure = 0x0200 | 0x0400  # encrypted + authenticated
        self._flag_write_secure = 0x1000 | 0x2000  # encrypted + authenticated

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
        self.dropped_writes = 0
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
        tx_flags = self._flag_read | self._flag_notify
        if self._secure:
            rx_flags |= self._flag_write_secure
            tx_flags |= self._flag_read_secure
        services = (
            (
                self.service_uuid,
                (
                    (self.rx_uuid, rx_flags),
                    (self.tx_uuid, tx_flags),
                ),
            ),
        )
        handles = self.ble.gatts_register_services(services)
        if handles and isinstance(handles[0], (tuple, list)):
            handles = handles[0]
        self._rx_handle = handles[0]
        self._tx_handle = handles[1]
        self._registered = True
        set_buffer = getattr(self.ble, "gatts_set_buffer", None)
        if set_buffer is not None:
            try:
                # The default GATT value buffer is 20 bytes and would
                # truncate writes received at a negotiated MTU above 23.
                set_buffer(self._rx_handle, MAX_BLE_PAYLOAD, False)
            except Exception:
                pass

    def _short_name(self):
        # MeshCore advertises only the first 8 chars in adv data and puts the
        # complete GAP name in the scan response (128-bit service UUID leaves
        # 10 bytes for the name AD).
        name = self.name.encode("utf-8", "replace")[:8]
        return name.decode("utf-8", "ignore").encode("utf-8")

    def _adv_payload(self):
        short_name = self._short_name()
        adv_fn = getattr(self._bt, "advertising_payload", None) if self._bt else None
        if adv_fn is not None:
            try:
                return adv_fn(name=short_name, services=[self.service_uuid])
            except Exception:
                pass
        service_ad = bytes((0x11, 0x07)) + uuid_le_bytes(self.service_uuid_str)
        if short_name:
            return bytes((0x02, 0x01, 0x06, len(short_name) + 1, 0x09)) + short_name + service_ad
        return bytes((0x02, 0x01, 0x06)) + service_ad

    def _scan_rsp_payload(self):
        name = self.name.encode("utf-8", "replace")[:29]
        if not name:
            return b""
        return bytes((len(name) + 1, 0x09)) + name

    def _configure_security(self):
        # The characteristics require an encrypted, authenticated link,
        # so security must be configured even when the passkey is 0.
        if self._security_configured:
            return
        self._security_configured = True
        try:
            self.ble.config(gap_name=self.name.encode("utf-8"))
        except Exception:
            pass
        if not self._secure:
            return
        try:
            self.ble.config(
                io=0,  # _IO_CAPABILITY_DISPLAY_ONLY
                mitm=True,
                le_secure=True,
                bond=True,
            )
        except Exception:
            pass

    def _load_secrets(self):
        if not self._secrets_path:
            return
        try:
            with open(self._secrets_path, "r") as f:
                entries = json.load(f)
            secrets = []
            for sec_type, key_b64, value_b64 in entries:
                secrets.append(
                    (
                        int(sec_type),
                        binascii.a2b_base64(key_b64),
                        binascii.a2b_base64(value_b64),
                    )
                )
            self._secrets = secrets[-MAX_SECRETS:]
        except Exception:
            self._secrets = []

    def _save_secrets(self, _arg=None):
        self._secrets_dirty = False
        if not self._secrets_path:
            return
        try:
            from .storage import atomic_write

            entries = [
                [
                    sec_type,
                    binascii.b2a_base64(key).decode("ascii"),
                    binascii.b2a_base64(value).decode("ascii"),
                ]
                for sec_type, key, value in list(self._secrets)
            ]
            atomic_write(self._secrets_path, json.dumps(entries).encode("utf-8"))
        except Exception:
            pass

    def _schedule_save_secrets(self):
        if not self._secrets_path or self._secrets_dirty:
            return
        self._secrets_dirty = True
        try:
            from micropython import schedule

            schedule(self._save_secrets, None)
        except ImportError:
            self._save_secrets()
        except Exception:
            # Scheduler queue full: let the next change retry.
            self._secrets_dirty = False

    def _get_secret(self, sec_type, index, key):
        key = None if key is None else bytes(key)
        match_index = 0
        for entry_type, entry_key, value in self._secrets:
            if entry_type != sec_type:
                continue
            if key is not None:
                if entry_key == key:
                    return value
            elif match_index == index:
                return value
            match_index += 1
        return None

    def _set_secret(self, sec_type, key, value):
        key = bytes(key)
        if value is None:
            new_value = None
        else:
            new_value = bytes(value) or None
        for i in range(len(self._secrets)):
            entry_type, entry_key, _old = self._secrets[i]
            if entry_type == sec_type and entry_key == key:
                if new_value is None:
                    self._secrets.pop(i)
                else:
                    self._secrets[i] = (entry_type, entry_key, new_value)
                self._schedule_save_secrets()
                return True
        if new_value is None:
            return False
        if len(self._secrets) >= MAX_SECRETS:
            # Evict the oldest bond entry, but never our own IRK.
            for i in range(len(self._secrets)):
                if self._secrets[i][0] != _SECRET_TYPE_OUR_IRK:
                    self._secrets.pop(i)
                    break
            else:
                self._secrets.pop(0)
        self._secrets.append((sec_type, key, new_value))
        self._schedule_save_secrets()
        return True

    def start(self):
        """Register the GATT service, install the IRQ handler and advertise."""
        self._closing = False
        self._stopped = False
        # Install the IRQ handler before activating the stack: NimBLE
        # loads our IRK and restores peer bonds through the secret store
        # in its sync callback as soon as the controller syncs.
        self.ble.irq(self._irq)
        active = getattr(self.ble, "active", None)
        if active is not None and not active():
            active(True)
        self._register()
        self._configure_security()
        self._advertise()
        return self

    def reset(self):
        """Prepare for a new connection after the previous session ended."""
        self._conn_handle = None
        self._rx = bytearray()
        return self.start()

    def is_connected(self):
        return self._conn_handle is not None

    def is_advertising(self):
        return bool(self._adv_running)

    def _advertise(self):
        adv_data = self._adv_payload()
        rsp_data = self._scan_rsp_payload()
        try:
            self.ble.gap_advertise(100000, adv_data=adv_data, resp_data=rsp_data)
            self._adv_running = True
        except TypeError:
            try:
                self.ble.gap_advertise(100000, adv_data=adv_data)
                self._adv_running = True
            except Exception:
                self._adv_running = False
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
            chunk = bytes(chunk)
            if len(chunk) > MAX_BLE_PAYLOAD:
                # One write is one frame; drop oversize writes like
                # upstream BLE interfaces drop frames over the max.
                self.dropped_writes += 1
                return
            # BLE writes carry raw bytes.  MeshCore companion frames are
            # synthesized back into the stream framing the session reads;
            # manager transport keeps raw stream bytes for line framing.
            if self._framing:
                incoming = bytes((_STREAM_IN_PREFIX, len(chunk) & 0xFF, len(chunk) >> 8)) + chunk
            else:
                incoming = chunk
            if len(self._rx) + len(incoming) > self.max_rx_buffer:
                # Malformed/runaway client: drop the connection.
                self._rx = bytearray()
                self._disconnect(conn_handle)
                return
            self._rx.extend(incoming)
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
        if event == self._irq_passkey:
            try:
                conn_handle, action = data[0], data[1]
                if action == 3:  # display
                    self.ble.gap_passkey(conn_handle, action, self.passkey)
                elif action == 4:  # numeric comparison
                    self.ble.gap_passkey(conn_handle, action, 1)
                elif action == 2:  # input
                    self.ble.gap_passkey(conn_handle, action, self.passkey)
            except Exception:
                pass
            return
        if event == self._irq_get_secret:
            try:
                return self._get_secret(data[0], data[1], data[2])
            except Exception:
                return None
        if event == self._irq_set_secret:
            try:
                return self._set_secret(data[0], data[1], data[2])
            except Exception:
                return False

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
        # The session layer hands us framed stream bytes (0x3E + u16 LE
        # length + payload); BLE notifications carry the raw payload only,
        # one frame per notification when it fits the negotiated MTU.
        payload = data
        if self._framing and len(data) >= 3 and data[0] == _STREAM_OUT_PREFIX:
            if (data[1] | (data[2] << 8)) == len(data) - 3:
                payload = data[3:]
        chunk_size = self.mtu - 3
        if chunk_size < 1:
            chunk_size = 20
        for i in range(0, len(payload), chunk_size):
            chunk = payload[i : i + chunk_size]
            # A write can be delivered by the host while SMP key
            # distribution is still finishing, before the encryption
            # change event; retry briefly instead of dropping the
            # session for a notify attempted in that window.
            attempts = 0
            while True:
                try:
                    self.ble.gatts_notify(self._conn_handle, self._tx_handle, chunk)
                    break
                except Exception:
                    attempts += 1
                    if attempts > 100 or self._conn_handle is None or self._closing:
                        self.dropped_notifies += 1
                        self._closing = True
                        raise
                    await _sleep_ms(20)
            self.tx_bytes += len(chunk)

    async def read_line(self, delimiter=b"\n", max_len=None):
        """Read one delimiter-terminated line from the raw RX buffer."""
        if max_len is None:
            max_len = self.max_rx_buffer
        while True:
            idx = self._rx.find(delimiter)
            if idx >= 0:
                line = bytes(self._rx[:idx])
                del self._rx[: idx + len(delimiter)]
                return line
            if len(self._rx) >= max_len:
                self._rx = bytearray()
                raise ValueError("BLE line exceeds buffer limit")
            if self._closing or self._stopped:
                return None
            await _sleep_ms(5)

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
        self.sessions = 0

    async def run(self):
        from .meshcore_companion import MeshCoreCompanionSession

        self._stopped = False
        while not self._stopped:
            if self.runtime.has_companion() or not self.transport.is_connected():
                # Always advertise while no BLE client is connected (even
                # when another transport holds the slot, so a connecting
                # central can evict it); claim the slot only once a BLE
                # client actually connects.
                if self.runtime.has_companion() and self.transport.is_connected():
                    # Newest client wins across transports (OpenHop-style
                    # eviction): a connected BLE central evicts the active
                    # session held by another transport.
                    active = self.runtime.active_companion()
                    if active is not None:
                        try:
                            active.transport.close()
                        except Exception:
                            pass
                if not self.transport.is_connected() and not self.transport.is_advertising():
                    self.transport.reset()
                await _sleep_ms(20)
                continue
            session = MeshCoreCompanionSession(
                self.runtime,
                self.transport,
                admin=self.admin,
                acl=self.acl,
                role=self.role,
                idle_timeout=self.idle_timeout,
            )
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

    def stop(self):
        self._stopped = True
        try:
            self.transport.close()
        except Exception:
            pass
