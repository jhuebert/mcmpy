"""Fundamental node API: BaseNode, Repeater, Companion.

Nodes are logical MeshCore identities attached to the device-global radio.
Radio tuning lives in ``mcmpy.radio`` and shared lifecycle/timers/events in
``mcmpy`` (device-level).  A node owns its persistent config, identity,
channels, contacts, messaging and node-local handlers/gates/commands.

    import mcmpy as mesh
    from mcmpy import radio

    radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

    cfg = mesh.RepeaterConfig("rpt_config")
    rpt = mesh.Repeater(cfg)
    if cfg.is_empty():
        rpt.name("hilltop")
        rpt.private_key(bytes.fromhex("..."))
        rpt.add_region("#oma")

    mesh.run()
"""

import hashlib
import os

from . import clock as _clock
from . import radio as _radio
from ._config import CompanionConfig, RepeaterConfig
from ._device import get_device
from ._model import Channel, Contact
from ._runtime import Runtime

_UNSET = object()
DEFAULT_BOARDS_DIR = "/boards"


def region_key(name):
    """Return the 16-byte transport/secret key for a hashtag region name."""
    if not isinstance(name, str) or not name:
        raise ValueError("region name must be a non-empty string")
    if not name.startswith("#"):
        name = "#" + name
    if len(name) < 2 or len(name) > 31:
        raise ValueError("region name must be 2..31 characters including '#'")
    return hashlib.sha256(name.encode()).digest()[:16]


def _canonical_region(name):
    if not isinstance(name, str) or not name:
        raise ValueError("region name must be a non-empty string")
    if not name.startswith("#"):
        name = "#" + name
    if len(name) < 2 or len(name) > 31:
        raise ValueError("region name must be 2..31 characters including '#'")
    return name


def _coerce_seed(value):
    if isinstance(value, str):
        raise TypeError("private_key expects bytes")
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError("private_key expects bytes")
    value = bytes(value)
    if len(value) == 64:
        value = value[:32]
    if len(value) != 32:
        raise ValueError("private_key must be a 32-byte seed or 64-byte MeshCore private key")
    return value


class BaseNode:
    """Shared node implementation for Repeater and Companion (not instantiated directly)."""

    _config_type = None
    _adv_type = None

    def __init__(self, config=None, lib_path=None):
        if type(self) is BaseNode:
            raise TypeError("BaseNode is abstract; create a Repeater or Companion")
        if config is None:
            config = self._config_type(None)
        if not isinstance(config, self._config_type):
            raise TypeError(
                "%s requires a %s" % (type(self).__name__, self._config_type.__name__)
            )
        if getattr(config, "_node", None) is not None:
            raise ValueError("config is already bound to another node")
        self.config = config
        config._node = self
        self._runtime_dirty = False
        self._seed = None

        # Identity/seed: config first, otherwise a generated seed.
        raw_key = config.private_key.get() if "private_key" in config._fields else b""
        if raw_key:
            if len(raw_key) == 64:
                raw_key = raw_key[:32]
            if len(raw_key) == 32:
                self._seed = bytes(raw_key)
        state = config.state.get() if "state" in config._fields else b""
        if self._seed is None and not state:
            try:
                self._seed = bytes(os.urandom(32))
            except Exception:
                self._seed = hashlib.sha256(
                    b"mcmpy-identity:" + str(config.config_name or "node").encode()
                ).digest()
        name = config.name.get() if "name" in config._fields else ""
        name = name or "mcmpy"
        rs = _radio.status()
        seed_for_init = self._seed
        if seed_for_init is None and state:
            # restore() replaces identity; Runtime needs some seed to build a kernel
            seed_for_init = hashlib.sha256(b"mcmpy-restore:" + name.encode()).digest()
        self.runtime = Runtime(
            name=name,
            seed=seed_for_init,
            freq_khz=rs["freq_khz"],
            bw_hz=rs["bw_hz"],
            sf=rs["sf"],
            cr=rs["cr"],
            lib_path=lib_path,
        )
        self.runtime.tx_power = rs["tx_power"]
        self.runtime.preamble = rs["preamble"]
        self.runtime.preamble_auto = rs.get("preamble_auto", True)
        if self._adv_type is not None:
            self.runtime.adv_type = int(self._adv_type) & 0x0F
        if "multi_acks" in config._fields:
            self.runtime.multi_acks = 1 if config.multi_acks.get() else 0
        if state:
            if self.runtime.restore(state):
                self._seed = self._seed  # keep config seed if present
                name = config.name.get() or self.runtime.name
                if name:
                    self.runtime.set_name(name)
            else:
                # Corrupt/unknown state: start from the config fields.
                pass
        # Own position is not part of the kernel snapshot on older builds;
        # config fields are authoritative for it.
        if "latitude" in config._fields:
            self.runtime.latitude = int(round(config.latitude.get() * 1000000))
            self.runtime.longitude = int(round(config.longitude.get() * 1000000))
        if self._seed is not None:
            self.runtime._seed = self._seed
        # Apply device-global radio settings (nodes do not own radio config).
        self._apply_radio_settings()
        # Restore persisted region metadata (stored in core KV/snapshot).
        self.regions = []
        self._load_regions()

        self.runtime._on_dirty = self._mark_runtime_dirty
        # Populate in-memory config fields without writing to flash yet.
        self._sync_config(save=False, include_state=False)
        get_device().add_node(self)

    # -- internal config sync --------------------------------------------

    def _mark_runtime_dirty(self):
        self._runtime_dirty = True

    def _apply_radio_settings(self):
        rs = _radio.status()
        rt = self.runtime
        rt.freq_khz = rs["freq_khz"]
        rt.bw_hz = rs["bw_hz"]
        rt.sf = rs["sf"]
        rt.cr = rs["cr"]
        rt.preamble = rs["preamble"]
        rt.preamble_auto = rs.get("preamble_auto", True)
        rt.tx_power = rs["tx_power"]
        try:
            rt.backend.set_radio_params(
                rs["freq_khz"], rs["bw_hz"], rs["sf"], rs["cr"]
            )
            rt.backend.set_preamble(rs["preamble"])
            rt.backend.set_tx_power(rs["tx_power"])
        except Exception:
            pass

    def _set_cfg(self, key, value):
        if key not in self.config._fields:
            return
        try:
            if self.config._fields[key].get() != value:
                self.config._set_internal(key, value)
        except Exception:
            pass

    def _sync_config(self, save=True, include_state=True):
        cfg = self.config
        rt = self.runtime
        self._set_cfg("version", 1)
        self._set_cfg("name", rt.name)
        if self._seed is not None:
            self._set_cfg("private_key", bytes(self._seed))
        elif cfg.private_key.get():
            # Restored state with a configured key: keep field intact.
            pass
        self._set_cfg("public_key", bytes(rt.pubkey))
        self._set_cfg("latitude", round(rt.latitude / 1000000.0, 6))
        self._set_cfg("longitude", round(rt.longitude / 1000000.0, 6))
        self._set_cfg("multi_acks", bool(rt.multi_acks))
        if include_state:
            try:
                state = rt.snapshot()
            except Exception:
                state = None
            if state:
                self._set_cfg("state", state)
        rt.clear_dirty()
        self._runtime_dirty = False
        if save and cfg.autosave():
            try:
                cfg._maybe_autosave()
            except Exception:
                pass

    def _flush_config_if_dirty(self):
        if self._runtime_dirty or self.runtime.is_dirty():
            self._sync_config(save=True, include_state=True)

    def save(self):
        self._sync_config(save=False, include_state=True)
        if not self.config.path:
            return False
        return self.config.save()

    # -- identity / common properties -------------------------------------

    @property
    def pubkey(self):
        return self.runtime.pubkey

    def name(self, value=_UNSET):
        if value is _UNSET:
            return self.runtime.name
        if not isinstance(value, str) or not value:
            raise ValueError("name must be a non-empty string")
        if len(value) > 31:
            raise ValueError("name too long (max 31)")
        self.runtime.set_name(value)
        self._sync_config()
        return self

    def private_key(self, value):
        seed = _coerce_seed(value)
        self.runtime.set_identity_seed(seed, self.runtime.name)
        self._seed = seed
        self._sync_config()
        return self

    def position(self, latitude=_UNSET, longitude=_UNSET):
        if latitude is _UNSET and longitude is _UNSET:
            return (
                self.runtime.latitude / 1000000.0,
                self.runtime.longitude / 1000000.0,
            )
        if latitude is _UNSET or longitude is _UNSET:
            raise TypeError("position requires latitude and longitude")
        return self.set_position(latitude, longitude)

    def set_position(self, latitude, longitude):
        return self.set_position_microdegrees(
            int(round(float(latitude) * 1000000)),
            int(round(float(longitude) * 1000000)),
        )

    def set_position_microdegrees(self, latitude, longitude):
        self.runtime.set_position_microdegrees(int(latitude), int(longitude))
        self._sync_config()
        return self

    def admin_password(self, password):
        if password is None:
            self.runtime.kv_del("sys.admin")
        elif isinstance(password, str) and password:
            verifier = hashlib.sha256(b"mcmpy-admin:" + password.encode()).digest()
            self.runtime.kv_set("sys.admin", verifier)
        else:
            raise ValueError("admin password must be a non-empty string or None")
        self._sync_config()
        return self

    def check_admin_password(self, password):
        stored = self.runtime.kv_get("sys.admin")
        if stored is None or not isinstance(password, str):
            return False
        verifier = hashlib.sha256(b"mcmpy-admin:" + password.encode()).digest()
        return verifier == stored

    def multi_acks(self, enabled=_UNSET):
        """Get/set whether direct messages trigger two ACKs (MeshCore multi_ack).

        When enabled, direct message ACKs are sent as a multipart ACK followed
        300 ms later by the final normal ACK, matching MeshCore firmware.
        """
        if enabled is _UNSET:
            return bool(self.runtime.multi_acks)
        if isinstance(enabled, bool):
            value = 1 if enabled else 0
        elif isinstance(enabled, int) and enabled in (0, 1):
            value = enabled
        else:
            raise TypeError("multi_acks expects a bool")
        self.runtime.multi_acks = value
        self._set_cfg("multi_acks", bool(value))
        self._sync_config()
        return self

    # -- regions / channels / contacts ------------------------------------

    def _load_regions(self):
        keys = []
        try:
            keys = self.runtime.kv_list()
        except Exception:
            keys = []
        for k in keys:
            if not k.startswith("r:"):
                continue
            name = k[2:]
            key = self.runtime.kv_get(k)
            if key and len(key) == 16:
                self.regions.append((name, bytes(key)))
                self.runtime._regions[name] = bytes(key)
        scope = self.runtime.kv_get("sys.scope")
        if scope:
            sname = scope.decode()
            for name, key in self.regions:
                if name == sname:
                    self.runtime.default_scope_name = name
                    self.runtime.default_scope_key = key
                    break

    def add_region(self, name, psk=None):
        canonical = _canonical_region(name)
        if psk is None:
            key = region_key(canonical)
        else:
            key = bytes(psk)
            if len(key) != 16:
                raise ValueError("region key must be 16 bytes")
        if self.runtime.channel(canonical) is None:
            self.runtime.add_channel(canonical, psk=key)
        if canonical not in [r[0] for r in self.regions]:
            self.regions.append((canonical, key))
        self.runtime._regions[canonical] = key
        self.runtime.kv_set("r:" + canonical, key)
        if not self.runtime.default_scope_name:
            self.runtime.default_scope_name = canonical
            self.runtime.default_scope_key = key
            self.runtime.kv_set("sys.scope", canonical.encode())
        self._sync_config()
        return self

    def remove_region(self, name):
        canonical = _canonical_region(name)
        self.regions = [r for r in self.regions if r[0] != canonical]
        self.runtime._regions.pop(canonical, None)
        self.runtime.kv_del("r:" + canonical)
        self.runtime.remove_channel(canonical)
        if self.runtime.default_scope_name == canonical:
            self.runtime.default_scope_name = ""
            self.runtime.default_scope_key = b"\x00" * 16
            self.runtime.kv_del("sys.scope")
        self._sync_config()
        return self

    @property
    def regions_list(self):
        return list(self.regions)

    def add_channel(self, name, psk=None, hash=None):
        if not isinstance(name, str) or not name:
            raise ValueError("channel name required")
        if psk is None:
            if not name.startswith("#"):
                raise ValueError("private channels require an explicit psk")
            psk = region_key(name)
        else:
            if isinstance(psk, str):
                raise TypeError("psk must be bytes")
            psk = bytes(psk)
            if not psk:
                raise ValueError("psk must not be empty")
        if hash is None:
            hash = hashlib.sha256(psk).digest()[0]
        self.runtime.add_channel(name, psk=psk, hash=hash)
        self._sync_config()
        return self

    def remove_channel(self, name):
        self.runtime.remove_channel(name)
        self._sync_config()
        return self

    def channel(self, name):
        return self.runtime.channel(name)

    def channels(self):
        return self.runtime.channels()

    def add_contact(self, name, pubkey, type=1, flags=0, **kwargs):
        if pubkey is None:
            raise TypeError("add_contact requires a pubkey")
        if isinstance(pubkey, str):
            raise TypeError("pubkey must be bytes")
        pubkey = bytes(pubkey)
        if len(pubkey) != 32:
            raise ValueError("contact pubkey must be 32 bytes")
        if not isinstance(name, str):
            raise TypeError("contact name must be a string")
        self.runtime.add_contact(pubkey, name, type, flags, **kwargs)
        self._sync_config()
        return self

    def remove_contact(self, ref):
        prefix = self._contact_prefix(ref)
        if prefix is None:
            return False
        ok = self.runtime.remove_contact(prefix)
        if ok:
            self._sync_config()
        return ok

    def _contact_prefix(self, ref):
        if isinstance(ref, (bytes, bytearray, memoryview)):
            return bytes(ref)
        if isinstance(ref, Contact):
            return ref.pubkey
        if isinstance(ref, str):
            c = self.contact(ref)
            return c.pubkey if c is not None else None
        return None

    def contact(self, ref):
        if isinstance(ref, Contact):
            return ref
        if isinstance(ref, str):
            for c in self.contacts():
                if c.name == ref:
                    return c
            return None
        if isinstance(ref, (bytes, bytearray, memoryview)):
            return self.runtime.contact_find(bytes(ref))
        return None

    def contact_find(self, prefix):
        return self.runtime.contact_find(prefix)

    def contacts(self):
        return self.runtime.contacts()

    # -- decorators / behaviour ------------------------------------------

    def on(self, event, fn=None, types=None, channel=None, kind=None, contact=None, verified=None):
        if fn is None:
            return lambda f: self.on(
                event, f, types=types, channel=channel, kind=kind,
                contact=contact, verified=verified,
            )
        if kind is None and contact is None and verified is None:
            return self.runtime.on(event, fn, types, channel)

        def _filtered(obj):
            if kind is not None and getattr(obj, "kind", None) != kind:
                return None
            if contact is not None and not self._contact_matches(obj, contact):
                return None
            if verified is not None and bool(getattr(obj, "verified", obj.get("verified", False) if hasattr(obj, "get") else False)) != bool(verified):
                return None
            return fn(obj)

        self.runtime.on(event, _filtered, types, channel)
        wrappers = getattr(self, "_handler_wrappers", None)
        if wrappers is None:
            wrappers = {}
            self._handler_wrappers = wrappers
        wrappers[fn] = _filtered
        return fn

    def _contact_matches(self, obj, contact):
        pubkey = getattr(obj, "pubkey", None)
        if isinstance(contact, Contact):
            return pubkey == contact.pubkey
        if isinstance(contact, str):
            if getattr(obj, "contact_name", None) == contact:
                return True
            found = self.contact(contact)
            return found is not None and pubkey == found.pubkey
        if isinstance(contact, (bytes, bytearray, memoryview)):
            if isinstance(pubkey, (bytes, bytearray, memoryview)):
                return bytes(pubkey).startswith(bytes(contact))
            return False
        return False

    def dm(self, fn=None, contact=None):
        """Decorator for direct/contact messages.

        Use ``@node.dm`` for every contact DM or ``@node.dm(contact=...)`` to
        filter by Contact handle, contact name, or pubkey prefix. The handler
        receives the normal ``Message`` object; ``msg.reply(...)`` responds.
        """
        if fn is not None and not callable(fn) and contact is None:
            contact = fn
            fn = None
        if fn is None:
            return lambda f: self.dm(f, contact=contact)
        return self.on("message", fn, kind="contact", contact=contact)

    def remove_handler(self, fn, event=None):
        wrapper = getattr(self, "_handler_wrappers", {}).pop(fn, fn)
        return self.runtime.remove_handler(wrapper, event)

    def gate(self, event="forward", fn=None, types=None, channel=None, budget_ms=2):
        if callable(event) and fn is None:
            fn = event
            event = "forward"
        if fn is None:
            return lambda f: self.gate(
                event, f, types=types, channel=channel, budget_ms=budget_ms
            )
        return self.runtime.gate(event, fn, types, channel, budget_ms)

    def command(self, name, fn=None, role=None, roles=None, admin=False):
        if fn is None:
            return lambda f: self.command(
                name, f, role=role, roles=roles, admin=admin
            )
        return self.runtime.command(name, fn, admin=admin, role=role, roles=roles)

    def remove_command(self, name):
        self.runtime._commands.pop(name, None)

    # -- messaging --------------------------------------------------------

    def send_channel_message(self, channel, text, **kwargs):
        return self.runtime.send_channel_message(channel, text, **kwargs)

    def send_message(self, peer, text, **kwargs):
        return self.runtime.send_message(peer, text, **kwargs)

    def send_dm(self, contact, text, **kwargs):
        """Send a direct message to a specific Contact/name/pubkey."""
        return self.send_message(contact, text, **kwargs)

    def send_channel_data(self, channel, data_type, data=b"", **kwargs):
        return self.runtime.send_channel_data(channel, data_type, data, **kwargs)

    def send_advert(self, adv_type=None, **kwargs):
        if adv_type is None:
            adv_type = self._adv_type
        return self.runtime.send_advert(adv_type=adv_type, **kwargs)

    def send_request(self, peer, request, **kwargs):
        return self.runtime.send_request(peer, request, **kwargs)

    async def request(self, peer, request, **kwargs):
        return await self.runtime.request(peer, request, **kwargs)

    def send_response(self, peer, tag, data=b"", **kwargs):
        return self.runtime.send_response(peer, tag, data, **kwargs)

    def send_login(self, peer, password, **kwargs):
        return self.runtime.send_login(peer, password, **kwargs)

    def reply(self, pkt, payload, **kwargs):
        return self.runtime.reply(pkt, payload, **kwargs)

    def send_raw(self, frame, **kwargs):
        return self.runtime.send_raw(frame, **kwargs)

    def send(self, payload, **kwargs):
        return self.runtime.send(payload, **kwargs)

    @property
    def telemetry_lpp(self):
        return self.runtime.telemetry_lpp

    @telemetry_lpp.setter
    def telemetry_lpp(self, value):
        self.runtime.telemetry_lpp = bytes(value or b"")

    def sign(self, data):
        return self.runtime.backend.sign(bytes(data))

    # -- diagnostics / lifecycle -----------------------------------------

    def stats(self):
        return self.runtime.stats()

    def reset_stats(self):
        self.runtime.reset_stats()

    def errors(self):
        return self.runtime.errors()

    def now_ms(self):
        return self.runtime.now_ms

    def now_seconds(self):
        return self.runtime.now_seconds()

    def uptime_seconds(self):
        return _clock.uptime_seconds()

    def run_command(self, line, role="owner", admin=False):
        return self.runtime.run_command(line, admin=admin, role=role)

    def _ensure_runtime_started(self, now_ms):
        if not self.runtime.started:
            self.runtime.start(now_ms)
        if self.runtime.is_dirty() or self._runtime_dirty:
            self._sync_config(save=True, include_state=True)
        elif self._seed is not None and self.config.autosave() and self.config.is_empty():
            self._sync_config(save=True, include_state=True)

    def start(self, now_ms=None):
        if now_ms is None:
            now_ms = get_device().now_ms
        self._ensure_runtime_started(now_ms)
        return self

    def stop(self):
        self._sync_config(save=True, include_state=True)
        self.runtime.stop()
        return self


class Repeater(BaseNode):
    """Forwarding repeater node (at most one per device).

    The repeater core owns its periodic advert schedule (separate from any
    companion nodes): a zero-hop/local advert every ``advert_interval``
    seconds (default 120) and a flood advert every ``flood_advert_interval``
    seconds (default 47 hours). No advert is sent on boot; set either interval
    to 0 to disable it. Intervals are persisted in the repeater's state.
    """

    _config_type = RepeaterConfig
    _adv_type = 2  # MeshCore ADV_TYPE_REPEATER
    DEFAULT_ADVERT_INTERVAL_S = 120
    DEFAULT_FLOOD_ADVERT_INTERVAL_S = 47 * 60 * 60
    _KV_ADVERT_INTERVAL = "sys.advert_interval"
    _KV_FLOOD_ADVERT_INTERVAL = "sys.advert_flood"

    def __init__(self, config=None, lib_path=None):
        super().__init__(config, lib_path=lib_path)
        self._advert_interval = self._load_interval(
            self._KV_ADVERT_INTERVAL, self.DEFAULT_ADVERT_INTERVAL_S
        )
        self._flood_advert_interval = self._load_interval(
            self._KV_FLOOD_ADVERT_INTERVAL, self.DEFAULT_FLOOD_ADVERT_INTERVAL_S
        )
        self._advert_timer_fns = []
        self._sync_advert_timers()

    def _load_interval(self, key, default):
        raw = self.runtime.kv_get(key)
        if not raw:
            return default
        try:
            value = int(bytes(raw))
        except Exception:
            return default
        return value if value >= 0 else default

    @staticmethod
    def _check_interval(seconds):
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise TypeError("advert interval must be an integer number of seconds")
        if seconds < 0:
            raise ValueError("advert interval must be >= 0 (0 disables)")
        return seconds

    def _set_interval(self, key, seconds):
        seconds = self._check_interval(seconds)
        self.runtime.kv_set(key, str(seconds).encode())
        self._sync_config()
        return seconds

    def advert_interval(self, seconds=_UNSET):
        """Get or set the zero-hop/local advert interval in seconds (0=off)."""
        if seconds is _UNSET:
            return self._advert_interval
        self._advert_interval = self._set_interval(self._KV_ADVERT_INTERVAL, seconds)
        self._sync_advert_timers()
        return self

    def flood_advert_interval(self, seconds=_UNSET):
        """Get or set the flood advert interval in seconds (0=off)."""
        if seconds is _UNSET:
            return self._flood_advert_interval
        self._flood_advert_interval = self._set_interval(
            self._KV_FLOOD_ADVERT_INTERVAL, seconds
        )
        self._sync_advert_timers()
        return self

    def _local_advert_tick(self):
        self.send_advert(flood=False)

    def _flood_advert_tick(self):
        self.send_advert(flood=True)

    def _sync_advert_timers(self):
        for fn in self._advert_timer_fns:
            self.runtime.remove_timer(fn)
        self._advert_timer_fns = []
        if self._advert_interval > 0:
            fn = self._local_advert_tick
            self.runtime.every(self._advert_interval, fn)
            self._advert_timer_fns.append(fn)
        if self._flood_advert_interval > 0:
            fn = self._flood_advert_tick
            self.runtime.every(self._flood_advert_interval, fn)
            self._advert_timer_fns.append(fn)


class Companion(BaseNode):
    """Companion node: exposes the MeshCore companion protocol over TCP/BLE.

    Defaults to ``port=None, ble=False`` (headless companion/bot/sensor).
    ``port=5000`` enables TCP on that port; ``ble=True`` enables BLE (at most
    one BLE companion per device). TCP/BLE servers start and stop automatically
    with the node.
    """

    _config_type = CompanionConfig
    _adv_type = 1  # MeshCore ADV_TYPE_CHAT

    def __init__(
        self,
        config=None,
        port=None,
        ble=False,
        ble_name=None,
        admin=False,
        read_only=False,
        allow_secrets=True,
        idle_timeout_s=0,
        tls_cert="",
        tls_key="",
        role=None,
        lib_path=None,
        adv_type=None,
    ):
        if adv_type is not None:
            self._adv_type = int(adv_type) & 0x0F
        self.port = port
        self.ble = bool(ble)
        self.ble_name = ble_name
        self.admin = bool(admin)
        self.read_only = bool(read_only)
        self.allow_secrets = bool(allow_secrets)
        self.idle_timeout_s = idle_timeout_s
        self.tls_cert = tls_cert
        self.tls_key = tls_key
        self.role = role or ("admin" if admin else "client")
        self._server = None
        self._ble_service = None
        self._ble_task = None
        super().__init__(config, lib_path=lib_path)
        self.runtime.set_forwarding(False)
        if self.port is not None or self.ble:
            self.runtime.on("boot", self._start_companion)
        if self.ble and not self.ble_name:
            self.ble_name = self.runtime.name

    async def _start_companion(self):
        from .meshcore_companion import SessionACL, _create_task, create_tls_context

        acl = SessionACL(
            admin=self.admin,
            read_only=self.read_only,
            allow_secrets=self.allow_secrets,
        )
        if self.port is not None:
            from .meshcore_companion import start_meshcore_tcp_server

            ssl_ctx = None
            if self.tls_cert or self.tls_key:
                if not (self.tls_cert and self.tls_key):
                    raise ValueError("companion TLS requires both tls_cert and tls_key")
                ssl_ctx = create_tls_context(self.tls_cert, self.tls_key)
            self._server = await start_meshcore_tcp_server(
                self.runtime,
                "0.0.0.0",
                self.port,
                admin=self.admin,
                idle_timeout=self.idle_timeout_s or None,
                acl=acl,
                ssl=ssl_ctx,
                role=self.role,
            )
        if self.ble:
            from .ble_companion import BleByteTransport, BleCompanionService

            transport = BleByteTransport(name=self.ble_name)
            self._ble_service = BleCompanionService(
                self.runtime,
                transport,
                admin=self.admin,
                acl=acl,
                role=self.role,
                idle_timeout=self.idle_timeout_s or None,
            )
            self._ble_task = _create_task(self._ble_service.run())

    def stop(self):
        if self._ble_service is not None:
            self._ble_service.stop()
            self._ble_service = None
        if self._server is not None:
            self._server.close()
            self._server = None
        return super().stop()

    def status(self):
        parts = []
        if self.port is not None:
            if self._server is None:
                parts.append("tcp stopped")
            else:
                parts.append(
                    "listening on 0.0.0.0:%d admin=%s read_only=%s clients=%d rejected=%d"
                    % (
                        self.port,
                        self.admin,
                        self.read_only,
                        self._server.active_count(),
                        self._server.rejected,
                    )
                )
        if self.ble:
            if self._ble_service is None:
                parts.append("ble stopped")
            else:
                parts.append(
                    "ble advertising name=%s sessions=%d admin=%s"
                    % (self.ble_name, self._ble_service.sessions, self.admin)
                )
        if not parts:
            return "headless (no TCP/BLE endpoint)"
        return "; ".join(parts)
