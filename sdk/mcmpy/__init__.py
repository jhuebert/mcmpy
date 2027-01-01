"""mcmpy — MeshCore MicroPython SDK.

Public API:
  * ``radio``, ``clock``, ``battery``: device-global hardware services.
  * ``Config`` (generic typed schema); nodes create fixed-schema configs
    internally and expose them through ``node.config()``; ``radio.config()``
    exposes the device-global fixed-schema ``RadioConfig``.
  * ``BaseNode`` with ``Repeater`` and ``Companion`` nodes sharing one radio.
  * Device-level lifecycle: ``@mesh.boot``, ``@mesh.shutdown``,
    ``@mesh.every``, ``@mesh.after``; typed observers via
    ``@mesh.listen(Events.DEVICE_RX, when=...)``.
  * Node-level typed events: ``@node.listen(Events.MESSAGE, when=...)``,
    stage policies via ``node.set_policy(Stages.RELAY, plan)``, responders via
    ``node.add_responder(...)``, and ``@node.command(..., role=...)``.
  * Generic helpers live in ``mcmpy.util``; optional networking in
    ``mcmpy.net``, ``mcmpy.mqtt`` and ``mcmpy.http``.
"""

from . import auth, battery, clock, filtering, http, mqtt, net, nodeadmin, power, radio, system, util, web
from . import telemetry
from .telemetry import LPPRangeError
from ._constants import (
    API_VERSION,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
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
    RX_DROPPED_GATE,
    RX_DUPLICATE,
    RX_TRANSIT,
    RX_FLAG_DIRECT_FORWARDED,
    RX_FLAG_DROPPED_GATE,
    RX_FLAG_DUPLICATE,
    RX_FLAG_FORWARDED,
    RX_FLAG_LOCAL,
    RX_FLAG_TRANSIT,
    RX_INVALID,
    RX_LOCAL,
    RX_OK,
    RX_QUEUE_FULL,
    STAT_NAMES,
    VERSION,
    PERM_ACL_ADMIN,
    PERM_ACL_GUEST,
    PERM_ACL_READ_ONLY,
    PERM_ACL_READ_WRITE,
    PERM_ACL_ROLE_MASK,
    TELEM_CHANNEL_SELF,
    TELEM_MODE_ALLOW_ALL,
    TELEM_MODE_ALLOW_FLAGS,
    TELEM_MODE_DENY,
    TELEM_PERM_BASE,
    TELEM_PERM_ENVIRONMENT,
    TELEM_PERM_LOCATION,
    LPP_DIGITAL_INPUT,
    LPP_DIGITAL_OUTPUT,
    LPP_ANALOG_INPUT,
    LPP_ANALOG_OUTPUT,
    LPP_GENERIC_SENSOR,
    LPP_LUMINOSITY,
    LPP_PRESENCE,
    LPP_TEMPERATURE,
    LPP_RELATIVE_HUMIDITY,
    LPP_ACCELEROMETER,
    LPP_BAROMETRIC_PRESSURE,
    LPP_VOLTAGE,
    LPP_CURRENT,
    LPP_FREQUENCY,
    LPP_PERCENTAGE,
    LPP_ALTITUDE,
    LPP_CONCENTRATION,
    LPP_POWER,
    LPP_DISTANCE,
    LPP_ENERGY,
    LPP_DIRECTION,
    LPP_UNIXTIME,
    LPP_GYROMETER,
    LPP_COLOUR,
    LPP_GPS,
    LPP_SWITCH,
    LPP_POLYLINE,
    LPP_DIGITAL_INPUT_SIZE,
    LPP_DIGITAL_OUTPUT_SIZE,
    LPP_ANALOG_INPUT_SIZE,
    LPP_ANALOG_OUTPUT_SIZE,
    LPP_GENERIC_SENSOR_SIZE,
    LPP_LUMINOSITY_SIZE,
    LPP_PRESENCE_SIZE,
    LPP_TEMPERATURE_SIZE,
    LPP_RELATIVE_HUMIDITY_SIZE,
    LPP_ACCELEROMETER_SIZE,
    LPP_BAROMETRIC_PRESSURE_SIZE,
    LPP_VOLTAGE_SIZE,
    LPP_CURRENT_SIZE,
    LPP_FREQUENCY_SIZE,
    LPP_PERCENTAGE_SIZE,
    LPP_ALTITUDE_SIZE,
    LPP_POWER_SIZE,
    LPP_DISTANCE_SIZE,
    LPP_ENERGY_SIZE,
    LPP_DIRECTION_SIZE,
    LPP_UNIXTIME_SIZE,
    LPP_GYROMETER_SIZE,
    LPP_GPS_SIZE,
    LPP_SWITCH_SIZE,
    LPP_CONCENTRATION_SIZE,
    LPP_COLOUR_SIZE,
    LPP_MIN_POLYLINE_SIZE,
    LPP_DIGITAL_INPUT_MULT,
    LPP_DIGITAL_OUTPUT_MULT,
    LPP_ANALOG_INPUT_MULT,
    LPP_ANALOG_OUTPUT_MULT,
    LPP_GENERIC_SENSOR_MULT,
    LPP_LUMINOSITY_MULT,
    LPP_PRESENCE_MULT,
    LPP_TEMPERATURE_MULT,
    LPP_RELATIVE_HUMIDITY_MULT,
    LPP_ACCELEROMETER_MULT,
    LPP_BAROMETRIC_PRESSURE_MULT,
    LPP_VOLTAGE_MULT,
    LPP_CURRENT_MULT,
    LPP_FREQUENCY_MULT,
    LPP_PERCENTAGE_MULT,
    LPP_ALTITUDE_MULT,
    LPP_POWER_MULT,
    LPP_DISTANCE_MULT,
    LPP_ENERGY_MULT,
    LPP_DIRECTION_MULT,
    LPP_UNIXTIME_MULT,
    LPP_GYROMETER_MULT,
    LPP_GPS_LAT_LON_MULT,
    LPP_GPS_ALT_MULT,
    LPP_SWITCH_MULT,
    LPP_CONCENTRATION_MULT,
    LPP_COLOUR_MULT,
    LPP_ERROR_OK,
    LPP_ERROR_OVERFLOW,
    LPP_ERROR_UNKOWN_TYPE,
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
from ._app import AppContext
from ._config import (
    Bool,
    BoundField,
    Bytes,
    CompanionConfig,
    Config,
    Field,
    Float,
    Int,
    PowerConfig,
    RadioConfig,
    RepeaterConfig,
    Str,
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


def local_companions():
    """Return live local companions that expose TCP and/or BLE."""
    from .meshcore_companion import list_local_companions

    return list_local_companions()


async def open_local_companion(pubkey):
    """Open an in-process client to a local companion by public key."""
    from .meshcore_companion import open_local_companion as _open

    return await _open(pubkey)


__all__ = [
    "VERSION",
    "API_VERSION",
    "BaseNode",
    "Repeater",
    "Companion",
    "auth",
    "radio",
    "clock",
    "battery",
    "util",
    "filtering",
    "net",
    "mqtt",
    "http",
    "nodeadmin",
    "system",
    "web",
    "power",
    "telemetry",
    "LPPRangeError",
    "PERM_ACL_ROLE_MASK",
    "PERM_ACL_GUEST",
    "PERM_ACL_READ_ONLY",
    "PERM_ACL_READ_WRITE",
    "PERM_ACL_ADMIN",
    "TELEM_PERM_BASE",
    "TELEM_PERM_LOCATION",
    "TELEM_PERM_ENVIRONMENT",
    "TELEM_MODE_DENY",
    "TELEM_MODE_ALLOW_FLAGS",
    "TELEM_MODE_ALLOW_ALL",
    "TELEM_CHANNEL_SELF",
    "LPP_DIGITAL_INPUT",
    "LPP_DIGITAL_OUTPUT",
    "LPP_ANALOG_INPUT",
    "LPP_ANALOG_OUTPUT",
    "LPP_GENERIC_SENSOR",
    "LPP_LUMINOSITY",
    "LPP_PRESENCE",
    "LPP_TEMPERATURE",
    "LPP_RELATIVE_HUMIDITY",
    "LPP_ACCELEROMETER",
    "LPP_BAROMETRIC_PRESSURE",
    "LPP_VOLTAGE",
    "LPP_CURRENT",
    "LPP_FREQUENCY",
    "LPP_PERCENTAGE",
    "LPP_ALTITUDE",
    "LPP_CONCENTRATION",
    "LPP_POWER",
    "LPP_DISTANCE",
    "LPP_ENERGY",
    "LPP_DIRECTION",
    "LPP_UNIXTIME",
    "LPP_GYROMETER",
    "LPP_COLOUR",
    "LPP_GPS",
    "LPP_SWITCH",
    "LPP_POLYLINE",
    "LPP_DIGITAL_INPUT_SIZE",
    "LPP_DIGITAL_OUTPUT_SIZE",
    "LPP_ANALOG_INPUT_SIZE",
    "LPP_ANALOG_OUTPUT_SIZE",
    "LPP_GENERIC_SENSOR_SIZE",
    "LPP_LUMINOSITY_SIZE",
    "LPP_PRESENCE_SIZE",
    "LPP_TEMPERATURE_SIZE",
    "LPP_RELATIVE_HUMIDITY_SIZE",
    "LPP_ACCELEROMETER_SIZE",
    "LPP_BAROMETRIC_PRESSURE_SIZE",
    "LPP_VOLTAGE_SIZE",
    "LPP_CURRENT_SIZE",
    "LPP_FREQUENCY_SIZE",
    "LPP_PERCENTAGE_SIZE",
    "LPP_ALTITUDE_SIZE",
    "LPP_POWER_SIZE",
    "LPP_DISTANCE_SIZE",
    "LPP_ENERGY_SIZE",
    "LPP_DIRECTION_SIZE",
    "LPP_UNIXTIME_SIZE",
    "LPP_GYROMETER_SIZE",
    "LPP_GPS_SIZE",
    "LPP_SWITCH_SIZE",
    "LPP_CONCENTRATION_SIZE",
    "LPP_COLOUR_SIZE",
    "LPP_MIN_POLYLINE_SIZE",
    "LPP_DIGITAL_INPUT_MULT",
    "LPP_DIGITAL_OUTPUT_MULT",
    "LPP_ANALOG_INPUT_MULT",
    "LPP_ANALOG_OUTPUT_MULT",
    "LPP_GENERIC_SENSOR_MULT",
    "LPP_LUMINOSITY_MULT",
    "LPP_PRESENCE_MULT",
    "LPP_TEMPERATURE_MULT",
    "LPP_RELATIVE_HUMIDITY_MULT",
    "LPP_ACCELEROMETER_MULT",
    "LPP_BAROMETRIC_PRESSURE_MULT",
    "LPP_VOLTAGE_MULT",
    "LPP_CURRENT_MULT",
    "LPP_FREQUENCY_MULT",
    "LPP_PERCENTAGE_MULT",
    "LPP_ALTITUDE_MULT",
    "LPP_POWER_MULT",
    "LPP_DISTANCE_MULT",
    "LPP_ENERGY_MULT",
    "LPP_DIRECTION_MULT",
    "LPP_UNIXTIME_MULT",
    "LPP_GYROMETER_MULT",
    "LPP_GPS_LAT_LON_MULT",
    "LPP_GPS_ALT_MULT",
    "LPP_SWITCH_MULT",
    "LPP_CONCENTRATION_MULT",
    "LPP_COLOUR_MULT",
    "LPP_ERROR_OK",
    "LPP_ERROR_OVERFLOW",
    "LPP_ERROR_UNKOWN_TYPE",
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
    "AppContext",
    "Config",
    "RadioConfig",
    "RepeaterConfig",
    "CompanionConfig",
    "PowerConfig",
    "Str",
    "Int",
    "Bool",
    "Float",
    "Bytes",
    "Field",
    "BoundField",
    "PacketType",
    "Route",
    "ROUTE_FLOOD",
    "ROUTE_DIRECT",
    "ROUTE_TRANSPORT_FLOOD",
    "ROUTE_TRANSPORT_DIRECT",
    "PAYLOAD_REQ",
    "PAYLOAD_RESPONSE",
    "PAYLOAD_TXT_MSG",
    "PAYLOAD_ACK",
    "PAYLOAD_ADVERT",
    "PAYLOAD_GRP_TXT",
    "PAYLOAD_GRP_DATA",
    "PAYLOAD_ANON_REQ",
    "PAYLOAD_PATH",
    "PAYLOAD_TRACE",
    "PAYLOAD_MULTIPART",
    "PAYLOAD_CONTROL",
    "PAYLOAD_RAW_CUSTOM",
    "build_packet",
    "parse_packet",
    "format_path",
    "build_epoch",
    "BUILD_EPOCH",
    "local_companions",
    "open_local_companion",
    "reboot_to_manager",
]


# -- device-level listeners and lifecycle ----------------------------------

def listen(event, fn=None, when=None):
    """Register a device-wide typed listener (see ``mcmpy.events``)."""
    if fn is None:
        return lambda f: listen(event, f, when=when)
    return get_device().listen(event, fn, when=when)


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
