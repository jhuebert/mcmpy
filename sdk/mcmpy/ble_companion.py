"""BLE companion transport for the MeshCore companion frame protocol.

Exposes the Nordic UART / MeshCore companion GATT service over MicroPython's
``bluetooth``/``ubluetooth`` module and feeds the same
``MeshCoreCompanionSession`` used by the TCP endpoint:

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

from . import storage as _storage
from .util import _elapsed, _mono_ms, _sleep_ms

try:
    import asyncio
except ImportError:
    asyncio = None


class _WakeFlag:
    """Cross-thread wake flag for BLE IRQ signalling.

    MicroPython's ThreadSafeFlag can be set from the NimBLE task; CPython
    tests use a self-clearing asyncio.Event wrapper instead.
    """

    def __init__(self):
        self._flag = None
        self._event = None
        if asyncio is not None:
            cls = getattr(asyncio, "ThreadSafeFlag", None)
            if cls is not None:
                try:
                    self._flag = cls()
                except Exception:
                    self._flag = None
            if self._flag is None:
                cls = getattr(asyncio, "Event", None)
                if cls is not None:
                    try:
                        self._event = cls()
                    except Exception:
                        self._event = None

    def available(self):
        return self._flag is not None or self._event is not None

    def set(self):
        if self._flag is not None:
            self._flag.set()
        elif self._event is not None:
            self._event.set()

    async def wait(self):
        if self._flag is not None:
            await self._flag.wait()
        elif self._event is not None:
            await self._event.wait()
            self._event.clear()


def _load_wake_main():
    try:
        import _mcmpy

        return getattr(_mcmpy, "wake_main", None)
    except Exception:
        return None


SERVICE_UUID_STR = "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
RX_CHAR_UUID_STR = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_CHAR_UUID_STR = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"
def uuid_le_bytes(uuid_str):
    """Convert a standard 128-bit UUID string to least-significant-first bytes."""
    raw = uuid_str.replace("-", "")
    data = bytes.fromhex(raw)
    return bytes(reversed(data))

DEFAULT_MTU = 23
DEFAULT_BLE_PIN = 123456
MAX_RX_BUFFER = 1024
# Stream framing prefixes used between transports and the session layer
# (see meshcore_companion.py). BLE itself carries raw payloads, one frame
# per characteristic write/notification, as upstream MeshCore BLE does.
_STREAM_IN_PREFIX = 0x3C
_STREAM_OUT_PREFIX = 0x3E
MAX_BLE_PAYLOAD = 176
# Independent responses keep a small gap, close to the fast connection
# interval, so a sync that issues sequential commands is not throttled to
# one frame per 60 ms like upstream's fixed write delay. Queued or
# multi-frame replies drain faster.
NOTIFY_MIN_INTERVAL_MS = 15
NOTIFY_BURST_INTERVAL_MS = 10
SYNC_BURST_FRAMES = 3
SYNC_BURST_WINDOW_MS = 2000
CONN_UPDATE_RETRY_MS = 100
CONN_UPDATE_MAX_ATTEMPTS = 5
# Secret-store types used by the MicroPython NimBLE port (modbluetooth.h).
# Type 10 is our own IRK, loaded by the host at sync time; it must never
# be evicted, or peer identity resolution breaks across reboots.
_SECRET_TYPE_OUR_IRK = 10
MAX_SECRETS = 32


def _load_bt_module():
    try:
        import bluetooth as bt
        return bt
    except ImportError:
        pass
    import ubluetooth as bt
    return bt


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
        if ble is None:
            ble = self._bt.BLE()
        self.ble = ble
        if uuid_cls is None:
            uuid_cls = self._bt.UUID
        self.name = name
        self.service_uuid_str = service_uuid
        self.service_uuid = uuid_cls(service_uuid)
        self.rx_uuid = uuid_cls(rx_uuid)
        self.tx_uuid = uuid_cls(tx_uuid)
        self._framing = bool(framing)
        self._secure = bool(secure)

        self._irq_connect = getattr(self._bt, "_IRQ_CENTRAL_CONNECT", 1) if self._bt else 1
        self._irq_disconnect = getattr(self._bt, "_IRQ_CENTRAL_DISCONNECT", 2) if self._bt else 2
        self._irq_write = getattr(self._bt, "_IRQ_GATTS_WRITE", 3) if self._bt else 3
        # The bluetooth module does not export IRQ constants, so fall back
        # to the numeric event ids from modbluetooth.h.
        self._irq_mtu = getattr(self._bt, "_IRQ_MTU_EXCHANGED", 21) if self._bt else 21
        self._irq_passkey = getattr(self._bt, "_IRQ_PASSKEY_ACTION", 31) if self._bt else 31
        self._irq_get_secret = getattr(self._bt, "_IRQ_GET_SECRET", 29) if self._bt else 29
        self._irq_set_secret = getattr(self._bt, "_IRQ_SET_SECRET", 30) if self._bt else 30
        self._irq_encryption_update = getattr(self._bt, "_IRQ_ENCRYPTION_UPDATE", 28) if self._bt else 28
        self._irq_connection_update = getattr(self._bt, "_IRQ_CONNECTION_UPDATE", 27) if self._bt else 27
        self.passkey = int(passkey or DEFAULT_BLE_PIN)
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
        self._event = _WakeFlag()
        self._wake_main = _load_wake_main()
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
        self.last_event = -1
        self.passkey_actions = 0
        self.last_passkey_action = -1
        self.last_passkey = 0
        self.last_passkey_error = ""
        self.encrypted = 0
        self.authenticated = 0
        self.bonded = 0
        self.key_size = 0
        self.conn_interval_ms = 0
        self.conn_latency = 0
        self.conn_timeout_ms = 0
        self.on_connect = None
        self.on_disconnect = None
        self.on_write = None
        self._fast = False
        self._last_activity_ms = 0
        self._burst = 0
        self._profile_pending = False
        self._profile_attempts = 0
        self._profile_retry_at_ms = 0
        self.last_conn_update_rc = None
        self.last_conn_update_error = ""
        self._last_notify_ms = 0
        self.rx_frames = 0
        self.tx_frames = 0
        self.mtu_splits = 0

    # -- power tuning ------------------------------------------------------

    def _power_value(self, name, default):
        try:
            from . import power

            return getattr(power.config(), name).get()
        except Exception:
            return default

    def _apply_ble_power(self):
        try:
            from . import power

            power.apply_ble_sleep()
        except Exception:
            pass
        try:
            import _mcmpy

            fn = getattr(_mcmpy, "ble_set_tx_power", None)
            if fn is not None:
                fn(int(self._power_value("ble_tx_dbm", 3)))
        except Exception:
            pass

    def _apply_conn_profile(self, fast):
        conn_handle = self._conn_handle
        if conn_handle is None or not self.encrypted or not self.authenticated:
            return False
        sync_ms = int(self._power_value("ble_sync_ms", 0))
        idle_ms = int(self._power_value("ble_conn_ms", 0))
        if fast:
            if sync_ms <= 0:
                return False
            interval_ms = sync_ms
            latency = 0
        else:
            if idle_ms <= 0:
                return True  # the phone decides; nothing to request
            interval_ms = idle_ms
            latency = int(self._power_value("ble_lat", 0))
        # Mirror the reference branch's iOS-safe window and timeout rules:
        # max >= min + 15 ms, timeout > 2 * max * (1 + latency), 4..6 s.
        min_units = max(6, int((interval_ms * 1000 + 625) // 1250))
        max_units = min(3200, min_units + 12)
        max_ms = max_units * 1.25
        timeout_ms = int(max_ms * 2.0 * (latency + 1) * 1.25)
        if timeout_ms < 4000:
            timeout_ms = 4000
        if timeout_ms > 6000:
            timeout_ms = 6000
        try:
            import _mcmpy
        except ImportError:
            return True
        fn = getattr(_mcmpy, "ble_set_conn_params", None)
        if fn is None:
            self.last_conn_update_rc = None
            self.last_conn_update_error = ""
            return True
        try:
            rc = int(fn(int(conn_handle), int(interval_ms), int(latency), int(timeout_ms)))
        except Exception as exc:
            self.last_conn_update_rc = None
            self.last_conn_update_error = repr(exc)
            return False
        self.last_conn_update_rc = rc
        self.last_conn_update_error = "" if rc == 0 else "rc=%d" % (rc,)
        return rc == 0

    def is_secured(self):
        return self._conn_handle is not None and bool(self.encrypted) and bool(self.authenticated)

    def is_link_active(self):
        return self._conn_handle is not None and self._fast

    def _set_fast_profile(self, fast):
        self._fast = bool(fast)
        self._burst = 0
        self._profile_pending = True
        self._profile_attempts = 0
        self._profile_retry_at_ms = 0

    def _flush_profile(self, now_ms):
        if not self._profile_pending or now_ms < self._profile_retry_at_ms:
            return
        if self._apply_conn_profile(self._fast):
            self._profile_pending = False
            self._profile_attempts = 0
            self._profile_retry_at_ms = 0
            return
        self._profile_attempts += 1
        if self._profile_attempts >= CONN_UPDATE_MAX_ATTEMPTS:
            self._profile_pending = False
            self._profile_retry_at_ms = 0
            return
        self._profile_retry_at_ms = now_ms + CONN_UPDATE_RETRY_MS

    def _note_activity(self):
        self._last_activity_ms = _mono_ms()
        if self._conn_handle is None or not self.encrypted or not self.authenticated:
            return
        sync_ms = int(self._power_value("ble_sync_ms", 0))
        idle_ms = int(self._power_value("ble_conn_ms", 0))
        if self._fast or sync_ms <= 0 or idle_ms <= 0:
            return
        if self._burst < 255:
            self._burst += 1
        if self._burst >= SYNC_BURST_FRAMES:
            self._set_fast_profile(True)

    def _maybe_idle_profile(self):
        if self._conn_handle is None or not self.encrypted or not self.authenticated:
            return
        now_ms = _mono_ms()
        self._flush_profile(now_ms)
        if self._fast:
            quiet_s = int(self._power_value("ble_quiet_s", 2))
            if _elapsed(self._last_activity_ms, now_ms) >= quiet_s * 1000:
                self._set_fast_profile(False)
                self._flush_profile(now_ms)
        elif self._burst and _elapsed(self._last_activity_ms, now_ms) > SYNC_BURST_WINDOW_MS:
            self._burst = 0

    def poll_ms(self):
        if self._fast:
            return 5
        try:
            from . import power

            tick = int(power.idle_tick_ms())
        except Exception:
            tick = 20
        return tick if tick > 20 else 20

    def _signal(self):
        try:
            self._event.set()
        except Exception:
            pass
        fn = self._wake_main
        if fn is not None:
            try:
                fn()
            except Exception:
                pass

    async def wait_event(self, timeout_ms=None):
        """Wait for a BLE IRQ or close signal, optionally with a timeout."""
        if not self._event.available():
            await _sleep_ms(timeout_ms if timeout_ms is not None else self.poll_ms())
            return False
        if timeout_ms is None:
            await self._event.wait()
            return True
        if timeout_ms <= 0:
            return False
        wait_for_ms = getattr(asyncio, "wait_for_ms", None)
        if wait_for_ms is not None:
            try:
                await wait_for_ms(self._event.wait(), timeout_ms)
                return True
            except Exception:
                return False
        wait_for = getattr(asyncio, "wait_for", None)
        if wait_for is not None:
            try:
                await wait_for(self._event.wait(), timeout_ms / 1000.0)
                return True
            except Exception:
                return False
        await self._event.wait()
        return True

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

    def _adv_payload(self):
        # MeshCore keeps the name out of the advertising packet and puts the
        # complete GAP name in the scan response.
        adv_fn = getattr(self._bt, "advertising_payload", None) if self._bt else None
        if adv_fn is not None:
            try:
                return adv_fn(services=[self.service_uuid])
            except Exception:
                pass
        service_ad = bytes((0x11, 0x07)) + uuid_le_bytes(self.service_uuid_str)
        return bytes((0x02, 0x01, 0x06)) + service_ad

    def _scan_rsp_payload(self):
        name = self.name.encode("utf-8", "replace")[:29]
        if not name:
            return b""
        return bytes((len(name) + 1, 0x09)) + name

    def _configure_security(self):
        # Security settings are applied before the stack becomes active so
        # NimBLE uses them for the first pairing and bonding exchange.
        # The characteristics require an encrypted, authenticated link,
        # so security must be configured even without a configured PIN.
        if self._security_configured:
            return
        self._security_configured = True
        if not self._secure:
            return
        try:
            self.ble.config(
                io=0,  # _IO_CAPABILITY_DISPLAY_ONLY (fixed passkey entry)
                mitm=True,
                le_secure=True,
                bond=True,
            )
        except Exception:
            pass

    def _apply_gap_name(self):
        try:
            self.ble.config(gap_name=self.name.encode("utf-8"))
        except Exception:
            pass

    def _configure_name(self):
        self._apply_gap_name()
        try:
            # MeshCore sends one protocol frame per notification, so negotiate
            # room for a full MAX_BLE_PAYLOAD frame (payload + 3 byte ATT).
            self.ble.config(mtu=MAX_BLE_PAYLOAD + 3)
        except Exception:
            pass

    def set_name(self, name):
        """Update the GAP and advertised name, refreshing idle advertising."""
        name = str(name or "")
        if name == self.name:
            return False
        self.name = name
        self._apply_gap_name()
        if self._adv_running and self._conn_handle is None:
            self.stop_advertising()
            self._advertise()
        return True

    def _load_secrets(self):
        if not self._secrets_path:
            return
        try:
            entries = _storage.load_json(self._secrets_path, None)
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
            entries = [
                [
                    sec_type,
                    binascii.b2a_base64(key).decode("ascii"),
                    binascii.b2a_base64(value).decode("ascii"),
                ]
                for sec_type, key, value in list(self._secrets)
            ]
            _storage.save_json(self._secrets_path, entries)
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
        self._configure_security()
        active = getattr(self.ble, "active", None)
        if active is not None and not active():
            active(True)
        self._configure_name()
        self._apply_ble_power()
        self._register()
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
        adv_ms = int(self._power_value("ble_adv_ms", 100))
        if adv_ms < 20:
            adv_ms = 20
        interval_us = adv_ms * 1000
        try:
            self.ble.gap_advertise(interval_us, adv_data=adv_data, resp_data=rsp_data)
            self._adv_running = True
        except TypeError:
            try:
                self.ble.gap_advertise(interval_us, adv_data=adv_data)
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
        result = self._handle_irq(event, data)
        self._signal()
        return result

    def _handle_irq(self, event, data):
        self.last_event = event
        if event == self._irq_connect:
            conn_handle = data[0]
            self._conn_handle = conn_handle
            self._closing = False
            self._rx = bytearray()
            self.connect_count += 1
            # Advertising stops automatically on connect; track it.
            self._adv_running = False
            self._last_activity_ms = _mono_ms()
            self.encrypted = 0
            self.authenticated = 0
            self.bonded = 0
            self._fast = False
            self._burst = 0
            self._profile_pending = False
            self._profile_attempts = 0
            self._profile_retry_at_ms = 0
            self.last_conn_update_rc = None
            self.last_conn_update_error = ""
            self._last_notify_ms = 0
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
            self.encrypted = 0
            self.authenticated = 0
            self.bonded = 0
            self._fast = False
            self._profile_pending = False
            self._profile_attempts = 0
            self._profile_retry_at_ms = 0
            self._burst = 0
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
            self._note_activity()
            # BLE writes carry raw bytes.  MeshCore companion frames are
            # synthesized back into the stream framing the session reads;
            # callers that pass framing=False receive raw bytes.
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
            self.rx_frames += 1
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
            self.passkey_actions += 1
            try:
                conn_handle, action = data[0], data[1]
                self.last_passkey_action = action
                if action == 3:  # display fixed passkey for client entry
                    self.last_passkey = self.passkey
                    self.ble.gap_passkey(conn_handle, action, self.passkey)
                elif action == 2:  # input fixed passkey
                    self.last_passkey = self.passkey
                    self.ble.gap_passkey(conn_handle, action, self.passkey)
                elif action == 4:  # numeric comparison: never auto-accept
                    self.last_passkey = 0
                    self.ble.gap_passkey(conn_handle, action, 0)
            except Exception as exc:
                self.last_passkey_error = repr(exc)
            return
        if event == self._irq_encryption_update:
            try:
                self.encrypted = int(data[1])
                self.authenticated = int(data[2])
                self.bonded = int(data[3])
                self.key_size = int(data[4])
            except Exception:
                pass
            self._last_activity_ms = _mono_ms()
            self._burst = 0
            if self.encrypted and self.authenticated:
                sync_ms = int(self._power_value("ble_sync_ms", 0))
                idle_ms = int(self._power_value("ble_conn_ms", 0))
                self._fast = bool(sync_ms > 0 and idle_ms > 0)
                self._profile_pending = True
                self._profile_attempts = 0
                self._profile_retry_at_ms = 0
            return
        if event == self._irq_connection_update:
            try:
                self.conn_interval_ms = int(data[1])
                self.conn_latency = int(data[2])
                self.conn_timeout_ms = int(data[3])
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
            self._maybe_idle_profile()
            timeout_ms = None
            if self._fast:
                quiet_s = int(self._power_value("ble_quiet_s", 2))
                elapsed = _elapsed(self._last_activity_ms, _mono_ms())
                remaining = quiet_s * 1000 - elapsed
                if remaining <= 0:
                    self._maybe_idle_profile()
                    if not self._fast:
                        continue
                    remaining = 1
                timeout_ms = remaining
            elif self._profile_pending:
                timeout_ms = self._profile_retry_at_ms - _mono_ms()
                if timeout_ms <= 0:
                    timeout_ms = 1
            await self.wait_event(timeout_ms)
        out = bytes(self._rx[:n])
        self._rx = self._rx[n:]
        return out

    async def write(self, data):
        await self._write(data, False)

    async def write_burst(self, data):
        await self._write(data, True)

    async def _write(self, data, burst):
        data = bytes(data)
        if self._conn_handle is None:
            self.dropped_notifies += 1
            raise OSError("BLE not connected")
        # The session layer hands us framed stream bytes (0x3E + u16 LE
        # length + payload); BLE notifications carry the raw payload only,
        # one frame per notification.
        payload = data
        if self._framing and len(data) >= 3 and data[0] == _STREAM_OUT_PREFIX:
            if (data[1] | (data[2] << 8)) == len(data) - 3:
                payload = data[3:]
        limit = self.mtu - 3
        if limit < 1:
            limit = 20
        if len(payload) <= limit:
            chunks = (payload,)
        else:
            # Fallback for clients that never negotiate a MeshCore MTU.
            self.mtu_splits += 1
            chunks = [payload[i : i + limit] for i in range(0, len(payload), limit)]
        min_interval = NOTIFY_BURST_INTERVAL_MS if burst else NOTIFY_MIN_INTERVAL_MS
        for chunk in chunks:
            if self._last_notify_ms:
                wait = min_interval - _elapsed(self._last_notify_ms, _mono_ms())
                if wait > 0:
                    await _sleep_ms(wait)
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
            self._last_notify_ms = _mono_ms()
            self.tx_bytes += len(chunk)
            self.tx_frames += 1

    def close(self):
        self._closing = True
        self.stop_advertising()
        # Session ended: disconnect the active client if it is still attached
        # (e.g. server-initiated shutdown). Client-initiated disconnects have
        # already cleared _conn_handle.
        if self._conn_handle is not None and not self._stopped:
            self._disconnect(self._conn_handle)
        self._stopped = True
        self._signal()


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
            if self.runtime.has_companion() or not self.transport.is_secured():
                # Always advertise while no BLE client is connected (even
                # when another transport holds the slot, so a connecting
                # central can evict it); claim the slot only once a BLE
                # client actually connects.
                evicted = False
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
                        evicted = True
                if evicted:
                    await _sleep_ms(5)
                    continue
                if not self.transport.is_connected() and not self.transport.is_advertising():
                    self.transport.reset()
                self.transport._maybe_idle_profile()
                await self.transport.wait_event()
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
            await _sleep_ms(self.transport.poll_ms())

    def stop(self):
        self._stopped = True
        try:
            self.transport.close()
        except Exception:
            pass
