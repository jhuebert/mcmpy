"""Typed node telemetry service: registry, permissions, payloads and pushes."""

import os
import struct

from . import telemetry as _codec
from ._constants import (
    LPP_ACCELEROMETER,
    LPP_ALTITUDE,
    LPP_ANALOG_INPUT,
    LPP_ANALOG_OUTPUT,
    LPP_BAROMETRIC_PRESSURE,
    LPP_COLOUR,
    LPP_CONCENTRATION,
    LPP_CURRENT,
    LPP_DIRECTION,
    LPP_DISTANCE,
    LPP_ENERGY,
    LPP_FREQUENCY,
    LPP_GENERIC_SENSOR,
    LPP_GPS,
    LPP_GYROMETER,
    LPP_LUMINOSITY,
    LPP_POLYLINE,
    LPP_POWER,
    LPP_RELATIVE_HUMIDITY,
    LPP_TEMPERATURE,
    LPP_UNIXTIME,
    LPP_VOLTAGE,
    PERM_ACL_GUEST,
    PERM_ACL_READ_ONLY,
    PERM_ACL_ROLE_MASK,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_FLOOD,
    TELEM_CHANNEL_SELF,
    TELEM_MODE_ALLOW_ALL,
    TELEM_MODE_ALLOW_FLAGS,
    TELEM_PERM_BASE,
    TELEM_PERM_ENVIRONMENT,
    TELEM_PERM_LOCATION,
)
from ._model import Packet
from .messaging import (
    REQ_TYPE_GET_TELEMETRY_DATA,
    REQ_TYPE_SUBSCRIBE,
    REQ_TYPE_UNSUBSCRIBE,
)
from .util import _is_coroutine_like

TELEMETRY_MAX_ENTRIES = 32
SENSOR_READ_INTERVAL_SECS = 60
TELEM_SUBSCRIBE_MAX_SECS = 3600
TELEM_MIN_DELTAS_MAX = 14

# MCMPY_MAX_PAYLOAD (184) minus outer hashes/MAC and block padding leaves 176
# plaintext bytes for encrypted datagrams. Response bodies carry a 4-byte tag
# and subscription pushes carry tag plus timestamp.
LPP_BUDGET_RESPONSE = 176 - 4
LPP_BUDGET_PUSH = 176 - 8
LPP_BUDGET_SELF = 176 - 8

TELEMETRY_NOT_HANDLED = 0
TELEMETRY_HANDLED = 1
TELEMETRY_REPLY = 2

_ALL_PERMISSIONS = TELEM_PERM_BASE | TELEM_PERM_LOCATION | TELEM_PERM_ENVIRONMENT

# MeshCore LPPData::getDataSize and multiplier/signed tables used to walk the
# SUBSCRIBE min_deltas buffer. Relative humidity is 2 bytes here even though
# the telemetry payload encoder writes 1 byte; current values are read at the
# wire widths in the payload itself.
_SUB_SIZES = {
    LPP_GPS: 9,
    LPP_POLYLINE: 8,
    LPP_GYROMETER: 6,
    LPP_ACCELEROMETER: 6,
    LPP_GENERIC_SENSOR: 4,
    LPP_FREQUENCY: 4,
    LPP_DISTANCE: 4,
    LPP_ENERGY: 4,
    LPP_UNIXTIME: 4,
    LPP_COLOUR: 3,
    LPP_ANALOG_INPUT: 2,
    LPP_ANALOG_OUTPUT: 2,
    LPP_LUMINOSITY: 2,
    LPP_TEMPERATURE: 2,
    LPP_CONCENTRATION: 2,
    LPP_BAROMETRIC_PRESSURE: 2,
    LPP_RELATIVE_HUMIDITY: 2,
    LPP_ALTITUDE: 2,
    LPP_VOLTAGE: 2,
    LPP_CURRENT: 2,
    LPP_DIRECTION: 2,
    LPP_POWER: 2,
}
_SUB_MULT = {
    LPP_CURRENT: 1000,
    LPP_DISTANCE: 1000,
    LPP_ENERGY: 1000,
    LPP_VOLTAGE: 100,
    LPP_ANALOG_INPUT: 100,
    LPP_ANALOG_OUTPUT: 100,
    LPP_TEMPERATURE: 10,
    LPP_BAROMETRIC_PRESSURE: 10,
    LPP_RELATIVE_HUMIDITY: 10,
}
_SUB_SIGNED = {
    LPP_ALTITUDE,
    LPP_TEMPERATURE,
    LPP_GYROMETER,
    LPP_ANALOG_INPUT,
    LPP_ANALOG_OUTPUT,
    LPP_GPS,
    LPP_ACCELEROMETER,
}


def _read_float(buf, offset, size, mult, signed):
    raw = bytes(buf[offset : offset + size])
    if len(raw) < size:
        raw += b"\x00" * (size - len(raw))
    value = int.from_bytes(raw, "big")
    if signed and value & (1 << (size * 8 - 1)):
        value -= 1 << (size * 8)
    return float(value) / float(mult or 1)


def _sub_float(buf, offset, kind):
    return _read_float(
        buf,
        offset,
        _SUB_SIZES.get(kind, 1),
        _SUB_MULT.get(kind, 1),
        kind in _SUB_SIGNED,
    )


def _parse_subscription_deltas(data):
    data = bytes(data)
    out = []
    i = 0
    n = len(data)
    while i + 2 <= n:
        channel = data[i]
        kind = data[i + 1]
        if channel == 0:
            if any(data[i:]):
                raise ValueError("invalid LPP channel 0")
            break
        out.append((channel, kind, _sub_float(data, i + 2, kind)))
        i += 2 + _SUB_SIZES.get(kind, 1)
    return out


def _wire_value(buf, channel, kind):
    i = 0
    n = len(buf)
    while i + 2 < n:
        ch = buf[i]
        t = buf[i + 1]
        i += 2
        if ch == 0:
            break
        if t == LPP_POLYLINE:
            break
        info = _codec.LPP_TYPES.get(t)
        if info is None:
            if ch == channel and t == kind:
                return 0.0
            i += 1
            continue
        size, mult, signed = info[1], info[2], info[3]
        if ch == channel and t == kind:
            return _read_float(buf, i, size, mult, signed)
        i += size
        if i > n:
            break
    return 0.0


class TelemetryOutcome:
    """Result of one inbound telemetry request."""

    __slots__ = ("status", "payload")

    def __init__(self, status, payload=None):
        self.status = status
        self.payload = payload

    @property
    def handled(self):
        return self.status != TELEMETRY_NOT_HANDLED

    @property
    def is_reply(self):
        return self.status == TELEMETRY_REPLY

    @classmethod
    def reply(cls, payload):
        return cls(TELEMETRY_REPLY, bytes(payload))

    def __repr__(self):
        return "<TelemetryOutcome status=%d payload=%r>" % (self.status, self.payload)


_NOT_HANDLED = TelemetryOutcome(TELEMETRY_NOT_HANDLED)
_HANDLED_NO_REPLY = TelemetryOutcome(TELEMETRY_HANDLED)


def apply_inverse_mask(permissions, inverse_mask):
    """Apply the MeshCore inverse permission mask byte."""
    return int(permissions) & ((~int(inverse_mask)) & 0xFF)


def evaluate_companion_permissions(telemetry_modes, contact_flags, inverse_mask):
    """Derive category grants for a companion peer from prefs and flags."""
    flags = (int(contact_flags or 0) >> 1) & _ALL_PERMISSIONS
    modes = int(telemetry_modes or 0) & 0x3F
    granted = 0
    for shift, bit in (
        (0, TELEM_PERM_BASE),
        (2, TELEM_PERM_LOCATION),
        (4, TELEM_PERM_ENVIRONMENT),
    ):
        mode = (modes >> shift) & 0x03
        if mode == TELEM_MODE_ALLOW_ALL:
            granted |= bit
        elif mode == TELEM_MODE_ALLOW_FLAGS and (flags & bit):
            granted |= bit
    return apply_inverse_mask(granted, inverse_mask)


def evaluate_repeater_permissions(permissions, inverse_mask):
    """Derive category grants for an authenticated repeater client."""
    role = int(permissions or 0) & PERM_ACL_ROLE_MASK
    if role == PERM_ACL_GUEST:
        return 0
    return apply_inverse_mask(0xFF, inverse_mask)


def _zero_value(value):
    if isinstance(value, tuple):
        return tuple(0.0 for _ in value)
    return 0.0


class TelemetryEntry:
    """Handle for one registered telemetry provider."""

    __slots__ = (
        "service",
        "channel",
        "kind",
        "permission",
        "callback",
        "raw",
        "active",
    )

    def __init__(self, service, channel, kind, permission, callback, raw):
        self.service = service
        self.channel = channel
        self.kind = kind
        self.permission = permission
        self.callback = callback
        self.raw = raw
        self.active = True

    def close(self):
        return self.service.remove(self)

    def remove(self):
        return self.close()

    def __repr__(self):
        if self.raw:
            if self.channel is None:
                return "<TelemetryEntry raw>"
            return "<TelemetryEntry raw channel=%d>" % self.channel
        return "<TelemetryEntry channel=%d kind=0x%02x>" % (
            self.channel,
            self.kind,
        )


class _Subscription:
    __slots__ = (
        "identity",
        "push_tag",
        "expiry",
        "scope_name",
        "scope_key",
        "min_deltas",
        "entries",
        "deliver",
    )

    def __init__(
        self, identity, push_tag, expiry, scope_name, scope_key,
        min_deltas, parsed, deliver,
    ):
        self.identity = bytes(identity)
        self.push_tag = int(push_tag) & 0xFFFFFFFF
        self.expiry = int(expiry) & 0xFFFFFFFF
        self.scope_name = scope_name
        self.scope_key = scope_key
        self.min_deltas = bytes(min_deltas)
        self.entries = []
        for channel, kind, min_value in parsed:
            self.entries.append([channel, kind, min_value, _zero_value(min_value)])
        self.deliver = deliver


class TelemetryService:
    """Per-node telemetry registry, payload builder and repeater subscriptions."""

    def __init__(self, runtime):
        self.runtime = runtime
        self._entries = []
        self.subscriptions = {}
        self._baselines = {}
        self._sampler_timer = None

    # -- provider registration -------------------------------------------

    def _check_permission(self, permission):
        if permission is None:
            raise ValueError("telemetry permission is required")
        if isinstance(permission, bool) or not isinstance(permission, int):
            raise ValueError("telemetry permission must be a TELEM_PERM_* mask")
        if permission <= 0 or (permission & ~_ALL_PERMISSIONS):
            raise ValueError("telemetry permission must be a non-zero TELEM_PERM_* mask")
        return permission

    def _check_channel(self, channel):
        if channel is None:
            return None
        if isinstance(channel, bool) or not isinstance(channel, int):
            raise ValueError("telemetry channel must be an integer")
        if channel == TELEM_CHANNEL_SELF:
            raise ValueError("telemetry channel 1 is reserved for battery voltage")
        if channel < 2 or channel > 0xFF:
            raise ValueError("telemetry channel must be 2..255")
        return channel

    def _allocate_channel(self):
        used = set()
        for entry in self._entries:
            if entry.active and entry.channel is not None:
                used.add(entry.channel)
        for channel in range(2, 256):
            if channel not in used:
                return channel
        raise ValueError("no free telemetry channel")

    def _check_duplicate(self, channel, kind):
        for entry in self._entries:
            if not entry.active:
                continue
            if entry.channel == channel and entry.kind == kind:
                if kind is None:
                    raise ValueError(
                        "duplicate raw telemetry registration on channel %d" % channel
                    )
                raise ValueError(
                    "duplicate telemetry channel/type %d/%d" % (channel, kind)
                )

    def add_typed(self, callback, kind=None, permission=None, channel=None):
        if not callable(callback):
            raise TypeError("telemetry callback must be callable")
        if kind is None:
            raise ValueError("telemetry kind is required")
        if isinstance(kind, bool) or not isinstance(kind, int):
            raise ValueError("telemetry kind must be an upstream LPP_* constant")
        try:
            _codec.entry_size(kind)
        except ValueError:
            raise ValueError("unsupported telemetry LPP kind %r" % (kind,))
        permission = self._check_permission(permission)
        if len(self._entries) >= TELEMETRY_MAX_ENTRIES:
            raise ValueError(
                "telemetry registry is full (max %d entries)" % TELEMETRY_MAX_ENTRIES
            )
        if channel is None:
            channel = self._allocate_channel()
        else:
            channel = self._check_channel(channel)
            self._check_duplicate(channel, kind)
        entry = TelemetryEntry(
            self, channel, kind, permission, callback, False
        )
        self._entries.append(entry)
        return entry

    def add_raw(self, callback, permission=None, channel=None):
        if not callable(callback):
            raise TypeError("telemetry callback must be callable")
        permission = self._check_permission(permission)
        if len(self._entries) >= TELEMETRY_MAX_ENTRIES:
            raise ValueError(
                "telemetry registry is full (max %d entries)" % TELEMETRY_MAX_ENTRIES
            )
        if channel is not None:
            channel = self._check_channel(channel)
            self._check_duplicate(channel, None)
        entry = TelemetryEntry(
            self, channel, None, permission, callback, True
        )
        self._entries.append(entry)
        return entry

    def add(self, callback, kind=None, permission=None, channel=None):
        if kind is None:
            return self.add_raw(callback, permission=permission, channel=channel)
        return self.add_typed(
            callback, kind=kind, permission=permission, channel=channel
        )

    def remove(self, ref=None, channel=None, kind=None):
        if ref is None and channel is None and kind is None:
            return False
        removed = False
        for entry in list(self._entries):
            if ref is not None:
                if isinstance(ref, TelemetryEntry):
                    if entry is not ref:
                        continue
                elif callable(ref):
                    if entry.callback is not ref:
                        continue
                elif entry is not ref:
                    continue
            if channel is not None and entry.channel != channel:
                continue
            if kind is not None and entry.kind != kind:
                continue
            entry.active = False
            try:
                self._entries.remove(entry)
            except ValueError:
                pass
            removed = True
        return removed

    def entries(self):
        return [entry for entry in self._entries if entry.active]

    def clear(self):
        """Remove every provider and subscription owned by this node."""
        for entry in list(self._entries):
            entry.active = False
        self._entries = []
        self.subscriptions = {}
        self._cancel_sampler()

    # -- payloads ---------------------------------------------------------

    @staticmethod
    def response_budget(route, path_len=0):
        """LPP byte budget for a telemetry request response on ``route``."""
        if route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            budget = 170 - int(path_len or 0)
            return budget if budget > 0 else 0
        return LPP_BUDGET_RESPONSE

    def response_budget_for_request(self, raw):
        if not raw:
            return LPP_BUDGET_RESPONSE
        try:
            pkt = Packet(raw)
            return self.response_budget(pkt.route, len(pkt.path))
        except Exception:
            return LPP_BUDGET_RESPONSE

    def build_payload(self, permissions, budget=None):
        """Build LPP telemetry: battery first, then permitted providers."""
        if budget is None:
            budget = LPP_BUDGET_RESPONSE
        try:
            budget = int(budget)
        except Exception:
            budget = 0
        if budget < 4:
            return b""
        permissions = int(permissions or 0) & 0xFF
        rt = self.runtime
        mv = int(rt.refresh_battery() or 0)
        if mv < 0:
            mv = 0
        elif mv > 655350:
            mv = 655350
        try:
            head = _codec.encode(
                TELEM_CHANNEL_SELF, LPP_VOLTAGE, (mv // 10) / 100.0
            )
        except Exception as exc:
            rt._log_error("telemetry", exc)
            return b""
        out = bytearray(head)
        if len(out) > budget:
            return b""
        for entry in list(self._entries):
            if not entry.active:
                continue
            if (permissions & entry.permission) != entry.permission:
                continue
            if entry.raw:
                if budget - len(out) < 3:
                    continue
                try:
                    raw = entry.callback()
                except Exception as exc:
                    rt._log_error("telemetry", exc)
                    continue
                if raw is None:
                    continue
                if _is_coroutine_like(raw):
                    try:
                        raw.close()
                    except Exception:
                        pass
                    rt._log_error(
                        "telemetry",
                        TypeError("telemetry callback must be synchronous"),
                    )
                    continue
                if not isinstance(raw, (bytes, bytearray, memoryview)):
                    rt._log_error(
                        "telemetry",
                        TypeError("raw telemetry callback must return bytes or None"),
                    )
                    continue
                raw = bytes(raw)
                if not raw:
                    continue
                if _raw_uses_channel_self(raw):
                    rt._log_error(
                        "telemetry",
                        ValueError("raw telemetry cannot override channel 1"),
                    )
                    continue
                if len(out) + len(raw) > budget:
                    continue
                out.extend(raw)
                continue
            try:
                needed = _codec.entry_size(entry.kind)
            except Exception:
                continue
            if len(out) + needed > budget:
                continue
            try:
                value = entry.callback()
            except Exception as exc:
                rt._log_error("telemetry", exc)
                continue
            if value is None:
                continue
            if _is_coroutine_like(value):
                try:
                    value.close()
                except Exception:
                    pass
                rt._log_error(
                    "telemetry",
                    TypeError("telemetry callback must be synchronous"),
                )
                continue
            try:
                encoded = _codec.encode(entry.channel, entry.kind, value)
            except Exception as exc:
                rt._log_error("telemetry", exc)
                continue
            if len(out) + len(encoded) > budget:
                continue
            out.extend(encoded)
        return bytes(out)

    def build_self_payload(self):
        """Companion self-telemetry: all categories within frame limits."""
        return self.build_payload(_ALL_PERMISSIONS, LPP_BUDGET_SELF)

    # -- request handling -------------------------------------------------

    def handle_request(
        self,
        req_data,
        tag=0,
        contact=None,
        repeater=False,
        identity=None,
        permissions=0,
        scope=None,
        deliver=None,
        budget=None,
    ):
        """Single telemetry request entry point for companion/repeater paths."""
        if not req_data:
            return _NOT_HANDLED
        if self.subscriptions:
            self._prune_expired(int(self.runtime.now_seconds()) & 0xFFFFFFFF)
        data = bytes(req_data)
        req_type = data[0]
        args = data[1:]
        if req_type == REQ_TYPE_GET_TELEMETRY_DATA:
            if budget is None:
                budget = LPP_BUDGET_RESPONSE
            inverse = args[0] if len(args) >= 1 else 0
            if repeater:
                granted = evaluate_repeater_permissions(permissions, inverse)
            else:
                granted = evaluate_companion_permissions(
                    self.runtime.telemetry_modes,
                    getattr(contact, "flags", 0) if contact is not None else 0,
                    inverse,
                )
                if not (granted & TELEM_PERM_BASE):
                    return _HANDLED_NO_REPLY
            body = self.build_payload(granted, budget)
            return TelemetryOutcome.reply(
                struct.pack("<I", int(tag) & 0xFFFFFFFF) + body
            )
        if not repeater:
            return _NOT_HANDLED
        if req_type == REQ_TYPE_SUBSCRIBE:
            return self._handle_subscribe(
                args, tag, identity, permissions, scope, deliver
            )
        if req_type == REQ_TYPE_UNSUBSCRIBE:
            return self._handle_unsubscribe(args, tag, identity, permissions)
        return _NOT_HANDLED

    def _normalize_scope(self, scope):
        runtime = self.runtime
        if scope is None:
            name = str(getattr(runtime, "default_scope_name", "") or "")
            if name == "*":
                return name, b""
            key = bytes(getattr(runtime, "default_scope_key", b"") or b"")
        elif isinstance(scope, (tuple, list)):
            name = str(scope[0] if len(scope) > 0 and scope[0] is not None else "")
            key = bytes(scope[1] if len(scope) > 1 and scope[1] else b"")
        elif isinstance(scope, str):
            name = scope
            key = b""
            if name and name != "*":
                key = bytes(
                    getattr(runtime, "_regions", {}).get(name, b"") or b""
                )
            if not key and name != "*":
                key = bytes(getattr(runtime, "default_scope_key", b"") or b"")
        else:
            name = ""
            key = b""
        if name == "*":
            return name, b""
        if len(key) >= 16 and any(key[:16]):
            return name, key[:16]
        return name, b""

    def _handle_subscribe(self, args, tag, identity, permissions, scope, deliver):
        role = int(permissions or 0) & PERM_ACL_ROLE_MASK
        if role < PERM_ACL_READ_ONLY:
            return _HANDLED_NO_REPLY
        if len(args) < 8:
            return _HANDLED_NO_REPLY
        if identity is None:
            return _HANDLED_NO_REPLY
        push_tag, timeout = struct.unpack_from("<IH", args, 0)
        min_deltas_len = args[7]
        prefix = struct.pack("<I", int(tag) & 0xFFFFFFFF)
        if min_deltas_len < 3 or min_deltas_len > TELEM_MIN_DELTAS_MAX:
            return TelemetryOutcome.reply(prefix + b"\x00" * 4)
        min_deltas = bytes(args[8 : 8 + min_deltas_len]).ljust(
            min_deltas_len, b"\x00"
        )
        try:
            parsed = _parse_subscription_deltas(min_deltas)
        except Exception:
            return TelemetryOutcome.reply(prefix + b"\x00" * 4)
        if not parsed:
            return TelemetryOutcome.reply(prefix + b"\x00" * 4)
        if timeout > TELEM_SUBSCRIBE_MAX_SECS:
            timeout = TELEM_SUBSCRIBE_MAX_SECS
        scope_name, scope_key = self._normalize_scope(scope)
        if not scope_name or scope_name == "*" or not scope_key:
            return TelemetryOutcome.reply(prefix + b"\x00" * 4)
        if deliver is None:
            deliver = self._default_deliver
        expiry = (int(self.runtime.now_seconds()) + timeout) & 0xFFFFFFFF
        identity = bytes(identity)
        old = self.subscriptions.get(identity)
        baseline = {}
        if old is not None:
            for entry in old.entries:
                baseline[(entry[0], entry[1])] = entry[3]
        for entry in self._baselines.get(identity, {}).items():
            baseline.setdefault(entry[0], entry[1])
        sub = _Subscription(
            identity,
            push_tag,
            expiry,
            scope_name,
            scope_key,
            min_deltas,
            parsed,
            deliver,
        )
        for entry in sub.entries:
            key = (entry[0], entry[1])
            if key in baseline:
                entry[3] = baseline[key]
        self._baselines.pop(identity, None)
        self.subscriptions[identity] = sub
        self._ensure_sampler()
        scope_bytes = scope_name.encode("utf-8", "replace")
        return TelemetryOutcome.reply(
            prefix + struct.pack("<HH", timeout, 0) + scope_bytes
        )

    def _handle_unsubscribe(self, args, tag, identity, permissions):
        role = int(permissions or 0) & PERM_ACL_ROLE_MASK
        if role < PERM_ACL_READ_ONLY:
            return _HANDLED_NO_REPLY
        if identity is not None:
            ident = bytes(identity)
            old = self.subscriptions.pop(ident, None)
            if old is not None:
                self._baselines[ident] = {
                    (entry[0], entry[1]): entry[3] for entry in old.entries
                }
            if not self.subscriptions:
                self._cancel_sampler()
        try:
            random2 = bytes(os.urandom(2))
        except Exception:
            random2 = struct.pack(
                "<H", int(self.runtime.now_seconds()) & 0xFFFF
            )
        return TelemetryOutcome.reply(
            struct.pack("<I", int(tag) & 0xFFFFFFFF) + b"\x00" * 8 + random2
        )

    def clear_subscriber(self, identity):
        ident = bytes(identity)
        removed = self.subscriptions.pop(ident, None) is not None
        self._baselines.pop(ident, None)
        if not self.subscriptions:
            self._cancel_sampler()
        return removed

    # -- subscription sampling -------------------------------------------

    def _default_deliver(self, identity, push_tag, timestamp, lpp, scope_key):
        return self.runtime.messaging._send_response_push(
            identity,
            push_tag,
            timestamp,
            lpp,
            scope_key=scope_key,
        )

    def _register_sampler(self):
        runtime = self.runtime
        register = getattr(runtime, "_register_internal_timer", None)
        if register is None:
            return None
        return register(
            self._sample_tick, SENSOR_READ_INTERVAL_SECS, True
        )

    def _ensure_sampler(self):
        if not self.subscriptions:
            self._cancel_sampler()
            return None
        if self._sampler_timer is not None:
            return self._sampler_timer
        if not getattr(self.runtime, "started", False):
            return None
        tid = self._register_sampler()
        if tid:
            self._sampler_timer = tid
        return self._sampler_timer

    def _cancel_sampler(self):
        timer = self._sampler_timer
        if timer is None:
            return
        self._sampler_timer = None
        cancel = getattr(self.runtime, "_cancel_internal_timer", None)
        if cancel is not None:
            try:
                cancel(timer)
            except Exception:
                pass

    def _on_start(self):
        if self.subscriptions:
            self._ensure_sampler()

    def _prune_expired(self, now):
        removed = False
        for identity, sub in list(self.subscriptions.items()):
            if now > sub.expiry:
                self.subscriptions.pop(identity, None)
                removed = True
        if removed and not self.subscriptions:
            self._cancel_sampler()
        return removed

    def _subscription_changed(self, sub, values):
        changed = False
        for entry in sub.entries:
            key = (entry[0], entry[1])
            current = values.get(key)
            if current is None:
                current = _zero_value(entry[2])
            if _delta_exceeded(current, entry[3], entry[2]):
                changed = True
        if changed:
            for entry in sub.entries:
                key = (entry[0], entry[1])
                current = values.get(key)
                if current is None:
                    current = _zero_value(entry[2])
                entry[3] = current
        return changed

    def _scope_available(self, sub):
        if not sub.scope_name or sub.scope_name == "*" or not sub.scope_key:
            return False
        regions = getattr(self.runtime, "_regions", {}) or {}
        key = regions.get(sub.scope_name)
        if key is None:
            if getattr(self.runtime, "default_scope_name", "") == sub.scope_name:
                key = getattr(self.runtime, "default_scope_key", b"")
        if key is None or len(key) < 16:
            return False
        return bytes(key[:16]) == bytes(sub.scope_key[:16]) and any(key[:16])

    def _sample_tick(self):
        runtime = self.runtime
        now = int(runtime.now_seconds()) & 0xFFFFFFFF
        self._prune_expired(now)
        if not self.subscriptions:
            self._cancel_sampler()
            return
        lpp = self.build_payload(_ALL_PERMISSIONS, LPP_BUDGET_PUSH)
        for identity, sub in list(self.subscriptions.items()):
            if not self._scope_available(sub):
                continue
            values = {}
            for entry in sub.entries:
                key = (entry[0], entry[1])
                if key not in values:
                    values[key] = _wire_value(lpp, key[0], key[1])
            if not self._subscription_changed(sub, values):
                continue
            timestamp = runtime.messaging._timestamp()
            try:
                sub.deliver(
                    identity, sub.push_tag, timestamp, lpp, sub.scope_key
                )
            except Exception as exc:
                runtime._log_error("telemetry_push", exc)
        if not self.subscriptions:
            self._cancel_sampler()


def _raw_uses_channel_self(data):
    """Best-effort scan for a raw LPP entry on the reserved battery channel."""
    i = 0
    size = len(data)
    while i + 2 <= size:
        channel = data[i]
        kind = data[i + 1]
        if channel == TELEM_CHANNEL_SELF:
            return True
        if channel == 0 or kind == LPP_POLYLINE:
            return False
        info = _codec.LPP_TYPES.get(kind)
        if info is None:
            return False
        i += 2 + info[1]
    return False


def _delta_exceeded(value, previous, min_delta):
    if isinstance(min_delta, tuple):
        if not isinstance(value, tuple) or len(value) != len(min_delta):
            return False
        if not isinstance(previous, tuple) or len(previous) != len(min_delta):
            previous = tuple(0.0 for _ in min_delta)
        for i in range(len(min_delta)):
            try:
                if abs(float(value[i]) - float(previous[i])) > float(min_delta[i]):
                    return True
            except Exception:
                continue
        return False
    if isinstance(value, tuple):
        value = value[0] if value else 0.0
    if isinstance(previous, tuple):
        previous = previous[0] if previous else 0.0
    try:
        return abs(float(value) - float(previous)) > float(min_delta)
    except Exception:
        return False