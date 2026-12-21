"""Kernel backends.

Two bindings expose the same interface:
  * MicroPythonBackend — the compiled ``_mcmpy`` C module (device firmware).
  * CtypesBackend      — ``libmcmpy.so`` via ctypes for CPython, tests and the simulator.

The ctypes backend lives in ``_backend_ctypes`` and is imported lazily, so it
is never frozen into firmware images.
"""


_KERNEL_BOUND = frozenset(
    (
        "set_tx_callback", "set_gate", "set_forward_gate", "set_forwarding",
        "set_airtime_factor", "set_flood_limits", "set_loop_detect", "set_cad_enabled", "contact_set_lastmod",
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

    def set_cad_enabled(self, enabled):
        self._m.set_cad_enabled(1 if enabled else 0)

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

    def lora_airtime_ms(self, bw_hz, sf, cr, preamble_len, payload_len):
        return self._m.lora_airtime_ms(
            int(bw_hz), int(sf), int(cr), int(preamble_len), int(payload_len)
        )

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


def _ctypes_fallback():
    from ._backend_ctypes import _stateless_ctypes, _u8

    return _stateless_ctypes(), _u8


def ed25519_public(seed):
    seed = bytes(seed)
    if len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    try:
        import _mcmpy

        return _mcmpy.crypto_ed25519_public(seed)
    except ImportError:
        (ctypes, lib), _u8 = _ctypes_fallback()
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
        (ctypes, lib), _u8 = _ctypes_fallback()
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
        (ctypes, lib), _u8 = _ctypes_fallback()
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
        from ._backend_ctypes import CtypesBackend

        return CtypesBackend(seed, name, freq_khz, bw_hz, sf, cr, lib_path=lib_path, pubkey=pubkey)
