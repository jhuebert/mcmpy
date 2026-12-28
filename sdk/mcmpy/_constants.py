"""Shared constants for the mcmpy SDK (MicroPython and CPython compatible)."""

VERSION = "0.4.0"
API_VERSION = 1

# Route types (MeshCore wire format).
ROUTE_TRANSPORT_FLOOD = 0
ROUTE_FLOOD = 1
ROUTE_DIRECT = 2
ROUTE_TRANSPORT_DIRECT = 3

# Payload types (MeshCore wire format).
PAYLOAD_REQ = 0x00
PAYLOAD_RESPONSE = 0x01
PAYLOAD_TXT_MSG = 0x02
PAYLOAD_ACK = 0x03
PAYLOAD_ADVERT = 0x04
PAYLOAD_GRP_TXT = 0x05
PAYLOAD_GRP_DATA = 0x06
PAYLOAD_ANON_REQ = 0x07
PAYLOAD_PATH = 0x08
PAYLOAD_TRACE = 0x09
PAYLOAD_MULTIPART = 0x0A
PAYLOAD_CONTROL = 0x0B
PAYLOAD_RAW_CUSTOM = 0x0F

# Event types.
EVENT_RX = 1
EVENT_TX = 2
EVENT_TIMER = 3

# RX event flags.
RX_FLAG_FORWARDED = 0x01
RX_FLAG_DROPPED_GATE = 0x02
RX_FLAG_LOCAL = 0x04
RX_FLAG_DIRECT_FORWARDED = 0x08
RX_FLAG_DUPLICATE = 0x10

# Stage callback return codes used between the runtime and C kernel.
ACTION_DROP = 0
ACTION_PASS = 1

# RX status codes.
RX_INVALID = -2
RX_DUPLICATE = -1
RX_DROPPED_GATE = 0
RX_OK = 1
RX_LOCAL = 2
RX_QUEUE_FULL = -3

# Friendly aliases used by apps.
FLOOD = ROUTE_FLOOD
DIRECT = ROUTE_DIRECT
TRANSPORT_FLOOD = ROUTE_TRANSPORT_FLOOD
TRANSPORT_DIRECT = ROUTE_TRANSPORT_DIRECT

REQ = PAYLOAD_REQ
RESPONSE = PAYLOAD_RESPONSE
TXT = PAYLOAD_TXT_MSG
ACK = PAYLOAD_ACK
ADVERT = PAYLOAD_ADVERT
GRP_TXT = PAYLOAD_GRP_TXT
GRP_DATA = PAYLOAD_GRP_DATA
ANON_REQ = PAYLOAD_ANON_REQ
PATH = PAYLOAD_PATH
TRACE = PAYLOAD_TRACE
MULTIPART = PAYLOAD_MULTIPART
CONTROL = PAYLOAD_CONTROL
RAW_CUSTOM = PAYLOAD_RAW_CUSTOM
RAW = PAYLOAD_RAW_CUSTOM

STAT_NAMES = (
    "rx_total",
    "rx_valid",
    "rx_dup",
    "rx_dropped_gate",
    "rx_forwarded",
    "rx_direct_forwarded",
    "rx_local",
    "tx_total",
    "tx_bytes",
    "tx_airtime_ms",
    "events_dropped",
    "timers_fired",
    "gate_calls",
    "gate_drops",
    "tx_queue_drops",
    "tx_flood",
    "tx_direct",
    "rx_flood",
    "rx_airtime_ms",
    "rx_errors",
    "tx_queue_len",
)


class Route:
    """Namespace for route-type constants (usable in annotations/filters)."""

    TRANSPORT_FLOOD = ROUTE_TRANSPORT_FLOOD
    FLOOD = ROUTE_FLOOD
    DIRECT = ROUTE_DIRECT
    TRANSPORT_DIRECT = ROUTE_TRANSPORT_DIRECT


class PacketType:
    """Namespace for payload-type constants."""

    REQ = PAYLOAD_REQ
    RESPONSE = PAYLOAD_RESPONSE
    TXT = PAYLOAD_TXT_MSG
    ACK = PAYLOAD_ACK
    ADVERT = PAYLOAD_ADVERT
    GRP_TXT = PAYLOAD_GRP_TXT
    GRP_DATA = PAYLOAD_GRP_DATA
    ANON_REQ = PAYLOAD_ANON_REQ
    PATH = PAYLOAD_PATH
    TRACE = PAYLOAD_TRACE
    MULTIPART = PAYLOAD_MULTIPART
    CONTROL = PAYLOAD_CONTROL
    RAW_CUSTOM = PAYLOAD_RAW_CUSTOM
