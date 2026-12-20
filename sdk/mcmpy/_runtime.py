"""App runtime: decorators, gates, timers, config/commands, event dispatch."""

import hashlib
import os
import struct
import sys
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
from ._constants import (
    ACTION_DROP,
    ACTION_FORWARD,
    ACTION_PASS,
    DROP,
    FORWARD,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
    FLOOD,
    PASS,
    POLICY_BATTERY_GATE,
    POLICY_DROP_CHANNEL,
    POLICY_DROP_PREFIX,
    POLICY_DROP_TYPE,
    POLICY_QUIET_HOURS,
    POLICY_RATE_LIMIT,
    RAW_CUSTOM,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
    STAT_NAMES,
)
from ._model import Channel, Contact, Packet
from .messaging import Messenger, TXT_TYPE_PLAIN, _channel_secret32
from . import storage as _storage

_NOARG = object()

# Payload types consumed by the built-in message layer: REQ, RESPONSE, TXT,
# ACK, ADVERT, GRP_TXT, GRP_DATA, ANON_REQ, PATH, TRACE, MULTIPART, CONTROL.
_MESSAGING_RX_MASK = 0x0FFF
_ALL_RX_MASK = 0xFFFF


def _now_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _elapsed_ms(start, end):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(end, start)
    return end - start


async def _sleep_ms(ms):
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


async def _yield():
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(0)
    else:
        await asyncio.sleep(0)


def _spawn(coro):
    if asyncio is None:
        return None
    try:
        return asyncio.create_task(coro)
    except AttributeError:
        try:
            return asyncio.ensure_future(coro)
        except Exception:
            return None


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
        self.preamble = 32 if int(sf) <= 8 else 16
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
        self.cad_enabled = 0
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

    @staticmethod
    def _types(types):
        if types is None:
            return None
        if isinstance(types, int):
            return (types,)
        return tuple(types)

    def on(self, event, fn=None, types=None, channel=None):
        if fn is None:
            return lambda f: self.on(event, f, types, channel)
        if event not in (
            "rx", "tx", "boot", "shutdown", "message", "advert", "ack", "path",
            "request", "response", "control", "trace",
        ):
            raise ValueError("unknown event %r" % (event,))
        entry = (event, fn, self._types(types), channel)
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
        entry = [fn, self._types(types), channel, budget_ms, True, 0]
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
        self._errors.append((where, repr(exc)))
        if len(self._errors) > 16:
            self._errors.pop(0)
        try:
            sys.print_exception(exc)
        except Exception:
            try:
                print("mcmpy error in %s: %r" % (where, exc))
            except Exception:
                pass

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
            if etype == EVENT_TX and self._tx_hook is not None:
                self._on_tx(pkt.raw, pkt.detail)
            if self._listeners:
                for listener in list(self._listeners):
                    try:
                        listener(kind, pkt)
                    except Exception as exc:
                        self._log_error("listener", exc)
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
            try:
                asyncio.run(self._main_forever(step_ms))
            except AttributeError:
                loop = asyncio.get_event_loop()
                loop.run_until_complete(self._main_forever(step_ms))

    def run_background(self, step_ms=5):
        """Run the runtime loop in a _thread background thread.

        Raises ImportError when the port has no _thread module; callers can
        fall back to a foreground run() / maintenance REPL.
        """
        import _thread

        rt = self
        self._running = True

        def _worker():
            try:
                rt.run(step_ms)
            except Exception as exc:
                rt._log_error("background", exc)
            finally:
                rt._running = False

        try:
            handle = _thread.start_new_thread(_worker, ())
        except Exception:
            self._running = False
            raise
        return handle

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
            # A snapshot restores identity, name and radio parameters in C.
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
        ) = t
        if out_path_len == 0xFF:
            out_path = b""
        else:
            hash_size = (out_path_len >> 6) + 1
            count = out_path_len & 0x3F
            out_path = bytes(raw_path[: hash_size * count])
        return Contact(
            pubkey, name, ctype, flags, last_seen, out_path, out_path_len, lat, lon, last_advert,
            sync_since,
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
                )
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
        self.pubkey = bytes(self.backend.get_pubkey())
        self.mark_dirty()
        if self._identity_changed is not None:
            try:
                self._identity_changed()
            except Exception:
                pass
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
        self.pubkey = bytes(self.backend.get_pubkey())
        self.mark_dirty()
        if self._identity_changed is not None:
            try:
                self._identity_changed()
            except Exception:
                pass
        return True

    def export_private_key(self):
        return self.backend.export_private_key()

    def sync_radio_module(self):
        try:
            from . import radio as _radio_mod

            _radio_mod.settings(
                freq_khz=int(self.freq_khz),
                bw_hz=int(self.bw_hz),
                sf=int(self.sf),
                cr=int(self.cr),
                tx_power=int(self.tx_power),
                preamble="auto" if getattr(self, "preamble_auto", True) else int(self.preamble),
            )
        except Exception:
            return
        # Radio settings are device-global: keep every node's persisted config
        # in sync so whichever node boots first restores the same parameters.
        try:
            from ._device import get_device

            dev = get_device()
            for node in list(getattr(dev, "nodes", []) or []):
                try:
                    node._sync_config(save=True, include_state=True)
                except Exception:
                    pass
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
        if not (100000 <= freq_khz <= 2500000 and 7000 <= bw_hz <= 500000 and 5 <= sf <= 12 and 5 <= cr <= 8):
            return False
        if not self.backend.set_radio_params(freq_khz, bw_hz, sf, cr):
            return False
        self.freq_khz = freq_khz
        self.bw_hz = bw_hz
        self.sf = sf
        self.cr = cr
        if self.preamble_auto:
            self.preamble = 32 if sf <= 8 else 16
        if not self.backend.set_preamble(self.preamble):
            return False
        self.mark_dirty()
        return True

    def set_preamble(self, preamble_len):
        auto = False
        if isinstance(preamble_len, str) and preamble_len == "auto":
            auto = True
            preamble_len = 32 if self.sf <= 8 else 16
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

    def run_command(self, line, admin=False, role=None):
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
            if not key or app not in self._configs:
                return "error: usage: get <app>.<key>"
            cfg = self._configs[app]
            if key not in cfg._fields:
                return "error: unknown config key %s" % key
            try:
                return str(cfg._fields[key].get())
            except Exception as exc:
                return "error: %r" % (exc,)
        if name == "set":
            target, _, value = rest.partition(" ")
            app, _, key = target.partition(".")
            if not key or app not in self._configs:
                return "error: usage: set <app>.<key> <value>"
            cfg = self._configs[app]
            if key not in cfg._fields:
                return "error: unknown config key %s" % key
            try:
                v = cfg._fields[key]._set_from_cli(value.strip())
                return "ok %s.%s = %s" % (app, key, v)
            except Exception as exc:
                return "error: %r" % (exc,)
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
