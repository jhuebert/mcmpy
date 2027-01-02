"""Composable filtering rules, static plans and policy files.

Rules are plain Python objects that can match a packet, a message or any
caller-supplied facts. Evaluation returns a decision without changing radio or
learned state. MicroPython ``re`` is the pattern engine.
"""

import hashlib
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
    _ticks_ms,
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


def _name_ids(names):
    ids = {}
    for value, name in names.items():
        ids[name] = value
    return ids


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

    NAMES = {IS: "is", IN: "in", INTERVAL: "interval", REGEX: "regex", CONTAINS: "contains"}
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class ActionKind:
    DROP = 1
    FORWARD = 2
    ALLOW = 3
    REPLY = 4
    PASS = 5
    CLAIM = 6

    ALL = (DROP, FORWARD, ALLOW, REPLY)
    NAMES = {
        DROP: "drop",
        FORWARD: "forward",
        ALLOW: "allow",
        REPLY: "reply",
        PASS: "pass",
        CLAIM: "claim",
    }
    IDS = _name_ids(NAMES)



class Events:
    DEVICE_RX = 1
    DEVICE_TX = 2
    DEVICE_ADVERT = 3
    RX = 4
    TX = 5
    MESSAGE = 6
    ADVERT = 7
    REQUEST = 8
    RESPONSE = 9
    ACK = 10
    PATH = 11
    TRACE = 12
    CONTROL = 13
    COMMAND = 14
    DECISION = 15
    PACKET_OUTCOME = 16

    NAMES = {
        DEVICE_RX: "device.rx",
        DEVICE_TX: "device.tx",
        DEVICE_ADVERT: "device.advert",
        RX: "node.rx",
        TX: "node.tx",
        MESSAGE: "message",
        ADVERT: "advert",
        REQUEST: "request",
        RESPONSE: "response",
        ACK: "ack",
        PATH: "path",
        TRACE: "trace",
        CONTROL: "control",
        COMMAND: "command",
        DECISION: "decision",
        PACKET_OUTCOME: "packet.outcome",
    }
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class Stages:
    ADMIT = 101
    RELAY = 102

    NAMES = {ADMIT: "admit", RELAY: "relay"}
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class ValueType:
    NUMBER = 1
    STRING = 2
    BOOLEAN = 3
    ANY = 4
    BYTES = 5
    LIST = 6


class DefaultAction:
    FORWARD = 1
    DROP = 2

    NAMES = {FORWARD: "forward", DROP: "drop"}
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class Verdict:
    PASS = 1
    DROP = 2


class Mode:
    ENFORCE = 1
    SHADOW = 2

    NAMES = {ENFORCE: "enforce", SHADOW: "shadow"}
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class PartKind:
    LITERAL = 1
    MESSAGE_FIELD = 2
    CAPTURE = 3
    NODE_STATE = 4

    NAMES = {
        LITERAL: "literal",
        MESSAGE_FIELD: "message_field",
        CAPTURE: "capture",
        NODE_STATE: "node_state",
    }
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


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
    MESSAGE_KIND = 17
    MESSAGE_PUBKEY = 18
    MESSAGE_TXT_TYPE = 19
    MESSAGE_CONTACT = 20
    ADVERT_VERIFIED = 21
    ADVERT_TYPE = 22
    ADVERT_NAME = 23
    ADVERT_PUBKEY = 24
    ADVERT_HAS_LOCATION = 25
    REQUEST_TYPE = 26
    REQUEST_DATA = 27
    REQUEST_ANON = 28
    REQUEST_PEER = 29
    RESPONSE_KIND = 30
    RESPONSE_DATA = 31
    RESPONSE_MATCHED = 32
    ACK_MATCHED = 33
    ACK_PEER = 34
    PATH_PEER = 35
    CONTROL_TYPE = 36
    CONTROL_DATA = 37
    TRACE_TAG = 38
    COMMAND_NAME = 39
    COMMAND_ARGS = 40
    COMMAND_ROLE = 41
    DECISION_STAGE = 42
    DECISION_RULE = 43
    DECISION_SOURCE = 44
    DECISION_VERDICT = 45
    DECISION_EFFECT = 46
    DECISION_ENFORCE = 47
    NODE_BATTERY_MV = 48
    NODE_UPTIME_S = 49
    NODE_NOW_S = 50
    NODE_NOW_MIN = 51
    PACKET_ORIGIN = 52
    PACKET_PAYLOAD = 53
    MESSAGE_DATA = 54
    PACKET_HASH = 55
    PACKET_PATH_HASH_SIZE = 56
    PACKET_PATH_BYTES = 57

    NAMES = {
        PAYLOAD_TYPE: "packet.payload_type",
        ROUTE: "packet.route",
        HOPS: "packet.hops",
        LENGTH: "packet.length",
        SNR: "packet.snr",
        RSSI: "packet.rssi",
        CHANNEL: "message.channel",
        CHANNEL_HASH: "packet.channel_hash",
        SENDER: "message.sender",
        TEXT: "message.text",
        SRC_HASH: "packet.src_hash",
        PATH: "packet.path",
        REGION: "packet.region",
        IS_GROUP: "packet.is_group",
        IS_FLOOD: "packet.is_flood",
        PAYLOAD_VERSION: "packet.payload_version",
        MESSAGE_KIND: "message.kind",
        MESSAGE_PUBKEY: "message.pubkey",
        MESSAGE_TXT_TYPE: "message.txt_type",
        MESSAGE_CONTACT: "message.contact",
        ADVERT_VERIFIED: "advert.verified",
        ADVERT_TYPE: "advert.type",
        ADVERT_NAME: "advert.name",
        ADVERT_PUBKEY: "advert.pubkey",
        ADVERT_HAS_LOCATION: "advert.has_location",
        REQUEST_TYPE: "request.type",
        REQUEST_DATA: "request.data",
        REQUEST_ANON: "request.anon",
        REQUEST_PEER: "request.peer",
        RESPONSE_KIND: "response.kind",
        RESPONSE_DATA: "response.data",
        RESPONSE_MATCHED: "response.matched",
        ACK_MATCHED: "ack.matched",
        ACK_PEER: "ack.peer",
        PATH_PEER: "path.peer",
        CONTROL_TYPE: "control.type",
        CONTROL_DATA: "control.data",
        TRACE_TAG: "trace.tag",
        COMMAND_NAME: "command.name",
        COMMAND_ARGS: "command.args",
        COMMAND_ROLE: "command.role",
        DECISION_STAGE: "decision.stage",
        DECISION_RULE: "decision.rule",
        DECISION_SOURCE: "decision.source",
        DECISION_VERDICT: "decision.verdict",
        DECISION_EFFECT: "decision.effect",
        DECISION_ENFORCE: "decision.enforce",
        NODE_BATTERY_MV: "node.battery_mv",
        NODE_UPTIME_S: "node.uptime_s",
        NODE_NOW_S: "node.now_s",
        NODE_NOW_MIN: "node.now_min",
        PACKET_ORIGIN: "packet.origin",
        PACKET_PAYLOAD: "packet.payload",
        MESSAGE_DATA: "message.data",
        PACKET_HASH: "packet.hash",
        PACKET_PATH_HASH_SIZE: "packet.path_hash_size",
        PACKET_PATH_BYTES: "packet.path_bytes",
    }
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


class NodeField:
    BATTERY_MV = 1
    UPTIME_S = 2
    NOW_S = 3
    NODE_NAME = 4

    NAMES = {
        BATTERY_MV: "battery_mv",
        UPTIME_S: "uptime_s",
        NOW_S: "now_s",
        NODE_NAME: "node_name",
    }
    ALL = tuple(NAMES)
    IDS = _name_ids(NAMES)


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


_PACKET_EVENTS = (
    Events.DEVICE_RX, Events.DEVICE_TX, Events.RX, Events.TX,
    Stages.ADMIT, Stages.RELAY,
)
_DECODED_EVENTS = (Events.RX, Events.TX, Stages.RELAY)


_BUILTIN_FIELD_GROUPS = (
    (
        (
            Field.PAYLOAD_TYPE, Field.ROUTE, Field.HOPS, Field.LENGTH,
            Field.SNR, Field.RSSI, Field.CHANNEL_HASH, Field.SRC_HASH,
            Field.PAYLOAD_VERSION, Field.PACKET_PATH_HASH_SIZE,
        ),
        ValueType.NUMBER,
        _PACKET_EVENTS,
    ),
    ((Field.PATH, Field.REGION), ValueType.STRING, _PACKET_EVENTS),
    ((Field.IS_GROUP, Field.IS_FLOOD), ValueType.BOOLEAN, _PACKET_EVENTS),
    (
        (
            Field.PACKET_ORIGIN, Field.PACKET_PAYLOAD, Field.PACKET_HASH,
            Field.PACKET_PATH_BYTES,
        ),
        ValueType.BYTES,
        _PACKET_EVENTS,
    ),
    (
        (Field.CHANNEL, Field.SENDER, Field.TEXT),
        ValueType.STRING,
        _DECODED_EVENTS + (Events.MESSAGE,),
    ),
    (
        (Field.MESSAGE_KIND, Field.MESSAGE_CONTACT),
        ValueType.STRING,
        (Events.MESSAGE,),
    ),
    ((Field.MESSAGE_TXT_TYPE,), ValueType.NUMBER, (Events.MESSAGE,)),
    (
        (Field.MESSAGE_PUBKEY, Field.MESSAGE_DATA),
        ValueType.BYTES,
        (Events.MESSAGE,),
    ),
    (
        (Field.ADVERT_TYPE,),
        ValueType.NUMBER,
        (Events.ADVERT, Events.DEVICE_ADVERT),
    ),
    (
        (Field.ADVERT_NAME,),
        ValueType.STRING,
        (Events.ADVERT, Events.DEVICE_ADVERT),
    ),
    (
        (Field.ADVERT_PUBKEY,),
        ValueType.BYTES,
        (Events.ADVERT, Events.DEVICE_ADVERT),
    ),
    (
        (Field.ADVERT_VERIFIED, Field.ADVERT_HAS_LOCATION),
        ValueType.BOOLEAN,
        (Events.ADVERT, Events.DEVICE_ADVERT),
    ),
    ((Field.REQUEST_TYPE,), ValueType.ANY, (Events.REQUEST,)),
    (
        (Field.REQUEST_DATA, Field.REQUEST_PEER),
        ValueType.BYTES,
        (Events.REQUEST,),
    ),
    ((Field.REQUEST_ANON,), ValueType.BOOLEAN, (Events.REQUEST,)),
    ((Field.RESPONSE_KIND,), ValueType.STRING, (Events.RESPONSE,)),
    ((Field.RESPONSE_DATA,), ValueType.BYTES, (Events.RESPONSE,)),
    ((Field.RESPONSE_MATCHED,), ValueType.BOOLEAN, (Events.RESPONSE,)),
    ((Field.ACK_MATCHED,), ValueType.BOOLEAN, (Events.ACK,)),
    ((Field.ACK_PEER,), ValueType.BYTES, (Events.ACK,)),
    ((Field.PATH_PEER,), ValueType.BYTES, (Events.PATH,)),
    ((Field.CONTROL_TYPE,), ValueType.ANY, (Events.CONTROL,)),
    ((Field.CONTROL_DATA,), ValueType.BYTES, (Events.CONTROL,)),
    ((Field.TRACE_TAG,), ValueType.NUMBER, (Events.TRACE,)),
    (
        (Field.COMMAND_NAME, Field.COMMAND_ARGS, Field.COMMAND_ROLE),
        ValueType.STRING,
        (Events.COMMAND,),
    ),
    (
        (
            Field.DECISION_STAGE, Field.DECISION_RULE, Field.DECISION_SOURCE,
            Field.DECISION_VERDICT, Field.DECISION_EFFECT,
        ),
        ValueType.STRING,
        (Events.DECISION,),
    ),
    ((Field.DECISION_ENFORCE,), ValueType.BOOLEAN, (Events.DECISION,)),
    (
        (
            Field.NODE_BATTERY_MV, Field.NODE_UPTIME_S, Field.NODE_NOW_S,
            Field.NODE_NOW_MIN,
        ),
        ValueType.NUMBER,
        None,
    ),
)


class FieldCatalog:
    """Names, value types, event availability and stable JSON names."""

    __slots__ = ("_specs", "_names", "_next")

    def __init__(self):
        self._specs = {}
        self._names = {}
        self._next = 1000
        for fields, value_type, events in _BUILTIN_FIELD_GROUPS:
            for field in fields:
                value_names = None
                if field == Field.PAYLOAD_TYPE:
                    value_names = (_PAYLOAD_TYPE_NAMES, _PAYLOAD_TYPE_IDS)
                elif field == Field.ROUTE:
                    value_names = (_ROUTE_NAMES, _ROUTE_IDS)
                self._specs[field] = (
                    Field.NAMES[field], value_type, value_names, events,
                )
        for field in Field.ALL:
            self._names[Field.NAMES[field]] = field

    def define(self, name, value_type=ValueType.ANY, value_names=None, events=None):
        if not name or not isinstance(name, str):
            raise ValueError("field name must be a non-empty string")
        existing = self._names.get(name)
        if existing is not None:
            return existing
        field = self._next
        self._next += 1
        self._specs[field] = (name, value_type, value_names, events)
        self._names[name] = field
        return field

    def has(self, field):
        return field in self._specs

    def allowed_on(self, field, event_id):
        spec = self._specs.get(field)
        if spec is None:
            raise ValueError("unknown field id: %r" % (field,))
        events = spec[3]
        return events is None or event_id in events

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
        if spec[1] == ValueType.BYTES and isinstance(value, (bytes, bytearray)):
            return bytes(value).hex()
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
        if spec[1] == ValueType.BYTES and isinstance(raw, str):
            try:
                return bytes.fromhex(raw)
            except Exception:
                raise ValueError("value for %s must be hex bytes" % spec[0])
        return raw


DEFAULT_FIELDS = FieldCatalog()


class Descriptor:
    """Static description of an event or decision stage."""

    __slots__ = ("key", "name", "scope", "effects", "source")

    def __init__(self, key, name, scope, effects=(), source=""):
        self.key = key
        self.name = name
        self.scope = scope
        self.effects = tuple(effects)
        self.source = source

    def allows(self, effect):
        return effect in self.effects

    def to_dict(self, fields):
        return {
            "key": self.key,
            "name": self.name,
            "scope": self.scope,
            "effects": [ActionKind.NAMES[e] for e in self.effects],
            "source": self.source,
            "fields": [
                {
                    "id": f,
                    "name": fields.name(f),
                    "type": fields.value_type(f),
                }
                for f in fields._specs
                if fields.allowed_on(f, self.key)
            ],
        }


EVENT_DESCRIPTORS = {
    Events.DEVICE_RX: Descriptor(
        Events.DEVICE_RX, "device.rx", "device", source="Packet"
    ),
    Events.DEVICE_TX: Descriptor(
        Events.DEVICE_TX, "device.tx", "device", source="Packet"
    ),
    Events.DEVICE_ADVERT: Descriptor(
        Events.DEVICE_ADVERT, "device.advert", "device", source="Advert"
    ),
    Events.RX: Descriptor(
        Events.RX, "node.rx", "node", source="Packet"
    ),
    Events.TX: Descriptor(
        Events.TX, "node.tx", "node", source="Packet"
    ),
    Events.MESSAGE: Descriptor(
        Events.MESSAGE, "message", "node", (ActionKind.REPLY,), source="Message"
    ),
    Events.ADVERT: Descriptor(
        Events.ADVERT, "advert", "node", source="Advert"
    ),
    Events.REQUEST: Descriptor(
        Events.REQUEST, "request", "node", (ActionKind.CLAIM,), source="dict"
    ),
    Events.RESPONSE: Descriptor(
        Events.RESPONSE, "response", "node", source="dict"
    ),
    Events.ACK: Descriptor(Events.ACK, "ack", "node", source="dict"),
    Events.PATH: Descriptor(Events.PATH, "path", "node", source="dict"),
    Events.TRACE: Descriptor(Events.TRACE, "trace", "node", source="dict"),
    Events.CONTROL: Descriptor(
        Events.CONTROL, "control", "node", source="dict"
    ),
    Events.COMMAND: Descriptor(
        Events.COMMAND, "command", "node", (ActionKind.REPLY,), source="Command"
    ),
    Events.DECISION: Descriptor(
        Events.DECISION, "decision", "node", source="Decision"
    ),
    Events.PACKET_OUTCOME: Descriptor(
        Events.PACKET_OUTCOME, "packet.outcome", "device", source="dict"
    ),
}

STAGE_DESCRIPTORS = {
    Stages.ADMIT: Descriptor(
        Stages.ADMIT, "admit", "node",
        (ActionKind.DROP, ActionKind.PASS, ActionKind.FORWARD, ActionKind.ALLOW),
        "Packet",
    ),
    Stages.RELAY: Descriptor(
        Stages.RELAY, "relay", "node",
        (ActionKind.DROP, ActionKind.FORWARD, ActionKind.ALLOW),
        "Packet",
    ),
}


def event_descriptor(event):
    desc = EVENT_DESCRIPTORS.get(event)
    if desc is None:
        raise ValueError("unknown event: %r" % (event,))
    return desc


def stage_descriptor(stage):
    desc = STAGE_DESCRIPTORS.get(stage)
    if desc is None:
        raise ValueError("unknown stage: %r" % (stage,))
    return desc


def export_catalog(fields=None, states=None):
    fields = fields or DEFAULT_FIELDS
    states = states or DEFAULT_STATES
    return {
        "events": [desc.to_dict(fields) for desc in EVENT_DESCRIPTORS.values()],
        "stages": [desc.to_dict(fields) for desc in STAGE_DESCRIPTORS.values()],
        "operators": [
            {"id": op, "name": Operator.NAMES[op]} for op in Operator.ALL
        ],
        "effects": [
            {"id": eff, "name": ActionKind.NAMES[eff]}
            for eff in ActionKind.ALL + (ActionKind.PASS, ActionKind.CLAIM)
        ],
        "states": [
            {"id": sid, "name": states.name(sid)}
            for sid in states._names
        ],
        "templates": [PartKind.NAMES[k] for k in PartKind.ALL],
    }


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
        try:
            facts.set(Field.PACKET_PAYLOAD, bytes(pkt.payload))
        except Exception:
            pass
        try:
            facts.set(Field.PACKET_HASH, bytes(pkt.packet_hash))
        except Exception:
            pass
        try:
            facts.set(Field.PACKET_PATH_HASH_SIZE, int(pkt.path_hash_size))
        except Exception:
            pass
        try:
            facts.set(Field.PACKET_PATH_BYTES, bytes(pkt.path))
        except Exception:
            pass
        if pkt.payload_type == PAYLOAD_ADVERT and len(pkt.payload) >= 32:
            facts.set(Field.PACKET_ORIGIN, bytes(pkt.payload[:32]))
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
        kind = getattr(msg, "kind", None)
        if kind is not None:
            facts.set(Field.MESSAGE_KIND, kind)
        pub = getattr(msg, "pubkey", None)
        if pub is not None:
            facts.set(Field.MESSAGE_PUBKEY, bytes(pub) if isinstance(pub, (bytes, bytearray)) else pub)
        contact_name = getattr(msg, "contact_name", None)
        if contact_name:
            facts.set(Field.MESSAGE_CONTACT, contact_name)
        txt_type = getattr(msg, "txt_type", None)
        if txt_type is not None:
            facts.set(Field.MESSAGE_TXT_TYPE, txt_type)
        data = getattr(msg, "data", None)
        if data:
            facts.set(Field.MESSAGE_DATA, bytes(data))
        return facts

    @classmethod
    def from_advert(cls, adv, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        for key, field, convert in (
            ("verified", Field.ADVERT_VERIFIED, bool),
            ("adv_type", Field.ADVERT_TYPE, int),
            ("name", Field.ADVERT_NAME, None),
            ("pubkey", Field.ADVERT_PUBKEY, bytes),
            ("has_location", Field.ADVERT_HAS_LOCATION, bool),
            ("snr", Field.SNR, None),
            ("rssi", Field.RSSI, None),
        ):
            value = adv.get(key) if hasattr(adv, "get") else getattr(adv, key, None)
            if value is not None:
                facts.set(field, convert(value) if convert else value)
        return facts

    @classmethod
    def from_request(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        data = bytes(req.get("data", b"") or b"")
        if data:
            facts.set(Field.REQUEST_TYPE, data[0])
            facts.set(Field.REQUEST_DATA, data)
        facts.set(Field.REQUEST_ANON, bool(req.get("anon", False)))
        peer = req.get("peer")
        if peer is not None:
            facts.set(Field.REQUEST_PEER, bytes(peer) if isinstance(peer, (bytes, bytearray)) else peer)
        return facts

    @classmethod
    def from_response(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        if "kind" in req:
            facts.set(Field.RESPONSE_KIND, req.get("kind"))
        data = req.get("data")
        if data is not None:
            facts.set(Field.RESPONSE_DATA, bytes(data))
        facts.set(Field.RESPONSE_MATCHED, bool(req.get("matched", False)))
        return facts

    @classmethod
    def from_ack(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        facts.set(Field.ACK_MATCHED, bool(req.get("matched", False)))
        if req.get("peer") is not None:
            facts.set(Field.ACK_PEER, bytes(req.get("peer")))
        return facts

    @classmethod
    def from_path(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        if req.get("peer") is not None:
            facts.set(Field.PATH_PEER, bytes(req.get("peer")))
        return facts

    @classmethod
    def from_control(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        data = bytes(req.get("data", b"") or b"")
        if data:
            facts.set(Field.CONTROL_TYPE, data[0])
            facts.set(Field.CONTROL_DATA, data)
        return facts

    @classmethod
    def from_trace(cls, req, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        if req.get("tag") is not None:
            facts.set(Field.TRACE_TAG, int(req.get("tag")))
        return facts

    @classmethod
    def from_command(cls, name, args, role=None, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        facts.set(Field.COMMAND_NAME, name)
        facts.set(Field.COMMAND_ARGS, args or "")
        if role is not None:
            if isinstance(role, (tuple, list, set)):
                role = ",".join(sorted(str(x) for x in role))
            facts.set(Field.COMMAND_ROLE, str(role))
        return facts

    @classmethod
    def from_decision(cls, decision, catalog=None):
        facts = cls(catalog=catalog or DEFAULT_FIELDS)
        stage = getattr(decision, "stage", None)
        facts.set(Field.DECISION_STAGE, str(Stages.NAMES.get(stage, stage or "")))
        facts.set(Field.DECISION_RULE, str(getattr(decision, "rule_id", "") or ""))
        facts.set(Field.DECISION_SOURCE, str(getattr(decision, "source", "") or ""))
        verdict = getattr(decision, "verdict", None)
        facts.set(Field.DECISION_VERDICT, "drop" if verdict == Verdict.DROP else "pass")
        kind = getattr(decision, "kind", None)
        if kind is not None and kind in ActionKind.NAMES:
            facts.set(Field.DECISION_EFFECT, ActionKind.NAMES[kind])
        facts.set(Field.DECISION_ENFORCE, bool(getattr(decision, "enforce", True)))
        return facts


class _Outcome:
    __slots__ = ("result", "captures")

    def __init__(self, result, captures=None):
        self.result = result
        self.captures = captures or {}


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
        if not isinstance(value, (str, int, float, bool, bytes, bytearray)):
            raise TypeError("field %s requires a scalar value" % catalog.name(field))
    elif value_type == ValueType.BYTES:
        if not isinstance(value, (bytes, bytearray)):
            raise TypeError("field %s requires bytes" % catalog.name(field))
    elif value_type == ValueType.LIST:
        if not isinstance(value, (list, tuple)):
            raise TypeError("field %s requires a list" % catalog.name(field))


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
                cat.encode_value(field, item)
                checked.append(item)
            value = checked
        else:
            _validate_scalar(field, value, cat)
            cat.encode_value(field, value)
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
            if isinstance(self.value, (bytes, bytearray)):
                result = bytes(value) == bytes(self.value) if isinstance(value, (bytes, bytearray)) else False
            else:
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

    def validate_for(self, event, catalog=None, state_catalog=None):
        cat = catalog or self._catalog or DEFAULT_FIELDS
        if not cat.allowed_on(self.field, event):
            raise ValueError(
                "field %s is not available on %s"
                % (cat.name(self.field), EVENT_DESCRIPTORS.get(event, STAGE_DESCRIPTORS.get(event)).name)
            )
        return self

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


class PathMatch:
    """Match a slide of adjacent path hashes on a flood packet."""

    __slots__ = ("hashes", "anchor")

    ANCHORS = ("any", "first", "last", "whole")

    def __init__(self, hashes, anchor="any"):
        if anchor not in self.ANCHORS:
            raise ValueError("unsupported path anchor: %r" % (anchor,))
        if not isinstance(hashes, (list, tuple)) or not hashes or len(hashes) > 4:
            raise ValueError("path match needs 1 to 4 hashes")
        checked = []
        for item in hashes:
            if not isinstance(item, (bytes, bytearray)):
                raise TypeError("path hash must be bytes")
            item = bytes(item)
            if not item or len(item) > 4:
                raise ValueError("path hash must be 1 to 4 bytes")
            checked.append(item)
        self.hashes = checked
        self.anchor = anchor

    def validate_for(self, event, catalog=None, state_catalog=None):
        cat = catalog or DEFAULT_FIELDS
        if not cat.allowed_on(Field.PACKET_PATH_BYTES, event):
            raise ValueError("path match is not available on %s" % event)
        return self

    def evaluate(self, facts):
        flooded = facts.get(Field.IS_FLOOD)
        path = facts.get(Field.PACKET_PATH_BYTES)
        hsize = facts.get(Field.PACKET_PATH_HASH_SIZE)
        if flooded is MISSING or path is MISSING or hsize is MISSING:
            return _Outcome(MatchResult.UNKNOWN)
        if flooded is not True:
            return _Outcome(MatchResult.FALSE)
        hsize = int(hsize)
        if hsize < 1 or hsize > 4:
            return _Outcome(MatchResult.FALSE)
        path = bytes(path)
        count = len(path) // hsize
        need = len(self.hashes)
        if count == 0 or need > count:
            return _Outcome(MatchResult.FALSE)
        if self.anchor == "first":
            starts = (0,)
        elif self.anchor == "last":
            starts = (count - need,)
        elif self.anchor == "whole":
            if count != need:
                return _Outcome(MatchResult.FALSE)
            starts = (0,)
        else:
            starts = range(0, count - need + 1)
        for start in starts:
            matched = True
            for idx in range(need):
                token = path[(start + idx) * hsize : (start + idx + 1) * hsize]
                entry = self.hashes[idx]
                cmp_len = len(entry) if len(entry) < hsize else hsize
                if token[:cmp_len] != entry[:cmp_len]:
                    matched = False
                    break
            if matched:
                return _Outcome(MatchResult.TRUE)
        return _Outcome(MatchResult.FALSE)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise TypeError("path match must be an object")
        for key in data:
            if key not in ("hashes", "anchor"):
                raise ValueError("unknown path match key: %s" % key)
        raw = data.get("hashes")
        if not isinstance(raw, list):
            raise ValueError("path match hashes must be a list")
        hashes = []
        for item in raw:
            if not isinstance(item, str):
                raise TypeError("path hash must be a hex string")
            text = item.strip()
            if not text or len(text) % 2 or len(text) > 8:
                raise ValueError("path hash must be 1 to 4 bytes of hex")
            try:
                hashes.append(bytes.fromhex(text))
            except Exception:
                raise ValueError("path hash must be hex")
        return cls(hashes, data.get("anchor", "any"))

    def to_dict(self):
        return {
            "path": {
                "hashes": [item.hex().upper() for item in self.hashes],
                "anchor": self.anchor,
            }
        }


class Predicate:
    """Custom runtime-only condition backed by a Python callable.

    The callable receives facts and returns True, False or None (unknown).
    It is intended for in-code policies and cannot be serialized to JSON.
    """

    __slots__ = ("fn", "fields")

    def __init__(self, fn):
        if not callable(fn):
            raise TypeError("predicate requires a callable")
        self.fn = fn
        self.fields = None

    def validate_for(self, event, catalog=None, state_catalog=None):
        return self

    def evaluate(self, facts):
        try:
            result = self.fn(facts)
        except Exception:
            return _Outcome(MatchResult.UNKNOWN)
        if result is None:
            return _Outcome(MatchResult.UNKNOWN)
        return _Outcome(MatchResult.TRUE if result else MatchResult.FALSE)

    def to_dict(self):
        raise ValueError("custom predicates cannot be serialized")


def _check_condition_items(items, label):
    if not items:
        raise ValueError("%s needs at least one condition" % label)
    for item in items:
        if not hasattr(item, "evaluate") or not hasattr(item, "to_dict"):
            raise TypeError("%s items must be conditions" % label)


def _validate_condition_items(items, event, catalog, state_catalog):
    for item in items:
        if hasattr(item, "validate_for"):
            item.validate_for(event, catalog, state_catalog)


class All:
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = list(items)
        _check_condition_items(self.items, "all")

    def validate_for(self, event, catalog=None, state_catalog=None):
        _validate_condition_items(self.items, event, catalog, state_catalog)
        return self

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
        _check_condition_items(self.items, "any")

    def validate_for(self, event, catalog=None, state_catalog=None):
        _validate_condition_items(self.items, event, catalog, state_catalog)
        return self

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

    def validate_for(self, event, catalog=None, state_catalog=None):
        if hasattr(self.item, "validate_for"):
            self.item.validate_for(event, catalog, state_catalog)
        return self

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
    if "path" in data:
        if len(data) != 1:
            raise ValueError("invalid path condition")
        return PathMatch.from_dict(data["path"])
    return ValueMatch.from_dict(data, catalog=catalog)


def condition_fields(condition):
    """Return the set of field ids referenced by a condition tree."""
    fields = set()
    if isinstance(condition, ValueMatch):
        fields.add(condition.field)
    elif isinstance(condition, PathMatch):
        fields.update((Field.IS_FLOOD, Field.PACKET_PATH_BYTES, Field.PACKET_PATH_HASH_SIZE))
    elif isinstance(condition, (All, Any)):
        for item in condition.items:
            fields.update(condition_fields(item))
    elif isinstance(condition, Not):
        fields.update(condition_fields(condition.item))
    return fields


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

    def validate_for(self, event, catalog=None, state_catalog=None):
        cat = catalog or DEFAULT_FIELDS
        states = state_catalog or DEFAULT_STATES
        for part in self.parts:
            if part.kind == PartKind.MESSAGE_FIELD and not cat.allowed_on(part.value, event):
                raise ValueError(
                    "field %s is not available on %s" % (cat.name(part.value), event)
                )
            if part.kind == PartKind.NODE_STATE and not states.has(part.value):
                raise ValueError("unknown node state id: %r" % (part.value,))
        return self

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

    def validate_for(self, context, catalog=None, state_catalog=None, allowed=None):
        desc = EVENT_DESCRIPTORS.get(context) or STAGE_DESCRIPTORS.get(context)
        if desc is None:
            raise ValueError("unknown event or stage: %r" % (context,))
        if allowed is not None and self.kind not in allowed:
            raise ValueError("action %s is not allowed on %s" % (ActionKind.NAMES[self.kind], desc.name))
        if not desc.allows(self.kind):
            raise ValueError("action %s is not allowed on %s" % (ActionKind.NAMES[self.kind], desc.name))
        if self.reply is not None:
            self.reply.validate_for(context, catalog, state_catalog)
        return self

    def to_dict(self, catalog=None, state_catalog=None):
        out = {"kind": ActionKind.NAMES[self.kind]}
        if self.reason:
            out["reason"] = self.reason
        if self.reply is not None:
            out["reply"] = self.reply.to_dict(catalog, state_catalog)
        return out


class Rule:
    __slots__ = (
        "id", "enabled", "when", "then", "probability", "throttle_s",
        "_throttle_last_ms", "_throttle_seen",
    )

    def __init__(self, rule_id, when, then, enabled=True, probability=100,
                 throttle_s=0):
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
        if isinstance(probability, bool) or not isinstance(probability, int):
            raise TypeError("probability must be an integer")
        if probability < 1 or probability > 100:
            raise ValueError("probability must be 1..100")
        if isinstance(throttle_s, bool) or not isinstance(throttle_s, int):
            raise TypeError("throttle_s must be an integer")
        if throttle_s < 0 or throttle_s > 65535:
            raise ValueError("throttle_s must be 0..65535")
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
        self.probability = probability
        self.throttle_s = throttle_s
        self._throttle_last_ms = None
        self._throttle_seen = False

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if not isinstance(data, dict):
            raise TypeError("rule must be an object")
        allowed = ("id", "enabled", "when", "then", "probability", "throttle_s")
        for key in data:
            if key not in allowed:
                raise ValueError("unknown rule key: %s" % key)
        if "when" not in data or "then" not in data:
            raise ValueError("rule needs when and then")
        when = condition_from_dict(data["when"], catalog)
        then = Action.from_dict(data["then"], catalog, state_catalog)
        return cls(
            data.get("id"),
            when,
            then,
            data.get("enabled", True),
            data.get("probability", 100),
            data.get("throttle_s", 0),
        )

    def validate_for(self, context, catalog=None, state_catalog=None, effects=None):
        if hasattr(self.when, "validate_for"):
            self.when.validate_for(context, catalog, state_catalog)
        self.then.validate_for(context, catalog, state_catalog, allowed=effects)
        return self

    def to_dict(self, catalog=None, state_catalog=None):
        out = {
            "id": self.id,
            "enabled": self.enabled,
            "when": self.when.to_dict(),
            "then": self.then.to_dict(catalog, state_catalog),
        }
        if self.probability != 100:
            out["probability"] = self.probability
        if self.throttle_s:
            out["throttle_s"] = self.throttle_s
        return out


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

    def validate_for(self, context, effects=None):
        desc = EVENT_DESCRIPTORS.get(context) or STAGE_DESCRIPTORS.get(context)
        if desc is None:
            raise ValueError("unknown event or stage: %r" % (context,))
        for rule in self.rules:
            rule.validate_for(context, self._catalog, self._state_catalog, effects=effects)
        return self

    def evaluate(self, facts, now_ms=None):
        return FilterPlan([self], default=self.default, mode=self.mode).evaluate(
            facts, now_ms=now_ms
        )


class Decision:
    """Result of evaluating a plan. It never applies effects by itself."""

    __slots__ = (
        "matched", "rule_id", "source", "verdict", "kind", "reason",
        "replies", "captures", "adaptive_exempt", "enforce", "default",
        "errors", "observations", "stage", "time_us",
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
        self.observations = []
        self.stage = None
        self.time_us = 0

    def to_dict(self):
        return {
            "matched": self.matched,
            "rule_id": self.rule_id,
            "source": self.source,
            "verdict": "drop" if self.verdict == Verdict.DROP else "pass",
            "kind": ActionKind.NAMES.get(self.kind),
            "reason": self.reason,
            "enforce": self.enforce,
            "adaptive_exempt": self.adaptive_exempt,
            "stage": Stages.NAMES.get(self.stage, self.stage),
            "time_us": self.time_us,
            "errors": list(self.errors),
        }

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


def _evaluate_rule(rule, facts):
    started = _now_us()
    try:
        outcome = rule.when.evaluate(facts)
    except Exception as exc:
        return None, 0, (rule.id, repr(exc))
    return outcome, _diff_us(started, _now_us()), None


def _rule_probability_decides(rule, facts):
    if rule.probability >= 100:
        return True
    packet_hash = facts.get(Field.PACKET_HASH)
    if packet_hash is MISSING:
        packet_hash = b""
    x = 2166136261
    for ch in rule.id:
        code = ch if isinstance(ch, int) else ord(ch)
        x = ((x ^ (code & 0xFF)) * 16777619) & 0xFFFFFFFF
    for byte in bytes(packet_hash):
        x = ((x ^ byte) * 16777619) & 0xFFFFFFFF
    return (x % 100) < rule.probability


def _rule_throttle_decides(rule, now_ms):
    limit = rule.throttle_s
    if limit <= 0:
        return True
    if (
        rule._throttle_seen
        and now_ms - rule._throttle_last_ms < limit * 1000
    ):
        return True
    rule._throttle_last_ms = now_ms
    rule._throttle_seen = True
    return False


def _rule_gates_admit(rule, facts, now_ms):
    if not _rule_probability_decides(rule, facts):
        return False
    if not _rule_throttle_decides(rule, now_ms):
        return False
    return True


def _update_stat(stats, key, elapsed, matched):
    stat = stats.get(key)
    if stat is None:
        stat = [0, 0, 0, 0]
        stats[key] = stat
    stat[0] += 1
    stat[2] += elapsed
    if elapsed > stat[3]:
        stat[3] = elapsed
    if matched:
        stat[1] += 1


def _apply_rule_decision(decision, rule, source_name, outcome, enforce):
    decision.matched = True
    decision.rule_id = rule.id
    decision.source = source_name
    decision.kind = rule.then.kind
    decision.reason = rule.then.reason
    decision.captures = outcome.captures
    decision.enforce = enforce
    if rule.then.kind == ActionKind.DROP:
        decision.verdict = Verdict.DROP
    else:
        decision.verdict = Verdict.PASS
        if rule.then.kind == ActionKind.ALLOW:
            decision.adaptive_exempt = True
        elif rule.then.kind == ActionKind.REPLY:
            decision.replies.append(rule.then.reply)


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

    def evaluate(self, facts, now_ms=None):
        if now_ms is None:
            now_ms = _ticks_ms()
        decision = Decision()
        decision.default = self.default
        for source_name, source_mode, rule in self.entries:
            if not rule.enabled:
                continue
            outcome, elapsed, error = _evaluate_rule(rule, facts)
            if error is not None:
                decision.errors.append(error)
                continue
            matched = outcome.result == MatchResult.TRUE
            if matched and not _rule_gates_admit(rule, facts, now_ms):
                matched = False
            _update_stat(self.stats, rule.id, elapsed, matched)
            if not matched:
                continue
            _apply_rule_decision(
                decision, rule, source_name, outcome, source_mode == Mode.ENFORCE
            )
            return decision
        if self.default == DefaultAction.DROP:
            decision.verdict = Verdict.DROP
        decision.enforce = self.mode == Mode.ENFORCE
        return decision


class StagePolicy:
    """Compiled decision list for a stage with mandatory guards and adaptive checks.

    Guards run before the operator policy for mandatory preconditions and again
    after it for mandatory fallback decisions. Adaptive checks are probed after
    operator matching unless an explicit allow exempted the packet. Probing is
    read-only; observations are committed later by the caller once the outcome
    is known.
    """

    __slots__ = (
        "guards_before", "operator", "adaptive", "guards_after", "default",
        "mode", "stage", "_catalog", "_state_catalog", "stats",
    )

    def __init__(
        self,
        guards_before=(),
        operator=None,
        adaptive=(),
        guards_after=(),
        default=DefaultAction.FORWARD,
        mode=Mode.ENFORCE,
        stage=None,
        catalog=None,
        state_catalog=None,
    ):
        if default not in DefaultAction.ALL:
            raise ValueError("unsupported default action: %r" % (default,))
        if mode not in Mode.ALL:
            raise ValueError("unsupported mode: %r" % (mode,))
        if stage is not None and stage not in Stages.ALL:
            raise ValueError("unsupported stage: %r" % (stage,))
        self.stage = stage
        self.guards_before = self._sources(guards_before)
        self.operator = self._source(operator) if operator is not None else None
        self.guards_after = self._sources(guards_after)
        self.adaptive = []
        for item in adaptive:
            if isinstance(item, (list, tuple)):
                if len(item) != 2:
                    raise ValueError("adaptive check must be (name, check)")
                name, check = item
            else:
                check = item
                name = getattr(check, "name", getattr(check, "__name__", "adaptive"))
            if not hasattr(check, "probe"):
                raise TypeError("adaptive check must provide probe()")
            self.adaptive.append((name, check))
        self.default = default
        self.mode = mode
        self._catalog = catalog or DEFAULT_FIELDS
        self._state_catalog = state_catalog or DEFAULT_STATES
        self.stats = {}
        for _name, policy in self.guards_before:
            self._ensure_stats(_name, policy)
        if self.operator is not None:
            self._ensure_stats(*self.operator)
        for _name, policy in self.guards_after:
            self._ensure_stats(_name, policy)

    @staticmethod
    def _source(source):
        if isinstance(source, FilterPolicy):
            return (None, source)
        if isinstance(source, (list, tuple)) and len(source) == 2:
            name, policy = source
            if isinstance(policy, FilterPolicy):
                return (name, policy)
        raise TypeError("source must be a FilterPolicy or (name, policy)")

    @classmethod
    def _sources(cls, sources):
        if isinstance(sources, FilterPolicy):
            sources = (sources,)
        if (
            isinstance(sources, tuple)
            and len(sources) == 2
            and (isinstance(sources[0], str) or sources[0] is None)
            and isinstance(sources[1], FilterPolicy)
        ):
            sources = (sources,)
        out = []
        for item in sources:
            out.append(cls._source(item))
        return out

    def _ensure_stats(self, name, policy):
        if not policy.enabled:
            return
        for rule in policy.rules:
            key = rule.id if name is None else "%s:%s" % (name, rule.id)
            if key not in self.stats:
                self.stats[key] = [0, 0, 0, 0]

    def condition_fields(self):
        fields = set()
        for _name, policy in self.guards_before:
            for rule in policy.rules:
                fields.update(condition_fields(rule.when))
        if self.operator is not None:
            for rule in self.operator[1].rules:
                fields.update(condition_fields(rule.when))
        for _name, policy in self.guards_after:
            for rule in policy.rules:
                fields.update(condition_fields(rule.when))
        return fields

    def validate_for(self, stage=None):
        stage = self.stage if stage is None else stage
        desc = stage_descriptor(stage)
        effects = desc.effects
        for name, policy in self.guards_before + self.guards_after:
            if policy.mode != Mode.ENFORCE:
                raise ValueError("mandatory guard %s must be enforcing" % (name or "guard"))
            for rule in policy.rules:
                if rule.then.kind != ActionKind.DROP:
                    raise ValueError("mandatory guard rules must drop")
                rule.validate_for(stage, self._catalog, self._state_catalog, effects=effects)
        if self.operator is not None:
            name, policy = self.operator
            for rule in policy.rules:
                rule.validate_for(stage, self._catalog, self._state_catalog, effects=effects)
        return self

    def _run_policy(self, name, policy, facts, decision, now_ms):
        if not policy.enabled:
            return None
        for rule in policy.rules:
            if not rule.enabled:
                continue
            outcome, elapsed, error = _evaluate_rule(rule, facts)
            if error is not None:
                decision.errors.append(error)
                continue
            key = rule.id if name is None else "%s:%s" % (name, rule.id)
            matched = outcome.result == MatchResult.TRUE
            if matched and not _rule_gates_admit(rule, facts, now_ms):
                matched = False
            _update_stat(self.stats, key, elapsed, matched)
            if not matched:
                continue
            _apply_rule_decision(
                decision,
                rule,
                name,
                outcome,
                decision.enforce and policy.mode == Mode.ENFORCE,
            )
            return outcome
        return None

    def evaluate(self, facts, now_ms=None):
        if now_ms is None:
            now_ms = _ticks_ms()
        started = _now_us()
        decision = Decision()
        decision.stage = self.stage
        decision.default = self.default
        decision.enforce = self.mode == Mode.ENFORCE

        for name, policy in self.guards_before:
            self._run_policy(name, policy, facts, decision, now_ms)
            if decision.verdict == Verdict.DROP:
                decision.time_us = _diff_us(started, _now_us())
                return decision

        operator_matched = False
        if self.operator is not None:
            name, policy = self.operator
            outcome = self._run_policy(name, policy, facts, decision, now_ms)
            operator_matched = outcome is not None
            if decision.verdict == Verdict.DROP:
                decision.time_us = _diff_us(started, _now_us())
                return decision
            if not operator_matched and policy.default == DefaultAction.DROP:
                decision.matched = False
                decision.verdict = Verdict.DROP
                decision.source = name
                decision.reason = "default"
                decision.enforce = decision.enforce and policy.mode == Mode.ENFORCE
                decision.time_us = _diff_us(started, _now_us())
                return decision

        if not decision.adaptive_exempt:
            for name, check in self.adaptive:
                try:
                    result = check.probe(facts, now_ms)
                except Exception as exc:
                    decision.errors.append((name, repr(exc)))
                    continue
                if result is None:
                    continue
                if isinstance(result, tuple):
                    veto = bool(result[0])
                    observation = result[1] if len(result) > 1 else None
                else:
                    veto = bool(result)
                    observation = None
                if observation is not None:
                    decision.observations.append((check, observation))
                if veto:
                    decision.matched = True
                    decision.rule_id = name
                    decision.source = "adaptive"
                    decision.kind = ActionKind.DROP
                    decision.reason = "adaptive:%s" % name
                    decision.verdict = Verdict.DROP
                    break

        if decision.verdict != Verdict.DROP:
            for name, policy in self.guards_after:
                self._run_policy(name, policy, facts, decision, now_ms)
                if decision.verdict == Verdict.DROP:
                    break

        if not operator_matched and self.default == DefaultAction.DROP:
            decision.verdict = Verdict.DROP
        decision.time_us = _diff_us(started, _now_us())
        return decision

    def commit(self, decision, forwarded, now_ms=None):
        if decision is None or not decision.enforce:
            return False
        if now_ms is None:
            now_ms = _ticks_ms()
        for check, observation in decision.observations:
            try:
                check.commit(observation, bool(forwarded), now_ms)
            except Exception:
                pass
        return bool(forwarded)

    def to_dict(self):
        out = {
            "mode": Mode.NAMES[self.mode],
            "default": DefaultAction.NAMES[self.default],
            "guards_before": [name for name, _p in self.guards_before],
            "guards_after": [name for name, _p in self.guards_after],
            "adaptive": [name for name, _c in self.adaptive],
            "operator": None,
        }
        if self.operator is not None:
            name, policy = self.operator
            out["source"] = name
            out["operator"] = policy.to_dict()
        return out


class AdmissionPolicy(StagePolicy):
    def __init__(self, **kwargs):
        kwargs["stage"] = Stages.ADMIT
        StagePolicy.__init__(self, **kwargs)


class RelayPolicy(StagePolicy):
    def __init__(self, **kwargs):
        kwargs["stage"] = Stages.RELAY
        StagePolicy.__init__(self, **kwargs)


class RateLimitCheck:
    """Adaptive limit per time window, committed only for accepted traffic."""

    def __init__(self, limit, window_ms=1000, name="rate", payload_type=None, prefix=b""):
        if limit < 1 or window_ms < 1:
            raise ValueError("rate limit and window must be >= 1")
        self.limit = int(limit)
        self.window_ms = int(window_ms)
        self.name = name
        self.payload_type = payload_type
        self.prefix = bytes(prefix or b"")
        self._gate = RateGate(limit, window_ms, max_keys=256)

    def _matches(self, facts):
        if self.payload_type is not None and facts.get(Field.PAYLOAD_TYPE) != self.payload_type:
            return False
        if self.prefix:
            payload = facts.get(Field.PACKET_PAYLOAD)
            if payload is MISSING or not isinstance(payload, (bytes, bytearray)):
                return False
            if not bytes(payload).startswith(self.prefix):
                return False
        return True

    def probe(self, facts, now_ms=None):
        if not self._matches(facts):
            return None
        allowed = self._gate.probe(0, now_ms=now_ms)
        return (not allowed, True if allowed else None)

    def commit(self, observation, forwarded, now_ms=None):
        if forwarded and observation:
            self._gate.commit(0, now_ms=now_ms)


class QuietHoursCheck:
    """Suppress traffic during a local minute-of-day interval (wraps midnight)."""

    def __init__(self, start_min, end_min, name="quiet_hours"):
        self.start_min = int(start_min) % 1440
        self.end_min = int(end_min) % 1440
        self.name = name

    def probe(self, facts, now_ms=None):
        now_s = facts.get(Field.NODE_NOW_S)
        if now_s is MISSING and now_ms is not None:
            now_s = int(now_ms // 1000)
        if now_s is MISSING:
            return None
        minute = (int(now_s) % 86400) // 60
        if self.start_min <= self.end_min:
            quiet = self.start_min <= minute < self.end_min
        else:
            quiet = minute >= self.start_min or minute < self.end_min
        return (quiet, None)

    def commit(self, observation, forwarded, now_ms=None):
        return None


class BatteryGateCheck:
    """Suppress traffic when battery voltage is known to be below a threshold."""

    def __init__(self, min_mv, name="battery"):
        if min_mv < 0:
            raise ValueError("min_mv must be >= 0")
        self.min_mv = int(min_mv)
        self.name = name

    def probe(self, facts, now_ms=None):
        mv = facts.get(Field.NODE_BATTERY_MV)
        if mv is MISSING:
            return None
        mv = int(mv)
        if mv <= 0:
            return (False, None)
        return (mv < self.min_mv, None)

    def commit(self, observation, forwarded, now_ms=None):
        return None


class AdvertLimiter:
    """Time-windowed advert origin limiter.

    Probe never mutates history. Commit records the origin only after the
    runtime confirms the advert was actually forwarded.
    """

    def __init__(self, limit=4, window_ms=60000, name="advert_limit"):
        if limit < 1 or window_ms < 1:
            raise ValueError("advert limiter limit and window must be >= 1")
        self.limit = int(limit)
        self.window_ms = int(window_ms)
        self.name = name
        self._seen = BoundedTable(256)

    def _key(self, facts):
        origin = facts.get(Field.PACKET_ORIGIN)
        if origin is not MISSING and origin:
            return bytes(origin[:8]) if isinstance(origin, (bytes, bytearray)) else str(origin)
        raw = facts.get(Field.PACKET_PAYLOAD)
        if raw is not MISSING and isinstance(raw, (bytes, bytearray)):
            return fingerprint("advert", bytes(raw[:32]))
        return None

    def _recent(self, key, now):
        table = self._seen.get(key, None, now_ms=now)
        if not table:
            return []
        cutoff = now - self.window_ms
        return [t for t in table if t > cutoff]

    def probe(self, facts, now_ms=None):
        key = self._key(facts)
        if key is None:
            return None
        now = _ticks_ms() if now_ms is None else now_ms
        recent = self._recent(key, now)
        return (len(recent) >= self.limit, key)

    def commit(self, key, forwarded, now_ms=None):
        if not forwarded or key is None:
            return
        now = _ticks_ms() if now_ms is None else now_ms
        recent = self._recent(key, now)
        recent.append(now)
        self._seen.put(key, recent, now_ms=now)

    def stats(self, now_ms=None):
        now = _ticks_ms() if now_ms is None else now_ms
        active = 0
        for _key, stamps in self._seen.items(now_ms=now):
            cutoff = now - self.window_ms
            if any(stamp > cutoff for stamp in stamps):
                active += 1
        return {"tracked": active}

    def clear(self):
        self._seen.clear()


class DeadPairFilter:
    """Track request/reply pairs and rate-limit reply-less probes.

    RAM-only. A pending request key is opened when a request is forwarded and
    consumed when its reply arrives. Repeated probes without a reply are
    throttled; callers choose when to enforce and can inspect statistics.
    """

    def __init__(self, ttl_ms=30000, probe_interval_ms=5000, max_entries=128,
                 dead_after=4):
        if ttl_ms < 1 or probe_interval_ms < 1:
            raise ValueError("ttl and probe interval must be >= 1")
        if dead_after < 1:
            raise ValueError("dead_after must be >= 1")
        self.name = "dead_pair"
        self.ttl_ms = int(ttl_ms)
        self.probe_interval_ms = int(probe_interval_ms)
        self.dead_after = int(dead_after)
        self._pending = Correlator(max_entries, ttl_ms)
        self._probes = BoundedTable(max_entries, probe_interval_ms)
        self._states = BoundedTable(max_entries)

    def note_request(self, key, info=None, now_ms=None):
        self._pending.open(key, True if info is None else info, now_ms=now_ms, ttl_ms=self.ttl_ms)

    def note_reply(self, key, now_ms=None):
        removed = self._pending.take(key, now_ms=now_ms) is not None
        if self._states.remove(key) is not None:
            removed = True
        return removed

    def has_pending(self, key, now_ms=None):
        return self._pending.peek(key, now_ms=now_ms) is not None

    def allow_probe(self, key, now_ms=None):
        now = _ticks_ms() if now_ms is None else now_ms
        if self._probes.get(key, now_ms=now) is not None:
            return False
        return True

    def commit_probe(self, key, now_ms=None):
        now = _ticks_ms() if now_ms is None else now_ms
        self._probes.put(key, now, now_ms=now)

    def expire(self, now_ms=None):
        return self._pending.expire(now_ms)

    def _pair_key(self, facts):
        ptype = facts.get(Field.PAYLOAD_TYPE)
        if ptype not in (PAYLOAD_REQ, PAYLOAD_ANON_REQ):
            return None
        if facts.get(Field.IS_FLOOD) is not True:
            return None
        payload = facts.get(Field.PACKET_PAYLOAD)
        if payload is MISSING or not isinstance(payload, (bytes, bytearray)):
            return None
        payload = bytes(payload)
        if ptype == PAYLOAD_REQ:
            if len(payload) < 2:
                return None
            return (ptype, payload[1], payload[0])
        if len(payload) < 5:
            return None
        return (ptype, payload[1:5], payload[0])

    def probe(self, facts, now_ms=None):
        key = self._pair_key(facts)
        if key is None:
            return None
        now = _ticks_ms() if now_ms is None else now_ms
        state = self._states.get(key, None, now_ms=now)
        if state is not None and state[2]:
            if now - state[1] < self.probe_interval_ms:
                return (True, None)
            return (False, (key, True))
        return (False, (key, False))

    def commit(self, observation, forwarded, now_ms=None):
        if not forwarded or observation is None:
            return
        key, is_probe = observation
        now = _ticks_ms() if now_ms is None else now_ms
        state = self._states.get(key, None, now_ms=now)
        if state is None:
            state = [0, now, False]
        if is_probe:
            state[1] = now
        else:
            state[0] += 1
            state[1] = now
            if state[0] >= self.dead_after:
                state[2] = True
        self._states.put(key, state, now_ms=now)

    def stats(self, now_ms=None):
        dead = 0
        for key in self._states.keys(now_ms=now_ms):
            state = self._states.get(key, None, now_ms=now_ms)
            if state is not None and state[2]:
                dead += 1
        return {
            "pending": len(self._pending),
            "probes_throttled": len(self._probes),
            "tracked": len(self._states),
            "dead": dead,
        }


class SpamFilter:
    """Adaptive spam score built from signals and bounded recent history.

    The initial operating mode observes and records scores. ``threshold`` can
    be used as an adaptive veto once enforcement is enabled by the caller.
    """

    def __init__(self, threshold=100, window_ms=60000, warmup_ms=5000,
                 name="spam", enforce=False):
        if threshold < 1:
            raise ValueError("threshold must be >= 1")
        self.threshold = float(threshold)
        self.window_ms = int(window_ms)
        self.warmup_ms = int(warmup_ms)
        self.name = name
        self.enforce = bool(enforce)
        self.scorer = Scorer()
        self._history = BoundedTable(256)
        self._enabled_at = None
        self.observations = []
        self.vetoes = 0

    def add_signal(self, name, weight, cap=0):
        self.scorer.add_signal(name, weight, cap)
        return self

    def _signals(self, facts, now):
        sender = facts.get(Field.SENDER)
        text = facts.get(Field.TEXT)
        if text is MISSING:
            text = ""
        fp = sender_text_fingerprint(sender if sender is not MISSING else "", text)
        repeats = 0
        entry = self._history.get(fp, None, now_ms=now)
        if entry:
            repeats = len([t for t in entry if t > now - self.window_ms])
        return {"repeat": repeats, "text_repeat": repeats}, fp

    def probe(self, facts, now_ms=None):
        now = _ticks_ms() if now_ms is None else now_ms
        if self._enabled_at is None:
            self._enabled_at = now
        if now - self._enabled_at < self.warmup_ms:
            return None
        signals, fp = self._signals(facts, now)
        result = self.scorer.score(signals, now_ms=now, enabled_ms=self._enabled_at)
        veto = self.enforce and result.score >= self.threshold
        if veto:
            self.vetoes += 1
        return (veto, (fp, result.score, result.contributions))

    def commit(self, observation, forwarded, now_ms=None):
        if observation is None:
            return
        fp, score, contributions = observation
        now = _ticks_ms() if now_ms is None else now_ms
        if forwarded:
            entry = self._history.get(fp, None, now_ms=now) or []
            cutoff = now - self.window_ms
            entry = [t for t in entry if t > cutoff]
            entry.append(now)
            self._history.put(fp, entry, now_ms=now)
            self.observations.append((now, score, contributions))
            if len(self.observations) > 64:
                del self.observations[0]


def _mapping(value, label):
    if not isinstance(value, dict):
        raise TypeError("%s must be an object" % label)
    return value


def _check_keys(mapping, allowed, label):
    for key in mapping:
        if key not in allowed:
            raise ValueError("unknown %s key: %s" % (label, key))


def _bool_setting(mapping, key, label):
    value = mapping.get(key, False)
    if not isinstance(value, bool):
        raise TypeError("%s.%s must be boolean" % (label, key))
    return value


RELAY_FILTER_VERSION = 1
MAX_RELAY_CHANNELS = 32
MAX_RELAY_PATTERN_LEN = 128


def _relay_hex_bytes(value, max_bytes, label, exact=None):
    if not isinstance(value, str):
        raise TypeError("%s must be a hex string" % label)
    text = value.strip()
    if not text or len(text) % 2 or len(text) > max_bytes * 2:
        raise ValueError("%s must be 1 to %d bytes of hex" % (label, max_bytes))
    if exact is not None and len(text) != exact * 2:
        raise ValueError("%s must be %d byte(s) of hex" % (label, exact))
    try:
        return bytes.fromhex(text)
    except Exception:
        raise ValueError("%s must be hex" % label)


def _relay_interval(value, label, integer=False, minimum=None, maximum=None):
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError("%s must be [low, high]" % label)
    lo, hi = value[0], value[1]
    if lo is None and hi is None:
        return None
    out = []
    for item in (lo, hi):
        if item is None:
            out.append(None)
            continue
        if isinstance(item, bool) or not _is_number(item):
            raise TypeError("%s endpoints must be numbers or null" % label)
        if integer and not isinstance(item, int):
            raise TypeError("%s endpoints must be integers or null" % label)
        if minimum is not None and item < minimum:
            raise ValueError("%s must be >= %s" % (label, minimum))
        if maximum is not None and item > maximum:
            raise ValueError("%s must be <= %s" % (label, maximum))
        out.append(item)
    if out[0] is not None and out[1] is not None and out[0] > out[1]:
        raise ValueError("%s low must not exceed high" % label)
    return out


def _relay_string_list(value, label, max_len=64, max_items=64):
    if value is None:
        return None
    if not isinstance(value, list):
        raise ValueError("%s must be a list" % label)
    out = []
    seen = {}
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValueError("%s entries must be non-empty strings" % label)
        if len(item) > max_len:
            raise ValueError("%s entry is too long" % label)
        if item not in seen:
            out.append(item)
            seen[item] = True
    if len(out) > max_items:
        raise ValueError("too many %s entries" % label)
    return out


def _normalize_relay_match(data):
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise TypeError("rule match must be an object")
    _check_keys(
        data,
        (
            "types", "route", "hops", "length", "snr", "rssi", "src",
            "path", "path_sizes", "channels", "channel_hash", "regions",
            "sender", "text",
        ),
        "rule match",
    )
    out = {}
    types = _relay_string_list(data.get("types"), "match.types", max_items=32)
    if types:
        checked = []
        for name in types:
            if name not in _PAYLOAD_TYPE_IDS:
                raise ValueError("unknown payload type: %s" % name)
            checked.append(name)
        out["types"] = checked
    route = data.get("route")
    if route is not None and route != "" and route != "any":
        if route not in ("flood", "direct"):
            raise ValueError("route must be any, flood or direct")
        out["route"] = route
    hops = _relay_interval(data.get("hops"), "match.hops", integer=True, minimum=0, maximum=63)
    if hops is not None:
        out["hops"] = hops
    length = _relay_interval(data.get("length"), "match.length", integer=True, minimum=0, maximum=65535)
    if length is not None:
        out["length"] = length
    snr = _relay_interval(data.get("snr"), "match.snr", minimum=-200, maximum=200)
    if snr is not None:
        out["snr"] = snr
    rssi = _relay_interval(data.get("rssi"), "match.rssi", integer=True, minimum=-32768, maximum=32767)
    if rssi is not None:
        out["rssi"] = rssi
    src = data.get("src")
    if src:
        if not isinstance(src, list) or len(src) > 4:
            raise ValueError("match.src must contain 1 to 4 hex bytes")
        checked = []
        for item in src:
            checked.append(_relay_hex_bytes(item, 1, "match.src entry", exact=1).hex().upper())
        out["src"] = checked
    path = data.get("path")
    if path:
        if not isinstance(path, dict):
            raise TypeError("match.path must be an object")
        _check_keys(path, ("hashes", "anchor"), "match.path")
        hashes = path.get("hashes")
        if not isinstance(hashes, list) or not hashes or len(hashes) > 4:
            raise ValueError("match.path.hashes must contain 1 to 4 entries")
        anchor = path.get("anchor", "any")
        if anchor not in PathMatch.ANCHORS:
            raise ValueError("unsupported path anchor: %r" % (anchor,))
        checked = []
        for item in hashes:
            checked.append(_relay_hex_bytes(item, 4, "match.path hash").hex().upper())
        out["path"] = {"hashes": checked, "anchor": anchor}
    path_sizes = data.get("path_sizes")
    if path_sizes:
        if not isinstance(path_sizes, list):
            raise ValueError("match.path_sizes must be a list")
        sizes = []
        for item in path_sizes:
            if isinstance(item, bool) or not isinstance(item, int):
                raise TypeError("match.path_sizes entries must be integers")
            if item < 1 or item > 4:
                raise ValueError("match.path_sizes entries must be 1..4")
            if item not in sizes:
                sizes.append(item)
        if sizes:
            out["path_sizes"] = sizes
    channels = _relay_string_list(data.get("channels"), "match.channels", max_len=31, max_items=MAX_RELAY_CHANNELS)
    if channels:
        out["channels"] = channels
    chash = data.get("channel_hash")
    if chash is not None:
        if isinstance(chash, str) and chash.strip():
            try:
                chash = int(chash.strip(), 0)
            except Exception:
                raise ValueError("match.channel_hash must be 0..255")
        if isinstance(chash, bool) or not isinstance(chash, int):
            raise TypeError("match.channel_hash must be an integer")
        if chash < 0 or chash > 255:
            raise ValueError("match.channel_hash must be 0..255")
        out["channel_hash"] = chash
    regions = _relay_string_list(data.get("regions"), "match.regions", max_len=31, max_items=32)
    if regions:
        out["regions"] = regions
    for key, label in (("sender", "match.sender"), ("text", "match.text")):
        pattern = data.get(key)
        if pattern is None or pattern == "":
            continue
        if not isinstance(pattern, str):
            raise TypeError("%s must be a string" % label)
        if len(pattern) > MAX_RELAY_PATTERN_LEN:
            raise ValueError("%s is too long" % label)
        try:
            re.compile(pattern)
        except Exception as exc:
            raise ValueError("invalid %s regex: %s" % (label, exc))
        out[key] = pattern
    return out


class RelayChannel:
    """One keyed channel used by relay content rules and decryption."""

    __slots__ = ("name", "psk", "derived", "hash")

    def __init__(self, name, psk=None):
        if not isinstance(name, str) or not name:
            raise ValueError("channel name must be a non-empty string")
        if len(name) > 31:
            raise ValueError("channel name is too long")
        self.name = name
        if psk is None:
            if not name.startswith("#"):
                raise ValueError("channel %s requires a key" % name)
            psk_bytes = hashlib.sha256(name.encode("utf-8")).digest()[:16]
            self.derived = True
        else:
            psk_bytes = bytes(psk)
            if len(psk_bytes) not in (16, 32):
                raise ValueError("channel key must be 16 or 32 bytes")
            self.derived = False
        self.psk = psk_bytes
        self.hash = hashlib.sha256(psk_bytes).digest()[0]

    @classmethod
    def from_dict(cls, data):
        _mapping(data, "channel")
        _check_keys(data, ("name", "key"), "channel")
        name = data.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError("channel name must be a non-empty string")
        key = data.get("key")
        if key is None or key == "":
            return cls(name, None)
        psk = _relay_hex_bytes(key, 32, "channel key")
        if len(psk) not in (16, 32):
            raise ValueError("channel key must be 16 or 32 bytes")
        return cls(name, psk)

    def to_dict(self):
        out = {"name": self.name}
        if not self.derived:
            out["key"] = self.psk.hex().upper()
        return out

    def public_dict(self):
        return {
            "name": self.name,
            "hash": self.hash,
            "derived": self.derived,
        }


class RelayRule:
    """One user-facing ordered relay filter rule."""

    __slots__ = ("id", "name", "enabled", "action", "match", "probability", "throttle_s")

    def __init__(self, rule_id, name, action, match=None, enabled=True,
                 probability=100, throttle_s=0):
        if not isinstance(rule_id, str) or not rule_id or len(rule_id) > 64:
            raise ValueError("rule id must be a non-empty string up to 64 chars")
        if not isinstance(name, str) or not name or len(name) > 64:
            raise ValueError("rule name must be a non-empty string up to 64 chars")
        if action not in ("drop", "allow"):
            raise ValueError("rule action must be drop or allow")
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean")
        if isinstance(probability, bool) or not isinstance(probability, int):
            raise TypeError("probability must be an integer")
        if probability < 1 or probability > 100:
            raise ValueError("probability must be 1..100")
        if isinstance(throttle_s, bool) or not isinstance(throttle_s, int):
            raise TypeError("throttle_s must be an integer")
        if throttle_s < 0 or throttle_s > 65535:
            raise ValueError("throttle_s must be 0..65535")
        self.id = rule_id
        self.name = name
        self.enabled = enabled
        self.action = action
        self.match = _normalize_relay_match(match)
        self.probability = probability
        self.throttle_s = throttle_s

    @classmethod
    def from_dict(cls, data):
        _mapping(data, "rule")
        _check_keys(
            data,
            ("id", "name", "enabled", "action", "match", "probability", "throttle_s"),
            "rule",
        )
        if "id" not in data or "name" not in data or "action" not in data:
            raise ValueError("rule needs id, name and action")
        return cls(
            data.get("id"),
            data.get("name"),
            data.get("action"),
            data.get("match"),
            data.get("enabled", True),
            data.get("probability", 100),
            data.get("throttle_s", 0),
        )

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "action": self.action,
            "match": self.match,
            "probability": self.probability,
            "throttle_s": self.throttle_s,
        }

    def to_rule(self):
        match = self.match
        conditions = []
        if match.get("types"):
            conditions.append(
                ValueMatch(
                    Field.PAYLOAD_TYPE,
                    Operator.IN,
                    [_PAYLOAD_TYPE_IDS[name] for name in match["types"]],
                )
            )
        route = match.get("route")
        if route == "flood":
            conditions.append(
                ValueMatch(
                    Field.ROUTE,
                    Operator.IN,
                    [ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD],
                )
            )
        elif route == "direct":
            conditions.append(
                ValueMatch(
                    Field.ROUTE,
                    Operator.IN,
                    [ROUTE_DIRECT, ROUTE_TRANSPORT_DIRECT],
                )
            )
        for key, field in (
            ("hops", Field.HOPS),
            ("length", Field.LENGTH),
            ("snr", Field.SNR),
            ("rssi", Field.RSSI),
        ):
            interval = match.get(key)
            if interval is not None:
                conditions.append(ValueMatch(field, Operator.INTERVAL, list(interval)))
        if match.get("src"):
            conditions.append(
                ValueMatch(
                    Field.SRC_HASH,
                    Operator.IN,
                    [int(item, 16) for item in match["src"]],
                )
            )
        path = match.get("path")
        if path:
            conditions.append(
                PathMatch(
                    [bytes.fromhex(item) for item in path["hashes"]],
                    path.get("anchor", "any"),
                )
            )
        if match.get("path_sizes"):
            conditions.append(
                ValueMatch(
                    Field.PACKET_PATH_HASH_SIZE,
                    Operator.IN,
                    list(match["path_sizes"]),
                )
            )
        if match.get("channels"):
            conditions.append(
                ValueMatch(Field.CHANNEL, Operator.IN, list(match["channels"]))
            )
        if match.get("channel_hash") is not None:
            conditions.append(
                ValueMatch(
                    Field.CHANNEL_HASH,
                    Operator.IS,
                    int(match["channel_hash"]),
                )
            )
        if match.get("regions"):
            conditions.append(
                ValueMatch(Field.REGION, Operator.IN, list(match["regions"]))
            )
        if match.get("sender"):
            conditions.append(
                ValueMatch(Field.SENDER, Operator.REGEX, match["sender"])
            )
        if match.get("text"):
            conditions.append(
                ValueMatch(Field.TEXT, Operator.REGEX, match["text"])
            )
        if not conditions:
            when = ValueMatch(Field.IS_FLOOD, Operator.IN, [True, False])
        elif len(conditions) == 1:
            when = conditions[0]
        else:
            when = All(conditions)
        action_kind = (
            ActionKind.DROP if self.action == "drop" else ActionKind.FORWARD
        )
        return Rule(
            self.id,
            when,
            Action(action_kind, reason=self.name),
            enabled=self.enabled,
            probability=self.probability,
            throttle_s=self.throttle_s,
        )


def _normalize_relay_services(services):
    out = {
        "advert_limiter": {"enabled": False, "hours": 0},
        "dead_pair": {"enabled": False},
    }
    if services is None:
        return out
    _mapping(services, "services")
    _check_keys(services, ("advert_limiter", "dead_pair"), "relay filter service")
    advert = services.get("advert_limiter")
    if advert is not None:
        _mapping(advert, "services.advert_limiter")
        _check_keys(advert, ("enabled", "hours"), "services.advert_limiter")
        enabled = _bool_setting(advert, "enabled", "services.advert_limiter")
        hours = advert.get("hours", 0)
        if isinstance(hours, bool) or not isinstance(hours, int):
            raise TypeError("services.advert_limiter.hours must be an integer")
        if hours < 0 or hours > 65535:
            raise ValueError("services.advert_limiter.hours must be 0..65535")
        if enabled and hours < 1:
            raise ValueError("services.advert_limiter.hours must be >= 1 when enabled")
        out["advert_limiter"] = {"enabled": enabled, "hours": hours}
    dead = services.get("dead_pair")
    if dead is not None:
        _mapping(dead, "services.dead_pair")
        _check_keys(dead, ("enabled",), "services.dead_pair")
        out["dead_pair"] = {
            "enabled": _bool_setting(dead, "enabled", "services.dead_pair")
        }
    return out


class RelayFilterDocument:
    """Single-repeater filter rules, automatic protections and channel keys."""

    __slots__ = ("rules_enabled", "monitor", "rules", "services", "channels")

    def __init__(self, rules_enabled=True, monitor=False, rules=None,
                 services=None, channels=None):
        if not isinstance(rules_enabled, bool):
            raise TypeError("rules_enabled must be a boolean")
        if not isinstance(monitor, bool):
            raise TypeError("monitor must be a boolean")
        self.rules_enabled = rules_enabled
        self.monitor = monitor
        self.rules = []
        for item in rules or []:
            if not isinstance(item, RelayRule):
                raise TypeError("rules must contain RelayRule objects")
            self.rules.append(item)
        self.services = _normalize_relay_services(services)
        self.channels = []
        for item in channels or []:
            if not isinstance(item, RelayChannel):
                raise TypeError("channels must contain RelayChannel objects")
            self.channels.append(item)
        self.validate()

    def validate(self):
        if len(self.rules) > MAX_RULES:
            raise ValueError("too many rules: %d" % len(self.rules))
        if len(self.channels) > MAX_RELAY_CHANNELS:
            raise ValueError("too many channels: %d" % len(self.channels))
        channel_names = {}
        for channel in self.channels:
            if channel.name in channel_names:
                raise ValueError("duplicate channel name: %s" % channel.name)
            channel_names[channel.name] = True
        seen = {}
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError("duplicate rule id: %s" % rule.id)
            seen[rule.id] = True
            for name in rule.match.get("channels", []) or []:
                if name not in channel_names:
                    raise ValueError(
                        "rule %s references unknown channel: %s"
                        % (rule.id, name)
                    )
        return self

    @classmethod
    def from_dict(cls, data, catalog=None, state_catalog=None):
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise TypeError("relay filter document must be an object")
        _check_keys(
            data,
            ("version", "rules_enabled", "monitor", "rules", "services", "channels"),
            "relay filter",
        )
        version = data.get("version", RELAY_FILTER_VERSION)
        if version != RELAY_FILTER_VERSION:
            raise ValueError("unsupported relay filter version: %r" % (version,))
        channels = []
        raw_channels = data.get("channels", []) or []
        if not isinstance(raw_channels, list):
            raise ValueError("channels must be a list")
        for item in raw_channels:
            channels.append(
                item if isinstance(item, RelayChannel) else RelayChannel.from_dict(item)
            )
        rules = []
        raw_rules = data.get("rules", []) or []
        if not isinstance(raw_rules, list):
            raise ValueError("rules must be a list")
        for item in raw_rules:
            rules.append(item if isinstance(item, RelayRule) else RelayRule.from_dict(item))
        return cls(
            data.get("rules_enabled", True),
            data.get("monitor", False),
            rules,
            data.get("services"),
            channels,
        )

    def to_dict(self):
        return {
            "version": RELAY_FILTER_VERSION,
            "rules_enabled": self.rules_enabled,
            "monitor": self.monitor,
            "rules": [rule.to_dict() for rule in self.rules],
            "services": {
                "advert_limiter": dict(self.services["advert_limiter"]),
                "dead_pair": dict(self.services["dead_pair"]),
            },
            "channels": [channel.to_dict() for channel in self.channels],
        }

    def compile(self):
        rule_objs = [rule.to_rule() for rule in self.rules]
        policy = FilterPolicy(
            enabled=self.rules_enabled,
            default=DefaultAction.FORWARD,
            mode=Mode.SHADOW if self.monitor else Mode.ENFORCE,
            rules=rule_objs,
        )
        operator = ("rules", policy) if rule_objs else None
        adaptive = []
        advert_limiter = None
        dead_pair = None
        advert = self.services.get("advert_limiter") or {}
        if advert.get("enabled"):
            hours = int(advert.get("hours") or 0)
            advert_limiter = AdvertLimiter(
                limit=1,
                window_ms=hours * 3600000,
                name="advert_limiter",
            )
            adaptive.append(("advert_limiter", advert_limiter))
        dead = self.services.get("dead_pair") or {}
        if dead.get("enabled"):
            dead_pair = DeadPairFilter()
            adaptive.append(("dead_pair", dead_pair))
        relay = RelayPolicy(operator=operator, adaptive=adaptive)
        relay.validate_for(Stages.RELAY)
        active = bool(adaptive) or (
            self.rules_enabled and any(rule.enabled for rule in self.rules)
        )
        return {
            "policy": relay,
            "active": active,
            "advert_limiter": advert_limiter,
            "dead_pair": dead_pair,
            "channels": [(channel.name, channel.psk) for channel in self.channels],
        }

    @classmethod
    def default_policy(cls):
        return cls()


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


__all__ = [
    "Action",
    "ActionKind",
    "AdmissionPolicy",
    "AdvertLimiter",
    "BatteryGateCheck",
    "DeadPairFilter",
    "Descriptor",
    "Events",
    "EVENT_DESCRIPTORS",
    "Field",
    "PathMatch",
    "Predicate",
    "QuietHoursCheck",
    "RateLimitCheck",
    "RelayChannel",
    "RelayFilterDocument",
    "RelayPolicy",
    "RelayRule",
    "SpamFilter",
    "StagePolicy",
    "Stages",
    "STAGE_DESCRIPTORS",
    "condition_fields",
    "event_descriptor",
    "export_catalog",
    "stage_descriptor",
    "All",
    "Any",
    "BloomFilter",
    "BoundedTable",
    "Correlator",
    "Decision",
    "DefaultAction",
    "Facts",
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
    "fingerprint",
    "sender_text_fingerprint",
    "text_fingerprint",
    "token_fingerprint",
]