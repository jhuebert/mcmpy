"""App runtime: decorators, gates, timers, config/commands, event dispatch."""

import hashlib
import os
import struct
import time

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports
    asyncio = None

try:
    import contextvars

    _active_var = contextvars.ContextVar("mcmpy_runtime", default=None)
except ImportError:  # MicroPython: single active runtime is enough
    _active_var = None

from ._backend import make_backend
from . import clock as _clock
from . import radio as _radio
from ._constants import (
    ACTION_DROP,
    ACTION_PASS,
    DROP,
    FORWARD,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
    FLOOD,
    POLICY_BATTERY_GATE,
    POLICY_DROP_CHANNEL,
    POLICY_DROP_PREFIX,
    POLICY_DROP_TYPE,
    POLICY_QUIET_HOURS,
    POLICY_RATE_LIMIT,
    RAW_CUSTOM,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_FLOOD,
    RX_FLAG_DUPLICATE,
    STAT_NAMES,
    VERSION,
)
from ._model import Channel, Contact, Packet
from .messaging import Messenger, TXT_TYPE_PLAIN, _channel_secret32
from . import storage as _storage
from .util import _elapsed as _elapsed_ms
from .util import _mono_ms as _now_ms
from .util import _normalize_types
from .util import _record_error
from .util import _run_background, _run_until_complete
from .util import _sleep_ms, _spawn, _yield

_NOARG = object()


def _fw_ftoa(value):
    text = ("%.6f" % float(value)).rstrip("0")
    if text.endswith("."):
        text += "0"
    return text


def _fw_ftoa3(value):
    text = ("%.3f" % float(value)).rstrip("0").rstrip(".")
    return text or "0"


def _fw_parse_float(text, default=0.0):
    try:
        return float(text)
    except Exception:
        return default


def _fw_parse_int(text, default=0):
    try:
        return int(str(text).strip(), 0)
    except Exception:
        return default


def _fw_parse_bool(text):
    return str(text).strip().lower() in ("on", "1", "true", "yes")

# Payload types consumed by the built-in message layer: REQ, RESPONSE, TXT,
# ACK, ADVERT, GRP_TXT, GRP_DATA, ANON_REQ, PATH, TRACE, MULTIPART, CONTROL.
_MESSAGING_RX_MASK = 0x0FFF
_ALL_RX_MASK = 0xFFFF


class Runtime:
    """One node runtime: a C kernel backend plus app registrations."""

    def __init__(
        self,
        name="mcmpy",
        pubkey=None,
        backend=None,
        seed=None,
        freq_khz=869618,
        bw_hz=62500,
        sf=8,
        cr=5,
        lib_path=None,
        capabilities=None,
    ):
        self.name = name
        self.freq_khz = freq_khz
        self.bw_hz = bw_hz
        self.sf = sf
        self.cr = cr
        self.preamble = _radio.preamble_for_sf(sf)
        self.preamble_auto = True
        self.tx_power = 22
        self.latitude = 0
        self.longitude = 0
        self.battery_mv = 0
        self.storage_used_kb = 0
        self.storage_total_kb = 0
        self.time_offset = 0
        self._dirty = False
        self.path_hash_mode = 0
        self.autoadd_config = 0
        self.autoadd_max_hops = 0
        self.manual_add_contacts = 0
        self.telemetry_modes = 0
        self.advert_loc_policy = 1
        self.multi_acks = 0
        self.ble_pin = 0
        self.tuning_rx_ms = 0
        self.tuning_af_ms = 1000
        self.adv_type = 1
        self.repeat_en = 0
        self.guest_password = ""
        self.read_only_password = ""
        self.allow_read_only = 0
        self.owner_info = ""
        self.flood_max = 64
        self.flood_max_unscoped = 64
        self.flood_max_advert = 8
        self.loop_detect = 1
        self.airtime_factor = 1.0
        self.rx_delay_base = 0.0
        self.tx_delay_factor = 0.5
        self.direct_tx_delay_factor = 0.2
        self.int_thresh = 0
        self.agc_reset_interval = 0
        self.cad_enabled = 1
        self.discovery_mod_timestamp = 0
        self.flood_scope_key = b"\x00" * 16
        self.send_unscoped = False
        self.default_scope_name = ""
        self.default_scope_key = b"\x00" * 16
        self.telemetry_lpp = b""
        self.neighbors = {}
        self.advert_paths = {}
        self._server = None
        self._save_node_config = None
        self._save_advert_blobs = None
        self._identity_changed = None
        self._priv = None
        if capabilities is None:
            self.capabilities = set(("radio", "config", "commands", "timers"))
        else:
            self.capabilities = set(capabilities)
        self._seed = None
        if seed is not None:
            seed = bytes(seed)
            if len(seed) != 32:
                raise ValueError("seed must be 32 bytes")
            self._seed = seed
            if pubkey is not None and len(pubkey) != 32:
                raise ValueError("pubkey must be 32 bytes")
        elif pubkey is not None:
            if len(pubkey) != 32:
                raise ValueError("pubkey must be 32 bytes")
            pubkey = bytes(pubkey)
        else:
            # Generate a fresh Ed25519 seed; fall back to a deterministic
            # name-derived seed only on platforms without os.urandom.
            try:
                self._seed = bytes(os.urandom(32))
            except Exception:
                self._seed = hashlib.sha256(b"mcmpy-identity:" + name.encode()).digest()
        if backend is None:
            if self._seed is not None:
                backend = make_backend(
                    self._seed, name, freq_khz, bw_hz, sf, cr, lib_path=lib_path
                )
            else:
                backend = make_backend(
                    None, name, freq_khz, bw_hz, sf, cr, lib_path=lib_path, pubkey=pubkey
                )
        self.backend = backend
        self.pubkey = bytes(backend.get_pubkey())
        self._apply_kernel_limits()
        self.now_ms = 0
        self.started = False
        self._handlers = []  # (event, fn, types, channel)
        self._gates = []  # [fn, types, channel, budget_ms, enabled, errors]
        self._forward_gates = []  # same shape, runs before relaying
        self._regions = {}  # region name -> 16-byte key (used for Packet.region)
        self._channel_psk_cache = None
        self._on_dirty = None
        self._forwarding_enabled = True
        self._timer_specs = []  # (fn, seconds, periodic)
        self._timers = {}  # backend timer id -> (fn, periodic)
        self._commands = {}  # name -> (fn, admin)
        self._configs = {}  # app name -> Config
        self._channel_cache = {}
        self._policies = []
        self._running = False
        self._pending_coros = []
        self._errors = []
        self._tx_hook = None
        self._companion_session = None
        self._listeners = []
        self._current_app = None
        self._owned = {}
        self.messaging = Messenger(self)

    def __enter__(self):
        global _active_runtime
        stack = getattr(self, "_ctx_stack", None)
        if stack is None:
            stack = []
            self._ctx_stack = stack
        prev_global = _active_runtime
        token = _active_var.set(self) if _active_var is not None else None
        stack.append((prev_global, token))
        _active_runtime = self
        self._in_context = True
        return self

    def __exit__(self, exc_type, exc, tb):
        global _active_runtime
        stack = getattr(self, "_ctx_stack", None)
        if not stack:
            return False
        prev_global, token = stack.pop()
        if _active_var is not None and token is not None:
            try:
                _active_var.reset(token)
            except Exception:
                pass
        _active_runtime = prev_global
        self._in_context = bool(stack)
        return False

    # -- registration -----------------------------------------------------

    def _track(self, kind, obj):
        if self._current_app is not None:
            self._owned.setdefault(self._current_app, []).append((kind, obj))

    def begin_app(self, name):
        prev = self._current_app
        self._current_app = name
        return prev

    def end_app(self, prev=None):
        self._current_app = prev

    def unload_app(self, name):
        entries = self._owned.pop(name, [])
        if not entries:
            return 0
        removed = 0
        gates_changed = False
        handlers_changed = False
        for kind, obj in entries:
            if kind == "handler":
                for i, h in enumerate(self._handlers):
                    if h is obj:
                        del self._handlers[i]
                        handlers_changed = True
                        removed += 1
                        break
            elif kind == "gate":
                for i, g in enumerate(self._gates):
                    if g is obj:
                        del self._gates[i]
                        gates_changed = True
                        removed += 1
                        break
            elif kind == "timer_spec":
                for i, spec in enumerate(self._timer_specs):
                    if spec is obj:
                        del self._timer_specs[i]
                        removed += 1
                        break
                fn = obj[0]
                for tid in list(self._timers.keys()):
                    if self._timers[tid][0] is fn:
                        self.backend.timer_cancel(tid)
                        del self._timers[tid]
                        removed += 1
            elif kind == "command":
                if obj in self._commands:
                    del self._commands[obj]
                    removed += 1
            elif kind == "config":
                if obj in self._configs:
                    del self._configs[obj]
                    removed += 1
        if gates_changed:
            self._sync_gate_callback()
        if handlers_changed:
            self._sync_event_mask()
        return removed

    def on(self, event, fn=None, types=None, channel=None):
        if fn is None:
            return lambda f: self.on(event, f, types, channel)
        if event not in (
            "rx", "tx", "boot", "shutdown", "message", "advert", "ack", "path",
            "request", "response", "control", "trace",
        ):
            raise ValueError("unknown event %r" % (event,))
        entry = (event, fn, _normalize_types(types), channel)
        self._handlers.append(entry)
        self._track("handler", entry)
        if event in ("rx", "tx"):
            self._sync_event_mask()
        if event == "boot" and self.started:
            with self:
                self._invoke(fn)
        return fn

    def remove_handler(self, fn, event=None):
        """Remove observer handler(s) registered for ``fn`` (optionally event)."""
        removed = False
        kept = []
        for entry in self._handlers:
            if entry[1] is fn and (event is None or entry[0] == event):
                removed = True
                continue
            kept.append(entry)
        if removed:
            self._handlers = kept
            self._sync_event_mask()
        return removed

    def gate(self, event="rx", fn=None, types=None, channel=None, budget_ms=2):
        if callable(event) and fn is None:
            fn = event
            event = "rx"
        if fn is None:
            return lambda f: self.gate(event, f, types, channel, budget_ms)
        if event not in ("rx", "forward"):
            raise ValueError("gates only support the 'rx' and 'forward' events")
        entry = [fn, _normalize_types(types), channel, budget_ms, True, 0]
        if event == "rx":
            self._gates.append(entry)
        else:
            self._forward_gates.append(entry)
        self._track("gate", entry)
        if self.started:
            self._sync_gate_callback()
        return fn

    def every(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.every(seconds, f)
        spec = (fn, seconds, True)
        self._timer_specs.append(spec)
        self._track("timer_spec", spec)
        if self.started:
            self._register_timer(spec)
        return fn

    def after(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.after(seconds, f)
        spec = (fn, seconds, False)
        self._timer_specs.append(spec)
        self._track("timer_spec", spec)
        if self.started:
            self._register_timer(spec)
        return fn

    def remove_timer(self, fn):
        """Remove timer callbacks registered with ``every``/``after``."""
        removed = False
        for spec in list(self._timer_specs):
            if spec[0] is fn:
                try:
                    self._timer_specs.remove(spec)
                except ValueError:
                    pass
                removed = True
        for tid, entry in list(self._timers.items()):
            if entry[0] is fn:
                try:
                    self.backend.timer_cancel(tid)
                except Exception:
                    pass
                try:
                    del self._timers[tid]
                except KeyError:
                    pass
                removed = True
        return removed

    def command(self, name, fn=None, admin=False, role=None, roles=None):
        if fn is None:
            return lambda f: self.command(name, f, admin=admin, role=role, roles=roles)
        required = None
        if roles is not None:
            required = set(roles) if not isinstance(roles, str) else {roles}
        elif role is not None:
            required = {role}
        elif admin:
            required = {"admin"}
        self._commands[name] = (fn, required)
        self._track("command", name)
        return fn

    def register_config(self, config):
        name = getattr(config, "config_name", None) or getattr(config, "app", "")
        self._configs[name] = config
        self._track("config", name)
        try:
            object.__setattr__(config, "_runtime", self)
        except Exception:
            pass
        # Load values mirrored in core KV (classic app-config integration).
        for key, bound in getattr(config, "_fields", {}).items():
            stored = self.backend.kv_get("%s.%s" % (name, key))
            if stored is None:
                continue
            try:
                value = bound.definition.parse(stored.decode())
            except Exception:
                continue
            try:
                object.__setattr__(config, "_persisted", True)
            except Exception:
                pass
            config._values[key] = value

        def _mirror(cfg, key, value):
            bound = cfg._fields.get(key)
            if bound is None:
                return
            try:
                text = bound.definition.format(value)
                self.kv_set("%s.%s" % (cfg.config_name, key), text.encode())
            except Exception:
                pass

        config.add_listener(_mirror)
        return config

    def _compute_event_mask(self):
        rx_mask = _MESSAGING_RX_MASK
        tx_enabled = self._tx_hook is not None
        if self._listeners:
            rx_mask = _ALL_RX_MASK
            tx_enabled = True
        for event, fn, types, channel in self._handlers:
            if event == "rx":
                if types is None:
                    rx_mask = _ALL_RX_MASK
                else:
                    for t in types:
                        if 0 <= t < 32:
                            rx_mask |= 1 << t
            elif event == "tx":
                tx_enabled = True
        return rx_mask, tx_enabled

    def _sync_event_mask(self):
        if not self.started:
            return
        setter = getattr(self.backend, "set_event_mask", None)
        if setter is None:
            return
        rx_mask, tx_enabled = self._compute_event_mask()
        setter(rx_mask, tx_enabled)

    # -- lifecycle --------------------------------------------------------

    def _register_timer(self, spec):
        fn, seconds, periodic = spec
        ms = int(seconds * 1000)
        if ms <= 0:
            ms = 1
        tid = self.backend.timer_add(self.now_ms, ms, ms if periodic else 0)
        if tid:
            self._timers[tid] = (fn, periodic)
        return tid

    def _sync_gate_callback(self):
        if self._gates:
            self.backend.set_gate_callback(self._gate_dispatch)
        else:
            self.backend.set_gate_callback(None)
        setter = getattr(self.backend, "set_forward_gate_callback", None)
        if setter is not None:
            if self._forward_gates:
                setter(self._forward_gate_dispatch)
            else:
                setter(None)

    def start(self, now_ms=None):
        if self.started:
            return self
        if now_ms is not None:
            self.now_ms = now_ms
        # Resolve channels early so missing channels fail at boot, not per packet.
        for event, fn, types, channel in self._handlers:
            if channel is not None:
                self._channel_hash(channel)
        for g in self._gates:
            if g[2] is not None:
                self._channel_hash(g[2])
        self._sync_gate_callback()
        for spec in self._timer_specs:
            self._register_timer(spec)
        self.started = True
        self._sync_event_mask()
        with self:
            self._dispatch_simple("boot", None)
        return self

    def set_tx_hook(self, fn):
        self._tx_hook = fn
        self._sync_event_mask()

    def acquire_companion(self, session):
        """Claim the single companion slot for ``session``.

        Only one companion connection exists at a time across all
        transports and listeners (one TCP client *or* one BLE central,
        never both). Returns True if ``session`` owns the slot.
        """
        if self._companion_session is None:
            self._companion_session = session
            return True
        return self._companion_session is session

    def release_companion(self, session):
        if self._companion_session is session:
            self._companion_session = None

    def has_companion(self):
        return self._companion_session is not None

    def active_companion(self):
        return self._companion_session

    def add_event_listener(self, fn):
        if fn not in self._listeners:
            self._listeners.append(fn)
            self._sync_event_mask()
        return fn

    def remove_event_listener(self, fn):
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass
        else:
            self._sync_event_mask()

    def _on_tx(self, frame, airtime_ms):
        if self._tx_hook is not None:
            try:
                self._tx_hook(frame, airtime_ms)
            except Exception as exc:
                self._log_error("tx_hook", exc)

    # -- dispatch ---------------------------------------------------------

    def _channel_hash(self, channel):
        if channel is None:
            return None
        if isinstance(channel, Channel):
            if channel.hash is not None:
                return channel.hash
            name = channel.name
        else:
            name = channel
        if name in self._channel_cache:
            h = self._channel_cache[name]
        else:
            found = self.backend.channel_find(name)
            if found is None:
                raise ValueError("unknown channel %r" % (name,))
            h = found[1]
            self._channel_cache[name] = h
        if isinstance(channel, Channel):
            channel.hash = h
        return h

    def _match(self, types, channel, pkt):
        if types is not None and pkt.payload_type not in types:
            return False
        if channel is not None:
            ch = self._channel_hash(channel)
            if pkt.channel_hash != ch:
                return False
        return True

    def _log_error(self, where, exc):
        _record_error(self._errors, where, exc)

    def _invoke(self, fn, arg=_NOARG):
        try:
            res = fn() if arg is _NOARG else fn(arg)
        except Exception as exc:
            self._log_error(getattr(fn, "__name__", "handler"), exc)
            return None
        if res is not None and hasattr(res, "send") and not isinstance(
            res, (bytes, bytearray, str, int, float, bool, tuple, list, dict)
        ):
            self._schedule_coro(res)
        return res

    def _schedule_coro(self, coro):
        try:
            asyncio.get_running_loop()
            loop_running = True
        except Exception:
            loop_running = False
        if loop_running and asyncio is not None:
            if _spawn(coro) is None:
                self._pending_coros.append(coro)
        else:
            self._pending_coros.append(coro)

    def _drain_pending(self):
        if not self._pending_coros or asyncio is None:
            return
        pending = self._pending_coros
        self._pending_coros = []
        with self:
            for coro in pending:
                _spawn(coro)

    def _emit_app_event(self, event, obj):
        handled = False
        for h_event, fn, types, channel in list(self._handlers):
            if h_event != event:
                continue
            if event == "message" and channel is not None:
                ch_name = getattr(channel, "name", channel)
                if getattr(obj, "channel_name", None) != ch_name:
                    continue
            if self._invoke(fn, obj) is True:
                handled = True
        return handled

    def _dispatch_simple(self, event, pkt):
        for h_event, fn, types, channel in list(self._handlers):
            if h_event != event:
                continue
            if pkt is not None and not self._match(types, channel, pkt):
                continue
            self._invoke(fn, pkt if pkt is not None else _NOARG)

    def _dispatch_event(self, ev):
        etype, flags, route, payload_type, snr_q4, rssi, ts, detail, raw = ev
        if etype == EVENT_RX or etype == EVENT_TX:
            try:
                pkt = Packet(raw, snr_q4, rssi, ts, flags, detail)
            except Exception as exc:
                self._log_error("packet", exc)
                return
            if etype == EVENT_RX and (flags & 0x02):
                # Gate-dropped packets are not delivered to app handlers.
                return
            kind = "rx" if etype == EVENT_RX else "tx"
            duplicate = etype == EVENT_RX and bool(flags & RX_FLAG_DUPLICATE)
            if etype == EVENT_TX and self._tx_hook is not None:
                self._on_tx(pkt.raw, pkt.detail)
            if self._listeners:
                for listener in list(self._listeners):
                    try:
                        listener(kind, pkt)
                    except Exception as exc:
                        self._log_error("listener", exc)
            if duplicate:
                # Duplicate frames are visible to observers/RX logging only.
                return
            if etype == EVENT_RX:
                try:
                    self.messaging.on_rx_packet(pkt)
                except Exception as exc:
                    self._log_error("messaging", exc)
            self._dispatch_simple(kind, pkt)
        elif etype == EVENT_TIMER:
            entry = self._timers.get(detail)
            if entry is not None:
                fn, periodic = entry
                if not periodic:
                    del self._timers[detail]
                self._invoke(fn)

    def step(self, now_ms=None):
        if not self.started:
            self.start(now_ms)
        if now_ms is not None:
            self.now_ms = now_ms
        with self:
            self._sync_policy_env()
            self.backend.tick(self.now_ms)
            while True:
                ev = self.backend.pop_event()
                if ev is None:
                    break
                self._dispatch_event(ev)
        return self.now_ms

    async def run_for(self, duration_ms, step_ms=5):
        """Advance virtual time for tests/simulator, letting async handlers run."""
        self.start()
        target = self.now_ms + duration_ms
        while self.now_ms < target:
            self.now_ms += step_ms
            self.step(self.now_ms)
            self._drain_pending()
            await _yield()
        self._drain_pending()
        await _yield()

    async def _main_forever(self, step_ms):
        self.start()
        while self._running:
            self.now_ms = _now_ms()
            self.step(self.now_ms)
            self._drain_pending()
            await _sleep_ms(step_ms)

    def stop(self):
        """Ask a running/background runtime loop to stop."""
        self._running = False

    def is_running(self):
        return bool(self._running)

    def run(self, step_ms=5):
        self._running = True
        if asyncio is None:
            self.start()
            while self._running:
                self.now_ms = _now_ms()
                self.step(self.now_ms)
                if hasattr(time, "sleep_ms"):
                    time.sleep_ms(step_ms)
                else:
                    time.sleep(step_ms / 1000.0)
        else:
            _run_until_complete(self._main_forever(step_ms))

    def run_background(self, step_ms=5):
        """Run the runtime loop in a _thread background thread.

        Raises ImportError when the port has no _thread module; callers can
        fall back to a foreground run() / maintenance REPL.
        """
        return _run_background(self, step_ms)

    # -- packet views / forwarding gates ---------------------------------

    def _channel_psks(self):
        if self._channel_psk_cache is None:
            cache = {}
            try:
                count = len(self.backend.channels())
            except Exception:
                count = 0
            for i in range(count):
                rec = self.backend.channel_get_at(i)
                if rec is None:
                    continue
                name, _h, psk = rec
                cache[name] = psk
            self._channel_psk_cache = cache
        return self._channel_psk_cache

    def _decrypt_group_fields(self, pkt):
        if not pkt.is_group or not pkt.is_flood:
            return None, None, None
        chash = pkt.channel_hash
        if chash is None or len(pkt.payload) < 2:
            return None, None, None
        enc = pkt.payload[1:]
        psks = self._channel_psks()
        # Preserve channel-store order for deterministic key-collision matches.
        try:
            order = [name for name, _h in self.backend.channels() if name]
        except Exception:
            order = list(psks.keys())
        for name in order:
            psk = psks.get(name)
            if psk is None:
                continue
            try:
                found = self.backend.channel_find(name)
            except Exception:
                found = None
            if found is None or found[1] != chash:
                continue
            secret = _channel_secret32(psk)
            dec = self.backend.mac_then_decrypt(secret, enc)
            if dec is None:
                continue
            if pkt.payload_type == 5:  # GRP_TXT
                if len(dec) < 5:
                    return name, None, None
                _ts, flags = struct.unpack_from("<IB", dec, 0)
                if ((flags >> 2) & 0x3F) != TXT_TYPE_PLAIN:
                    return name, None, None
                raw_text = dec[5:]
                nul = raw_text.find(b"\x00")
                if nul >= 0:
                    raw_text = raw_text[:nul]
                from ._model import split_channel_text

                sender, body = split_channel_text(raw_text.decode("utf-8", "replace"))
                return name, sender, body
            return name, None, None
        return None, None, None

    def _resolve_region(self, pkt):
        if not self._regions or len(pkt.transport) != 4:
            return None
        try:
            codes = struct.unpack("<HH", pkt.transport)
        except Exception:
            return None
        data = bytes((pkt.payload_type,)) + pkt.payload
        for name, key in self._regions.items():
            try:
                digest = self.backend.hmac_sha256(key, data)
            except Exception:
                continue
            if len(digest) < 2:
                continue
            code = digest[0] | (digest[1] << 8)
            if code == 0:
                code = 1
            elif code == 0xFFFF:
                code = 0xFFFE
            if code in codes:
                return name
        return None

    def _packet_view(self, raw, snr_q4, rssi, timestamp_ms, decrypt=True):
        base = Packet(raw, snr_q4, rssi, timestamp_ms)
        channel = sender = text = None
        if decrypt:
            channel, sender, text = self._decrypt_group_fields(base)
        region = self._resolve_region(base)
        if channel is None and sender is None and text is None and region is None:
            return base
        return Packet(
            raw, snr_q4, rssi, timestamp_ms,
            channel=channel, sender=sender, text=text, region=region,
        )

    def _run_gate_list(self, gates, pkt, forward=False):
        for g in gates:
            if not g[4]:
                continue
            if not self._match(g[1], g[2], pkt):
                continue
            start = _now_ms()
            try:
                res = g[0](pkt)
            except Exception as exc:
                g[5] += 1
                self._log_error("gate", exc)
                continue
            elapsed = _elapsed_ms(start, _now_ms())
            if elapsed > g[3]:
                g[4] = False
                self._errors.append(("gate_budget", "disabled after %dms (budget %dms)" % (elapsed, g[3])))
                if len(self._errors) > 16:
                    self._errors.pop(0)
            if res is not None and hasattr(res, "send") and not isinstance(res, (bytes, bytearray, str)):
                try:
                    res.close()
                except Exception:
                    pass
                continue
            if res is False or res == DROP:
                return ACTION_DROP
            if forward and res == FORWARD:
                return ACTION_PASS  # terminal allow
        return ACTION_PASS

    def _gate_dispatch(self, raw, snr_q4, rssi, route, payload_type, timestamp_ms):
        if not self._gates:
            return ACTION_PASS
        try:
            pkt = self._packet_view(raw, snr_q4, rssi, timestamp_ms)
        except Exception:
            return ACTION_PASS
        return self._run_gate_list(self._gates, pkt, forward=False)

    def _forward_gate_dispatch(self, raw, snr_q4, rssi, route, payload_type, timestamp_ms):
        if not self._forward_gates:
            return ACTION_PASS
        try:
            pkt = self._packet_view(raw, snr_q4, rssi, timestamp_ms)
        except Exception:
            return ACTION_PASS
        return self._run_gate_list(self._forward_gates, pkt, forward=True)

    def set_forwarding(self, enabled):
        self._forwarding_enabled = bool(enabled)
        setter = getattr(self.backend, "set_forwarding", None)
        if setter is not None:
            setter(self._forwarding_enabled)
        return self

    # -- app API ----------------------------------------------------------

    # -- C policy engine --------------------------------------------------

    def _sync_policy_env(self):
        try:
            count = self.backend.policy_count()
        except Exception:
            return
        if count <= 0:
            return
        mv = int(self.battery_mv)
        if mv < 0:
            mv = 0
        elif mv > 0xFFFF:
            mv = 0xFFFF
        self.backend.set_battery_mv(mv)
        self.backend.set_time_of_day(self.now_seconds() % 86400)

    def add_policy(
        self,
        rule_type,
        payload_type=None,
        prefix=b"",
        window_ms=0,
        limit=0,
        start_min=0,
        end_min=0,
        min_mv=0,
    ):
        ptype = 0xFF if payload_type is None else int(payload_type)
        idx = self.backend.policy_add(
            int(rule_type),
            ptype & 0xFF,
            bytes(prefix or b""),
            int(window_ms),
            int(limit),
            int(start_min),
            int(end_min),
            int(min_mv),
        )
        if idx >= 0:
            self._policies.append(
                {
                    "type": int(rule_type),
                    "payload_type": None if ptype == 0xFF else ptype,
                    "prefix": bytes(prefix or b""),
                    "window_ms": int(window_ms),
                    "limit": int(limit),
                    "start_min": int(start_min),
                    "end_min": int(end_min),
                    "min_mv": int(min_mv),
                }
            )
            self._sync_policy_env()
        return idx

    def drop_prefix(self, prefix, payload_type=None):
        return self.add_policy(POLICY_DROP_PREFIX, payload_type=payload_type, prefix=prefix)

    def drop_type(self, payload_type):
        return self.add_policy(POLICY_DROP_TYPE, payload_type=payload_type)

    def drop_channel(self, channel):
        if isinstance(channel, int):
            h = channel & 0xFF
        else:
            h = self._channel_hash(channel)
        return self.add_policy(POLICY_DROP_CHANNEL, prefix=bytes((h,)))

    def rate_limit(self, limit, window_ms=1000, payload_type=None, prefix=b""):
        return self.add_policy(
            POLICY_RATE_LIMIT,
            payload_type=payload_type,
            prefix=prefix,
            window_ms=window_ms,
            limit=limit,
        )

    def quiet_hours(self, start_min, end_min, payload_type=None):
        return self.add_policy(
            POLICY_QUIET_HOURS,
            payload_type=payload_type,
            start_min=start_min,
            end_min=end_min,
        )

    def battery_gate(self, min_mv, payload_type=None):
        return self.add_policy(
            POLICY_BATTERY_GATE, payload_type=payload_type, min_mv=min_mv
        )

    def clear_policies(self):
        self.backend.policy_clear()
        self._policies = []

    def policy_count(self):
        return self.backend.policy_count()

    def now_seconds(self):
        # Shared clock service first (NTP/app-synced), plus any manual
        # per-runtime offset from SET_DEVICE_TIME / CLI clock commands.
        try:
            base = int(_clock.now_seconds())
        except Exception:
            try:
                base = int(time.time())
            except Exception:
                base = int(self.now_ms // 1000)
        return (base + int(self.time_offset)) & 0xFFFFFFFF

    def send_message(
        self,
        peer,
        text,
        txt_type=0,
        attempt=0,
        timestamp=None,
        delay_ms=0,
        track_ack=True,
        force_flood=False,
        signed_prefix=None,
    ):
        return self.messaging.send_contact_text(
            peer, text, txt_type, attempt, timestamp, delay_ms, track_ack, force_flood,
            signed_prefix,
        )

    def send_channel_message(
        self, channel, text, timestamp=None, sender_name=None, path=None, path_hash_size=1, delay_ms=0
    ):
        return self.messaging.send_channel_text(
            channel, text, timestamp, sender_name, path, path_hash_size, delay_ms
        )

    def send_channel_data(self, channel, data_type, data=b"", path=None, path_hash_size=1, delay_ms=0):
        return self.messaging.send_channel_data(channel, data_type, data, path, path_hash_size, delay_ms)

    def send_advert(self, **kwargs):
        if kwargs.get("adv_type") is None:
            kwargs.pop("adv_type", None)
            kwargs["adv_type"] = getattr(self, "adv_type", 1)
        return self.messaging.send_advert(**kwargs)

    def send_request(self, peer, request, timeout_ms=8000, delay_ms=0, force_flood=False):
        return self.messaging.send_request(peer, request, timeout_ms, delay_ms, force_flood)

    async def request(self, peer, request, timeout_ms=8000, delay_ms=0):
        return await self.messaging.request(peer, request, timeout_ms, delay_ms)

    def send_trace(self, path, hash_size=1, tag=None, auth=0, delay_ms=0):
        return self.messaging.send_trace(path, hash_size, tag, auth, delay_ms)

    def send_path_discovery(self, peer, timeout_ms=8000, delay_ms=0):
        return self.messaging.send_path_discovery(peer, timeout_ms, delay_ms)

    async def path_discovery(self, peer, timeout_ms=8000):
        return await self.messaging.path_discovery(peer, timeout_ms)

    def send_response(self, peer, tag, data=b"", **kwargs):
        return self.messaging.send_response(peer, tag, data, **kwargs)

    def send_login(self, peer, password, **kwargs):
        return self.messaging.send_login(peer, password, **kwargs)

    def next_message(self):
        return self.messaging.next_message()

    def pending_messages(self):
        return self.messaging.pending_messages()

    def add_message_listener(self, fn):
        return self.messaging.add_listener(fn)

    def remove_message_listener(self, fn):
        return self.messaging.remove_listener(fn)

    def send_raw(self, frame, delay_ms=0, priority=0):
        return self.backend.send_raw(frame, self.now_ms, delay_ms, priority)

    def _transport_code(self, key, payload_type, payload):
        data = bytes((int(payload_type) & 0xFF,)) + bytes(payload)
        digest = self.backend.hmac_sha256(bytes(key), data)
        code = digest[0] | (digest[1] << 8)
        if code == 0:
            code = 1
        elif code == 0xFFFF:
            code = 0xFFFE
        return code

    def send(self, payload, route=FLOOD, payload_type=RAW_CUSTOM, path=b"", path_hash_size=None, delay_ms=0, scope_key=None):
        payload = bytes(payload)
        path = bytes(path)
        if route == ROUTE_FLOOD:
            if path_hash_size is None:
                hs = int(getattr(self, "path_hash_mode", 0)) + 1
            else:
                hs = int(path_hash_size)
            if hs < 1 or hs > 3:
                hs = 1
            key = None
            if scope_key is not None:
                sk = bytes(scope_key or b"")
                if len(sk) >= 16 and any(sk[:16]):
                    key = sk[:16]
            elif not getattr(self, "send_unscoped", False):
                fk = getattr(self, "flood_scope_key", b"") or b""
                if len(fk) >= 16 and any(fk[:16]):
                    key = fk[:16]
                else:
                    dk = getattr(self, "default_scope_key", b"") or b""
                    if len(dk) >= 16 and any(dk[:16]):
                        key = dk[:16]
            if key is not None:
                code = self._transport_code(key, payload_type, payload)
                header = (ROUTE_TRANSPORT_FLOOD & 0x03) | ((int(payload_type) & 0x0F) << 2)
                raw = (
                    bytes((header,))
                    + struct.pack("<HH", code, 0)
                    + bytes((((hs - 1) << 6) & 0xFF,))
                    + payload
                )
                return self.backend.send_raw(raw, self.now_ms, delay_ms, 1)
            return self.backend.send_packet(
                ROUTE_FLOOD, payload_type, payload, b"", hs, self.now_ms, delay_ms
            )
        return self.backend.send_packet(
            route, payload_type, payload, path, path_hash_size or 1, self.now_ms, delay_ms
        )

    def reply(self, pkt, payload, payload_type=RAW_CUSTOM, delay_ms=0):
        if pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            return self.send(payload, route=FLOOD, payload_type=payload_type, delay_ms=delay_ms)
        size = pkt.path_hash_size
        chunks = [pkt.path[i : i + size] for i in range(0, len(pkt.path), size)]
        chunks.reverse()
        path = b"".join(chunks)
        return self.send(
            payload,
            route=ROUTE_DIRECT,
            payload_type=payload_type,
            path=path,
            path_hash_size=size,
            delay_ms=delay_ms,
        )

    def stats(self):
        return dict(zip(STAT_NAMES, self.backend.stats()))

    def reset_stats(self):
        self.backend.reset_stats()

    def snapshot(self):
        return self.backend.snapshot()

    def restore(self, data):
        ok = self.backend.restore(data)
        if ok:
            # A snapshot restores identity, name and radio parameters in C;
            # node startup applies the global RadioConfig afterwards.
            self.pubkey = bytes(self.backend.get_pubkey())
            self.name = self.backend.get_name()
            self._seed = None
            self._priv = None
            self._dirty = False
            self._channel_cache = {}
            self._channel_psk_cache = None
        return ok

    def save(self, path):
        data = self.backend.snapshot()
        if data is None:
            return False
        _storage.atomic_write(path, data)
        self.refresh_storage(path)
        self.clear_dirty()
        return True

    def load(self, path):
        ok = _storage.load_snapshot(self, path)
        if ok:
            self.refresh_storage(path)
        return ok

    @staticmethod
    def _contact_from_tuple(t):
        (
            pubkey,
            name,
            ctype,
            flags,
            last_seen,
            raw_path,
            out_path_len,
            lat,
            lon,
            last_advert,
            sync_since,
            lastmod,
        ) = t
        if out_path_len == 0xFF:
            out_path = b""
        else:
            hash_size = (out_path_len >> 6) + 1
            count = out_path_len & 0x3F
            out_path = bytes(raw_path[: hash_size * count])
        return Contact(
            pubkey, name, ctype, flags, last_seen, out_path, out_path_len, lat, lon, last_advert,
            sync_since, lastmod,
        )

    def contacts(self):
        return [self._contact_from_tuple(c) for c in self.backend.contacts()]

    def contact_find(self, prefix):
        c = self.backend.contact_find(prefix)
        return self._contact_from_tuple(c) if c is not None else None

    def add_contact(
        self,
        pubkey,
        name,
        type=0,
        flags=0,
        last_seen=None,
        out_path=None,
        out_path_len=None,
        latitude=None,
        longitude=None,
        last_advert=None,
        sync_since=None,
        lastmod=None,
    ):
        rc = self.backend.contact_add(
            pubkey, name, type, flags,
            int(self.now_seconds()) if last_seen is None else last_seen,
        )
        if rc >= 0:
            self.mark_dirty()
            if any(
                v is not None
                for v in (out_path, out_path_len, latitude, longitude, last_advert, sync_since)
            ):
                self.set_contact_meta(
                    pubkey,
                    out_path=out_path,
                    out_path_len=out_path_len,
                    latitude=latitude,
                    longitude=longitude,
                    last_advert=last_advert,
                    sync_since=sync_since,
                    lastmod=lastmod,
                )
            elif lastmod is not None:
                if self.backend.contact_set_lastmod(pubkey, int(lastmod) & 0xFFFFFFFF):
                    self.mark_dirty()
        return rc

    def set_contact_meta(
        self,
        pubkey,
        out_path=None,
        out_path_len=None,
        latitude=None,
        longitude=None,
        last_advert=None,
        sync_since=None,
        lastmod=None,
    ):
        current = self.backend.contact_find(pubkey)
        if current is None:
            return False
        cur = self._contact_from_tuple(current)
        if out_path is None:
            out_path = cur.out_path
        if out_path_len is None:
            out_path_len = cur.out_path_len if cur.out_path_len != 0xFF else (
                len(out_path) if out_path else 0xFF
            )
        if out_path_len == 0xFF:
            out_path = b""
        ok = self.backend.contact_set_meta(
            pubkey,
            bytes(out_path),
            out_path_len,
            cur.latitude if latitude is None else latitude,
            cur.longitude if longitude is None else longitude,
            cur.last_advert if last_advert is None else last_advert,
        )
        if ok and sync_since is not None:
            ok = self.backend.contact_set_sync_since(pubkey, sync_since)
        if ok and lastmod is not None:
            ok = self.backend.contact_set_lastmod(pubkey, int(lastmod) & 0xFFFFFFFF)
        if ok:
            self.mark_dirty()
        return ok

    def remove_contact(self, prefix):
        contact = self.contact_find(prefix)
        ok = self.backend.contact_remove(prefix)
        if ok:
            if contact is not None:
                try:
                    self.messaging._advert_blobs.pop(contact.pubkey, None)
                    self.persist_advert_blobs()
                except Exception:
                    pass
            self.mark_dirty()
        return ok

    def channels(self):
        return [Channel(name, h) for name, h in self.backend.channels() if name]

    def channel(self, name):
        found = self.backend.channel_find(name)
        return Channel(found[0], found[1]) if found is not None else None

    def add_channel(self, name, psk=None, hash=None):
        if hash is None:
            if psk is None:
                raise ValueError("add_channel requires psk or hash")
            hash = hashlib.sha256(bytes(psk)).digest()[0]
        rc = self.backend.channel_add(name, hash, bytes(psk) if psk else b"")
        if rc < 0:
            raise RuntimeError("channel add failed")
        self._channel_cache.pop(name, None)
        self._channel_psk_cache = None
        self.mark_dirty()
        return Channel(name, hash)

    def remove_channel(self, name):
        self._channel_cache.pop(name, None)
        self._channel_psk_cache = None
        ok = self.backend.channel_remove(name)
        if ok:
            self.mark_dirty()
        return ok

    def channel_at(self, idx):
        return self.backend.channel_get_at(idx)

    def set_channel_at(self, idx, name, psk):
        rc = self.backend.channel_set_at(idx, name, psk)
        self._channel_cache.pop(name, None)
        self._channel_psk_cache = None
        if rc:
            self.mark_dirty()
        return rc

    def mark_dirty(self):
        self._dirty = True
        cb = self._on_dirty
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def set_identity_seed(self, seed, name=None):
        seed = bytes(seed)
        if len(seed) != 32:
            raise ValueError("seed must be 32 bytes")
        if name is None:
            name = self.name
        if not self.backend.set_identity_seed(seed, name):
            return False
        self._seed = seed
        self._priv = None
        self.name = name
        self._finish_identity_change()
        return True

    def set_identity_private_key(self, priv, name=None):
        priv = bytes(priv)
        if len(priv) != 64:
            raise ValueError("private key must be 64 bytes")
        if name is None:
            name = self.name
        if not self.backend.set_identity_private(priv, name):
            return False
        self._seed = None
        self._priv = priv
        self.name = name
        self._finish_identity_change()
        return True

    def _finish_identity_change(self):
        self.pubkey = bytes(self.backend.get_pubkey())
        self.mark_dirty()
        if self._identity_changed is not None:
            try:
                self._identity_changed()
            except Exception:
                pass

    def export_private_key(self):
        return self.backend.export_private_key()

    def import_private_key(self, key):
        """Validate and adopt a 64-byte Ed25519 private key (expanded form)."""
        try:
            key = bytes(key)
            if len(key) != 64:
                return False
            backend = self.backend
            pub = backend.ed25519_public_from_private(key)
            if pub is None or pub[0] in (0x00, 0xFF):
                return False
            # X25519 consistency check, as in MeshCore validatePrivateKey:
            # ss(priv, test_pub) must equal ss(test_priv, derived_pub).
            test_prv = bytes.fromhex(
                "7065e18fd9fabb70c1ed90dca19907de698c88b709ea146eafd93d9b830c7b60"
                "c4681193c79bbc39945ba8064104bb618f8fd7a84a0af6f57033d6e8ddcd6471"
            )
            test_pub = bytes.fromhex(
                "1ec77175b0918ed206f9ae04ec136d6d5d4315bb26305427f645b492e9350c10"
            )
            ss1 = backend.ed25519_shared_secret_from_private(key, test_pub)
            ss2 = backend.ed25519_shared_secret_from_private(test_prv, pub)
            if ss1 is None or ss2 is None or ss1 != ss2 or not any(ss1):
                return False
            return bool(self.set_identity_private_key(key, self.name))
        except Exception:
            return False

    def _apply_kernel_limits(self):
        """Push duty-cycle, flood hop-limit, and loop-detect settings
        into the kernel (created before node config is loaded, so this
        is re-applied after settings load and on every change)."""
        backend = self.backend
        try:
            backend.set_airtime_factor(float(getattr(self, "airtime_factor", 0.0) or 0.0))
        except Exception:
            pass
        try:
            backend.set_flood_limits(
                int(getattr(self, "flood_max", 64) or 64),
                int(getattr(self, "flood_max_unscoped", 64) or 64),
                int(getattr(self, "flood_max_advert", 8) or 8),
            )
        except Exception:
            pass
        try:
            backend.set_loop_detect(int(getattr(self, "loop_detect", 1)))
        except Exception:
            pass
        try:
            backend.set_cad_enabled(bool(getattr(self, "cad_enabled", 0)))
        except Exception:
            pass

    def persist_settings(self):
        cb = getattr(self, "_save_node_config", None)
        if cb is not None:
            try:
                cb()
                return
            except Exception:
                pass
        self.mark_dirty()

    def persist_advert_blobs(self):
        cb = getattr(self, "_save_advert_blobs", None)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    def reboot(self):
        cb = getattr(self, "_save_node_config", None)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
        try:
            import machine

            reset = getattr(machine, "reset", None)
            if reset is not None:
                reset()
        except Exception:
            pass

    def is_dirty(self):
        return bool(self._dirty)

    def clear_dirty(self):
        self._dirty = False

    def refresh_storage(self, path="."):
        used, total = _storage.statvfs_kb(path)
        self.storage_used_kb = used
        self.storage_total_kb = total
        return used, total

    def set_name(self, name):
        self.name = name
        self.backend.set_name(name)
        self.mark_dirty()

    def set_position_microdegrees(self, latitude, longitude):
        self.latitude = int(latitude)
        self.longitude = int(longitude)
        self.mark_dirty()

    def set_radio_params(self, freq_khz, bw_hz, sf, cr):
        if not _radio._valid_params(freq_khz, bw_hz, sf, cr):
            return False
        if not self.backend.set_radio_params(freq_khz, bw_hz, sf, cr):
            return False
        self.freq_khz = freq_khz
        self.bw_hz = bw_hz
        self.sf = sf
        self.cr = cr
        if self.preamble_auto:
            self.preamble = _radio.preamble_for_sf(sf)
        if not self.backend.set_preamble(self.preamble):
            return False
        self.mark_dirty()
        return True

    def apply_radio_settings(self, st):
        self.freq_khz = st["freq_khz"]
        self.bw_hz = st["bw_hz"]
        self.sf = st["sf"]
        self.cr = st["cr"]
        self.preamble = st["preamble"]
        self.preamble_auto = st.get("preamble_auto", True)
        self.tx_power = st["tx_power"]
        try:
            self.backend.set_radio_params(
                self.freq_khz, self.bw_hz, self.sf, self.cr
            )
            self.backend.set_preamble(self.preamble)
            self.backend.set_tx_power(self.tx_power)
        except Exception:
            pass

    def set_preamble(self, preamble_len):
        auto = False
        if isinstance(preamble_len, str) and preamble_len == "auto":
            auto = True
            preamble_len = _radio.preamble_for_sf(self.sf)
        elif isinstance(preamble_len, bool) or not isinstance(preamble_len, int):
            return False
        if not (1 <= preamble_len <= 65535):
            return False
        if not self.backend.set_preamble(preamble_len):
            return False
        self.preamble = preamble_len
        self.preamble_auto = auto
        self.mark_dirty()
        return True

    def set_tx_power(self, dbm):
        if not (-9 <= dbm <= 29):
            return False
        if not self.backend.set_tx_power(dbm):
            return False
        self.tx_power = dbm
        self.mark_dirty()
        return True

    def set_rx_duty_cycle(self, rx_ms, sleep_ms):
        """Configure SX1262 low-power RX duty cycle (0, 0 = continuous)."""
        if rx_ms < 0 or sleep_ms < 0 or (rx_ms == 0) != (sleep_ms == 0):
            return False
        return bool(self.backend.set_rx_duty_cycle(int(rx_ms), int(sleep_ms)))

    def kv_set(self, key, value):
        if isinstance(value, str):
            value = value.encode()
        ok = self.backend.kv_set(key, value)
        if ok:
            self.mark_dirty()
        return ok

    def kv_get(self, key):
        return self.backend.kv_get(key)

    def kv_del(self, key):
        ok = self.backend.kv_del(key)
        if ok:
            self.mark_dirty()
        return ok

    def kv_list(self):
        return self.backend.kv_list()

    def hooks(self):
        out = []
        for event, fn, types, channel in self._handlers:
            out.append(("on", event, getattr(fn, "__name__", "?"), types))
        for g in self._gates:
            out.append(("gate", "rx", getattr(g[0], "__name__", "?"), g[4]))
        for tid, (fn, periodic) in self._timers.items():
            out.append(("timer", "every" if periodic else "after", getattr(fn, "__name__", "?"), tid))
        return out

    def errors(self):
        return list(self._errors)

    # -- commands / config CLI -------------------------------------------

    # -- firmware-style CLI (shared by CMD_RUN_CLI_COMMAND and the
    # repeater/room remote CLI in _server.py) --------------------------

    def _fw_radio_text(self):
        st = _radio.status()
        return "> %s,%s,%d,%d" % (
            _fw_ftoa(st["freq_khz"] / 1000.0),
            _fw_ftoa3(st["bw_hz"] / 1000.0),
            int(st["sf"]),
            int(st["cr"]),
        )

    def _fw_set_radio(self, text):
        parts = text.replace(",", " ").split()
        if len(parts) < 4:
            return "Error, invalid radio params"
        try:
            freq_khz = int(round(float(parts[0]) * 1000))
            bw_hz = int(round(float(parts[1]) * 1000))
            sf = int(parts[2])
            cr = int(parts[3])
        except Exception:
            return "Error, invalid radio params"
        if not _radio._valid_params(freq_khz, bw_hz, sf, cr, 150000):
            return "Error, invalid radio params"
        cfg = _radio.config()
        try:
            cfg.freq_khz.set(freq_khz)
            cfg.bw_hz.set(bw_hz)
            cfg.sf.set(sf)
            cfg.cr.set(cr)
        except (TypeError, ValueError):
            return "Error, invalid radio params"
        self.apply_radio_settings(_radio.status())
        return "OK"

    def _fw_clock_set(self, epoch):
        from . import clock as _clock

        epoch = int(epoch) & 0xFFFFFFFF
        _clock.set_unix(epoch)
        try:
            self.time_offset = int(self.time_offset) + epoch - int(self.now_seconds())
        except Exception:
            pass

    def _fw_get(self, key, allow_secrets=False):
        rt = self
        node = getattr(rt, "_node", None)
        if key == "name":
            return "> %s" % (node.name() if node is not None else rt.name)
        if key == "radio":
            return self._fw_radio_text()
        if key == "freq":
            return "> %s" % _fw_ftoa(_radio.status()["freq_khz"] / 1000.0)
        if key == "tx":
            return "> %d" % int(_radio.status()["tx_power"])
        if key == "af":
            return "> %s" % _fw_ftoa(getattr(rt, "airtime_factor", 1.0))
        if key == "dutycycle":
            af = float(getattr(rt, "airtime_factor", 1.0))
            return "> %.1f%%" % (100.0 / (af + 1.0))
        if key == "repeat":
            return "> %s" % ("on" if getattr(rt, "repeat_en", 0) else "off")
        if key == "lat":
            return "> %s" % _fw_ftoa(getattr(rt, "latitude", 0) / 1000000.0)
        if key == "lon":
            return "> %s" % _fw_ftoa(getattr(rt, "longitude", 0) / 1000000.0)
        if key == "public.key":
            return "> " + bytes(rt.pubkey).hex()
        if key == "prv.key":
            # Direct-client only (serial/BLE/TCP companion CLI with secrets
            # allowed), matching upstream: never over remote LoRa CLI.
            if not allow_secrets:
                return "??: prv.key"
            prv = rt.export_private_key()
            if not prv or len(prv) != 64:
                return "??: prv.key"
            return "> " + bytes(prv).hex()
        if key in ("pin", "ble_pin"):
            return "> %d" % int(getattr(rt, "ble_pin", 0) or 0)
        if key == "gps":
            val = rt.kv_get("custom.gps")
            return "> " + (bytes(val).decode("utf-8", "replace") if val else "0")
        if key == "gps_interval":
            val = rt.kv_get("custom.gps_interval")
            return "> " + (bytes(val).decode("utf-8", "replace") if val else "0")
        if key == "role":
            return "> repeater" if getattr(rt, "_server", None) is not None else "> companion"
        if key == "guest.password":
            return "> %s" % (getattr(rt, "guest_password", "") or "")
        if key == "ro.password":
            return "> %s" % (getattr(rt, "read_only_password", "") or "")
        if key == "owner.info":
            return "> " + (getattr(rt, "owner_info", "") or "").replace("\n", "|")
        if key == "allow.read.only":
            return "> %s" % ("on" if getattr(rt, "allow_read_only", 0) else "off")
        if key == "advert.interval":
            fn = getattr(node, "advert_interval", None) if node is not None else None
            secs = fn() if fn is not None else int(getattr(rt, "advert_interval_s", 0) or 0)
            return "> %d" % (secs // 60)
        if key == "flood.advert.interval":
            fn = getattr(node, "flood_advert_interval", None) if node is not None else None
            secs = fn() if fn is not None else int(getattr(rt, "flood_advert_interval_s", 0) or 0)
            return "> %d" % (secs // 3600)
        if key == "flood.max":
            return "> %d" % int(getattr(rt, "flood_max", 64))
        if key == "flood.max.unscoped":
            return "> %d" % int(getattr(rt, "flood_max_unscoped", 64))
        if key == "flood.max.advert":
            return "> %d" % int(getattr(rt, "flood_max_advert", 8))
        if key == "path.hash.mode":
            return "> %d" % int(getattr(rt, "path_hash_mode", 0))
        if key == "multi.acks":
            return "> %d" % int(getattr(rt, "multi_acks", 0))
        if key == "loop.detect":
            return "> " + ("off", "minimal", "moderate", "strict")[min(3, max(0, int(getattr(rt, "loop_detect", 1))))]
        if key == "advert.loc":
            pol = int(getattr(rt, "advert_loc_policy", 0))
            return "> " + ("none", "share", "prefs")[min(2, max(0, pol))]
        if key == "rxdelay":
            return "> %s" % _fw_ftoa(getattr(rt, "rx_delay_base", 0.0))
        if key == "txdelay":
            return "> %s" % _fw_ftoa(getattr(rt, "tx_delay_factor", 0.5))
        if key == "direct.txdelay":
            return "> %s" % _fw_ftoa(getattr(rt, "direct_tx_delay_factor", 0.2))
        if key == "int.thresh":
            return "> %d" % int(getattr(rt, "int_thresh", 0))
        if key == "agc.reset.interval":
            return "> %d" % int(getattr(rt, "agc_reset_interval", 0))
        if key == "cad":
            busy = int(_radio.status().get("cad_busy_count", 0) or 0)
            return "> %s; channel busy: %d" % ("on" if getattr(rt, "cad_enabled", 0) else "off", busy)
        if key.startswith("wifi."):
            return self._fw_get_wifi(key)
        # custom vars: get <name> falls back to custom.<name>
        val = rt.kv_get("custom." + key)
        if val is not None:
            return "> " + bytes(val).decode("utf-8", "replace")
        return "??: " + key

    def _fw_get_wifi(self, key):
        try:
            from . import net as _netmod
        except Exception:
            return "??: " + key
        cfg = getattr(_netmod, "_configured", None) or {}
        try:
            status = _netmod.wifi_status()
        except Exception:
            status = {"mode": "unavailable", "sta": {}, "ap": {}}
        sta = status.get("sta") or {}
        ap = status.get("ap") or {}
        if key == "wifi.ssid":
            return "> %s" % (cfg.get("sta_ssid") or "")
        if key == "wifi.pwd":
            return "> %s" % (cfg.get("sta_password") or "")
        if key == "wifi.enabled":
            on = bool(cfg.get("sta_ssid") or cfg.get("ap_ssid") or status.get("mode") not in (None, "off", "unavailable"))
            return "> %s" % ("on" if on else "off")
        if key == "wifi.ip":
            return "> %s" % (sta.get("ip") or ap.get("ip") or "")
        if key == "wifi.status":
            return "> %s %s" % (status.get("mode") or "off", sta.get("ip") or ap.get("ip") or "")
        return "??: " + key

    def _fw_set_wifi(self, key, value):
        try:
            from . import net as _net

            cfg = dict(getattr(_net, "_configured", None) or {})
        except Exception:
            return "Error, wifi not available"
        value = value.strip()
        if key == "wifi.clear":
            try:
                _net.stop_sta()
            except Exception:
                pass
            _net.configure()
            return "OK"
        if key == "wifi.ssid":
            cfg["sta_ssid"] = value or None
        elif key == "wifi.pwd":
            cfg["sta_password"] = value or None
        elif key == "wifi.enabled":
            if not _fw_parse_bool(value):
                try:
                    _net.stop_sta()
                except Exception:
                    pass
                cfg["sta_ssid"] = None
                cfg["ap_ssid"] = None
            elif not cfg.get("sta_ssid") and not cfg.get("ap_ssid"):
                return "Error, wifi not configured"
        else:
            return "??: " + key
        _net.configure(
            sta_ssid=cfg.get("sta_ssid"),
            sta_password=cfg.get("sta_password"),
            sta_hostname=cfg.get("sta_hostname"),
            ap_ssid=cfg.get("ap_ssid"),
            ap_password=cfg.get("ap_password"),
            ap_channel=cfg.get("ap_channel"),
            timeout_ms=cfg.get("timeout_ms", 15000),
        )
        if key == "wifi.enabled" and _fw_parse_bool(value):
            try:
                _spawn(_net.apply_configured())
            except Exception:
                pass
        return "OK"

    def _fw_set(self, key, value, allow_secrets=False):
        rt = self
        node = getattr(rt, "_node", None)
        value = value.strip()
        if key == "name":
            if not value or any(ch in value for ch in "[]\\:,?*"):
                return "Error, bad chars"
            try:
                if node is not None:
                    node.name(value[:31])
                else:
                    rt.set_name(value[:31])
            except Exception:
                return "Error, bad chars"
            rt.persist_settings()
            return "OK"
        if key == "radio":
            return self._fw_set_radio(value)
        if key == "freq":
            try:
                freq_khz = int(round(float(value) * 1000))
            except Exception:
                return "Error, invalid frequency"
            cfg = _radio.config()
            if not _radio._valid_params(
                freq_khz,
                int(cfg.bw_hz.get()),
                int(cfg.sf.get()),
                int(cfg.cr.get()),
                150000,
            ):
                return "Error, invalid frequency"
            try:
                cfg.freq_khz.set(freq_khz)
            except (TypeError, ValueError):
                return "Error, invalid frequency"
            rt.apply_radio_settings(_radio.status())
            return "OK"
        if key == "tx":
            try:
                power = int(value)
            except Exception:
                return "Error, invalid tx power"
            if not (-9 <= power <= 22):
                return "Error, invalid tx power"
            try:
                _radio.config().tx_power.set(power)
            except (TypeError, ValueError):
                return "Error, invalid tx power"
            rt.apply_radio_settings(_radio.status())
            return "OK"
        if key == "af":
            af = _fw_parse_float(value, -1.0)
            if af < 0 or af > 9:
                return "ERROR: af must be 0-9"
            rt.airtime_factor = af
            rt.tuning_af_ms = int(round(af * 1000))
            rt.persist_settings()
            rt._apply_kernel_limits()
            return "OK"
        if key == "dutycycle":
            dc = _fw_parse_float(value, 0.0)
            if dc < 1 or dc > 100:
                return "ERROR: dutycycle must be 1-100"
            af = (100.0 / dc) - 1.0
            rt.airtime_factor = af
            rt.tuning_af_ms = int(round(af * 1000))
            rt.persist_settings()
            rt._apply_kernel_limits()
            return "OK - %.1f%%" % (100.0 / (af + 1.0))
        if key == "repeat":
            on = _fw_parse_bool(value)
            rt.repeat_en = 1 if on else 0
            rt.set_forwarding(on)
            rt.persist_settings()
            return "OK - repeat is now %s" % ("ON" if on else "OFF")
        if key == "lat":
            try:
                lat = float(value)
            except Exception:
                return "Error, invalid latitude"
            if lat < -90 or lat > 90:
                return "Error, invalid latitude"
            if node is not None:
                node.set_position(lat, getattr(rt, "longitude", 0) / 1000000.0)
            else:
                rt.set_position_microdegrees(int(round(lat * 1000000)), int(getattr(rt, "longitude", 0) or 0))
            return "OK"
        if key == "lon":
            try:
                lon = float(value)
            except Exception:
                return "Error, invalid longitude"
            if lon < -180 or lon > 180:
                return "Error, invalid longitude"
            if node is not None:
                node.set_position(getattr(rt, "latitude", 0) / 1000000.0, lon)
            else:
                rt.set_position_microdegrees(int(getattr(rt, "latitude", 0) or 0), int(round(lon * 1000000)))
            return "OK"
        if key == "guest.password":
            pw = value[:15]
            guest = getattr(rt, "guest_password", "") or ""
            ro = getattr(rt, "read_only_password", "") or ""
            admin_ok = bool(node is not None and hasattr(node, "check_admin_password") and node.check_admin_password(pw))
            if pw and (admin_ok or (ro and pw == ro)):
                return "Error, must differ from admin and ro passwords"
            rt.guest_password = pw
            rt.persist_settings()
            return "OK"
        if key == "ro.password":
            pw = value[:15]
            guest = getattr(rt, "guest_password", "") or ""
            ro = getattr(rt, "read_only_password", "") or ""
            admin_ok = bool(node is not None and hasattr(node, "check_admin_password") and node.check_admin_password(pw))
            if pw and (admin_ok or (guest and pw == guest)):
                return "Error, must differ from admin and guest passwords"
            rt.read_only_password = pw
            rt.persist_settings()
            return "OK"
        if key == "owner.info":
            text = value.replace("|", "\n")[:120]
            rt.owner_info = text
            rt.persist_settings()
            return "OK"
        if key == "allow.read.only":
            rt.allow_read_only = 1 if _fw_parse_bool(value) else 0
            rt.persist_settings()
            return "OK"
        if key == "advert.interval":
            mins = _fw_parse_int(value, -1)
            if mins < 0 or (mins > 0 and (mins < 60 or mins > 240)):
                return "Error: interval range is 60-240 minutes"
            fn = getattr(node, "advert_interval", None) if node is not None else None
            if fn is not None:
                fn(mins * 60)
            else:
                rt.advert_interval_s = mins * 60
                rt.persist_settings()
            return "OK"
        if key == "flood.advert.interval":
            hours = _fw_parse_int(value, -1)
            if hours < 0 or (hours > 0 and (hours < 3 or hours > 168)):
                return "Error: interval range is 3-168 hours"
            fn = getattr(node, "flood_advert_interval", None) if node is not None else None
            if fn is not None:
                fn(hours * 3600)
            else:
                rt.flood_advert_interval_s = hours * 3600
                rt.persist_settings()
            return "OK"
        if key in ("flood.max", "flood.max.unscoped", "flood.max.advert"):
            m = _fw_parse_int(value, 255)
            if m < 0 or m > 64:
                return "Error, max 64"
            setattr(rt, key.replace(".", "_"), m)
            rt.persist_settings()
            rt._apply_kernel_limits()
            return "OK"
        if key == "path.hash.mode":
            mode = _fw_parse_int(value, 9)
            if mode not in (0, 1, 2):
                return "Error, must be 0,1, or 2"
            fn = getattr(node, "path_hash_mode", None) if node is not None else None
            if fn is not None:
                fn(mode)
            else:
                rt.path_hash_mode = mode
                rt.persist_settings()
            return "OK"
        if key == "multi.acks":
            v = _fw_parse_int(value, 0)
            if v not in (0, 1):
                return "Error, must be 0 or 1"
            fn = getattr(node, "multi_acks", None) if node is not None else None
            if fn is not None:
                fn(bool(v))
            else:
                rt.multi_acks = v
                rt.persist_settings()
            return "OK"
        if key == "loop.detect":
            names = {"off": 0, "minimal": 1, "moderate": 2, "strict": 3}
            if value.lower() not in names:
                return "Error, must be: off, minimal, moderate, or strict"
            rt.loop_detect = names[value.lower()]
            rt.persist_settings()
            rt._apply_kernel_limits()
            return "OK"
        if key == "advert.loc":
            names = {"none": 0, "share": 1, "prefs": 2}
            if value.lower() not in names:
                return "Error, invalid policy"
            rt.advert_loc_policy = names[value.lower()]
            rt.persist_settings()
            return "OK"
        if key == "rxdelay":
            val = _fw_parse_float(value, -1.0)
            if val < 0 or val > 20:
                return "Error, must be 0-20"
            rt.rx_delay_base = val
            rt.tuning_rx_ms = int(round(val * 1000))
            rt.persist_settings()
            return "OK"
        if key == "txdelay":
            val = _fw_parse_float(value, -1.0)
            if val < 0 or val > 2:
                return "Error, must be 0-2"
            rt.tx_delay_factor = val
            rt.persist_settings()
            return "OK"
        if key == "direct.txdelay":
            val = _fw_parse_float(value, -1.0)
            if val < 0 or val > 2:
                return "Error, must be 0-2"
            rt.direct_tx_delay_factor = val
            rt.persist_settings()
            return "OK"
        if key == "int.thresh":
            rt.int_thresh = max(0, min(255, _fw_parse_int(value, 0)))
            rt.persist_settings()
            return "OK"
        if key == "agc.reset.interval":
            secs = max(0, min(1020, _fw_parse_int(value, 0)))
            secs -= secs % 4
            rt.agc_reset_interval = secs
            rt.persist_settings()
            return "OK - interval rounded to %d" % secs
        if key == "cad":
            rt.cad_enabled = 1 if _fw_parse_bool(value) else 0
            rt.persist_settings()
            rt._apply_kernel_limits()
            return "OK"
        if key == "prv.key":
            if not allow_secrets:
                return "Error, private key export disabled"
            try:
                raw = bytes.fromhex(value.strip())
            except Exception:
                return "Error, invalid private key"
            if len(raw) != 64 or not rt.import_private_key(raw):
                return "Error, invalid private key"
            rt.persist_settings()
            return "OK"
        if key in ("pin", "ble_pin"):
            pin = _fw_parse_int(value, -1)
            if pin != 0 and not (100000 <= pin <= 999999):
                return "Error, pin must be 0 or 6 digits"
            if node is not None and hasattr(node, "set_ble_pin"):
                node.set_ble_pin(pin)
            else:
                rt.ble_pin = pin
            rt.persist_settings()
            return "OK"
        if key == "gps":
            rt.kv_set("custom.gps", b"1" if _fw_parse_bool(value) else b"0")
            rt.persist_settings()
            return "OK"
        if key == "gps_interval":
            secs = _fw_parse_int(value, -1)
            if secs < 0 or secs > 86400:
                return "Error, gps_interval must be 0-86400"
            rt.kv_set("custom.gps_interval", str(secs).encode())
            rt.persist_settings()
            return "OK"
        if key.startswith("wifi."):
            return self._fw_set_wifi(key, value)
        # custom vars
        if len(key) >= 1:
            rt.kv_set("custom." + key, value.encode())
            rt.persist_settings()
            return "OK"
        return "unknown config: " + key

    def _firmware_cli(self, line, allow_secrets=False):
        """Firmware-style CLI commands, as on stock companion/repeater
        firmware serial consoles. Returns None if not a firmware command."""
        if line == "ver":
            return "mcmpy %s" % VERSION
        if line == "board":
            return _radio.board or "mcmpy"
        if line == "role":
            return "repeater" if getattr(self, "_server", None) is not None else "companion"
        if line == "reboot":
            self.reboot()
            return ""
        if line in ("poweroff", "shutdown"):
            self.reboot()
            return ""
        if line == "clear stats":
            node = getattr(self, "_node", None)
            if node is not None and hasattr(node, "reset_stats"):
                node.reset_stats()
            else:
                self.reset_stats()
            return "(OK - stats reset)"
        if line == "clock" or line.startswith("clock "):
            from . import clock as _clock

            return "%s - %s UTC" % (_clock.hms()[:5], _clock.dmy())
        if line.startswith("time "):
            from . import clock as _clock

            secs = _fw_parse_int(line[5:], 0)
            if secs > int(_clock.now_seconds()):
                self._fw_clock_set(secs)
                return "OK - clock set: %s - %s UTC" % (
                    _clock.hms()[:5],
                    _clock.dmy(),
                )
            return "(ERR: clock cannot go backwards)"
        if line == "advert.zerohop":
            self.after(1.5, lambda: self.send_advert(flood=False))
            return "OK - zerohop advert sent"
        if line.startswith("stats-core"):
            return '{"battery_mv":%d,"uptime_secs":%d,"errors":%d,"queue_len":%d}' % (
                int(getattr(self, "battery_mv", 0) or 0),
                (self.now_ms // 1000) & 0xFFFFFFFF,
                min(len(self.errors()), 0xFFFF),
                0,
            )
        if line.startswith("stats-radio"):
            st = self.stats()
            return '{"noise_floor":%d,"last_rssi":%d,"last_snr":%.2f,"tx_air_secs":%d,"rx_air_secs":0}' % (
                int(_radio.status().get("noise_floor_dbm", 0) or 0),
                int(getattr(self.messaging, "last_rssi", 0) or 0),
                float(getattr(self.messaging, "last_snr", 0.0) or 0.0),
                (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF,
            )
        if line.startswith("stats-packets"):
            st = self.stats()
            return '{"recv":%d,"sent":%d,"flood_tx":%d,"direct_tx":0,"flood_rx":%d,"direct_rx":%d,"recv_errors":0}' % (
                st["rx_total"],
                st["tx_total"],
                st["tx_total"],
                st["rx_valid"],
                st["rx_direct_forwarded"],
            )
        if line.startswith("get "):
            return self._fw_get(line[4:].strip(), allow_secrets=allow_secrets)
        if line.startswith("set "):
            rest = line[4:].strip()
            if not rest:
                return "Error, missing value"
            parts = rest.split(None, 1)
            return self._fw_set(parts[0], parts[1] if len(parts) > 1 else "", allow_secrets=allow_secrets)
        if line.startswith("password "):
            pw = line[9:].strip()[:15]
            if not pw:
                return "Error, empty password"
            rt = self
            guest = getattr(rt, "guest_password", "") or ""
            ro = getattr(rt, "read_only_password", "") or ""
            if (guest and pw == guest) or (ro and pw == ro):
                return "Error, must differ from guest and ro passwords"
            node = getattr(rt, "_node", None)
            if node is not None and hasattr(node, "admin_password"):
                node.admin_password(pw)
            return "password now: " + pw
        return None

    def run_command(self, line, admin=False, role=None, allow_secrets=False):
        line = (line or "").strip()
        if not line:
            return ""
        parts = line.split(None, 1)
        name = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        caller_roles = set()
        if role is not None:
            if isinstance(role, (tuple, list, set)):
                caller_roles.update(role)
            else:
                caller_roles.add(role)
        if admin:
            caller_roles.add("admin")

        if name == "help":
            cmds = ["help", "apps", "get", "set", "stats", "contacts", "channels", "hooks", "errors", "identity", "inbox", "advert"]
            cmds.extend(sorted(self._commands))
            return "commands: " + " ".join(cmds)
        if name in ("apps", "config"):
            if not self._configs:
                return "(no apps with config)"
            out = []
            for app in sorted(self._configs):
                cfg = self._configs[app]
                for key, meta in cfg.schema().items():
                    bound = cfg._fields[key]
                    val = bound.definition.format(bound.get())
                    out.append("%s.%s = %s (%s) %s" % (app, key, val, meta["kind"], meta["help"]))
            return "\n".join(out)
        if name == "get":
            app, _, key = rest.partition(".")
            if key and app in self._configs:
                cfg = self._configs[app]
                if key not in cfg._fields:
                    return "error: unknown config key %s" % key
                try:
                    return str(cfg._fields[key].get())
                except Exception as exc:
                    return "error: %r" % (exc,)
            # Fall through to firmware-style get below.
        if name == "set":
            target, _, value = rest.partition(" ")
            app, _, key = target.partition(".")
            if key and app in self._configs:
                cfg = self._configs[app]
                if key not in cfg._fields:
                    return "error: unknown config key %s" % key
                try:
                    v = cfg._fields[key]._set_from_cli(value.strip())
                    return "ok %s.%s = %s" % (app, key, v)
                except Exception as exc:
                    return "error: %r" % (exc,)
            # Fall through to firmware-style set below.
        if name == "stats":
            st = self.stats()
            return "\n".join("%s=%d" % (k, st[k]) for k in STAT_NAMES)
        if name == "contacts":
            return "\n".join("%s %s" % (c.name, c.pubkey[:4].hex()) for c in self.contacts())
        if name == "channels":
            return "\n".join("%s 0x%02x" % (c.name, c.hash) for c in self.channels())
        if name == "hooks":
            return "\n".join("%s %s %s %s" % h for h in self.hooks())
        if name == "errors":
            return "\n".join("%s: %s" % e for e in self._errors) or "(no errors)"
        if name == "identity":
            return "name=%s pubkey=%s sign=%s" % (
                self.name,
                bytes(self.pubkey).hex() if hasattr(self.pubkey, "hex") else "",
                "yes" if self.backend.can_sign() else "no",
            )
        if name == "inbox":
            return "pending=%d received=%d adverts=%d" % (
                self.pending_messages(),
                self.messaging.decrypted_messages,
                self.messaging.received_adverts,
            )
        if name == "advert":
            try:
                res = self.send_advert(flood=(rest.strip() != "zero"))
            except Exception as exc:
                return "error: %r" % (exc,)
            return "sent advert (%d bytes)" % len(res.payload) if res.success else "error: send failed"
        if name in self._commands:
            fn, required = self._commands[name]
            if required and "owner" not in caller_roles:
                if not (caller_roles & required):
                    if "admin" in required and "admin" not in caller_roles:
                        return "error: admin required"
                    return "error: role required: %s" % ",".join(sorted(required))
            try:
                with self:
                    res = fn(rest)
            except Exception as exc:
                self._log_error("command", exc)
                return "error: %r" % (exc,)
            return "" if res is None else str(res)
        fw = self._firmware_cli(line, allow_secrets=allow_secrets)
        if fw is not None:
            return fw
        return "error: unknown command %r" % (name,)


# -- active runtime context -------------------------------------------------

_active_runtime = None


def get_runtime():
    global _active_runtime
    if _active_var is not None:
        rt = _active_var.get()
        if rt is not None:
            return rt
    if _active_runtime is None:
        _active_runtime = Runtime()
    return _active_runtime


def set_runtime(rt):
    global _active_runtime
    old = _active_runtime
    _active_runtime = rt
    if _active_var is not None:
        _active_var.set(rt)
    return old


class use:
    """Context manager: register decorators/config on a specific Runtime."""

    def __init__(self, runtime):
        self.runtime = runtime
        self._old = None
        self._token = None

    def __enter__(self):
        self.runtime.__enter__()
        return self.runtime

    def __exit__(self, exc_type, exc, tb):
        return self.runtime.__exit__(exc_type, exc, tb)
