"""App runtime: decorators, gates, timers, config/commands, event dispatch."""

import hashlib
import os
import struct
import time

from ._backend import make_backend
from . import clock as _clock
from . import radio as _radio
from ._constants import (
    ACTION_DROP,
    ACTION_PASS,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
    DIAG_NAMES,
    PAYLOAD_ACK,
    PAYLOAD_RAW_CUSTOM,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_FLOOD,
    RX_FLAG_DROPPED_GATE,
    RX_FLAG_DUPLICATE,
    RX_FLAG_FORWARDED,
    RX_FLAG_TRANSIT,
    STAT_NAMES,
    VERSION,
)
from ._model import OUT_PATH_UNKNOWN, Channel, Contact, Packet, decode_path_len, encode_path_len
from .messaging import Messenger, TXT_TYPE_PLAIN, _channel_secret32
from ._telemetry import TelemetryService
from . import filtering as _flt
from . import events as _events
from . import storage as _storage

from .util import _is_coroutine_like
from .util import _record_error
from .util import random_seed_32
from .util import _yield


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


class Runtime(_events._HandlerDispatch):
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
        self.suppress_requests = False
        self.suppress_contact_writes = False
        self.autoadd_config = 0
        self.autoadd_max_hops = 0
        self.manual_add_contacts = 0
        self.telemetry_modes = 0
        self.advert_loc_policy = 1
        self.multi_acks = 0
        self.ble_pin = 0
        self.tuning_rx_ms = 0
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
        self.cad_enabled = 1
        self.discovery_mod_timestamp = 0
        self.flood_scope_key = b"\x00" * 16
        self.send_unscoped = False
        self.default_scope_name = ""
        self.default_scope_key = b"\x00" * 16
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
            self._seed = random_seed_32()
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
        self._subscriptions = []
        self._lifecycle = []  # (event, fn)
        self._stage_policies = {}  # stage -> [revision, StagePolicy]
        self._stage_revision = 0
        self._pending_observations = {}
        self._pending_decisions = {}
        self._outcome_listeners = []
        self._filter_records = []
        self._state_fns = {}
        self._providers = []
        self._responders = []
        self._regions = {}  # region name -> 16-byte key (used for Packet.region)
        self._channel_psk_cache = None
        self._filter_channels = None
        self._on_dirty = None
        self._name_changed = None
        self._forwarding_enabled = True
        self._timer_specs = []  # (fn, seconds, periodic)
        self._timers = {}  # backend timer id -> (fn, periodic)
        self._internal_timers = {}  # internal timer id -> (fn, periodic)
        self._commands = {}  # name -> CommandSubscription
        self._configs = {}  # app name -> Config
        self._channel_cache = {}
        self._init_dispatch(False)
        self._errors = []
        self._tx_hook = None
        self._companion_session = None
        self._listeners = []
        self.messaging = Messenger(self)
        self.telemetry = TelemetryService(self)

    # -- registration -----------------------------------------------------

    def listen(self, event, handler=None, when=None):
        """Register a listener for a typed event.

        Explicit and decorator forms return the same :class:`Subscription`
        handle. Listeners observe; they never decide forwarding or admission.
        """
        desc = _flt.event_descriptor(event)
        if desc.scope != "node":
            raise ValueError("node listener requires a node event: %r" % (event,))
        _events.validate_condition(event, when)
        if handler is None:
            return lambda fn: self.listen(event, fn, when=when)
        sub = _events.Subscription(self, event, handler, when)
        self._subscriptions.append(sub)
        if event in (_flt.Events.RX, _flt.Events.TX):
            self._sync_event_mask()
        return sub

    def _remove_subscription(self, sub):
        if not _events.remove_subscription(self._subscriptions, sub):
            return False
        if sub.event in (_flt.Events.RX, _flt.Events.TX):
            self._sync_event_mask()
        return True

    def subscriptions(self, event=None):
        return _events.active_subscriptions(self._subscriptions, event)

    def lifecycle(self, event, fn=None):
        """Register a node lifecycle callback (boot or shutdown)."""
        if fn is None:
            return _events.register_lifecycle(self._lifecycle, event)
        _events.register_lifecycle(self._lifecycle, event, fn)
        if event == "boot" and self.started:
            self._invoke(fn)
        return fn

    def add_provider(self, event, fields, fn=None, name=None):
        """Register a read-only fact provider for one event or stage."""
        return _events.add_provider(
            self._providers, event, fields, fn=fn, name=name
        )

    def every(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.every(seconds, f)
        spec = (fn, seconds, True)
        self._timer_specs.append(spec)
        if self.started:
            self._register_timer(spec)
        return fn

    def after(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.after(seconds, f)
        spec = (fn, seconds, False)
        self._timer_specs.append(spec)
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

    def command(self, name, fn=None, admin=False, role=None, roles=None, when=None):
        if fn is None:
            return lambda f: self.command(
                name, f, admin=admin, role=role, roles=roles, when=when
            )
        required = None
        if roles is not None:
            required = set(roles) if not isinstance(roles, str) else {roles}
        elif role is not None:
            required = {role}
        elif admin:
            required = {"admin"}
        previous = self._commands.get(name)
        if previous is not None:
            previous.active = False
        sub = _events.CommandSubscription(self, name, fn, when=when, required=required)
        self._commands[name] = sub
        return sub

    def _remove_command(self, name, sub=None):
        current = self._commands.get(name)
        if current is None or (sub is not None and current is not sub):
            return False
        current.active = False
        del self._commands[name]
        return True

    def register_config(self, config):
        name = getattr(config, "config_name", None) or getattr(config, "app", "")
        self._configs[name] = config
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
        elif self._outcome_listeners:
            rx_mask = _ALL_RX_MASK
        for _stage, entry in self._stage_policies.items():
            if getattr(entry[1], "adaptive", None):
                rx_mask = _ALL_RX_MASK
        for sub in self._subscriptions:
            if not sub.active:
                continue
            if sub.event == _flt.Events.RX:
                rx_mask = _ALL_RX_MASK
            elif sub.event == _flt.Events.TX:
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

    def _register_internal_timer(self, fn, seconds, periodic=True):
        ms = int(seconds * 1000)
        if ms <= 0:
            ms = 1
        tid = self.backend.timer_add(self.now_ms, ms, ms if periodic else 0)
        if tid:
            self._internal_timers[tid] = (fn, periodic)
        return tid

    def _cancel_internal_timer(self, tid):
        entry = self._internal_timers.pop(tid, None)
        if entry is None:
            return False
        try:
            self.backend.timer_cancel(tid)
        except Exception:
            pass
        return True

    def _sync_gate_callback(self):
        if _flt.Stages.ADMIT in self._stage_policies:
            self.backend.set_gate_callback(self._admit_dispatch)
        else:
            self.backend.set_gate_callback(None)
        setter = getattr(self.backend, "set_forward_gate_callback", None)
        if setter is not None:
            if _flt.Stages.RELAY in self._stage_policies:
                setter(self._relay_dispatch)
            else:
                setter(None)

    def start(self, now_ms=None):
        if self.started:
            return self
        if now_ms is not None:
            self.now_ms = now_ms
        self._sync_gate_callback()
        for spec in self._timer_specs:
            self._register_timer(spec)
        self.started = True
        self.telemetry._on_start()
        self._sync_event_mask()
        for event, fn in list(self._lifecycle):
            if event == "boot":
                self._invoke(fn)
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

    def add_outcome_listener(self, fn):
        if fn not in self._outcome_listeners:
            self._outcome_listeners.append(fn)
            self._sync_event_mask()
        return fn

    def remove_outcome_listener(self, fn):
        try:
            self._outcome_listeners.remove(fn)
        except ValueError:
            pass
        else:
            self._sync_event_mask()

    def set_filter_channels(self, channels):
        """Configure channel keys used only for relay-stage decryption."""
        if channels is None:
            self._filter_channels = None
            return
        entries = []
        for item in channels:
            if isinstance(item, dict):
                name = item.get("name")
                psk = item.get("key", item.get("psk"))
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                name, psk = item
            else:
                raise TypeError("filter channel must be (name, psk)")
            if not isinstance(name, str) or not name:
                raise ValueError("filter channel name is required")
            if isinstance(psk, str):
                psk = bytes.fromhex(psk)
            psk = bytes(psk or b"")
            if not psk or len(psk) > 32:
                raise ValueError("filter channel key must be 1 to 32 bytes")
            entries.append(
                (
                    name,
                    _channel_secret32(psk),
                    hashlib.sha256(psk).digest()[0],
                )
            )
        self._filter_channels = entries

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

    def _log_error(self, where, exc):
        _record_error(self._errors, where, exc)

    def _add_node_facts(self, facts):
        self.refresh_battery()
        try:
            facts.set(_flt.Field.NODE_BATTERY_MV, int(self.battery_mv))
        except Exception:
            pass
        try:
            uptime = int(_clock.uptime_seconds())
        except Exception:
            uptime = int(self.now_ms // 1000)
        try:
            facts.set(_flt.Field.NODE_UPTIME_S, uptime)
        except Exception:
            pass
        try:
            now_s = int(self.now_seconds())
            facts.set(_flt.Field.NODE_NOW_S, now_s)
            facts.set(_flt.Field.NODE_NOW_MIN, (now_s % 86400) // 60)
        except Exception:
            pass
        return facts

    def _facts_for(self, event, source):
        if event in (_flt.Events.DEVICE_RX, _flt.Events.DEVICE_TX,
                     _flt.Events.RX, _flt.Events.TX):
            return _flt.Facts.from_packet(source)
        if event == _flt.Events.MESSAGE:
            return self._add_node_facts(_flt.Facts.from_message(source))
        if event in (_flt.Events.ADVERT, _flt.Events.DEVICE_ADVERT):
            return _flt.Facts.from_advert(source)
        if event == _flt.Events.REQUEST:
            return self._add_node_facts(_flt.Facts.from_request(source))
        if event == _flt.Events.RESPONSE:
            return self._add_node_facts(_flt.Facts.from_response(source))
        if event == _flt.Events.ACK:
            return self._add_node_facts(_flt.Facts.from_ack(source))
        if event == _flt.Events.PATH:
            return self._add_node_facts(_flt.Facts.from_path(source))
        if event == _flt.Events.CONTROL:
            return self._add_node_facts(_flt.Facts.from_control(source))
        if event == _flt.Events.TRACE:
            return self._add_node_facts(_flt.Facts.from_trace(source))
        if event == _flt.Events.COMMAND:
            return _flt.Facts.from_command(source.name, source.args, source.role)
        return _flt.Facts()

    def _context_fields(self, event):
        fields = _events.listener_fields(self._subscriptions, event)
        policy = self._stage_policies.get(event)
        if policy is not None:
            try:
                fields.update(policy[1].condition_fields())
            except Exception:
                pass
        return fields

    def _apply_providers(self, event, source, facts):
        return _events.dispatch_providers(
            self._providers,
            event,
            source,
            facts,
            lambda: self._context_fields(event),
            self._log_error,
        )

    def _apply_context_effect(self, ctx):
        if ctx.event != _flt.Events.MESSAGE or not ctx.replies:
            return
        for text, sender_name in ctx.replies:
            try:
                ctx.source.reply(text, sender_name=sender_name)
            except Exception as exc:
                self._log_error("reply", exc)

    def _dispatch_listeners(self, event, source, facts=None):
        """Dispatch an event to matching node listeners; return claim state."""
        if facts is None:
            facts = self._facts_for(event, source)
        facts = self._apply_providers(event, source, facts)
        return _events.dispatch_subscriptions(
            self._subscriptions,
            event,
            source,
            facts,
            node=getattr(self, "_node", None),
            device=getattr(getattr(self, "_node", None), "_device", None),
            on_error=self._log_error,
            schedule=self._schedule_coro,
            on_delivery=self._apply_context_effect,
        )

    def _emit_app_event(self, event, obj):
        if event == "message":
            try:
                self._run_responders(obj)
            except Exception as exc:
                self._log_error("responder", exc)
        mapping = {
            "message": _flt.Events.MESSAGE,
            "advert": _flt.Events.ADVERT,
            "request": _flt.Events.REQUEST,
            "response": _flt.Events.RESPONSE,
            "ack": _flt.Events.ACK,
            "path": _flt.Events.PATH,
            "control": _flt.Events.CONTROL,
            "trace": _flt.Events.TRACE,
        }
        ev = mapping.get(event)
        if ev is None:
            return False
        return self._dispatch_listeners(ev, obj)

    def _resolve_pending_observations(self, pkt, flags):
        key = (pkt.packet_hash, pkt.timestamp_ms)
        entries = self._pending_observations.pop(key, None)
        if not entries:
            return
        forwarded = bool(flags & 0x09)  # FORWARDED or DIRECT_FORWARDED
        dropped = bool(flags & 0x02)
        now = pkt.timestamp_ms
        for stage, policy, decision in entries:
            outcome = (not dropped) if stage == _flt.Stages.ADMIT else forwarded
            try:
                policy.commit(decision, outcome, now_ms=now)
            except Exception as exc:
                self._log_error("filter_commit", exc)

    def _stash_pending_decision(self, pkt, decision):
        key = (pkt.packet_hash, pkt.timestamp_ms)
        items = self._pending_decisions.get(key)
        if items is None:
            if len(self._pending_decisions) >= 256:
                try:
                    first = next(iter(self._pending_decisions))
                    del self._pending_decisions[first]
                except Exception:
                    pass
            items = []
            self._pending_decisions[key] = items
        items.append(decision)

    def _take_pending_decisions(self, pkt):
        if not self._pending_decisions:
            return []
        return self._pending_decisions.pop(
            (pkt.packet_hash, pkt.timestamp_ms), []
        )

    @staticmethod
    def _outcome_name(flags, decisions):
        for decision in decisions:
            if decision.verdict == _flt.Verdict.DROP and decision.enforce:
                return "blocked"
        if flags & RX_FLAG_DROPPED_GATE:
            return "blocked"
        if flags & RX_FLAG_DUPLICATE:
            return "duplicate"
        if flags & RX_FLAG_FORWARDED:
            return "forwarded"
        if flags & RX_FLAG_TRANSIT:
            return "transit"
        return "local"

    def _emit_packet_outcome(self, pkt, flags, decisions):
        view = pkt
        if not (flags & RX_FLAG_DROPPED_GATE):
            try:
                view = self._packet_view(
                    pkt.raw, pkt.snr_q4, pkt.rssi, pkt.timestamp_ms,
                    decrypt=True, flags=pkt.flags, detail=pkt.detail,
                    for_filter=True,
                )
            except Exception:
                view = pkt
        decision_dicts = []
        for decision in decisions:
            try:
                decision_dicts.append(decision.to_dict())
            except Exception:
                pass
        record = {
            "node": self.name,
            "node_pubkey": bytes(self.pubkey).hex().upper(),
            "direction": "rx",
            "timestamp_ms": pkt.timestamp_ms,
            "time": _clock.iso(),
            "payload_type": pkt.payload_type,
            "payload_type_name": pkt.payload_type_name,
            "route": pkt.route,
            "route_name": "flood" if pkt.is_flood else "direct",
            "hops": pkt.hops,
            "path_hash_size": pkt.path_hash_size,
            "length": len(pkt.raw),
            "payload_len": pkt.payload_len,
            "snr": pkt.snr,
            "rssi": int(pkt.rssi),
            "flags": int(flags),
            "packet_hash": bytes(pkt.packet_hash).hex().upper(),
            "channel": view.channel,
            "sender": view.sender,
            "text": view.text,
            "region": view.region,
            "outcome": self._outcome_name(flags, decisions),
            "decisions": decision_dicts,
        }
        for listener in list(self._outcome_listeners):
            try:
                listener(record)
            except Exception as exc:
                self._log_error("outcome_listener", exc)

    def _dispatch_event(self, ev):
        etype, flags, route, payload_type, snr_q4, rssi, ts, detail, raw = ev
        if etype == EVENT_RX or etype == EVENT_TX:
            try:
                pkt = Packet(raw, snr_q4, rssi, ts, flags, detail)
            except Exception as exc:
                self._log_error("packet", exc)
                return
            if etype == EVENT_RX:
                decisions = self._take_pending_decisions(pkt)
                self._resolve_pending_observations(pkt, flags)
                if self._outcome_listeners:
                    self._emit_packet_outcome(pkt, flags, decisions)
            if etype == EVENT_RX and (flags & 0x02):
                # Stage-dropped packets are not delivered to app handlers.
                return
            duplicate = etype == EVENT_RX and bool(flags & RX_FLAG_DUPLICATE)
            if etype == EVENT_TX and self._tx_hook is not None:
                self._on_tx(pkt.raw, pkt.detail)
            kind = "rx" if etype == EVENT_RX else "tx"
            if self._listeners:
                for listener in list(self._listeners):
                    try:
                        listener(kind, pkt)
                    except Exception as exc:
                        self._log_error("listener", exc)
            if duplicate:
                return
            if etype == EVENT_RX and (flags & RX_FLAG_TRANSIT):
                # Transit direct traffic is routing-only. Raw listeners above
                # still observe it, and a direct ACK is peeked early like
                # MeshCore onAckRecv, but it is not delivered as local payload.
                if payload_type == PAYLOAD_ACK:
                    try:
                        self.messaging.on_rx_packet(pkt)
                    except Exception as exc:
                        self._log_error("messaging", exc)
                return
            if etype == EVENT_RX:
                # Decrypt once for message handling and node/view consumers.
                try:
                    view = self._packet_view(
                        pkt.raw, snr_q4, rssi, ts, flags=pkt.flags, detail=pkt.detail
                    )
                except Exception:
                    view = pkt
                self._dispatch_listeners(
                    _flt.Events.RX,
                    view,
                    self._add_node_facts(_flt.Facts.from_packet(view)),
                )
            else:
                self._dispatch_listeners(
                    _flt.Events.TX,
                    pkt,
                    self._add_node_facts(_flt.Facts.from_packet(pkt)),
                )
            if etype == EVENT_RX:
                try:
                    self.messaging.on_rx_packet(pkt)
                except Exception as exc:
                    self._log_error("messaging", exc)
        elif etype == EVENT_TIMER:
            entry = self._timers.get(detail)
            store = self._timers
            if entry is None:
                entry = self._internal_timers.get(detail)
                store = self._internal_timers
            if entry is not None:
                fn, periodic = entry
                if not periodic:
                    try:
                        del store[detail]
                    except KeyError:
                        pass
                self._invoke(fn)

    def tick(self, now_ms=None):
        if not self.started:
            self.start(now_ms)
        if now_ms is not None:
            self.now_ms = now_ms
        self.backend.tick(self.now_ms)

    def poll_events(self):
        while True:
            ev = self.backend.pop_event()
            if ev is None:
                break
            self._dispatch_event(ev)

    def step(self, now_ms=None, poll_radio=True):
        self.tick(now_ms)
        if poll_radio:
            _radio.poll(self.now_ms)
        self.poll_events()
        return self.now_ms

    def next_due_ms(self, now_ms):
        fn = getattr(self.backend, "next_due_ms", None)
        if fn is None:
            return None
        try:
            return fn(now_ms)
        except Exception:
            return None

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

    def dispose(self):
        """Release every registration and kernel resource owned by this node."""
        for sub in list(self._subscriptions):
            try:
                sub.close()
            except Exception:
                pass
        self._subscriptions = []
        for stage in list(self._stage_policies.keys()):
            try:
                self.remove_policy(stage)
            except Exception:
                self._stage_policies.pop(stage, None)
        try:
            self._sync_gate_callback()
        except Exception:
            pass
        for provider in list(self._providers):
            provider.active = False
        self._providers = []
        self._state_fns = {}
        self._responders = []
        for sub in list(self._commands.values()):
            sub.active = False
        self._commands = {}
        for event, fn in list(self._lifecycle):
            try:
                if event == "shutdown":
                    self._invoke(fn)
            except Exception:
                pass
        self._lifecycle = []
        for tid, entry in list(self._timers.items()):
            try:
                self.backend.timer_cancel(tid)
            except Exception:
                pass
        self._timers = {}
        for tid in list(self._internal_timers.keys()):
            try:
                self.backend.timer_cancel(tid)
            except Exception:
                pass
        self._internal_timers = {}
        self._timer_specs = []
        for fn in list(self._listeners):
            try:
                self.remove_event_listener(fn)
            except Exception:
                pass
        self._listeners = []
        self._tx_hook = None
        try:
            self.telemetry.clear()
        except Exception:
            pass
        self._pending_observations = {}
        self._pending_decisions = {}
        self._outcome_listeners = []
        self._filter_channels = None
        self._channel_psk_cache = None
        self._channel_cache = {}
        self._companion_session = None
        self.backend.close()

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

    def _node_channel_entries(self):
        psks = self._channel_psks()
        # Preserve channel-store order for deterministic key-collision matches.
        try:
            listed = self.backend.channels()
        except Exception:
            listed = [(name, None) for name in psks]
        entries = []
        for name, chash in listed:
            if not name:
                continue
            psk = psks.get(name)
            if psk is None:
                continue
            if chash is None:
                try:
                    found = self.backend.channel_find(name)
                except Exception:
                    found = None
                if found is None:
                    continue
                chash = found[1]
            entries.append((name, _channel_secret32(psk), chash))
        return entries

    def _decrypt_group_fields(self, pkt, for_filter=False):
        if not pkt.is_group or not pkt.is_flood:
            return None, None, None
        chash = pkt.channel_hash
        if chash is None or len(pkt.payload) < 2:
            return None, None, None
        enc = pkt.payload[1:]
        if for_filter and self._filter_channels is not None:
            entries = self._filter_channels
        else:
            entries = self._node_channel_entries()
        for name, secret, channel_hash in entries:
            if channel_hash != chash:
                continue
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
        if pkt.route == ROUTE_FLOOD:
            return "unscoped"
        if pkt.route == ROUTE_TRANSPORT_FLOOD and len(pkt.transport) >= 2:
            try:
                if struct.unpack_from("<H", pkt.transport, 0)[0] == 0:
                    return "unscoped"
            except Exception:
                pass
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

    def _packet_view(self, raw, snr_q4, rssi, timestamp_ms, decrypt=True, flags=0, detail=0,
                     for_filter=False):
        base = Packet(raw, snr_q4, rssi, timestamp_ms, flags, detail)
        channel = sender = text = None
        if decrypt:
            channel, sender, text = self._decrypt_group_fields(
                base, for_filter=for_filter
            )
        region = self._resolve_region(base)
        if channel is None and sender is None and text is None and region is None:
            return base
        return Packet(
            raw, snr_q4, rssi, timestamp_ms,
            flags=base.flags, detail=base.detail,
            channel=channel, sender=sender, text=text, region=region,
        )

    # -- stages, diagnostics and responders -------------------------------

    @staticmethod
    def _stage_id(stage):
        if isinstance(stage, str):
            sid = _flt.Stages.IDS.get(stage)
            if sid is None:
                raise ValueError("unknown stage: %r" % (stage,))
            return sid
        if stage not in _flt.Stages.ALL:
            raise ValueError("unknown stage: %r" % (stage,))
        return stage

    def set_policy(self, stage, policy):
        """Validate, compile and atomically install a stage policy."""
        stage = self._stage_id(stage)
        if isinstance(policy, _flt.FilterPolicy):
            policy = _flt.StagePolicy(
                operator=policy,
                default=policy.default,
                mode=policy.mode,
                stage=stage,
                catalog=policy._catalog,
                state_catalog=policy._state_catalog,
            )
        if not isinstance(policy, _flt.StagePolicy):
            raise TypeError("stage policy must be a FilterPolicy or StagePolicy")
        if policy.stage is not None and policy.stage != stage:
            raise ValueError("policy is for a different stage")
        policy.stage = stage
        policy.validate_for(stage)
        self._stage_revision += 1
        revision = self._stage_revision
        self._stage_policies[stage] = [revision, policy]
        self._sync_gate_callback()
        self._sync_event_mask()
        return _events.StageHandle(self, stage, revision)

    def remove_policy(self, stage, revision=None):
        stage = self._stage_id(stage)
        entry = self._stage_policies.get(stage)
        if entry is None:
            return False
        if revision is not None and entry[0] != revision:
            return False
        del self._stage_policies[stage]
        self._sync_gate_callback()
        self._sync_event_mask()
        return True

    def policy(self, stage):
        stage = self._stage_id(stage)
        entry = self._stage_policies.get(stage)
        return entry[1] if entry is not None else None

    def stage_revision(self, stage):
        stage = self._stage_id(stage)
        entry = self._stage_policies.get(stage)
        return entry[0] if entry is not None else 0

    def _record_decision(self, decision, now_ms):
        record = _events.DecisionRecord(decision, now_ms)
        self._filter_records.append(record)
        if len(self._filter_records) > 128:
            del self._filter_records[0]
        try:
            self._dispatch_listeners(
                _flt.Events.DECISION, record, _flt.Facts.from_decision(decision)
            )
        except Exception as exc:
            self._log_error("decision_event", exc)
        return record

    def decision_records(self, limit=None):
        items = list(self._filter_records)
        if limit is not None:
            items = items[-int(limit):]
        return items

    def decision_dicts(self, limit=None):
        return [r.to_dict() for r in self.decision_records(limit)]

    def clear_decisions(self):
        self._filter_records = []

    def _evaluate_stage(self, stage, pkt, now_ms, decrypt):
        entry = self._stage_policies.get(stage)
        if entry is None:
            return None
        view = self._packet_view(
            pkt.raw, pkt.snr_q4, pkt.rssi, pkt.timestamp_ms,
            decrypt=decrypt, flags=pkt.flags, detail=pkt.detail,
            for_filter=(stage == _flt.Stages.RELAY),
        )
        facts = self._add_node_facts(_flt.Facts.from_packet(view))
        facts = self._apply_providers(stage, view, facts)
        policy = entry[1]
        decision = policy.evaluate(facts, now_ms)
        self._record_decision(decision, now_ms)
        if self._outcome_listeners:
            self._stash_pending_decision(view, decision)
        if decision.observations and decision.enforce and decision.verdict != _flt.Verdict.DROP:
            key = (view.packet_hash, view.timestamp_ms)
            items = self._pending_observations.get(key)
            if items is None:
                if len(self._pending_observations) >= 256:
                    # Drop the oldest pending confirmation entry.
                    try:
                        first = next(iter(self._pending_observations))
                        del self._pending_observations[first]
                    except Exception:
                        pass
                items = []
                self._pending_observations[key] = items
            items.append((stage, policy, decision))
        return decision

    def _stage_dispatch(self, stage, decrypt, raw, snr_q4, rssi, timestamp_ms):
        if stage not in self._stage_policies:
            return ACTION_PASS
        try:
            pkt = Packet(raw, snr_q4, rssi, timestamp_ms)
            decision = self._evaluate_stage(stage, pkt, timestamp_ms, decrypt)
        except Exception as exc:
            self._log_error(
                "admit_policy" if stage == _flt.Stages.ADMIT else "relay_policy",
                exc,
            )
            return ACTION_PASS
        return ACTION_DROP if decision is not None and decision.is_drop() else ACTION_PASS

    def _admit_dispatch(self, raw, snr_q4, rssi, route, payload_type, timestamp_ms):
        return self._stage_dispatch(
            _flt.Stages.ADMIT, False, raw, snr_q4, rssi, timestamp_ms
        )

    def _relay_dispatch(self, raw, snr_q4, rssi, route, payload_type, timestamp_ms):
        return self._stage_dispatch(
            _flt.Stages.RELAY, True, raw, snr_q4, rssi, timestamp_ms
        )

    def add_state_provider(self, field, fn):
        if isinstance(field, str):
            field = _flt.DEFAULT_STATES.define(field)
        if not _flt.DEFAULT_STATES.has(field):
            raise ValueError("unknown node state field: %r" % (field,))
        if not callable(fn):
            raise TypeError("state provider must be callable")
        self._state_fns[field] = fn
        return fn

    def _state_values(self):
        values = {}
        self.refresh_battery()
        try:
            values[_flt.NodeField.BATTERY_MV] = int(self.battery_mv)
        except Exception:
            pass
        try:
            values[_flt.NodeField.UPTIME_S] = int(_clock.uptime_seconds())
        except Exception:
            values[_flt.NodeField.UPTIME_S] = int(self.now_ms // 1000)
        try:
            values[_flt.NodeField.NOW_S] = int(self.now_seconds())
        except Exception:
            pass
        values[_flt.NodeField.NODE_NAME] = self.name
        for field, fn in list(self._state_fns.items()):
            try:
                values[field] = fn()
            except Exception as exc:
                self._log_error("state_provider", exc)
        # Also expose names for templates persisted with stable names.
        for field, value in list(values.items()):
            try:
                values[_flt.DEFAULT_STATES.name(field)] = value
            except Exception:
                pass
        return values

    def add_responder(self, name=None, policy=None):
        if isinstance(name, _flt.FilterPolicy) and policy is None:
            policy = name
            name = None
        if policy is None:
            raise ValueError("responder policy is required")
        if not name:
            name = "responder%d" % (len(self._responders) + 1)
        if not isinstance(policy, _flt.FilterPolicy):
            raise TypeError("responder policy must be a FilterPolicy")
        policy.validate_for(_flt.Events.MESSAGE, effects=(_flt.ActionKind.REPLY,))
        for rule in policy.rules:
            if rule.then.kind != _flt.ActionKind.REPLY:
                raise ValueError("responder rules must use reply actions")
        if any(r["name"] == name for r in self._responders):
            raise ValueError("duplicate responder name: %s" % name)
        record = {
            "name": name,
            "policy": policy,
            "cooldowns": _flt.BoundedTable(256),
            "seen": _flt.BoundedTable(256),
        }
        self._responders.append(record)
        return _events.ResponderHandle(self, record, name)

    def remove_responder(self, record):
        if isinstance(record, _events.ResponderHandle):
            record = record.record
        try:
            self._responders.remove(record)
            return True
        except ValueError:
            return False

    def responders(self):
        return [
            {"name": r["name"], "policy": r["policy"].to_dict()}
            for r in self._responders
        ]

    def _run_responders(self, msg):
        if not self._responders:
            return False
        sender = getattr(msg, "sender", "") or ""
        if sender and sender == self.name:
            return False
        if getattr(msg, "kind", "") == "contact":
            pub = getattr(msg, "pubkey", b"")
            if pub and bytes(pub) == bytes(self.pubkey):
                return False
        facts = self._add_node_facts(_flt.Facts.from_message(msg))
        now = int(self.now_ms)
        text = getattr(msg, "text", "") or ""
        raw = getattr(msg, "raw", b"") or b""
        msg_key = _flt.fingerprint(
            "message", bytes(raw) if raw else b"", sender, text
        )
        conv = getattr(msg, "channel_name", "") or ""
        if not conv:
            conv = bytes(getattr(msg, "pubkey", b"") or b"").hex()
        for record in list(self._responders):
            if record["seen"].get(msg_key, now_ms=now) is not None:
                return True
            policy = record["policy"]
            decision = policy.evaluate(facts)
            if not decision.matched or not decision.replies:
                continue
            if not decision.enforce:
                # Shadow responder reports intent without sending or committing.
                decision.stage = "responder"
                self._record_decision(decision, now)
                return True
            template = decision.replies[0]
            if template.cooldown_s:
                ckey = "%s:%s:%s" % (record["name"], decision.rule_id, conv)
                expiry = record["cooldowns"].get(ckey, now_ms=now)
                if expiry is not None:
                    if expiry > now:
                        return True
                    record["cooldowns"].remove(ckey)
            rendered = template.render(
                facts, decision.captures, self._state_values()
            )
            if rendered is None:
                decision.errors.append((decision.rule_id, "template value unavailable"))
                decision.stage = "responder"
                self._record_decision(decision, now)
                return True
            if not rendered:
                return True
            try:
                result = msg.reply(rendered)
                success = bool(result)
                if hasattr(result, "success"):
                    success = bool(result.success)
            except Exception as exc:
                self._log_error("responder_send", exc)
                success = False
            decision.stage = "responder"
            self._record_decision(decision, now)
            if not success:
                return True
            record["seen"].put(msg_key, now, now_ms=now)
            if template.cooldown_s:
                record["cooldowns"].put(
                    ckey, now + int(template.cooldown_s) * 1000, now_ms=now
                )
            return True
        return False

    def set_forwarding(self, enabled):
        self._forwarding_enabled = bool(enabled)
        setter = getattr(self.backend, "set_forwarding", None)
        if setter is not None:
            setter(self._forwarding_enabled)
        return self

    def refresh_battery(self):
        """Refresh runtime.battery_mv from the device battery service."""
        try:
            from . import battery as _battery

            mv = _battery.voltage_mv()
        except Exception:
            mv = None
        if mv is not None:
            try:
                self.battery_mv = int(mv)
            except Exception:
                pass
        return int(self.battery_mv or 0)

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

    def send_request(self, peer, request, timeout_ms=None, delay_ms=0, force_flood=False):
        return self.messaging.send_request(peer, request, timeout_ms, delay_ms, force_flood)

    async def request(self, peer, request, timeout_ms=8000, delay_ms=0):
        return await self.messaging.request(peer, request, timeout_ms, delay_ms)

    def send_trace(self, path, hash_size=1, tag=None, auth=0, delay_ms=0):
        return self.messaging.send_trace(path, hash_size, tag, auth, delay_ms)

    def send_path_discovery(self, peer, timeout_ms=None, delay_ms=0):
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

    def send(self, payload, route=ROUTE_FLOOD, payload_type=PAYLOAD_RAW_CUSTOM, path=b"", path_hash_size=None, delay_ms=0, scope_key=None):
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
                    + bytes((encode_path_len(hs, 0),))
                    + payload
                )
                return self.backend.send_raw(raw, self.now_ms, delay_ms, 1)
            return self.backend.send_packet(
                ROUTE_FLOOD, payload_type, payload, b"", hs, self.now_ms, delay_ms
            )
        return self.backend.send_packet(
            route, payload_type, payload, path, path_hash_size or 1, self.now_ms, delay_ms
        )

    def reply(self, pkt, payload, payload_type=PAYLOAD_RAW_CUSTOM, delay_ms=0):
        if pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            return self.send(payload, route=ROUTE_FLOOD, payload_type=payload_type, delay_ms=delay_ms)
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

    def diagnostics(self):
        raw = dict(zip(DIAG_NAMES, self.backend.diag()))
        resources = {
            "contacts": {
                "used": raw["contact_count"],
                "allocated": raw["contact_cap"],
                "limit": raw["contact_limit"],
            },
            "channels": {
                "used": raw["channel_count"],
                "allocated": raw["channel_cap"],
                "limit": raw["channel_limit"],
            },
            "kv": {
                "used": raw["kv_count"],
                "allocated": raw["kv_cap"],
                "limit": raw["kv_limit"],
            },
            "timers": {
                "used": raw["timer_active"],
                "allocated": raw["timer_cap"],
                "limit": raw["timer_limit"],
                "slots": raw["timer_slots"],
            },
            "events": {
                "used": raw["event_count"],
                "allocated": raw["event_cap"],
                "limit": raw["event_limit"],
            },
            "outbound": {
                "used": raw["outbound_count"],
                "allocated": raw["outbound_cap"],
                "limit": raw["outbound_limit"],
            },
            "dedup": {
                "used": raw["dedup_count"],
                "allocated": raw["dedup_cap"],
                "limit": raw["dedup_limit"],
                "cursor": raw["dedup_cursor"],
            },
        }
        kernel_bytes = raw["kernel_bytes"]
        table_bytes = raw["table_bytes"]
        return {
            "memory": {
                "kernel_bytes": kernel_bytes,
                "table_bytes": table_bytes,
                "total_bytes": kernel_bytes + table_bytes,
            },
            "resources": resources,
        }

    def neighbor_age_seconds(self, info, now_uptime=None):
        """Return a neighbour's age from monotonic uptime, with wall fallback."""
        if "heard_uptime_s" in info:
            now_up = int(_clock.uptime_seconds()) if now_uptime is None else int(now_uptime)
            age = now_up - int(info.get("heard_uptime_s", 0) or 0)
            return age if age > 0 else 0
        heard = int(info.get("heard_timestamp", 0) or 0)
        if heard == 0:
            return 0
        secs = (int(self.now_seconds()) - heard) & 0xFFFFFFFF
        if secs & 0x80000000:
            return 0
        return secs

    def put_neighbor(self, pubkey, info, limit=50):
        pub = bytes(pubkey)
        table = self.neighbors
        if pub not in table and len(table) >= limit:
            oldest_key = None
            oldest_score = None
            for key, item in table.items():
                score = int(
                    item.get("heard_uptime_s", item.get("heard_timestamp", 0)) or 0
                )
                if oldest_score is None or score < oldest_score:
                    oldest_score = score
                    oldest_key = key
            if oldest_key is not None:
                del table[oldest_key]
        table[pub] = info
        return info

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
        if out_path_len == OUT_PATH_UNKNOWN:
            out_path = b""
        else:
            hash_size, count = decode_path_len(out_path_len)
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
        mark_dirty=True,
    ):
        if len(pubkey) != 32:
            return -1
        validator = getattr(self.backend, "is_small_order", None)
        if validator is not None and validator(pubkey):
            return -1
        rc = self.backend.contact_add(
            pubkey, name, type, flags,
            int(self.now_seconds()) if last_seen is None else last_seen,
        )
        if rc >= 0:
            if mark_dirty:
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
                    mark_dirty=mark_dirty,
                )
            elif lastmod is not None:
                if self.backend.contact_set_lastmod(pubkey, int(lastmod) & 0xFFFFFFFF):
                    if mark_dirty:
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
        mark_dirty=True,
    ):
        current = self.backend.contact_find(pubkey)
        if current is None:
            return False
        cur = self._contact_from_tuple(current)
        if out_path is None:
            out_path = cur.out_path
        out_path = bytes(out_path)
        if out_path_len is None:
            out_path_len = cur.out_path_len if cur.out_path_len != OUT_PATH_UNKNOWN else (
                len(out_path) if out_path else OUT_PATH_UNKNOWN
            )
        if out_path_len == OUT_PATH_UNKNOWN:
            out_path = b""
        else:
            decoded = decode_path_len(int(out_path_len))
            if decoded is None or len(out_path) != decoded[0] * decoded[1]:
                return False
        ok = self.backend.contact_set_meta(
            pubkey,
            out_path,
            out_path_len,
            cur.latitude if latitude is None else latitude,
            cur.longitude if longitude is None else longitude,
            cur.last_advert if last_advert is None else last_advert,
        )
        if ok and sync_since is not None:
            ok = self.backend.contact_set_sync_since(pubkey, sync_since)
        if ok and lastmod is not None:
            ok = self.backend.contact_set_lastmod(pubkey, int(lastmod) & 0xFFFFFFFF)
        if ok and mark_dirty:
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
        changed = name != self.name
        self.name = name
        self.backend.set_name(name)
        if changed and self._name_changed is not None:
            try:
                self._name_changed(name)
            except Exception:
                pass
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
        self.airtime_factor = float(st["airtime_factor"])
        self.cad_enabled = 1 if st["cad_enabled"] else 0
        try:
            self.backend.set_radio_params(
                self.freq_khz, self.bw_hz, self.sf, self.cr
            )
            self.backend.set_preamble(self.preamble)
            self.backend.set_tx_power(self.tx_power)
            self.backend.set_airtime_factor(float(self.airtime_factor))
            self.backend.set_cad_enabled(bool(self.cad_enabled))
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
        for sub in self._subscriptions:
            if not sub.active:
                continue
            out.append(("listen", _flt.Events.NAMES.get(sub.event, "?"), sub.name, True))
        for stage, entry in self._stage_policies.items():
            out.append(("policy", _flt.Stages.NAMES.get(stage, "?"), stage, entry[0]))
            for rule_id, stat in entry[1].stats.items():
                out.append(("rule", _flt.Stages.NAMES.get(stage, "?"), rule_id, stat[0]))
        for record in self._responders:
            out.append(("responder", _flt.Events.NAMES[_flt.Events.MESSAGE], record["name"], True))
        for name in self._commands:
            out.append(("command", "command", name, True))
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

    def _update_global_radio(self, values):
        result = _radio.update_config(values)
        self.apply_radio_settings(result["radio"])
        return result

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
        try:
            self._update_global_radio(
                {"freq_khz": freq_khz, "bw_hz": bw_hz, "sf": sf, "cr": cr}
            )
        except (TypeError, ValueError, OSError) as exc:
            return "Error, %s" % (exc or "invalid radio params")
        return "OK"

    def set_clock(self, epoch):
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
            return "> %s" % _fw_ftoa(_radio.status()["airtime_factor"])
        if key == "dutycycle":
            return "> %.1f%%" % float(_radio.status()["tx_duty_cycle"])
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
            if node is not None and hasattr(node, "ble_pin"):
                return "> %d" % int(node.ble_pin())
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
        if key == "cad":
            st = _radio.status()
            busy = int(st.get("cad_busy_count", 0) or 0)
            return "> %s; channel busy: %d" % ("on" if st.get("cad_enabled") else "off", busy)
        if key.startswith("wifi."):
            return self._fw_get_wifi(key, allow_secrets=allow_secrets)
        # custom vars: get <name> falls back to custom.<name>
        val = rt.kv_get("custom." + key)
        if val is not None:
            return "> " + bytes(val).decode("utf-8", "replace")
        return "??: " + key

    def _fw_get_wifi(self, key, allow_secrets=False):
        try:
            from . import net as _net
        except Exception:
            return "??: " + key
        cfg = _net.config()
        try:
            status = _net.wifi_status()
        except Exception:
            status = {"mode": "unavailable", "sta": {}, "ap": {}}
        sta = status.get("sta") or {}
        ap = status.get("ap") or {}
        if key == "wifi.ssid":
            return "> %s" % (cfg.sta_ssid.get() or "")
        if key == "wifi.pwd":
            return "> %s" % ((cfg.sta_password.get() or "") if allow_secrets else "***")
        if key == "wifi.mode":
            try:
                mode = _net.normalize_mode(cfg.mode.get())
            except ValueError:
                mode = _net.DEFAULT_MODE
            return "> %s" % mode
        if key == "wifi.hostname":
            return "> %s" % (cfg.sta_hostname.get() or "")
        if key == "wifi.ap.ssid":
            return "> %s" % (cfg.ap_ssid.get() or "")
        if key == "wifi.ap.pwd":
            return "> %s" % ((cfg.ap_password.get() or "") if allow_secrets else "***")
        if key == "wifi.enabled":
            return "> %s" % ("on" if _net.wifi_active() else "off")
        if key == "wifi.ip":
            ip = sta.get("ip") or ap.get("ip") or ""
            return "> %s" % ip
        if key == "wifi.status":
            mode = status.get("mode") or "off"
            if mode in ("off", "unavailable"):
                return "> off"
            ip = (sta.get("ip") if sta.get("connected") else "") or ap.get("ip") or sta.get("ip") or ""
            return "> %s %s" % (mode, ip) if ip else "> %s" % mode
        return "??: " + key

    def _fw_set_wifi(self, key, value):
        try:
            from . import net as _net
        except Exception:
            return "Error, wifi not available"
        value = value.strip()
        if key == "wifi.enabled":
            on = _fw_parse_bool(value)
            if on:
                try:
                    _net.wifi_enable()
                except (ValueError, OSError) as exc:
                    return "Error, %s" % (exc,)
                return "OK - starting"
            _net.schedule_disable()
            return "OK - stopping"
        if key == "wifi.clear":
            try:
                cfg = _net.config()
                updates = {"sta_ssid": "", "sta_password": ""}
                if _net.normalize_mode(cfg.mode.get()) == _net.MODE_STA:
                    updates["mode"] = _net.MODE_AP
                _net.update_config(updates)
            except (TypeError, ValueError, OSError) as exc:
                return "Error, %s" % (exc,)
            _net._schedule_restart()
            return "OK"
        updates = {}
        if key == "wifi.mode":
            updates["mode"] = value
        elif key == "wifi.ssid":
            updates["sta_ssid"] = value
        elif key == "wifi.pwd":
            updates["sta_password"] = value
        elif key == "wifi.hostname":
            if not value:
                return "Error, hostname required"
            updates["sta_hostname"] = value
        elif key == "wifi.ap.ssid":
            if not value:
                return "Error, AP SSID required"
            updates["ap_ssid"] = value
        elif key == "wifi.ap.pwd":
            updates["ap_password"] = value
        else:
            return "??: " + key
        try:
            _net.update_config(updates)
        except (TypeError, ValueError, OSError) as exc:
            return "Error, %s" % (exc,)
        _net._schedule_restart()
        return "OK"

    def _fw_set_auth_field(self, key, value, node):
        pw = value[:15]
        guest = getattr(self, "guest_password", "") or ""
        ro = getattr(self, "read_only_password", "") or ""
        admin_ok = bool(
            node is not None
            and hasattr(node, "check_admin_password")
            and node.check_admin_password(pw)
        )
        if key == "guest.password":
            if pw and (admin_ok or (ro and pw == ro)):
                return "Error, must differ from admin and ro passwords"
            self.guest_password = pw
        else:
            if pw and (admin_ok or (guest and pw == guest)):
                return "Error, must differ from admin and guest passwords"
            self.read_only_password = pw
        self.persist_settings()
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
            current = _radio.status()
            if not _radio._valid_params(
                freq_khz,
                int(current["bw_hz"]),
                int(current["sf"]),
                int(current["cr"]),
                150000,
            ):
                return "Error, invalid frequency"
            try:
                self._update_global_radio({"freq_khz": freq_khz})
            except (TypeError, ValueError, OSError) as exc:
                return "Error, %s" % (exc or "invalid frequency")
            return "OK"
        if key == "tx":
            try:
                power = int(value)
            except Exception:
                return "Error, invalid tx power"
            if not (-9 <= power <= 22):
                return "Error, invalid tx power"
            try:
                self._update_global_radio({"tx_power": power})
            except (TypeError, ValueError, OSError) as exc:
                return "Error, %s" % (exc or "invalid tx power")
            return "OK"
        if key == "af":
            af = _fw_parse_float(value, -1.0)
            if af < 0 or af > 9:
                return "ERROR: af must be 0-9"
            try:
                self._update_global_radio({"tx_duty_cycle": 100.0 / (af + 1.0)})
            except (TypeError, ValueError, OSError) as exc:
                return "ERROR: %s" % (exc or "af must be 0-9")
            return "OK"
        if key == "dutycycle":
            dc = _fw_parse_float(value, 0.0)
            if dc < 1 or dc > 100:
                return "ERROR: dutycycle must be 1-100"
            try:
                self._update_global_radio({"tx_duty_cycle": dc})
            except (TypeError, ValueError, OSError) as exc:
                return "ERROR: %s" % (exc or "dutycycle must be 1-100")
            return "OK - %.1f%%" % float(_radio.status()["tx_duty_cycle"])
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
        if key in ("guest.password", "ro.password"):
            return rt._fw_set_auth_field(key, value, node)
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
        if key == "cad":
            try:
                self._update_global_radio({"cad_enabled": bool(_fw_parse_bool(value))})
            except (TypeError, ValueError, OSError) as exc:
                return "Error, %s" % (exc,)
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
            if node is not None and hasattr(node, "ble_pin"):
                try:
                    node.ble_pin(pin)
                except ValueError as exc:
                    return "Error, %s" % (exc,)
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

    def _mcmpy_cli(self, args):
        if not args or args == "help":
            return "mcmpy commands: manager boot, power"
        if args == "manager boot":
            from . import _apps

            if not _apps.manager_mode_supported():
                return "error: manager mode not available"
            if not _apps.request_manager_boot(reset=False):
                return "error: could not set manager boot flag"
            return "OK - manager mode on next boot"
        if args == "power":
            from . import power

            st = power.status()
            keys = (
                "preset",
                "wifi_auto_stop",
                "cpu_max_mhz",
                "cpu_min_mhz",
                "cpu_light_sleep",
                "idle_tick_ms",
                "ble_adv_ms",
                "ble_tx_dbm",
                "ble_conn_ms",
                "ble_lat",
                "ble_sync_ms",
                "ble_quiet_s",
                "ble_sleep",
                "cpu_freq_hz",
                "pm_light_sleep",
                "pm_error",
                "ble_sleep_applied",
                "watchdog_active",
                "watchdog_timeout_ms",
            )
            out = ["%s=%s" % (key, st.get(key)) for key in keys]
            return "\n".join(out)
        return "error: unknown mcmpy command %r" % (args,)

    def _firmware_cli(self, line, allow_secrets=False, admin=False):
        """Compatible firmware-style CLI commands; mismatched ones are omitted."""
        if line == "mcmpy" or line.startswith("mcmpy "):
            if not admin:
                return "Error, admin required"
            return self._mcmpy_cli(line[5:].strip())
        if (line.startswith("get wifi.") or line.startswith("set wifi.")) and not admin:
            return "Error, admin required"
        if line == "ver":
            return "mcmpy %s" % VERSION
        if line == "board":
            return _radio.board or "mcmpy"
        if line == "role":
            return "repeater" if getattr(self, "_server", None) is not None else "companion"
        if line == "reboot":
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
            return "%s - %s UTC" % (_clock.hms()[:5], _clock.dmy())
        if line.startswith("time "):
            secs = _fw_parse_int(line[5:], 0)
            if secs > int(_clock.now_seconds()):
                self.set_clock(secs)
                return "OK - clock set: %s - %s UTC" % (
                    _clock.hms()[:5],
                    _clock.dmy(),
                )
            return "(ERR: clock cannot go backwards)"
        if line == "advert.zerohop":
            self.after(1.5, lambda: self.send_advert(flood=False))
            return "OK - zerohop advert sent"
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
            cmds = ["help", "apps", "get", "set", "stats", "contacts", "channels", "hooks", "errors", "identity", "inbox", "advert", "mcmpy"]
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
                    out.append("%s.%s = %s (%s) %s" % (app, key, val, meta["type"], meta["help"]))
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
            sub = self._commands[name]
            required = sub.required
            if required and "owner" not in caller_roles:
                if not (caller_roles & required):
                    if "admin" in required and "admin" not in caller_roles:
                        return "error: admin required"
                    return "error: role required: %s" % ",".join(sorted(required))
            role_text = ",".join(sorted(caller_roles)) if caller_roles else ""
            facts = _flt.Facts.from_command(name, rest, role_text)
            captures = {}
            if sub.when is not None:
                try:
                    outcome = sub.when.evaluate(facts)
                except Exception as exc:
                    self._log_error("command_filter", exc)
                    return "error: %r" % (exc,)
                if outcome.result != _flt.MatchResult.TRUE:
                    return "error: unknown command %r" % (name,)
                captures = outcome.captures
            req = _events.CommandRequest(name, rest, role_text)
            ctx = _events.CommandContext(
                getattr(self, "_node", None), req, facts, captures=captures, role=role_text
            )
            try:
                res = sub.handler(ctx)
            except Exception as exc:
                self._log_error("command", exc)
                return "error: %r" % (exc,)
            if _is_coroutine_like(res):
                self._schedule_coro(res)
            return "" if ctx.response is None else str(ctx.response)
        is_admin = "owner" in caller_roles or "admin" in caller_roles
        fw = self._firmware_cli(line, allow_secrets=allow_secrets, admin=is_admin)
        if fw is not None:
            return fw
        return "error: unknown command %r" % (name,)
