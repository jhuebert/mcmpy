"""mcmpy — MeshCore MicroPython SDK.

Public API:
  * ``radio``, ``clock``, ``battery``: device-global hardware services.
  * ``Config`` (generic typed schema); nodes create fixed-schema configs
    internally and expose them through ``node.config()``; ``radio.config()``
    exposes the device-global fixed-schema ``RadioConfig``.
  * ``BaseNode`` with ``Repeater`` and ``Companion`` nodes sharing one radio.
  * Device-level decorators: ``@mesh.boot``, ``@mesh.shutdown``,
    ``@mesh.every``, ``@mesh.after``, ``@mesh.on("rx"|"tx"|"advert")``.
  * Node-level behaviour: ``@node.on(...)``, ``@node.gate(...)``,
    ``@node.command(..., role=...)``.
  * Generic helpers live in ``mcmpy.util``; optional networking in
    ``mcmpy.net``, ``mcmpy.mqtt`` and ``mcmpy.http``.
"""

from . import battery, clock, filtering, http, mqtt, net, radio, util
from . import telemetry
from ._constants import (
    ACK,
    ACTION_DROP,
    ACTION_FORWARD,
    ACTION_PASS,
    ADVERT,
    ANON_REQ,
    API_VERSION,
    CONTROL,
    DIRECT,
    DROP,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
    FLOOD,
    FORWARD,
    GRP_DATA,
    GRP_TXT,
    MULTIPART,
    PASS,
    PATH,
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
    POLICY_BATTERY_GATE,
    POLICY_DROP_CHANNEL,
    POLICY_DROP_PREFIX,
    POLICY_DROP_TYPE,
    POLICY_QUIET_HOURS,
    POLICY_RATE_LIMIT,
    RAW,
    RAW_CUSTOM,
    REQ,
    RESPONSE,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
    RX_DROPPED_GATE,
    RX_DUPLICATE,
    RX_FLAG_DIRECT_FORWARDED,
    RX_FLAG_DROPPED_GATE,
    RX_FLAG_DUPLICATE,
    RX_FLAG_FORWARDED,
    RX_FLAG_LOCAL,
    RX_INVALID,
    RX_LOCAL,
    RX_OK,
    RX_QUEUE_FULL,
    STAT_NAMES,
    TRACE,
    TRANSPORT_DIRECT,
    TRANSPORT_FLOOD,
    TXT,
    VERSION,
    Action,
    PacketType,
    Route,
)
from ._model import Advert, Channel, Contact, Packet, build_packet, format_path, parse_packet
from .messaging import (
    ADV_TYPE_CHAT,
    ADV_TYPE_REPEATER,
    ADV_TYPE_ROOM,
    ADV_TYPE_SENSOR,
    REQ_TYPE_GET_OWNER_INFO,
    REQ_TYPE_GET_STATUS,
    REQ_TYPE_GET_TELEMETRY_DATA,
    REQ_TYPE_KEEP_ALIVE,
    RESP_SERVER_LOGIN_OK,
    TXT_TYPE_CLI_COMMAND,
    TXT_TYPE_CLI_DATA,
    TXT_TYPE_PLAIN,
    TXT_TYPE_SIGNED_PLAIN,
)
from ._config import (
    Bool,
    BoundField,
    Bytes,
    CompanionConfig,
    Config,
    Field,
    Float,
    Int,
    RadioConfig,
    RepeaterConfig,
    Str,
    app_config_dir,
)
from ._device import get_device, reset_device
from .node import (
    BaseNode,
    Companion,
    Repeater,
    region_key,
)

__version__ = VERSION

# Firmware build timestamp (Unix seconds) used e.g. to reject stale adverts.
BUILD_EPOCH = 1767225600


def build_epoch():
    return BUILD_EPOCH


__all__ = [
    "VERSION",
    "API_VERSION",
    "BaseNode",
    "Repeater",
    "Companion",
    "radio",
    "clock",
    "battery",
    "util",
    "filtering",
    "net",
    "mqtt",
    "http",
    "telemetry",
    "get_device",
    "reset_device",
    "region_key",
    "Channel",
    "Contact",
    "Packet",
    "Advert",
    "ADV_TYPE_CHAT",
    "ADV_TYPE_REPEATER",
    "ADV_TYPE_ROOM",
    "ADV_TYPE_SENSOR",
    "TXT_TYPE_PLAIN",
    "TXT_TYPE_CLI_DATA",
    "TXT_TYPE_SIGNED_PLAIN",
    "TXT_TYPE_CLI_COMMAND",
    "REQ_TYPE_GET_STATUS",
    "REQ_TYPE_KEEP_ALIVE",
    "REQ_TYPE_GET_TELEMETRY_DATA",
    "REQ_TYPE_GET_OWNER_INFO",
    "RESP_SERVER_LOGIN_OK",
    "Config",
    "app_config_dir",
    "RadioConfig",
    "RepeaterConfig",
    "CompanionConfig",
    "Str",
    "Int",
    "Bool",
    "Float",
    "Bytes",
    "Field",
    "BoundField",
    "PacketType",
    "Route",
    "Action",
    "build_packet",
    "parse_packet",
    "format_path",
    "build_epoch",
    "BUILD_EPOCH",
    "reboot_to_manager",
]


# -- device-level decorators ----------------------------------------------

def on(event, fn=None, types=None, channel=None, kind=None, contact=None, verified=None):
    """Register a device-wide observer for ``rx``, ``tx``, ``advert``, ``boot`` or ``shutdown``."""
    if fn is None:
        return lambda f: on(
            event, f, types=types, channel=channel, kind=kind,
            contact=contact, verified=verified,
        )
    dev = get_device()
    if kind is None and contact is None:
        return dev.on(event, fn, types=types, channel=channel, verified=verified)

    def _filtered(obj):
        if kind is not None and getattr(obj, "kind", None) != kind:
            return None
        if contact is not None:
            expected = contact.pubkey if isinstance(contact, Contact) else contact
            if getattr(obj, "contact_name", None) != expected and getattr(obj, "pubkey", None) != expected:
                return None
        return fn(obj)

    return dev.on(event, _filtered, types=types, channel=channel, verified=verified)


def boot(fn=None):
    if fn is None:
        return lambda f: boot(f)
    return get_device().boot(fn)


def shutdown(fn=None):
    if fn is None:
        return lambda f: shutdown(f)
    return get_device().shutdown(fn)


def every(seconds=None, fn=None):
    if fn is None:
        return lambda f: every(seconds, f)
    return get_device().every(seconds, fn)


def after(seconds=None, fn=None):
    if fn is None:
        return lambda f: after(seconds, f)
    return get_device().after(seconds, fn)


# -- lifecycle -------------------------------------------------------------

def start(now_ms=None):
    return get_device().start(now_ms)


def step(now_ms=None):
    return get_device().step(now_ms)


def run(step_ms=5):
    return get_device().run(step_ms)


def run_for(duration_ms, step_ms=5):
    return get_device().run_for(duration_ms, step_ms)


def run_background(step_ms=5):
    return get_device().run_background(step_ms)


def stop():
    return get_device().stop()


def run_with_repl(step_ms=5):
    return get_device().run_with_repl(step_ms)


def reset():
    """Reset the device manager (useful for tests and reconfiguration)."""
    reset_device()


def reboot_to_manager():
    """Set the boot flag and reset the device into manager mode.

    Apps with a UI should expose this as a Return to manager action so users
    can switch apps, install updates or back up files without a CLI. Recovery
    is also available through the boot button gesture and automatic fallback
    when no app is installed or repeated boots fail.
    """
    from . import _apps

    return _apps.request_manager_boot(reset=True)
