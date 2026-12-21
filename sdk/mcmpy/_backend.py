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

    def __init__(self, seed, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5, lib_path=None, pubkey=None):
        import ctypes

        self._ctypes = ctypes
        self.lib = ctypes.CDLL(lib_path or _default_lib_path())

        c = ctypes
        self.TX_CB = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(c.c_uint8), c.c_size_t, c.c_uint32, c.c_uint8)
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
                ("out_path", c.c_uint8 * 64),
                ("out_path_len", c.c_uint8),
                ("lat", c.c_int32),
                ("lon", c.c_int32),
                ("last_advert", c.c_uint32),
                ("sync_since", c.c_uint32),
                ("lastmod", c.c_uint32),
            ]

        class Channel(c.Structure):
            _fields_ = [("name", c.c_char * 32), ("hash", c.c_uint8)]

        class PolicySpec(c.Structure):
            _fields_ = [
                ("type", c.c_uint8),
                ("payload_type", c.c_uint8),
                ("prefix_len", c.c_uint8),
                ("prefix", c.c_uint8 * 8),
                ("window_ms", c.c_uint32),
                ("limit", c.c_uint16),
                ("start_min", c.c_uint16),
                ("end_min", c.c_uint16),
                ("min_mv", c.c_uint16),
            ]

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
                ("tx_flood", c.c_uint32),
                ("tx_direct", c.c_uint32),
                ("rx_flood", c.c_uint32),
                ("rx_airtime_ms", c.c_uint32),
                ("rx_errors", c.c_uint32),
                ("tx_queue_len", c.c_uint32),
            ]

        self.Event = Event
        self.Contact = Contact
        self.Channel = Channel
        self.Stats = Stats
        self.PolicySpec = PolicySpec

        lib = self.lib
        P = c.POINTER
        u8p = P(c.c_uint8)

        lib.mcmpy_kernel_create.restype = c.c_void_p
        lib.mcmpy_kernel_create.argtypes = []
        lib.mcmpy_kernel_set_identity.argtypes = [c.c_void_p, u8p, c.c_char_p]
        lib.mcmpy_kernel_set_identity.restype = None
        lib.mcmpy_kernel_set_identity_seed.argtypes = [c.c_void_p, u8p, c.c_char_p]
        lib.mcmpy_kernel_set_identity_seed.restype = None
        lib.mcmpy_kernel_set_identity_private.argtypes = [c.c_void_p, u8p, c.c_char_p]
        lib.mcmpy_kernel_set_identity_private.restype = c.c_int
        lib.mcmpy_kernel_export_private_key.argtypes = [c.c_void_p, u8p]
        lib.mcmpy_kernel_export_private_key.restype = c.c_int
        lib.mcmpy_kernel_get_pubkey.argtypes = [c.c_void_p, u8p]
        lib.mcmpy_kernel_get_pubkey.restype = None
        lib.mcmpy_kernel_can_sign.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_can_sign.restype = c.c_int
        lib.mcmpy_kernel_sign.argtypes = [c.c_void_p, u8p, c.c_size_t, u8p]
        lib.mcmpy_kernel_sign.restype = c.c_int
        lib.mcmpy_kernel_shared_secret.argtypes = [c.c_void_p, u8p, u8p]
        lib.mcmpy_kernel_shared_secret.restype = c.c_int
        lib.mcmpy_kernel_set_radio.argtypes = [c.c_void_p, c.c_uint32, c.c_uint32, c.c_uint8, c.c_uint8]
        lib.mcmpy_kernel_set_radio.restype = None
        lib.mcmpy_kernel_set_preamble.argtypes = [c.c_void_p, c.c_uint16]
        lib.mcmpy_kernel_set_preamble.restype = None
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
        lib.mcmpy_kernel_set_forward_gate_cb.argtypes = [c.c_void_p, self.GATE_CB, c.c_void_p]
        lib.mcmpy_kernel_set_forward_gate_cb.restype = None
        lib.mcmpy_kernel_set_forwarding.argtypes = [c.c_void_p, c.c_uint8]
        lib.mcmpy_kernel_set_forwarding.restype = None
        lib.mcmpy_kernel_set_airtime_factor.argtypes = [c.c_void_p, c.c_float]
        lib.mcmpy_kernel_set_airtime_factor.restype = None
        lib.mcmpy_kernel_set_flood_limits.argtypes = [c.c_void_p, c.c_uint8, c.c_uint8, c.c_uint8]
        lib.mcmpy_kernel_set_flood_limits.restype = None
        lib.mcmpy_kernel_set_loop_detect.argtypes = [c.c_void_p, c.c_uint8]
        lib.mcmpy_kernel_set_loop_detect.restype = None
        lib.mcmpy_kernel_set_event_mask.argtypes = [c.c_void_p, c.c_uint32, c.c_uint8]
        lib.mcmpy_kernel_set_event_mask.restype = None
        lib.mcmpy_kernel_policy_add.argtypes = [c.c_void_p, P(PolicySpec)]
        lib.mcmpy_kernel_policy_add.restype = c.c_int
        lib.mcmpy_kernel_policy_clear.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_policy_clear.restype = None
        lib.mcmpy_kernel_policy_count.argtypes = [c.c_void_p]
        lib.mcmpy_kernel_policy_count.restype = c.c_int
        lib.mcmpy_kernel_set_battery_mv.argtypes = [c.c_void_p, c.c_uint16]
        lib.mcmpy_kernel_set_battery_mv.restype = None
        lib.mcmpy_kernel_set_time_of_day.argtypes = [c.c_void_p, c.c_uint32]
        lib.mcmpy_kernel_set_time_of_day.restype = None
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
        lib.mcmpy_kernel_contact_set_meta.argtypes = [c.c_void_p, u8p, u8p, c.c_uint8, c.c_int32, c.c_int32, c.c_uint32]
        lib.mcmpy_kernel_contact_set_meta.restype = c.c_int
        lib.mcmpy_kernel_contact_set_sync_since.argtypes = [c.c_void_p, u8p, c.c_uint32]
        lib.mcmpy_kernel_contact_set_sync_since.restype = c.c_int
        lib.mcmpy_kernel_contact_set_lastmod.argtypes = [c.c_void_p, u8p, c.c_uint32]
        lib.mcmpy_kernel_contact_set_lastmod.restype = c.c_int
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

        # Crypto primitives (stateless; kernel identity methods use the seed).
        lib.mcmpy_crypto_encrypt_then_mac.argtypes = [u8p, u8p, c.c_size_t, u8p, c.c_size_t]
        lib.mcmpy_crypto_encrypt_then_mac.restype = c.c_int
        lib.mcmpy_crypto_mac_then_decrypt.argtypes = [u8p, u8p, c.c_size_t, u8p, c.c_size_t]
        lib.mcmpy_crypto_mac_then_decrypt.restype = c.c_int
        lib.mcmpy_crypto_hmac_sha256.argtypes = [u8p, c.c_size_t, u8p, c.c_size_t, u8p]
        lib.mcmpy_crypto_hmac_sha256.restype = None
        lib.mcmpy_crypto_ed25519_verify.argtypes = [u8p, u8p, c.c_size_t, u8p]
        lib.mcmpy_crypto_ed25519_verify.restype = c.c_int
        lib.mcmpy_crypto_ed25519_keypair.argtypes = [u8p, u8p, u8p]
        lib.mcmpy_crypto_ed25519_keypair.restype = None
        lib.mcmpy_crypto_ed25519_public.argtypes = [u8p, u8p]
        lib.mcmpy_crypto_ed25519_public.restype = None
        lib.mcmpy_crypto_ed25519_sign.argtypes = [u8p, u8p, u8p, c.c_size_t, u8p]
        lib.mcmpy_crypto_ed25519_sign.restype = None
        lib.mcmpy_crypto_ed25519_shared_secret.argtypes = [u8p, u8p, u8p]
        lib.mcmpy_crypto_ed25519_shared_secret.restype = None

        self.k = lib.mcmpy_kernel_create()
        if not self.k:
            raise MemoryError("mcmpy kernel allocation failed")
        self._tx_ref = None
        self._gate_ref = None
        self._forward_gate_ref = None
        if seed is not None:
            if len(seed) != 32:
                raise ValueError("seed must be 32 bytes")
            seed_arr = (c.c_uint8 * 32).from_buffer_copy(bytes(seed))
            lib.mcmpy_kernel_set_identity_seed(self.k, seed_arr, name.encode())
        else:
            if pubkey is None or len(pubkey) != 32:
                raise ValueError("seed or 32-byte pubkey required")
            pub_arr = (c.c_uint8 * 32).from_buffer_copy(bytes(pubkey))
            lib.mcmpy_kernel_set_identity(self.k, pub_arr, name.encode())
        lib.mcmpy_kernel_set_radio(self.k, freq_khz, bw_hz, sf, cr)
        self.pubkey = self.get_pubkey()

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

        def _trampoline(ctx, frame, length, airtime, priority):
            try:
                cb(bytes(ctypes.string_at(frame, length)), airtime)
            except Exception:
                pass

        self._tx_ref = self.TX_CB(_trampoline)
        self.lib.mcmpy_kernel_set_tx_cb(self.k, self._tx_ref, None)

    def _gate_ref_for(self, cb):
        ctypes = self._ctypes

        def _trampoline(ctx, frame, length, snr_q4, rssi, route, payload_type, timestamp_ms):
            try:
                return int(cb(bytes(ctypes.string_at(frame, length)), snr_q4, rssi, route, payload_type, timestamp_ms))
            except Exception:
                return 1

        return self.GATE_CB(_trampoline)

    def set_gate_callback(self, cb):
        if cb is None:
            self._gate_ref = None
            self.lib.mcmpy_kernel_set_gate_cb(self.k, self._ctypes.cast(None, self.GATE_CB), None)
            return
        self._gate_ref = self._gate_ref_for(cb)
        self.lib.mcmpy_kernel_set_gate_cb(self.k, self._gate_ref, None)

    def set_forward_gate_callback(self, cb):
        if cb is None:
            self._forward_gate_ref = None
            self.lib.mcmpy_kernel_set_forward_gate_cb(self.k, self._ctypes.cast(None, self.GATE_CB), None)
            return
        self._forward_gate_ref = self._gate_ref_for(cb)
        self.lib.mcmpy_kernel_set_forward_gate_cb(self.k, self._forward_gate_ref, None)

    def set_forwarding(self, enabled):
        self.lib.mcmpy_kernel_set_forwarding(self.k, 1 if enabled else 0)

    def set_airtime_factor(self, af):
        self.lib.mcmpy_kernel_set_airtime_factor(self.k, float(af))

    def set_flood_limits(self, flood_max, flood_max_unscoped, flood_max_advert):
        self.lib.mcmpy_kernel_set_flood_limits(
            self.k, int(flood_max) & 0xFF, int(flood_max_unscoped) & 0xFF, int(flood_max_advert) & 0xFF
        )

    def set_loop_detect(self, mode):
        self.lib.mcmpy_kernel_set_loop_detect(self.k, int(mode) & 0xFF)

    def set_identity_seed(self, seed, name):
        seed = bytes(seed)
        if len(seed) != 32:
            return False
        arr = self._arr(seed)
        self.lib.mcmpy_kernel_set_identity_seed(self.k, arr, str(name).encode())
        self.pubkey = self.get_pubkey()
        return True

    def set_identity_private(self, priv, name):
        priv = bytes(priv)
        if len(priv) != 64:
            return False
        arr = self._arr(priv)
        if self.lib.mcmpy_kernel_set_identity_private(self.k, arr, str(name).encode()) != 0:
            return False
        self.pubkey = self.get_pubkey()
        return True

    def export_private_key(self):
        out = (self._ctypes.c_uint8 * 64)()
        if self.lib.mcmpy_kernel_export_private_key(self.k, out) != 0:
            return None
        return bytes(out)

    def set_event_mask(self, rx_type_mask, tx_enabled):
        self.lib.mcmpy_kernel_set_event_mask(
            self.k, int(rx_type_mask) & 0xFFFF, 1 if tx_enabled else 0
        )

    def policy_add(
        self, rule_type, payload_type=0xFF, prefix=b"", window_ms=0, limit=0, start_min=0, end_min=0, min_mv=0
    ):
        prefix = bytes(prefix or b"")
        if len(prefix) > 8:
            raise ValueError("policy prefix too long (max 8 bytes)")
        spec = self.PolicySpec()
        spec.type = int(rule_type) & 0xFF
        spec.payload_type = int(payload_type) & 0xFF
        spec.prefix_len = len(prefix)
        for i, b in enumerate(prefix):
            spec.prefix[i] = b
        spec.window_ms = int(window_ms) & 0xFFFFFFFF
        spec.limit = int(limit) & 0xFFFF
        spec.start_min = int(start_min) & 0xFFFF
        spec.end_min = int(end_min) & 0xFFFF
        spec.min_mv = int(min_mv) & 0xFFFF
        return self.lib.mcmpy_kernel_policy_add(self.k, self._ctypes.byref(spec))

    def policy_clear(self):
        self.lib.mcmpy_kernel_policy_clear(self.k)

    def policy_count(self):
        return self.lib.mcmpy_kernel_policy_count(self.k)

    def set_battery_mv(self, mv):
        self.lib.mcmpy_kernel_set_battery_mv(self.k, int(mv) & 0xFFFF)

    def set_time_of_day(self, seconds):
        self.lib.mcmpy_kernel_set_time_of_day(self.k, int(seconds) & 0xFFFFFFFF)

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
        return (
            bytes(c.pubkey),
            c.name.decode(),
            c.type,
            c.flags,
            c.last_seen,
            bytes(c.out_path),
            c.out_path_len,
            c.lat,
            c.lon,
            c.last_advert,
            c.sync_since,
            c.lastmod,
        )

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

    def contact_set_meta(self, pubkey, out_path, out_path_len, lat, lon, last_advert):
        pub = self._arr(pubkey)
        if pub is None:
            return False
        path = self._arr(out_path) if out_path else None
        rc = self.lib.mcmpy_kernel_contact_set_meta(
            self.k, pub, path, out_path_len & 0xFF, int(lat), int(lon), int(last_advert) & 0xFFFFFFFF
        )
        return rc == 0

    def contact_set_sync_since(self, pubkey, sync_since):
        pub = self._arr(pubkey)
        if pub is None:
            return False
        return self.lib.mcmpy_kernel_contact_set_sync_since(
            self.k, pub, int(sync_since) & 0xFFFFFFFF
        ) == 0

    def contact_set_lastmod(self, pubkey, lastmod):
        pub = self._arr(pubkey)
        if pub is None:
            return False
        return self.lib.mcmpy_kernel_contact_set_lastmod(
            self.k, pub, int(lastmod) & 0xFFFFFFFF
        ) == 0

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

    def get_pubkey(self):
        buf = (self._ctypes.c_uint8 * 32)()
        self.lib.mcmpy_kernel_get_pubkey(self.k, buf)
        return bytes(buf)

    def can_sign(self):
        return self.lib.mcmpy_kernel_can_sign(self.k) == 1

    def sign(self, msg):
        msg = bytes(msg)
        arr = self._arr(msg) if msg else None
        sig = (self._ctypes.c_uint8 * 64)()
        rc = self.lib.mcmpy_kernel_sign(self.k, arr, len(msg), sig)
        return bytes(sig) if rc == 0 else None

    def shared_secret(self, peer_pub):
        pub = self._arr(peer_pub)
        if pub is None or len(peer_pub) != 32:
            return None
        out = (self._ctypes.c_uint8 * 32)()
        rc = self.lib.mcmpy_kernel_shared_secret(self.k, pub, out)
        return bytes(out) if rc == 0 else None

    def encrypt_then_mac(self, secret, plaintext):
        secret = bytes(secret)
        if len(secret) != 32:
            return None
        plaintext = bytes(plaintext)
        cap = 2 + ((len(plaintext) + 15) // 16) * 16
        out = (self._ctypes.c_uint8 * cap)()
        rc = self.lib.mcmpy_crypto_encrypt_then_mac(
            self._arr(secret), self._arr(plaintext), len(plaintext), out, cap
        )
        return bytes(out[:rc]) if rc >= 0 else None

    def mac_then_decrypt(self, secret, data):
        secret = bytes(secret)
        data = bytes(data)
        if len(secret) != 32 or len(data) <= 2:
            return None
        cap = len(data) - 2
        out = (self._ctypes.c_uint8 * cap)()
        rc = self.lib.mcmpy_crypto_mac_then_decrypt(self._arr(secret), self._arr(data), len(data), out, cap)
        return bytes(out[:rc]) if rc >= 0 else None

    def hmac_sha256(self, key, data):
        key = bytes(key)
        data = bytes(data)
        out = (self._ctypes.c_uint8 * 32)()
        self.lib.mcmpy_crypto_hmac_sha256(
            self._arr(key) if key else None, len(key), self._arr(data) if data else None, len(data), out
        )
        return bytes(out)

    def verify(self, pubkey, msg, sig):
        if len(pubkey) != 32 or len(sig) != 64:
            return False
        msg = bytes(msg)
        return (
            self.lib.mcmpy_crypto_ed25519_verify(
                self._arr(pubkey),
                self._arr(msg) if msg else None,
                len(msg),
                self._arr(sig),
            )
            == 1
        )

    def ed25519_public(self, seed):
        seed = bytes(seed)
        if len(seed) != 32:
            return None
        pub = (self._ctypes.c_uint8 * 32)()
        priv = (self._ctypes.c_uint8 * 64)()
        self.lib.mcmpy_crypto_ed25519_keypair(self._arr(seed), pub, priv)
        return bytes(pub)

    def ed25519_public_from_private(self, priv):
        priv = bytes(priv)
        if len(priv) != 64:
            return None
        pub = (self._ctypes.c_uint8 * 32)()
        self.lib.mcmpy_crypto_ed25519_public(self._arr(priv), pub)
        return bytes(pub)

    def ed25519_shared_secret_from_private(self, priv, peer_pub):
        priv = bytes(priv)
        peer_pub = bytes(peer_pub)
        if len(priv) != 64 or len(peer_pub) != 32:
            return None
        out = (self._ctypes.c_uint8 * 32)()
        self.lib.mcmpy_crypto_ed25519_shared_secret(
            self._arr(priv), self._arr(peer_pub), out
        )
        return bytes(out)

    def ed25519_sign(self, seed, msg):
        seed = bytes(seed)
        msg = bytes(msg)
        if len(seed) != 32:
            return None
        pub = (self._ctypes.c_uint8 * 32)()
        priv = (self._ctypes.c_uint8 * 64)()
        sig = (self._ctypes.c_uint8 * 64)()
        self.lib.mcmpy_crypto_ed25519_keypair(self._arr(seed), pub, priv)
        self.lib.mcmpy_crypto_ed25519_sign(priv, pub, self._arr(msg) if msg else None, len(msg), sig)
        return bytes(sig)

    def ed25519_shared_secret(self, seed, peer_pub):
        seed = bytes(seed)
        peer_pub = bytes(peer_pub)
        if len(seed) != 32 or len(peer_pub) != 32:
            return None
        pub = (self._ctypes.c_uint8 * 32)()
        priv = (self._ctypes.c_uint8 * 64)()
        out = (self._ctypes.c_uint8 * 32)()
        self.lib.mcmpy_crypto_ed25519_keypair(self._arr(seed), pub, priv)
        self.lib.mcmpy_crypto_ed25519_shared_secret(priv, self._arr(peer_pub), out)
        return bytes(out)

    def set_name(self, name):
        self.lib.mcmpy_kernel_set_name(self.k, name.encode())

    def get_name(self):
        v = self.lib.mcmpy_kernel_get_name(self.k)
        return v.decode() if v is not None else ""

    def set_radio_params(self, freq_khz, bw_hz, sf, cr):
        self.lib.mcmpy_kernel_set_radio(self.k, freq_khz, bw_hz, sf, cr)
        return True

    def set_preamble(self, preamble_len):
        self.lib.mcmpy_kernel_set_preamble(self.k, int(preamble_len))
        return True

    def set_tx_power(self, dbm):
        return True

    def set_rx_duty_cycle(self, rx_ms, sleep_ms):
        return False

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
            st.tx_flood,
            st.tx_direct,
            st.rx_flood,
            st.rx_airtime_ms,
            st.rx_errors,
            st.tx_queue_len,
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



_KERNEL_BOUND = frozenset(
    (
        "set_tx_callback", "set_gate", "set_forward_gate", "set_forwarding",
        "set_airtime_factor", "set_flood_limits", "set_loop_detect", "contact_set_lastmod",
        "set_identity_seed", "set_identity_private", "export_private_key", "set_event_mask", "policy_add", "policy_clear",
        "policy_count", "set_battery_mv", "set_time_of_day", "inject_rx", "tick",
        "pop_event", "send_raw", "send_packet", "timer_add", "timer_cancel",
        "contact_add", "contacts", "contact_find", "contact_remove",
        "contact_set_meta", "contact_set_sync_since", "channels", "channel_find", "channel_add",
        "channel_remove", "channel_get_at", "channel_set_at", "set_name",
        "get_name", "set_radio", "set_preamble", "kv_set", "kv_get", "kv_del", "kv_list",
        "stats", "reset_stats", "save_state", "load_state", "pubkey",
        "can_sign", "sign", "shared_secret",
    )
)


class _KernelModuleProxy:
    """Route _mcmpy kernel operations to one of the module's kernel handles."""

    def __init__(self, real, handle):
        self._real = real
        self._handle = handle
        self._cache = {}

    def __getattr__(self, name):
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        attr = getattr(self._real, name)
        if name in _KERNEL_BOUND:
            select = self._real.kernel_select
            handle = self._handle

            def _bound(*args, **kwargs):
                select(handle)
                return attr(*args, **kwargs)

            self._cache[name] = _bound
            return _bound
        return attr


class MicroPythonBackend:
    """MicroPython backend talking to the compiled _mcmpy C module."""

    def __init__(self, seed, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5, pubkey=None):
        import _mcmpy

        if seed is not None:
            if len(seed) != 32:
                raise ValueError("seed must be 32 bytes")
            handle = _mcmpy.init_seed(bytes(seed), name, freq_khz, bw_hz, sf, cr)
        else:
            if pubkey is None or len(pubkey) != 32:
                raise ValueError("seed or 32-byte pubkey required")
            handle = _mcmpy.init(bytes(pubkey), name, freq_khz, bw_hz, sf, cr)
        if isinstance(handle, int):
            self._m = _KernelModuleProxy(_mcmpy, handle)
            self._handle = handle
        else:
            self._m = _mcmpy
            self._handle = 0
        self.pubkey = self._m.pubkey()

    def set_tx_callback(self, cb):
        self._m.set_tx_callback(cb)

    def set_gate_callback(self, cb):
        self._m.set_gate(cb)

    def set_forward_gate_callback(self, cb):
        self._m.set_forward_gate(cb)

    def set_forwarding(self, enabled):
        self._m.set_forwarding(1 if enabled else 0)

    def set_airtime_factor(self, af):
        self._m.set_airtime_factor(float(af))

    def set_flood_limits(self, flood_max, flood_max_unscoped, flood_max_advert):
        self._m.set_flood_limits(
            int(flood_max) & 0xFF, int(flood_max_unscoped) & 0xFF, int(flood_max_advert) & 0xFF
        )

    def set_loop_detect(self, mode):
        self._m.set_loop_detect(int(mode) & 0xFF)

    def set_identity_seed(self, seed, name):
        seed = bytes(seed)
        if len(seed) != 32:
            return False
        self._m.set_identity_seed(seed, name)
        self.pubkey = self._m.pubkey()
        return True

    def set_identity_private(self, priv, name):
        priv = bytes(priv)
        if len(priv) != 64:
            return False
        self._m.set_identity_private(priv, name)
        self.pubkey = self._m.pubkey()
        return True

    def export_private_key(self):
        return self._m.export_private_key()

    def set_event_mask(self, rx_type_mask, tx_enabled):
        self._m.set_event_mask(int(rx_type_mask) & 0xFFFF, 1 if tx_enabled else 0)

    def policy_add(
        self, rule_type, payload_type=0xFF, prefix=b"", window_ms=0, limit=0, start_min=0, end_min=0, min_mv=0
    ):
        prefix = bytes(prefix or b"")
        if len(prefix) > 8:
            raise ValueError("policy prefix too long (max 8 bytes)")
        return self._m.policy_add(
            int(rule_type),
            int(payload_type) & 0xFF,
            prefix,
            int(window_ms),
            int(limit),
            int(start_min),
            int(end_min),
            int(min_mv),
        )

    def policy_clear(self):
        self._m.policy_clear()

    def policy_count(self):
        return self._m.policy_count()

    def set_battery_mv(self, mv):
        self._m.set_battery_mv(int(mv))

    def set_time_of_day(self, seconds):
        self._m.set_time_of_day(int(seconds))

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

    def contact_set_meta(self, pubkey, out_path, out_path_len, lat, lon, last_advert):
        return self._m.contact_set_meta(pubkey, out_path, out_path_len, lat, lon, last_advert)

    def contact_set_sync_since(self, pubkey, sync_since):
        return self._m.contact_set_sync_since(pubkey, sync_since)

    def contact_set_lastmod(self, pubkey, lastmod):
        return self._m.contact_set_lastmod(pubkey, lastmod)

    def get_pubkey(self):
        return self._m.pubkey()

    def can_sign(self):
        return self._m.can_sign()

    def sign(self, msg):
        return self._m.sign(bytes(msg))

    def shared_secret(self, peer_pub):
        return self._m.shared_secret(bytes(peer_pub))

    def encrypt_then_mac(self, secret, plaintext):
        return self._m.crypto_encrypt_then_mac(bytes(secret), bytes(plaintext))

    def mac_then_decrypt(self, secret, data):
        return self._m.crypto_mac_then_decrypt(bytes(secret), bytes(data))

    def hmac_sha256(self, key, data):
        return self._m.crypto_hmac_sha256(bytes(key), bytes(data))

    def verify(self, pubkey, msg, sig):
        return self._m.crypto_verify(bytes(pubkey), bytes(msg), bytes(sig))

    def ed25519_public(self, seed):
        return self._m.crypto_ed25519_public(bytes(seed))

    def ed25519_public_from_private(self, priv):
        return self._m.crypto_ed25519_public_from_private(bytes(priv))

    def ed25519_shared_secret_from_private(self, priv, peer_pub):
        return self._m.crypto_ed25519_shared_secret_from_private(
            bytes(priv), bytes(peer_pub)
        )

    def ed25519_sign(self, seed, msg):
        return self._m.crypto_ed25519_sign(bytes(seed), bytes(msg))

    def ed25519_shared_secret(self, seed, peer_pub):
        return self._m.crypto_ed25519_shared_secret(bytes(seed), bytes(peer_pub))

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

    def set_preamble(self, preamble_len):
        self._m.set_preamble(preamble_len)
        if self._m.radio_status()[0]:
            return self._m.radio_set_preamble(preamble_len) == 0
        return True

    def set_tx_power(self, dbm):
        if self._m.radio_status()[0]:
            return self._m.radio_set_tx_power(dbm) == 0
        return True

    def set_rx_duty_cycle(self, rx_ms, sleep_ms):
        if self._m.radio_status()[0]:
            return self._m.radio_set_rx_duty_cycle(rx_ms, sleep_ms) == 0
        return False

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


# -- stateless Ed25519 helpers (usable without creating a Runtime) ----------

_STATELESS_LIB = None


def _stateless_ctypes():
    global _STATELESS_LIB
    if _STATELESS_LIB is not None:
        return _STATELESS_LIB
    import ctypes

    lib = ctypes.CDLL(_default_lib_path())
    u8p = ctypes.POINTER(ctypes.c_uint8)
    lib.mcmpy_crypto_ed25519_public.argtypes = [u8p, u8p]
    lib.mcmpy_crypto_ed25519_public.restype = None
    lib.mcmpy_crypto_ed25519_sign.argtypes = [u8p, u8p, u8p, ctypes.c_size_t, u8p]
    lib.mcmpy_crypto_ed25519_sign.restype = None
    lib.mcmpy_crypto_ed25519_verify.argtypes = [u8p, u8p, ctypes.c_size_t, u8p]
    lib.mcmpy_crypto_ed25519_verify.restype = ctypes.c_int
    lib.mcmpy_crypto_ed25519_keypair.argtypes = [u8p, u8p, u8p]
    lib.mcmpy_crypto_ed25519_keypair.restype = None
    _STATELESS_LIB = (ctypes, lib)
    return _STATELESS_LIB


def _u8(ctypes, data):
    return (ctypes.c_uint8 * len(data)).from_buffer_copy(bytes(data)) if data else None


def ed25519_public(seed):
    seed = bytes(seed)
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    try:
        import _mcmpy

        return _mcmpy.crypto_ed25519_public(seed)
    except ImportError:
        ctypes, lib = _stateless_ctypes()
        pub = (ctypes.c_uint8 * 32)()
        priv = (ctypes.c_uint8 * 64)()
        lib.mcmpy_crypto_ed25519_keypair(_u8(ctypes, seed), pub, priv)
        return bytes(pub)


def ed25519_sign(seed, msg):
    seed = bytes(seed)
    msg = bytes(msg)
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    try:
        import _mcmpy

        return _mcmpy.crypto_ed25519_sign(seed, msg)
    except ImportError:
        ctypes, lib = _stateless_ctypes()
        pub = (ctypes.c_uint8 * 32)()
        priv = (ctypes.c_uint8 * 64)()
        sig = (ctypes.c_uint8 * 64)()
        lib.mcmpy_crypto_ed25519_keypair(_u8(ctypes, seed), pub, priv)
        lib.mcmpy_crypto_ed25519_sign(priv, pub, _u8(ctypes, msg), len(msg), sig)
        return bytes(sig)


def ed25519_verify(pubkey, msg, sig):
    pubkey = bytes(pubkey)
    sig = bytes(sig)
    msg = bytes(msg)
    if len(pubkey) != 32 or len(sig) != 64:
        return False
    try:
        import _mcmpy

        return bool(_mcmpy.crypto_verify(pubkey, msg, sig))
    except ImportError:
        ctypes, lib = _stateless_ctypes()
        return (
            lib.mcmpy_crypto_ed25519_verify(
                _u8(ctypes, pubkey), _u8(ctypes, msg), len(msg), _u8(ctypes, sig)
            )
            == 1
        )


def make_backend(seed, name, freq_khz=869618, bw_hz=62500, sf=8, cr=5, lib_path=None, pubkey=None):
    try:
        import _mcmpy  # noqa: F401

        return MicroPythonBackend(seed, name, freq_khz, bw_hz, sf, cr, pubkey=pubkey)
    except ImportError:
        return CtypesBackend(seed, name, freq_khz, bw_hz, sf, cr, lib_path=lib_path, pubkey=pubkey)
