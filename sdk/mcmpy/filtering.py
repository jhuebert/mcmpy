"""Composable filtering rules, static plans and policy files.

Rules are plain Python objects that can match a packet, a message or any
caller-supplied facts. Evaluation returns a decision without changing radio or
learned state. MicroPython ``re`` is the pattern engine.
"""

import time

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

import re

from . import storage
from ._constants import (
    PAYLOAD_ACK,
    PAYLOAD_ADVERT,
    PAYLOAD_ANON_REQ,
    PAYLOAD_CONTROL,
    PAYLOAD_GRP_DATA,
    PAYLOAD_GRP_TXT,
    PAYLOAD_MULTIPART,
    PAYLOAD_PATH,
    PAYLOAD_RAW_CUSTOM,
    PAYLOAD_REQ,
    PAYLOAD_RESPONSE,
    PAYLOAD_TRACE,
    PAYLOAD_TXT_MSG,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
)
from ._filter_state import (
    BloomFilter,
    BoundedTable,
    Correlator,
    RateGate,
    RotatingBloom,
    ScoreResult,
    Scorer,
    canonical_text,
    fingerprint,
    sender_text_fingerprint,
    text_fingerprint,
    token_fingerprint,
)

MISSING = object()
MAX_RULES = 128
MAX_REPLY_LEN = 512
FILE_FORMAT = 1


class MatchResult:
    FALSE = 0
    TRUE = 1
    UNKNOWN = 2


class Operator:
    IS = 1
    IN = 2
    INTERVAL = 3
    REGEX = 4
    CONTAINS = 5

    ALL = (IS, IN, INTERVAL, REGEX, CONTAINS)
    NAMES = {IS: "is", IN: "in", INTERVAL: "interval", REGEX: "regex", CONTAINS: "contains"}
    IDS = {"is": IS, "in": IN, "interval": INTERVAL, "regex": REGEX, "contains": CONTAINS}


class ActionKind:
    DROP = 1
    FORWARD = 2
    ALLOW = 3
    REPLY = 4

    ALL = (DROP, FORWARD, ALLOW, REPLY)
    NAMES = {DROP: "drop", FORWARD: "forward", ALLOW: "allow", REPLY: "reply"}
    IDS = {"drop": DROP, "forward": FORWARD, "allow": ALLOW, "reply": REPLY}


class DefaultAction:
    FORWARD = 1
    DROP = 2

    ALL = (FORWARD, DROP)
    NAMES = {FORWARD: "forward", DROP: "drop"}
    IDS = {"forward": FORWARD, "drop": DROP}


class Verdict:
    PASS = 1
    DROP = 2


class Mode:
    ENFORCE = 1
    SHADOW = 2

    ALL = (ENFORCE, SHADOW)
    NAMES = {ENFORCE: "enforce", SHADOW: "shadow"}
    IDS = {"enforce": ENFORCE, "shadow": SHADOW}


class ValueType:
    NUMBER = 1
    STRING = 2
    BOOLEAN = 3
    ANY = 4


class PartKind:
    LITERAL = 1
    MESSAGE_FIELD = 2
    CAPTURE = 3
    NODE_STATE = 4

    ALL = (LITERAL, MESSAGE_FIELD, CAPTURE, NODE_STATE)
    NAMES = {
        LITERAL: "literal",
        MESSAGE_FIELD: "message_field",
        CAPTURE: "capture",
        NODE_STATE: "node_state",
    }
    IDS = {
        "literal": LITERAL,
        "message_field": MESSAGE_FIELD,
        "capture": CAPTURE,
        "node_state": NODE_STATE,
    }


class Field:
    PAYLOAD_TYPE = 1
    ROUTE = 2
    HOPS = 3
    LENGTH = 4
    SNR = 5
    RSSI = 6
    CHANNEL = 7
    CHANNEL_HASH = 8
    SENDER = 9
    TEXT = 10
    SRC_HASH = 11
    PATH = 12
    REGION = 13
    IS_GROUP = 14
    IS_FLOOD = 15
    PAYLOAD_VERSION = 16

    ALL = (
        PAYLOAD_TYPE, ROUTE, HOPS, LENGTH, SNR, RSSI, CHANNEL, CHANNEL_HASH,
        SENDER, TEXT, SRC_HASH, PATH, REGION, IS_GROUP, IS_FLOOD,
        PAYLOAD_VERSION,
    )
    NAMES = {
        PAYLOAD_TYPE: "payload_type",
        ROUTE: "route",
        HOPS: "hops",
        LENGTH: "length",
        SNR: "snr",
        RSSI: "rssi",
        CHANNEL: "channel",
        CHANNEL_HASH: "channel_hash",
        SENDER: "sender",
        TEXT: "text",
        SRC_HASH: "src_hash",
        PATH: "path",
        REGION: "region",
        IS_GROUP: "is_group",
        IS_FLOOD: "is_flood",
        PAYLOAD_VERSION: "payload_version",
    }
    IDS = {
        "payload_type": PAYLOAD_TYPE,
        "route": ROUTE,
        "hops": HOPS,
        "length": LENGTH,
        "snr": SNR,
        "rssi": RSSI,
        "channel": CHANNEL,
        "channel_hash": CHANNEL_HASH,
        "sender": SENDER,
        "text": TEXT,
        "src_hash": SRC_HASH,
        "path": PATH,
        "region": REGION,
        "is_group": IS_GROUP,
        "is_flood": IS_FLOOD,
        "payload_version": PAYLOAD_VERSION,
    }


class NodeField:
    BATTERY_MV = 1
    UPTIME_S = 2
    NOW_S = 3
    NODE_NAME = 4

    ALL = (BATTERY_MV, UPTIME_S, NOW_S, NODE_NAME)
    NAMES = {
        BATTERY_MV: "battery_mv",
        UPTIME_S: "uptime_s",
        NOW_S: "now_s",
        NODE_NAME: "node_name",
    }
    IDS = {
        "battery_mv": BATTERY_MV,
        "uptime_s": UPTIME_S,
        "now_s": NOW_S,
        "node_name": NODE_NAME,
    }


_PAYLOAD_TYPE_NAMES = {
    PAYLOAD_REQ: "req",
    PAYLOAD_RESPONSE: "response",
    PAYLOAD_TXT_MSG: "txt",
    PAYLOAD_ACK: "ack",
    PAYLOAD_ADVERT: "advert",
    PAYLOAD_GRP_TXT: "grp_txt",
    PAYLOAD_GRP_DATA: "grp_data",
    PAYLOAD_ANON_REQ: "anon_req",
    PAYLOAD_PATH: "path",
    PAYLOAD_TRACE: "trace",
    PAYLOAD_MULTIPART: "multipart",
    PAYLOAD_CONTROL: "control",
    PAYLOAD_RAW_CUSTOM: "raw_custom",
}
_PAYLOAD_TYPE_IDS = {}
for _key, _name in _PAYLOAD_TYPE_NAMES.items():
    _PAYLOAD_TYPE_IDS[_name] = _key

_ROUTE_NAMES = {
    ROUTE_TRANSPORT_FLOOD: "transport_flood",
    ROUTE_FLOOD: "flood",
    ROUTE_DIRECT: "direct",
    ROUTE_TRANSPORT_DIRECT: "transport_direct",
}
_ROUTE_IDS = {}
for _key, _name in _ROUTE_NAMES.items():
    _ROUTE_IDS[_name] = _key


class FieldCatalog:
    """Names, value types and stable JSON names for fact fields."""

    __slots__ = ("_specs", "_names", "_next")

    def __init__(self):
        self._specs = {}
        self._names = {}
        self._next = 1000
        for field in Field.ALL:
            value_type = ValueType.ANY
            value_names = None
            if field in (
                Field.PAYLOAD_TYPE, Field.ROUTE, Field.HOPS, Field.LENGTH,
                Field.SNR, Field.RSSI, Field.CHANNEL_HASH, Field.SRC_HASH,
                Field.PAYLOAD_VERSION,
            ):
                value_type = ValueType.NUMBER
            elif field in (Field.CHANNEL, Field.SENDER, Field.TEXT, Field.PATH, Field.REGION):
                value_type = ValueType.STRING
            elif field in (Field.IS_GROUP, Field.IS_FLOOD):
                value_type = ValueType.BOOLEAN
            if field == Field.PAYLOAD_TYPE:
                value_names = (_PAYLOAD_TYPE_NAMES, _PAYLOAD_TYPE_IDS)
            elif field == Field.ROUTE:
                value_names = (_ROUTE_NAMES, _ROUTE_IDS)
            self._specs[field] = (Field.NAMES[field], value_type, value_names)
            self._names[Field.NAMES[field]] = field

    def define(self, name, value_type=ValueType.ANY, value_names=None):
        if not name or not isinstance(name, str):
            raise ValueError("field name must be a non-empty string")
        existing = self._names.get(name)
        if existing is not None:
            return existing
        field = self._next
        self._next += 1
        self._specs[field] = (name, value_type, value_names)
        self._names[name] = field
        return field

    def has(self, field):
        return field in self._specs

    def name(self, field):
        spec = self._specs.get(field)
        if spec is None:
            raise ValueError("unknown field id: %r" % (field,))
        return spec[0]

    def id(self, name):
        field = self._names.get(name)
        if field is None:
            raise ValueError("unknown field name: %r" % (name,))
        return field

    def value_type(self, field):
        spec = self._specs.get(field)
        if spec is None:
            raise ValueError("unknown field id: %r" % (field,))
        return spec[1]

    def encode_value(self, field, value):
        spec = self._specs.get(field)
        if spec is None:
            raise ValueError("unknown field id: %r" % (field,))
        value_names = spec[2]
        if value_names is not None:
            names = value_names[0]
            if value not in names:
                raise ValueError("value %r is not valid for %s" % (value, spec[0]))
            return names[value]
        return value

    def decode_value(self, field, raw):
        spec = self._specs.get(field)
        if spec is None:
            raise ValueError("unknown field id: %r" % (field,))
        value_names = spec[2]
        if value_names is not None:
            ids = value_names[1]
            if raw not in ids:
                raise ValueError("value %r is not valid for %s" % (raw, spec[0]))
            return ids[raw]
        return raw


DEFAULT_FIELDS = FieldCatalog()


class StateCatalog:
    """Stable names for node-state providers usable in reply templates."""

    __slots__ = ("_names", "_ids", "_next")

    def __init__(self):
        self._names = {}
        self._ids = {}
        self._next = 1000
        for field in NodeField.ALL:
            self._names[field] = NodeField.NAMES[field]
            self._ids[NodeField.NAMES[field]] = field

    def define(self, name):
        if not name or not isinstance(name, str):
            raise ValueError("state name must be non-empty")
        existing = self._ids.get(name)
        if existing is not None:
            return existing
        field = self._next
        self._next += 1
        self._names[field] = name
        self._ids[name] = field
        return field

    def has(self, field):
        return field in self._names

    def name(self, field):
        name = self._names.get(field)
        if name is None:
            raise ValueError("unknown node state id: %r" % (field,))
        return name

    def id(self, name):
        field = self._ids.get(name)
        if field is None:
            raise ValueError("unknown node state name: %r" % (name,))
        return field


DEFAULT_STATES = StateCatalog()


class Facts:
    """Known facts for one candidate. Missing fields evaluate as unknown."""

    __slots__ = ("_values", "_catalog")

    def __init__(self, values=None, catalog=None):
        self._values = {}
        self._catalog = catalog or DEFAULT_FIELDS
        if values:
            for field, value in values.items():
                self.set(field, value)

    def set(self, field, value):
        if not self._catalog.has(field):
            raise ValueError("unknown field id: %r" % (field,))
        if value is None:
            self._values.pop(field, None)
        else:
            self._values[field] = value
        return self

    def unset(self, field):
        self._values.pop(field, None)
        return self

    def get(self, field, default=MISSING):
        return self._values.get(field, default)

    def has(self, field):
        return field in self._values

    def copy(self):
        copy = Facts(catalog=self._catalog)
        for field, value in self._values.items():
            copy._values[field] = value
        return copy

    @classmethod
    def from_packet(cls, pkt, catalog=None):
        cat = catalog or DEFAULT_FIELDS
        facts = cls(catalog=cat)
        facts.set(Field.PAYLOAD_TYPE, pkt.payload_type)
        facts.set(Field.ROUTE, pkt.route)
        if pkt.is_flood:
            facts.set(Field.HOPS, pkt.hops)
        facts.set(Field.LENGTH, len(pkt.payload))
        facts.set(Field.SNR, pkt.snr)
        facts.set(Field.RSSI, pkt.rssi)
        facts.set(Field.IS_GROUP, pkt.is_group)
        facts.set(Field.IS_FLOOD, pkt.is_flood)
        facts.set(Field.PAYLOAD_VERSION, pkt.payload_version)
        try:
            facts.set(Field.PATH, pkt.path_text())
        except Exception:
            pass
        chash = pkt.channel_hash
        if chash is not None:
            facts.set(Field.CHANNEL_HASH, chash)
        src = pkt.src_hash
        if src is not None:
            facts.set(Field.SRC_HASH, src)
        channel = getattr(pkt, "channel", None)
        if channel is not None:
            facts.set(Field.CHANNEL, channel)
        sender = getattr(pkt, "sender", None)
        if sender is not None:
            facts.set(Field.SENDER, sender)
        text = getattr(pkt, "text", None)
        if text is not None:
            facts.set(Field.TEXT, text)
        region = getattr(pkt, "region", None)
        if region is not None:
            facts.set(Field.REGION, region)
        return facts

    @classmethod
    def from_message(cls, msg, catalog=None):
        cat = catalog or DEFAULT_FIELDS
        facts = cls(catalog=cat)
        channel = getattr(msg, "channel_name", None) or getattr(msg, "channel", None)
        if channel:
            facts.set(Field.CHANNEL, channel)
        sender = getattr(msg, "sender", None)
        if sender is not None:
            facts.set(Field.SENDER, sender)
        text = getattr(msg, "text", None)
        if text is not None:
            facts.set(Field.TEXT, text)
        facts.set(Field.LENGTH, len(text or ""))
        facts.set(Field.SNR, getattr(msg, "snr", 0.0))
        facts.set(Field.RSSI, getattr(msg, "rssi", 0))
        flooded = bool(getattr(msg, "is_flood", False))
        if flooded:
            facts.set(Field.HOPS, getattr(msg, "hops", 0))
        facts.set(Field.IS_FLOOD, flooded)
        facts.set(Field.PATH, msg.path_text() if hasattr(msg, "path_text") else "")
        return facts


class _Outcome:
    __slots__ = ("result", "captures")

    def __init__(self, result, captures=None):
        self.result = result
        self.captures = captures or {}

    def merge_captures(self, other):
        for key in other:
            self.captures[key] = other[key]


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_scalar(field, value, catalog):
    value_type = catalog.value_type(field)
    if value_type == ValueType.NUMBER:
        if not _is_number(value):
            raise TypeError("field %s requires a number" % catalog.name(field))
    elif value_type == ValueType.STRING:
        if not isinstance(value, str):
            raise TypeError("field %s requires a string" % catalog.name(field))
    elif value_type == ValueType.BOOLEAN:
        if not isinstance(value, bool):
            raise TypeError("field %s requires a boolean" % catalog.name(field))
    elif value_type == ValueType.ANY:
        if not isinstance(value, (str, int, float, bool)):
            raise TypeError("field %s requires a scalar value" % catalog.name(field))


class ValueMatch:
    """One field/operator test. Regex captures carry an optional label."""

    __slots__ = (
        "field", "operator", "value", "capture", "_compiled", "_catalog",
        "_field_name",
    )

    def __init__(self, field, operator, value, capture=None, catalog=None):
        cat = catalog or DEFAULT_FIELDS
        if not cat.has(field):
            raise ValueError("unknown field id: %r" % (field,))
        if operator not in Operator.ALL:
            raise ValueError("unsupported operator: %r" % (operator,))
        if capture is not None:
            if operator != Operator.REGEX:
                raise ValueError("only regex conditions may capture text")
            if not isinstance(capture, str) or not capture:
                raise ValueError("capture label must be a non-empty string")
        value_type = cat.value_type(field)
        if operator in (Operator.REGEX, Operator.CONTAINS):
            if value_type not in (ValueType.STRING, ValueType.ANY):
                raise TypeError("field %s cannot use text matching" % cat.name(field))
            if not isinstance(value, str):
                raise TypeError("text pattern must be a string")
            if not value:
                raise ValueError("text pattern must not be empty")
        elif operator == Operator.INTERVAL:
            if value_type != ValueType.NUMBER:
                raise TypeError("interval requires a numeric field")
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise ValueError("interval value must be [low, high]")
            lo, hi = value[0], value[1]
            if lo is not None and not _is_number(lo):
                raise TypeError("interval low endpoint must be a number or None")
            if hi is not None and not _is_number(hi):
                raise TypeError("interval high endpoint must be a number or None")
            if lo is None and hi is None:
                raise ValueError("interval needs at least one endpoint")
            if lo is not None and hi is not None and lo > hi:
                raise ValueError("interval low must not exceed high")
            value = [lo, hi]
        elif operator == Operator.IN:
            if not isinstance(value, (list, tuple)) or not value:
                raise ValueError("in value must be a non-empty list")
            checked = []
            for item in value:
                _validate_scalar(field, item, cat)
                try:
                    cat.encode_value(field, item)
                except ValueError as exc:
                    raise ValueError(str(exc))
                checked.append(item)
            value = checked
        else:
            _validate_scalar(field, value, cat)
            try:
                cat.encode_value(field, value)
            except ValueError as exc:
                raise ValueError(str(exc))
            if operator == Operator.IS and value is None:
                raise ValueError("is value must not be None")
        self.field = field
        self.operator = operator
        self.value = value
        self.capture = capture
        self._catalog = cat
        self._field_name = cat.name(field)
        if operator == Operator.REGEX:
            try:
                self._compiled = re.compile(value)
            except Exception as exc:
                raise ValueError("invalid regex %r: %s" % (value, exc))
        else:
            self._compiled = None

    def evaluate(self, facts):
        value = facts.get(self.field)
        if value is MISSING:
            return _Outcome(MatchResult.UNKNOWN)
        capture = {}
        if self.operator == Operator.IS:
            result = value == self.value
        elif self.operator == Operator.IN:
            result = value in self.value
        elif self.operator == Operator.INTERVAL:
            if not _is_number(value):
                return _Outcome(MatchResult.UNKNOWN)
            lo, hi = self.value[0], self.value[1]
            result = True
            if lo is not None and value < lo:
                result = False
            if hi is not None and value > hi:
                result = False
        elif self.operator == Operator.CONTAINS:
            if not isinstance(value, str):
                return _Outcome(MatchResult.UNKNOWN)
            result = value.find(self.value) >= 0
        else:
            if not isinstance(value, str):
                return _Outcome(MatchResult.UNKNOWN)
            matched = self._compiled.search(value)
            result = matched is not None
            if result and self.capture:
                capture[self.capture] = matched
        return _Outcome(MatchResult.TRUE if result else MatchResult.FALSE, capture)

    @classmethod
    def from_dict(cls, data, catalog=None):
        if not isinstance(data, dict):
            raise TypeError("condition must be an object")
        allowed = ("field", "operator", "value", "capture")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown condition key: %s" % key)
        if "field" not in data or "operator" not in data or "value" not in data:
            raise ValueError("condition needs field, operator and value")
        cat = catalog or DEFAULT_FIELDS
        field = cat.id(data["field"])
        operator = Operator.IDS.get(data["operator"])
        if operator is None:
            raise ValueError("unknown operator: %r" % (data["operator"],))
        raw = data["value"]
        if operator == Operator.REGEX or operator == Operator.CONTAINS:
            value = raw
        elif operator == Operator.INTERVAL:
            if not isinstance(raw, list) or len(raw) != 2:
                raise ValueError("interval value must be [low, high]")
            value = raw
        elif operator == Operator.IN:
            if not isinstance(raw, list):
                raise ValueError("in value must be a list")
            value = [cat.decode_value(field, item) for item in raw]
        else:
            value = cat.decode_value(field, raw)
        return cls(field, operator, value, data.get("capture"), catalog=cat)

    def to_dict(self):
        cat = self._catalog
        if self.operator == Operator.REGEX or self.operator == Operator.CONTAINS:
            encoded = self.value
        elif self.operator == Operator.INTERVAL:
            encoded = [self.value[0], self.value[1]]
        elif self.operator == Operator.IN:
            encoded = [cat.encode_value(self.field, item) for item in self.value]
        else:
            encoded = cat.encode_value(self.field, self.value)
        out = {
            "field": self._field_name,
            "operator": Operator.NAMES[self.operator],
            "value": encoded,
        }
        if self.capture is not None:
            out["capture"] = self.capture
        return out


class All:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = list(items)
        if not self.items:
            raise ValueError("all needs at least one condition")
        for item in self.items:
            if not hasattr(item, "evaluate") or not hasattr(item, "to_dict"):
                raise TypeError("all items must be conditions")

    def evaluate(self, facts):
        captures = {}
        unknown = False
        for item in self.items:
            outcome = item.evaluate(facts)
            if outcome.result == MatchResult.FALSE:
                return _Outcome(MatchResult.FALSE)
            if outcome.result == MatchResult.UNKNOWN:
                unknown = True
            else:
                for key in outcome.captures:
                    captures[key] = outcome.captures[key]
        if unknown:
            return _Outcome(MatchResult.UNKNOWN)
        return _Outcome(MatchResult.TRUE, captures)

    def to_dict(self):
        return {"all": [item.to_dict() for item in self.items]}


class Any:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = list(items)
        if not self.items:
            raise ValueError("any needs at least one condition")
        for item in self.items:
            if not hasattr(item, "evaluate") or not hasattr(item, "to_dict"):
                raise TypeError("any items must be conditions")

    def evaluate(self, facts):
        unknown = False
        for item in self.items:
            outcome = item.evaluate(facts)
            if outcome.result == MatchResult.TRUE:
                return outcome
            if outcome.result == MatchResult.UNKNOWN:
                unknown = True
        if unknown:
            return _Outcome(MatchResult.UNKNOWN)
        return _Outcome(MatchResult.FALSE)

    def to_dict(self):
        return {"any": [item.to_dict() for item in self.items]}


class Not:
    __slots__ = ("item",)

    def __init__(self, item):
        if not hasattr(item, "evaluate") or not hasattr(item, "to_dict"):
            raise TypeError("not needs a condition")
        self.item = item

    def evaluate(self, facts):
        outcome = self.item.evaluate(facts)
        if outcome.result == MatchResult.UNKNOWN:
            return _Outcome(MatchResult.UNKNOWN)
        if outcome.result == MatchResult.TRUE:
            return _Outcome(MatchResult.FALSE)
        return _Outcome(MatchResult.TRUE)

    def to_dict(self):
        return {"not": self.item.to_dict()}


def condition_from_dict(data, catalog=None):
    if not isinstance(data, dict):
        raise TypeError("condition must be an object")
    if "all" in data:
        if len(data) != 1 or not isinstance(data["all"], list):
            raise ValueError("invalid all condition")
        return All([condition_from_dict(item, catalog) for item in data["all"]])
    if "any" in data:
        if len(data) != 1 or not isinstance(data["any"], list):
            raise ValueError("invalid any condition")
        return Any([condition_from_dict(item, catalog) for item in data["any"]])
    if "not" in data:
        if len(data) != 1:
            raise ValueError("invalid not condition")
        return Not(condition_from_dict(data["not"], catalog))
    return ValueMatch.from_dict(data, catalog=catalog)


def _collect_captures(condition, positive=True):
    labels = []
    if isinstance(condition, ValueMatch):
        if positive and condition.capture:
            labels.append(condition.capture)
    elif isinstance(condition, All) or isinstance(condition, Any):
        for item in condition.items:
            labels.extend(_collect_captures(item, positive))
    elif isinstance(condition, Not):
        # Negated branches never publish captures.
        pass
    return labels


class TemplatePart:
    __slots__ = ("kind", "value", "group")

    def __init__(self, kind, value=None, group=0, catalog=None, state_catalog=None):
        if kind not in PartKind.ALL:
            raise ValueError("unsupported template part kind: %r" % (kind,))
        if kind == PartKind.LITERAL:
            if not isinstance(value, str):
                raise TypeError("literal part needs a string")
        elif kind == PartKind.MESSAGE_FIELD:
            cat = catalog or DEFAULT_FIELDS
            if not cat.has(value):
                raise ValueError("unknown message field id: %r" % (value,))
        elif kind == PartKind.CAPTURE:
            if not isinstance(value, str) or not value:
                raise ValueError("capture reference needs a label")
            if isinstance(group, bool) or not isinstance(group, int) or group < 0:
                raise ValueError("capture group must be an integer >= 0")
        elif kind == PartKind.NODE_STATE:
            cats = state_catalog or DEFAULT_STATES
            if not cats.has(value):
                raise ValueError("unknown node state id: %r" % (value,))
        self.kind = kind
        self.value = value
        self.group = group

    @classmethod
    def literal(cls, text):
        return cls(PartKind.LITERAL, str(text))

    @classmethod
    def message(cls, field, catalog=None):
        return cls(PartKind.MESSAGE_FIELD, field, catalog=catalog)

    @classmethod
    def capture(cls, label, group=1):
        return cls(PartKind.CAPTURE, label, group=group)

    @classmethod
    def node_state(cls, field, state_catalog=None):
        return cls(PartKind.NODE_STATE, field, state_catalog=state_catalog)

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("template part must be an object")
        allowed = ("kind", "value", "group")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown template part key: %s" % key)
        kind = PartKind.IDS.get(data.get("kind"))
        if kind is None:
            raise ValueError("unknown template part kind: %r" % (data.get("kind"),))
        cat = catalog or DEFAULT_FIELDS
        states = state_catalog or DEFAULT_STATES
        raw = data.get("value")
        if kind == PartKind.LITERAL:
            return cls(kind, raw)
        if kind == PartKind.MESSAGE_FIELD:
            field = cat.id(raw)
            return cls(kind, field, catalog=cat)
        if kind == PartKind.CAPTURE:
            return cls(kind, raw, group=data.get("group", 1))
        return cls(kind, states.id(raw), state_catalog=states)

    def to_dict(self, catalog=None, state_catalog=None):
        out = {"kind": PartKind.NAMES[self.kind]}
        if self.kind == PartKind.LITERAL:
            out["value"] = self.value
        elif self.kind == PartKind.MESSAGE_FIELD:
            out["value"] = (catalog or DEFAULT_FIELDS).name(self.value)
        elif self.kind == PartKind.CAPTURE:
            out["value"] = self.value
            out["group"] = self.group
        else:
            out["value"] = (state_catalog or DEFAULT_STATES).name(self.value)
        return out


class ReplyTemplate:
    __slots__ = ("parts", "cooldown_s")

    def __init__(self, parts, cooldown_s=0):
        self.parts = list(parts)
        if not self.parts:
            raise ValueError("reply template needs at least one part")
        for part in self.parts:
            if not isinstance(part, TemplatePart):
                raise TypeError("reply parts must be TemplatePart objects")
        if isinstance(cooldown_s, bool) or not isinstance(cooldown_s, int) or cooldown_s < 0:
            raise ValueError("cooldown_s must be an integer >= 0")
        self.cooldown_s = cooldown_s

    @classmethod
    def from_text(cls, text, cooldown_s=0):
        if not isinstance(text, str) or not text:
            raise ValueError("reply text must be non-empty")
        return cls([TemplatePart.literal(text)], cooldown_s)

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("reply template must be an object")
        allowed = ("parts", "cooldown_s")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown reply key: %s" % key)
        parts = data.get("parts")
        if not isinstance(parts, list):
            raise ValueError("reply parts must be a list")
        return cls(
            [TemplatePart.from_dict(p, catalog, state_catalog) for p in parts],
            data.get("cooldown_s", 0),
        )

    def to_dict(self, catalog=None, state_catalog=None):
        return {
            "parts": [part.to_dict(catalog, state_catalog) for part in self.parts],
            "cooldown_s": self.cooldown_s,
        }

    def capture_labels(self):
        labels = []
        for part in self.parts:
            if part.kind == PartKind.CAPTURE:
                labels.append(part.value)
        return labels

    def render(self, facts, captures=None, state_values=None, catalog=None, state_catalog=None):
        captures = captures or {}
        state_values = state_values or {}
        cat = catalog or DEFAULT_FIELDS
        states = state_catalog or DEFAULT_STATES
        pieces = []
        for part in self.parts:
            if part.kind == PartKind.LITERAL:
                pieces.append(part.value)
                continue
            if part.kind == PartKind.MESSAGE_FIELD:
                value = facts.get(part.value) if facts is not None else MISSING
                if value is MISSING or value is None:
                    return None
                pieces.append(str(value))
                continue
            if part.kind == PartKind.CAPTURE:
                matched = captures.get(part.value)
                if matched is None:
                    return None
                try:
                    value = matched.group(part.group)
                except Exception:
                    return None
                if value is None:
                    return None
                pieces.append(str(value))
                continue
            state = state_values.get(part.value, MISSING)
            if state is MISSING:
                state = state_values.get(states.name(part.value), MISSING)
            if state is MISSING:
                return None
            if callable(state):
                try:
                    state = state()
                except Exception:
                    return None
            if state is None:
                return None
            pieces.append(str(state))
        rendered = "".join(pieces)
        if len(rendered) > MAX_REPLY_LEN:
            rendered = rendered[:MAX_REPLY_LEN]
        return rendered


class Action:
    __slots__ = ("kind", "reason", "reply")

    def __init__(self, kind, reason="", reply=None):
        if kind not in ActionKind.ALL:
            raise ValueError("unsupported action kind: %r" % (kind,))
        if not isinstance(reason, str):
            raise TypeError("reason must be a string")
        if kind == ActionKind.REPLY:
            if not isinstance(reply, ReplyTemplate):
                raise TypeError("reply action requires a ReplyTemplate")
        elif reply is not None:
            raise ValueError("reply settings are only valid for reply actions")
        self.kind = kind
        self.reason = reason
        self.reply = reply

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("action must be an object")
        allowed = ("kind", "reason", "reply")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown action key: %s" % key)
        kind = ActionKind.IDS.get(data.get("kind"))
        if kind is None:
            raise ValueError("unknown action kind: %r" % (data.get("kind"),))
        reply = data.get("reply")
        if reply is not None:
            reply = ReplyTemplate.from_dict(reply, catalog, state_catalog)
        return cls(kind, data.get("reason", ""), reply)

    def to_dict(self, catalog=None, state_catalog=None):
        out = {"kind": ActionKind.NAMES[self.kind]}
        if self.reason:
            out["reason"] = self.reason
        if self.reply is not None:
            out["reply"] = self.reply.to_dict(catalog, state_catalog)
        return out


class Rule:
    __slots__ = ("id", "enabled", "when", "then")

    def __init__(self, rule_id, when, then, enabled=True):
        if not isinstance(rule_id, str) or not rule_id:
            raise ValueError("rule id must be a non-empty string")
        if len(rule_id) > 64:
            raise ValueError("rule id is too long")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        if not hasattr(when, "evaluate") or not hasattr(when, "to_dict"):
            raise TypeError("when must be a condition")
        if not isinstance(then, Action):
            raise TypeError("then must be an Action")
        labels = _collect_captures(when)
        unique = {}
        for label in labels:
            if label in unique:
                raise ValueError("duplicate capture label: %s" % label)
            unique[label] = True
        if then.reply is not None:
            for label in then.reply.capture_labels():
                if label not in unique:
                    raise ValueError("reply references unknown capture: %s" % label)
        self.id = rule_id
        self.enabled = enabled
        self.when = when
        self.then = then

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("rule must be an object")
        allowed = ("id", "enabled", "when", "then")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown rule key: %s" % key)
        if "when" not in data or "then" not in data:
            raise ValueError("rule needs when and then")
        when = condition_from_dict(data["when"], catalog)
        then = Action.from_dict(data["then"], catalog, state_catalog)
        return cls(data.get("id"), when, then, data.get("enabled", True))

    def to_dict(self, catalog=None, state_catalog=None):
        return {
            "id": self.id,
            "enabled": self.enabled,
            "when": self.when.to_dict(),
            "then": self.then.to_dict(catalog, state_catalog),
        }


class FilterPolicy:
    """One ordered first-match rule document."""

    __slots__ = ("enabled", "default", "mode", "rules", "_catalog", "_state_catalog")

    def __init__(self, enabled=True, default=DefaultAction.FORWARD, mode=Mode.ENFORCE,
                 rules=None, catalog=None, state_catalog=None):
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        if default not in DefaultAction.ALL:
            raise ValueError("unsupported default action: %r" % (default,))
        if mode not in Mode.ALL:
            raise ValueError("unsupported mode: %r" % (mode,))
        self.enabled = enabled
        self.default = default
        self.mode = mode
        self.rules = list(rules or [])
        self._catalog = catalog or DEFAULT_FIELDS
        self._state_catalog = state_catalog or DEFAULT_STATES
        self.validate()

    def validate(self):
        if len(self.rules) > MAX_RULES:
            raise ValueError("too many rules: %d" % len(self.rules))
        seen = {}
        for rule in self.rules:
            if not isinstance(rule, Rule):
                raise TypeError("rules must contain Rule objects")
            if rule.id in seen:
                raise ValueError("duplicate rule id: %s" % rule.id)
            seen[rule.id] = True
        return self

    @classmethod
    def default_policy(cls):
        return cls()

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("policy must be an object")
        allowed = ("enabled", "default", "mode", "rules")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown policy key: %s" % key)
        default = DefaultAction.IDS.get(data.get("default", "forward"))
        if default is None:
            raise ValueError("unknown default action: %r" % (data.get("default"),))
        mode = Mode.IDS.get(data.get("mode", "enforce"))
        if mode is None:
            raise ValueError("unknown mode: %r" % (data.get("mode"),))
        rules_raw = data.get("rules", [])
        if not isinstance(rules_raw, list):
            raise ValueError("rules must be a list")
        rules = [
            Rule.from_dict(item, catalog, state_catalog) for item in rules_raw
        ]
        return cls(data.get("enabled", True), default, mode, rules, catalog, state_catalog)

    def to_dict(self):
        return {
            "enabled": self.enabled,
            "default": DefaultAction.NAMES[self.default],
            "mode": Mode.NAMES[self.mode],
            "rules": [rule.to_dict(self._catalog, self._state_catalog) for rule in self.rules],
        }

    def evaluate(self, facts):
        return FilterPlan([self], default=self.default, mode=self.mode).evaluate(facts)


class Decision:
    """Result of evaluating a plan. It never applies effects by itself."""

    __slots__ = (
        "matched", "rule_id", "source", "verdict", "kind", "reason",
        "replies", "captures", "adaptive_exempt", "enforce", "default",
        "errors",
    )

    def __init__(self):
        self.matched = False
        self.rule_id = None
        self.source = None
        self.verdict = Verdict.PASS
        self.kind = None
        self.reason = ""
        self.replies = []
        self.captures = {}
        self.adaptive_exempt = False
        self.enforce = True
        self.default = None
        self.errors = []

    def is_drop(self):
        return self.enforce and self.verdict == Verdict.DROP

    def is_allow(self):
        return self.enforce and self.adaptive_exempt


def _now_us():
    if hasattr(time, "ticks_us"):
        return time.ticks_us()
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms() * 1000
    return int(time.monotonic() * 1000000)


def _diff_us(start, end):
    if hasattr(time, "ticks_diff") and hasattr(time, "ticks_us"):
        return time.ticks_diff(end, start)
    return end - start


class FilterPlan:
    """Ordered policies from several sources compiled into one matching plan."""

    __slots__ = ("entries", "default", "mode", "_catalog", "_state_catalog", "stats")

    def __init__(self, sources=(), default=DefaultAction.FORWARD, mode=Mode.ENFORCE,
                 catalog=None, state_catalog=None):
        if default not in DefaultAction.ALL:
            raise ValueError("unsupported default action: %r" % (default,))
        if mode not in Mode.ALL:
            raise ValueError("unsupported mode: %r" % (mode,))
        self.default = default
        self.mode = mode
        self._catalog = catalog or DEFAULT_FIELDS
        self._state_catalog = state_catalog or DEFAULT_STATES
        self.entries = []
        self.stats = {}
        for source in sources:
            source_name = None
            policy = source
            if isinstance(source, (list, tuple)):
                if len(source) != 2:
                    raise ValueError("source must be (name, policy)")
                source_name, policy = source
            if not isinstance(policy, FilterPolicy):
                raise TypeError("plan sources must be policies")
            if not policy.enabled:
                continue
            for rule in policy.rules:
                self.entries.append((source_name, policy.mode, rule))
                if rule.id not in self.stats:
                    self.stats[rule.id] = [0, 0, 0, 0]

    def evaluate(self, facts):
        decision = Decision()
        decision.default = self.default
        for source_name, source_mode, rule in self.entries:
            if not rule.enabled:
                continue
            started = _now_us()
            try:
                outcome = rule.when.evaluate(facts)
            except Exception as exc:
                decision.errors.append((rule.id, repr(exc)))
                continue
            elapsed = _diff_us(started, _now_us())
            stat = self.stats.get(rule.id)
            if stat is not None:
                stat[0] += 1
                stat[2] += elapsed
                if elapsed > stat[3]:
                    stat[3] = elapsed
            if outcome.result != MatchResult.TRUE:
                continue
            if stat is not None:
                stat[1] += 1
            decision.matched = True
            decision.rule_id = rule.id
            decision.source = source_name
            decision.kind = rule.then.kind
            decision.reason = rule.then.reason
            decision.captures = outcome.captures
            decision.enforce = source_mode == Mode.ENFORCE
            if rule.then.kind == ActionKind.DROP:
                decision.verdict = Verdict.DROP
            else:
                decision.verdict = Verdict.PASS
                if rule.then.kind == ActionKind.ALLOW:
                    decision.adaptive_exempt = True
                elif rule.then.kind == ActionKind.REPLY:
                    decision.replies.append(rule.then.reply)
            return decision
        if self.default == DefaultAction.DROP:
            decision.verdict = Verdict.DROP
        decision.enforce = self.mode == Mode.ENFORCE
        return decision


class FilterFile:
    """One JSON policy file with an envelope, independent of Config."""

    __slots__ = ("path", "kind", "model_cls", "catalog", "state_catalog")

    def __init__(self, path, kind, model_cls=None, catalog=None, state_catalog=None):
        if not path or not isinstance(path, str):
            raise ValueError("filter file path is required")
        if not kind or not isinstance(kind, str):
            raise ValueError("filter file kind is required")
        self.path = path
        self.kind = kind
        self.model_cls = model_cls or FilterPolicy
        self.catalog = catalog or DEFAULT_FIELDS
        self.state_catalog = state_catalog or DEFAULT_STATES

    def _decode(self, text):
        envelope = json.loads(text)
        if not isinstance(envelope, dict):
            raise ValueError("filter file must contain an object")
        allowed = ("kind", "format", "document")
        for key in envelope:
            if key not in allowed:
                raise ValueError("unknown filter file key: %s" % key)
        if envelope.get("kind") != self.kind:
            raise ValueError("filter file kind mismatch: %r" % (envelope.get("kind"),))
        if envelope.get("format") != FILE_FORMAT:
            raise ValueError("unsupported filter file format: %r" % (envelope.get("format"),))
        document = envelope.get("document")
        return self.model_cls.from_dict(
            document,
            catalog=self.catalog,
            state_catalog=self.state_catalog,
        )

    def load(self):
        saw_file = False
        last_error = None
        for candidate in (self.path, self.path + ".bak"):
            if not storage.exists(candidate):
                continue
            saw_file = True
            try:
                return self._decode(storage.read_file(candidate).decode())
            except Exception as exc:
                last_error = exc
        if saw_file:
            raise ValueError("invalid filter file %s: %s" % (self.path, last_error))
        default = getattr(self.model_cls, "default_policy", None)
        if default is None:
            return self.model_cls()
        return default()

    def save(self, model):
        if hasattr(model, "validate"):
            model.validate()
        document = model.to_dict()
        envelope = {
            "kind": self.kind,
            "format": FILE_FORMAT,
            "document": document,
        }
        data = json.dumps(envelope).encode() + b"\n"
        return storage.atomic_write(self.path, data)


def evaluate(policy_or_plan, facts):
    """Evaluate a FilterPolicy or FilterPlan against facts."""
    if isinstance(policy_or_plan, FilterPlan):
        return policy_or_plan.evaluate(facts)
    if isinstance(policy_or_plan, FilterPolicy):
        return policy_or_plan.evaluate(facts)
    raise TypeError("expected FilterPolicy or FilterPlan")


__all__ = [
    "Action",
    "ActionKind",
    "All",
    "Any",
    "BloomFilter",
    "BoundedTable",
    "Correlator",
    "Decision",
    "DefaultAction",
    "Facts",
    "Field",
    "FieldCatalog",
    "FilterFile",
    "FilterPlan",
    "FilterPolicy",
    "MAX_REPLY_LEN",
    "MAX_RULES",
    "MISSING",
    "MatchResult",
    "Mode",
    "NodeField",
    "Not",
    "Operator",
    "PartKind",
    "RateGate",
    "ReplyTemplate",
    "RotatingBloom",
    "Rule",
    "ScoreResult",
    "Scorer",
    "StateCatalog",
    "TemplatePart",
    "ValueMatch",
    "ValueType",
    "Verdict",
    "canonical_text",
    "condition_from_dict",
    "evaluate",
    "fingerprint",
    "sender_text_fingerprint",
    "text_fingerprint",
    "token_fingerprint",
]