"""Kernel backends.

Two bindings expose the same interface:
  * MicroPythonBackend — the compiled ``_mcmpy`` C module.
  * CtypesBackend      — ``libmcmpy.so`` via ctypes for CPython, tests and the simulator.
"""

import os

MAX_FRAME = 256
MAX_PAYLOAD = 184


def _default_lib_path():
    env = os.getenv("MCMPY_LIB")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "..", "..", "build", "libmcmpy.so"),
        os.path.join(here, "..", "..", "..", "build", "libmcmpy.so"),
        "build/libmcmpy.so",
    ]
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


class CtypesBackend:
    """CPython backend talking to the C kernel through ctypes."""

    def __init__(self, pubkey, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5, lib_path=None):
        import ctypes

        self._ctypes = ctypes
        self.lib = ctypes.CDLL(lib_path or _default_lib_path())

        c = ctypes
        self.TX_CB = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(c.c_uint8), c.c_size_t, c.c_uint32)
        self.GATE_CB = c.CFUNCTYPE(
            c.c_int,
            c.c_void_p,
            c.POINTER(c.c_uint8),
            c.c_size_t,
            c.c_int16,
            c.c_int16,
            c.c_uint8,
            c.c_uint8,
            c.c_uint32,
        )

        class Event(c.Structure):
            _fields_ = [
                ("type", c.c_uint8),
                ("flags", c.c_uint8),
                ("route", c.c_uint8),
                ("payload_type", c.c_uint8),
                ("snr_q4", c.c_int16),
                ("rssi", c.c_int16),
                ("raw_len", c.c_uint16),
                ("timestamp_ms", c.c_uint32),
                ("detail", c.c_uint32),
                ("raw", c.c_uint8 * MAX_FRAME),
            ]

        class Contact(c.Structure):
            _fields_ = [
                ("pubkey", c.c_uint8 * 32),
                ("name", c.c_char * 32),
                ("type", c.c_uint8),
                ("flags", c.c_uint8),
                ("last_seen", c.c_uint32),
            ]

        class Channel(c.Structure):
            _fields_ = [("name", c.c_char * 32), ("hash", c.c_uint8)]

        class Stats(c.Structure):
            _fields_ = [
                ("rx_total", c.c_uint32),
                ("rx_valid", c.c_uint32),
                ("rx_dup", c.c_uint32),
                ("rx_dropped_gate", c.c_uint32),
                ("rx_forwarded", c.c_uint32),
                ("rx_direct_forwarded", c.c_uint32),
                ("rx_local", c.c_uint32),
                ("tx_total", c.c_uint32),
                ("tx_bytes", c.c_uint32),
                ("tx_airtime_ms", c.c_uint32),
                ("events_dropped", c.c_uint32),
                ("timers_fired", c.c_uint32),
                ("gate_calls", c.c_uint32),
                ("gate_drops", c.c_uint32),
                ("tx_queue_drops", c.c_uint32),
            ]

        self.Event = Event
        self.Contact = Contact
        self.Channel = Channel
        self.Stats = Stats

        lib = self.lib
        P = c.POINTER
        u8p = P(c.c_uint8)

        lib.mcmpy_kernel_create.restype = c.c_void_p
        lib.mcmpy_kernel_create.argtypes = []
        lib.mcmpy_kernel_set_identity.argtypes = [c.c_void_p, u8p, c.c_char_p]
        lib.mcmpy_kernel_set_identity.restype = None
        lib.mcmpy_kernel_set_radio.argtypes = [c.c_void_p, c.c_uint32, c.c_uint32, c.c_uint8, c.c_uint8]
        lib.mcmpy_kernel_set_radio.restype = None
        lib.mcmpy_kernel_set_name.argtypes = [c.c_void_p, c.c_char_p]
        lib.mcmpy_kernel_set_name.restype = None
        lib.mcmpy_kernel_get_name.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_get_name.restype = c.c_char_p
        lib.mcmpy_kernel_channel_get_at.argtypes = [c.c_void_p, c.c_int, c.c_char_p, c.c_size_t, u8p, u8p, c.c_size_t, u8p]
        lib.mcmpy_kernel_channel_get_at.restype = c.c_int
        lib.mcmpy_kernel_channel_set_at.argtypes = [c.c_void_p, c.c_int, c.c_char_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_channel_set_at.restype = c.c_int
        lib.mcmpy_kernel_set_tx_cb.argtypes = [c.c_void_p, self.TX_CB, c.c_void_p]
        lib.mcmpy_kernel_set_tx_cb.restype = None
        lib.mcmpy_kernel_set_gate_cb.argtypes = [c.c_void_p, self.GATE_CB, c.c_void_p]
        lib.mcmpy_kernel_set_gate_cb.restype = None
        lib.mcmpy_kernel_rx_frame.argtypes = [c.c_void_p, c.c_uint32, u8p, c.c_size_t, c.c_int16, c.c_int16]
        lib.mcmpy_kernel_rx_frame.restype = c.c_int
        lib.mcmpy_kernel_tick.argtypes = [c.c_void_p, c.c_uint32]
        lib.mcmpy_kernel_tick.restype = None
        lib.mcmpy_kernel_send_raw.argtypes = [c.c_void_p, c.c_uint32, u8p, c.c_size_t, c.c_uint32, c.c_uint8]
        lib.mcmpy_kernel_send_raw.restype = c.c_int
        lib.mcmpy_kernel_send_packet.argtypes = [
            c.c_void_p, c.c_uint32, c.c_uint8, c.c_uint8, u8p, c.c_size_t, u8p, c.c_size_t, c.c_uint8, c.c_uint32
        ]
        lib.mcmpy_kernel_send_packet.restype = c.c_int
        lib.mcmpy_kernel_pop_event.argtypes = [c.c_void_p, P(Event)]
        lib.mcmpy_kernel_pop_event.restype = c.c_int
        lib.mcmpy_kernel_timer_add.argtypes = [c.c_void_p, c.c_uint32, c.c_uint32, c.c_uint32]
        lib.mcmpy_kernel_timer_add.restype = c.c_uint32
        lib.mcmpy_kernel_timer_cancel.argtypes = [c.c_void_p, c.c_uint32]
        lib.mcmpy_kernel_timer_cancel.restype = None
        lib.mcmpy_kernel_contact_add.argtypes = [c.c_void_p, u8p, c.c_char_p, c.c_uint8, c.c_uint8, c.c_uint32]
        lib.mcmpy_kernel_contact_add.restype = c.c_int
        lib.mcmpy_kernel_contact_count.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_contact_count.restype = c.c_int
        lib.mcmpy_kernel_contact_get.argtypes = [c.c_void_p, c.c_int, P(Contact)]
        lib.mcmpy_kernel_contact_get.restype = c.c_int
        lib.mcmpy_kernel_contact_find_prefix.argtypes = [c.c_void_p, u8p, c.c_size_t, P(Contact)]
        lib.mcmpy_kernel_contact_find_prefix.restype = c.c_int
        lib.mcmpy_kernel_contact_remove.argtypes = [c.c_void_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_contact_remove.restype = c.c_int
        lib.mcmpy_kernel_channel_add.argtypes = [c.c_void_p, c.c_char_p, c.c_uint8, u8p, c.c_size_t]
        lib.mcmpy_kernel_channel_add.restype = c.c_int
        lib.mcmpy_kernel_channel_count.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_channel_count.restype = c.c_int
        lib.mcmpy_kernel_channel_get.argtypes = [c.c_void_p, c.c_int, P(Channel)]
        lib.mcmpy_kernel_channel_get.restype = c.c_int
        lib.mcmpy_kernel_channel_find.argtypes = [c.c_void_p, c.c_char_p, P(Channel)]
        lib.mcmpy_kernel_channel_find.restype = c.c_int
        lib.mcmpy_kernel_channel_remove.argtypes = [c.c_void_p, c.c_char_p]
        lib.mcmpy_kernel_channel_remove.restype = c.c_int
        lib.mcmpy_kernel_kv_set.argtypes = [c.c_void_p, c.c_char_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_kv_set.restype = c.c_int
        lib.mcmpy_kernel_kv_get.argtypes = [c.c_void_p, c.c_char_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_kv_get.restype = c.c_int
        lib.mcmpy_kernel_kv_del.argtypes = [c.c_void_p, c.c_char_p]
        lib.mcmpy_kernel_kv_del.restype = c.c_int
        lib.mcmpy_kernel_kv_count.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_kv_count.restype = c.c_int
        lib.mcmpy_kernel_kv_key_at.argtypes = [c.c_void_p, c.c_int, c.c_char_p, c.c_size_t]
        lib.mcmpy_kernel_kv_key_at.restype = c.c_int
        lib.mcmpy_kernel_stats.argtypes = [c.c_void_p, P(Stats)]
        lib.mcmpy_kernel_stats.restype = None
        lib.mcmpy_kernel_reset_stats.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_reset_stats.restype = None
        lib.mcmpy_kernel_save.argtypes = [c.c_void_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_save.restype = c.c_int
        lib.mcmpy_kernel_load.argtypes = [c.c_void_p, u8p, c.c_size_t]
        lib.mcmpy_kernel_load.restype = c.c_int

        self.k = lib.mcmpy_kernel_create()
        if not self.k:
            raise MemoryError("mcmpy kernel allocation failed")
        self._tx_ref = None
        self._gate_ref = None
        pub_arr = (c.c_uint8 * 32).from_buffer_copy(bytes(pubkey))
        lib.mcmpy_kernel_set_identity(self.k, pub_arr, name.encode())
        lib.mcmpy_kernel_set_radio(self.k, freq_khz, bw_hz, sf, cr)

    def _arr(self, data):
        if not data:
            return None
        return (self._ctypes.c_uint8 * len(data)).from_buffer_copy(bytes(data))

    def set_tx_callback(self, cb):
        if cb is None:
            self._tx_ref = None
            self.lib.mcmpy_kernel_set_tx_cb(self.k, self._ctypes.cast(None, self.TX_CB), None)
            return
        ctypes = self._ctypes

        def _trampoline(ctx, frame, length, airtime):
            try:
                cb(bytes(ctypes.string_at(frame, length)), airtime)
            except Exception:
                pass

        self._tx_ref = self.TX_CB(_trampoline)
        self.lib.mcmpy_kernel_set_tx_cb(self.k, self._tx_ref, None)

    def set_gate_callback(self, cb):
        if cb is None:
            self._gate_ref = None
            self.lib.mcmpy_kernel_set_gate_cb(self.k, self._ctypes.cast(None, self.GATE_CB), None)
            return
        ctypes = self._ctypes

        def _trampoline(ctx, frame, length, snr_q4, rssi, route, payload_type, timestamp_ms):
            try:
                return int(cb(bytes(ctypes.string_at(frame, length)), snr_q4, rssi, route, payload_type, timestamp_ms))
            except Exception:
                return 1

        self._gate_ref = self.GATE_CB(_trampoline)
        self.lib.mcmpy_kernel_set_gate_cb(self.k, self._gate_ref, None)

    def inject_rx(self, frame, snr_q4, rssi, now_ms):
        arr = self._arr(frame)
        if arr is None:
            return -2
        return self.lib.mcmpy_kernel_rx_frame(self.k, now_ms, arr, len(frame), snr_q4, rssi)

    def tick(self, now_ms):
        self.lib.mcmpy_kernel_tick(self.k, now_ms)

    def pop_event(self):
        ev = self.Event()
        if not self.lib.mcmpy_kernel_pop_event(self.k, self._ctypes.byref(ev)):
            return None
        return (
            ev.type,
            ev.flags,
            ev.route,
            ev.payload_type,
            ev.snr_q4,
            ev.rssi,
            ev.timestamp_ms,
            ev.detail,
            bytes(ev.raw[: ev.raw_len]),
        )

    def send_raw(self, frame, now_ms, delay_ms, priority):
        arr = self._arr(frame)
        if arr is None:
            return -1
        return self.lib.mcmpy_kernel_send_raw(self.k, now_ms, arr, len(frame), delay_ms, priority)

    def send_packet(self, route, payload_type, payload, path, path_hash_size, now_ms, delay_ms):
        parr = self._arr(payload)
        qarr = self._arr(path)
        return self.lib.mcmpy_kernel_send_packet(
            self.k, now_ms, route, payload_type, parr, len(payload), qarr, len(path), path_hash_size, delay_ms
        )

    def timer_add(self, now_ms, delay_ms, period_ms):
        return self.lib.mcmpy_kernel_timer_add(self.k, now_ms, delay_ms, period_ms)

    def timer_cancel(self, timer_id):
        self.lib.mcmpy_kernel_timer_cancel(self.k, timer_id)

    def _contact_tuple(self, c):
        return (bytes(c.pubkey), c.name.decode(), c.type, c.flags, c.last_seen)

    def contact_add(self, pubkey, name, type, flags, now_ms):
        arr = self._arr(pubkey)
        if arr is None:
            return -1
        return self.lib.mcmpy_kernel_contact_add(self.k, arr, name.encode(), type, flags, now_ms)

    def contacts(self):
        out = []
        n = self.lib.mcmpy_kernel_contact_count(self.k)
        for i in range(n):
            c = self.Contact()
            if self.lib.mcmpy_kernel_contact_get(self.k, i, self._ctypes.byref(c)) == 0:
                out.append(self._contact_tuple(c))
        return out

    def contact_find(self, prefix):
        arr = self._arr(prefix)
        if arr is None:
            return None
        c = self.Contact()
        if self.lib.mcmpy_kernel_contact_find_prefix(self.k, arr, len(prefix), self._ctypes.byref(c)) != 0:
            return None
        return self._contact_tuple(c)

    def contact_remove(self, prefix):
        arr = self._arr(prefix)
        if arr is None:
            return False
        return self.lib.mcmpy_kernel_contact_remove(self.k, arr, len(prefix)) == 0

    def _channel_tuple(self, ch):
        return (ch.name.decode(), ch.hash)

    def channel_add(self, name, hash, psk=b""):
        arr = self._arr(psk)
        return self.lib.mcmpy_kernel_channel_add(self.k, name.encode(), hash, arr, len(psk))

    def channels(self):
        out = []
        n = self.lib.mcmpy_kernel_channel_count(self.k)
        for i in range(n):
            ch = self.Channel()
            if self.lib.mcmpy_kernel_channel_get(self.k, i, self._ctypes.byref(ch)) == 0:
                out.append(self._channel_tuple(ch))
        return out

    def channel_find(self, name):
        ch = self.Channel()
        if self.lib.mcmpy_kernel_channel_find(self.k, name.encode(), self._ctypes.byref(ch)) != 0:
            return None
        return self._channel_tuple(ch)

    def channel_remove(self, name):
        return self.lib.mcmpy_kernel_channel_remove(self.k, name.encode()) == 0

    def channel_get_at(self, idx):
        name = self._ctypes.create_string_buffer(32)
        hash_v = self._ctypes.c_uint8(0)
        psk = (self._ctypes.c_uint8 * 32)()
        psk_len = self._ctypes.c_uint8(0)
        rc = self.lib.mcmpy_kernel_channel_get_at(
            self.k, idx, name, 32, self._ctypes.byref(hash_v), psk, 32, self._ctypes.byref(psk_len)
        )
        if rc != 0:
            return None
        return (name.value.decode(), hash_v.value, bytes(psk[: psk_len.value]))

    def channel_set_at(self, idx, name, psk):
        arr = self._arr(psk)
        return self.lib.mcmpy_kernel_channel_set_at(self.k, idx, name.encode(), arr, len(psk)) == 0

    def set_name(self, name):
        self.lib.mcmpy_kernel_set_name(self.k, name.encode())

    def get_name(self):
        v = self.lib.mcmpy_kernel_get_name(self.k)
        return v.decode() if v is not None else ""

    def set_radio_params(self, freq_khz, bw_hz, sf, cr):
        self.lib.mcmpy_kernel_set_radio(self.k, freq_khz, bw_hz, sf, cr)
        return True

    def set_tx_power(self, dbm):
        return True

    def kv_set(self, key, value):
        arr = self._arr(value)
        return self.lib.mcmpy_kernel_kv_set(self.k, key.encode(), arr, len(value)) == 0

    def kv_get(self, key):
        buf = (self._ctypes.c_uint8 * 64)()
        n = self.lib.mcmpy_kernel_kv_get(self.k, key.encode(), buf, 64)
        if n < 0:
            return None
        return bytes(buf[:n])

    def kv_del(self, key):
        return self.lib.mcmpy_kernel_kv_del(self.k, key.encode()) == 0

    def kv_list(self):
        out = []
        n = self.lib.mcmpy_kernel_kv_count(self.k)
        for i in range(n):
            buf = self._ctypes.create_string_buffer(24)
            if self.lib.mcmpy_kernel_kv_key_at(self.k, i, buf, 24) == 0:
                out.append(buf.value.decode())
        return out

    def stats(self):
        st = self.Stats()
        self.lib.mcmpy_kernel_stats(self.k, self._ctypes.byref(st))
        return (
            st.rx_total,
            st.rx_valid,
            st.rx_dup,
            st.rx_dropped_gate,
            st.rx_forwarded,
            st.rx_direct_forwarded,
            st.rx_local,
            st.tx_total,
            st.tx_bytes,
            st.tx_airtime_ms,
            st.events_dropped,
            st.timers_fired,
            st.gate_calls,
            st.gate_drops,
            st.tx_queue_drops,
        )

    def reset_stats(self):
        self.lib.mcmpy_kernel_reset_stats(self.k)

    def snapshot(self):
        need = self.lib.mcmpy_kernel_save(self.k, None, 0)
        if need <= 0:
            return None
        buf = (self._ctypes.c_uint8 * need)()
        rc = self.lib.mcmpy_kernel_save(self.k, buf, need)
        if rc < 0:
            return None
        return bytes(buf[:rc])

    def restore(self, data):
        arr = self._arr(data)
        if arr is None:
            return False
        return self.lib.mcmpy_kernel_load(self.k, arr, len(data)) == 0


class MicroPythonBackend:
    """MicroPython backend talking to the compiled _mcmpy C module."""

    def __init__(self, pubkey, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5):
        import _mcmpy

        self._m = _mcmpy
        self._m.init(bytes(pubkey), name, freq_khz, bw_hz, sf, cr)

    def set_tx_callback(self, cb):
        self._m.set_tx_callback(cb)

    def set_gate_callback(self, cb):
        self._m.set_gate(cb)

    def inject_rx(self, frame, snr_q4, rssi, now_ms):
        return self._m.inject_rx(frame, snr_q4, rssi, now_ms)

    def tick(self, now_ms):
        self._m.tick(now_ms)

    def pop_event(self):
        return self._m.pop_event()

    def send_raw(self, frame, now_ms, delay_ms, priority):
        return self._m.send_raw(frame, now_ms, delay_ms, priority)

    def send_packet(self, route, payload_type, payload, path, path_hash_size, now_ms, delay_ms):
        return self._m.send_packet(route, payload_type, payload, path, path_hash_size, now_ms, delay_ms)

    def timer_add(self, now_ms, delay_ms, period_ms):
        return self._m.timer_add(now_ms, delay_ms, period_ms)

    def timer_cancel(self, timer_id):
        self._m.timer_cancel(timer_id)

    def contact_add(self, pubkey, name, type, flags, now_ms):
        return self._m.contact_add(pubkey, name, type, flags, now_ms)

    def contacts(self):
        return self._m.contacts()

    def contact_find(self, prefix):
        return self._m.contact_find(prefix)

    def contact_remove(self, prefix):
        return self._m.contact_remove(prefix)

    def channel_add(self, name, hash, psk=b""):
        return self._m.channel_add(name, hash, psk)

    def channels(self):
        return self._m.channels()

    def channel_find(self, name):
        return self._m.channel_find(name)

    def channel_remove(self, name):
        return self._m.channel_remove(name)

    def channel_get_at(self, idx):
        return self._m.channel_get_at(idx)

    def channel_set_at(self, idx, name, psk):
        return self._m.channel_set_at(idx, name, psk)

    def set_name(self, name):
        self._m.set_name(name)

    def get_name(self):
        return self._m.get_name()

    def set_radio_params(self, freq_khz, bw_hz, sf, cr):
        self._m.set_radio(freq_khz, bw_hz, sf, cr)
        if self._m.radio_status()[0]:
            rc = self._m.radio_set_frequency(freq_khz * 1000)
            if rc != 0:
                return False
            rc = self._m.radio_set_modem(bw_hz, sf, cr)
            if rc != 0:
                return False
        return True

    def set_tx_power(self, dbm):
        if self._m.radio_status()[0]:
            return self._m.radio_set_tx_power(dbm) == 0
        return True

    def kv_set(self, key, value):
        return self._m.kv_set(key, value)

    def kv_get(self, key):
        return self._m.kv_get(key)

    def kv_del(self, key):
        return self._m.kv_del(key)

    def kv_list(self):
        return self._m.kv_list()

    def stats(self):
        return self._m.stats()

    def reset_stats(self):
        self._m.reset_stats()

    def snapshot(self):
        return self._m.save_state()

    def restore(self, data):
        return self._m.load_state(data)


def make_backend(pubkey, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5, lib_path=None):
    try:
        import _mcmpy  # noqa: F401

        return MicroPythonBackend(pubkey, name, freq_khz, bw_hz, sf, cr)
    except ImportError:
        return CtypesBackend(pubkey, name, freq_khz, bw_hz, sf, cr, lib_path=lib_path)
