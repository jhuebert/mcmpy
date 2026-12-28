"""CayenneLPP telemetry codec (MeshCore-compatible sensor payloads).

Encoders return bytes ``channel(1) | type(1) | value(N)`` in big-endian LPP
format. Decoders return a list of ``{"channel", "type", "name", "value"}``
dicts. MicroPython-compatible.
"""

from ._constants import (
    LPP_ACCELEROMETER,
    LPP_ACCELEROMETER_MULT,
    LPP_ALTITUDE,
    LPP_ALTITUDE_MULT,
    LPP_ANALOG_INPUT,
    LPP_ANALOG_INPUT_MULT,
    LPP_ANALOG_INPUT_SIZE,
    LPP_ANALOG_OUTPUT,
    LPP_ANALOG_OUTPUT_MULT,
    LPP_ANALOG_OUTPUT_SIZE,
    LPP_BAROMETRIC_PRESSURE,
    LPP_BAROMETRIC_PRESSURE_MULT,
    LPP_COLOUR,
    LPP_CONCENTRATION,
    LPP_CURRENT,
    LPP_CURRENT_MULT,
    LPP_DIGITAL_INPUT,
    LPP_DIGITAL_OUTPUT,
    LPP_DIRECTION,
    LPP_DISTANCE,
    LPP_DISTANCE_MULT,
    LPP_ENERGY,
    LPP_ENERGY_MULT,
    LPP_FREQUENCY,
    LPP_GENERIC_SENSOR,
    LPP_GPS,
    LPP_GPS_ALT_MULT,
    LPP_GPS_LAT_LON_MULT,
    LPP_GYROMETER,
    LPP_GYROMETER_MULT,
    LPP_LUMINOSITY,
    LPP_PERCENTAGE,
    LPP_POLYLINE,
    LPP_POWER,
    LPP_PRESENCE,
    LPP_RELATIVE_HUMIDITY,
    LPP_RELATIVE_HUMIDITY_MULT,
    LPP_SWITCH,
    LPP_TEMPERATURE,
    LPP_TEMPERATURE_MULT,
    LPP_UNIXTIME,
    LPP_VOLTAGE,
    LPP_VOLTAGE_MULT,
)


class LPPRangeError(ValueError):
    """Raised when an LPP value cannot be represented by its field width."""


# type -> (readable name, total value byte count, multiplier, signed)
LPP_TYPES = {
    LPP_DIGITAL_INPUT: ("digital_input", 1, 1, False),
    LPP_DIGITAL_OUTPUT: ("digital_output", 1, 1, False),
    LPP_ANALOG_INPUT: ("analog_input", LPP_ANALOG_INPUT_SIZE, LPP_ANALOG_INPUT_MULT, True),
    LPP_ANALOG_OUTPUT: ("analog_output", LPP_ANALOG_OUTPUT_SIZE, LPP_ANALOG_OUTPUT_MULT, True),
    LPP_GENERIC_SENSOR: ("generic_sensor", 4, 1, False),
    LPP_LUMINOSITY: ("illuminance", 2, 1, False),
    LPP_PRESENCE: ("presence", 1, 1, False),
    LPP_TEMPERATURE: ("temperature", 2, LPP_TEMPERATURE_MULT, True),
    LPP_RELATIVE_HUMIDITY: ("humidity", 1, LPP_RELATIVE_HUMIDITY_MULT, False),
    LPP_ACCELEROMETER: ("accelerometer", 6, LPP_ACCELEROMETER_MULT, True),
    LPP_BAROMETRIC_PRESSURE: ("barometer", 2, LPP_BAROMETRIC_PRESSURE_MULT, False),
    LPP_VOLTAGE: ("voltage", 2, LPP_VOLTAGE_MULT, False),
    LPP_CURRENT: ("current", 2, LPP_CURRENT_MULT, False),
    LPP_FREQUENCY: ("frequency", 4, 1, False),
    LPP_PERCENTAGE: ("percentage", 1, 1, False),
    LPP_ALTITUDE: ("altitude", 2, LPP_ALTITUDE_MULT, True),
    LPP_CONCENTRATION: ("concentration", 2, 1, False),
    LPP_POWER: ("power", 2, 1, False),
    LPP_DISTANCE: ("distance", 4, LPP_DISTANCE_MULT, False),
    LPP_ENERGY: ("energy", 4, LPP_ENERGY_MULT, False),
    LPP_DIRECTION: ("direction", 2, 1, False),
    LPP_UNIXTIME: ("unixtime", 4, 1, False),
    LPP_GYROMETER: ("gyrometer", 6, LPP_GYROMETER_MULT, True),
    LPP_COLOUR: ("colour", 3, 1, False),
    LPP_GPS: ("gps", 9, LPP_GPS_LAT_LON_MULT, True),
    LPP_SWITCH: ("switch", 1, 1, False),
}

# Multi-field types: tuple of (field byte width, multiplier, signed).
_LPP_FIELDS = {
    LPP_ACCELEROMETER: (
        (2, LPP_ACCELEROMETER_MULT, True),
        (2, LPP_ACCELEROMETER_MULT, True),
        (2, LPP_ACCELEROMETER_MULT, True),
    ),
    LPP_GYROMETER: (
        (2, LPP_GYROMETER_MULT, True),
        (2, LPP_GYROMETER_MULT, True),
        (2, LPP_GYROMETER_MULT, True),
    ),
    LPP_COLOUR: (
        (1, 1, False),
        (1, 1, False),
        (1, 1, False),
    ),
    LPP_GPS: (
        (3, LPP_GPS_LAT_LON_MULT, True),
        (3, LPP_GPS_LAT_LON_MULT, True),
        (3, LPP_GPS_ALT_MULT, True),
    ),
}


def entry_size(kind):
    """Return the encoded byte size of one LPP entry including its header."""
    info = LPP_TYPES.get(kind)
    if info is None:
        raise ValueError("unsupported LPP type %r" % (kind,))
    return 2 + info[1]


def _fields(kind):
    fields = _LPP_FIELDS.get(kind)
    if fields is not None:
        return fields
    info = LPP_TYPES[kind]
    return ((info[1], info[2], info[3]),)


def _pack_field(value, width, multiplier, signed):
    try:
        scaled = int(round(float(value) * multiplier))
    except Exception:
        raise LPPRangeError("invalid LPP value %r" % (value,))
    bits = width * 8
    if signed:
        lo = -(1 << (bits - 1))
        hi = (1 << (bits - 1)) - 1
    else:
        lo = 0
        hi = (1 << bits) - 1
    if scaled < lo or scaled > hi:
        raise LPPRangeError(
            "LPP value %r scaled to %d, outside %d..%d" % (value, scaled, lo, hi)
        )
    if signed and scaled < 0:
        scaled += 1 << bits
    out = bytearray()
    for i in range(width):
        shift = 8 * (width - 1 - i)
        out.append((scaled >> shift) & 0xFF)
    return bytes(out)


def encode(channel, kind, value, *args):
    """Encode one LPP entry for an upstream LPP kind byte."""
    if isinstance(channel, bool) or not isinstance(channel, int):
        raise ValueError("LPP channel must be an integer")
    if channel < 0 or channel > 0xFF:
        raise LPPRangeError("LPP channel %r is outside 0..255" % (channel,))
    if isinstance(kind, bool) or not isinstance(kind, int) or kind not in LPP_TYPES:
        raise ValueError("unsupported LPP type %r" % (kind,))
    fields = _fields(kind)
    if len(fields) == 1:
        if args:
            raise ValueError("LPP type %d expects one value" % kind)
        values = (value,)
    else:
        if args:
            values = (value,) + args
        elif isinstance(value, (tuple, list)):
            values = tuple(value)
        else:
            raise ValueError("LPP type %d expects a tuple of values" % kind)
        if kind == LPP_GPS and len(values) == 2:
            values = (values[0], values[1], 0.0)
        if len(values) != len(fields):
            raise ValueError(
                "LPP type %d expects %d values" % (kind, len(fields))
            )
    out = bytearray((channel, kind))
    for field_value, spec in zip(values, fields):
        out.extend(_pack_field(field_value, spec[0], spec[1], spec[2]))
    return bytes(out)


def _read_unsigned(raw, width):
    out = 0
    for i in range(width):
        out = (out << 8) | raw[i]
    return out


def _read_signed(raw, width):
    out = _read_unsigned(raw, width)
    bits = width * 8
    if out & (1 << (bits - 1)):
        out -= 1 << bits
    return out


def _decode_value(kind, raw):
    fields = _fields(kind)
    if len(fields) == 1:
        width, multiplier, signed = fields[0]
        value = _read_signed(raw, width) if signed else _read_unsigned(raw, width)
        return value if multiplier == 1 else value / float(multiplier)
    out = []
    offset = 0
    for width, multiplier, signed in fields:
        chunk = raw[offset : offset + width]
        value = _read_signed(chunk, width) if signed else _read_unsigned(chunk, width)
        out.append(value if multiplier == 1 else value / float(multiplier))
        offset += width
    return tuple(out)


def _decode_entry(data, offset=0):
    if offset < 0 or offset + 2 > len(data):
        raise ValueError("truncated LPP header")
    channel = data[offset]
    kind = data[offset + 1]
    info = LPP_TYPES.get(kind)
    if info is None:
        if kind == LPP_POLYLINE:
            raise ValueError("LPP polyline is raw-only")
        raise ValueError("unknown LPP type 0x%02x" % kind)
    if channel == 0:
        raise ValueError("invalid LPP channel 0")
    start = offset + 2
    end = start + info[1]
    if end > len(data):
        raise ValueError("truncated LPP value for %s" % info[0])
    return channel, kind, _decode_value(kind, data[start:end]), end


def decode(data):
    """Decode a CayenneLPP buffer into a list of sensor dicts.

    Channel 0 is the CayenneLPP end-of-data marker (also produced by zero
    padding), so decoding stops there.
    """
    data = bytes(data)
    out = []
    i = 0
    while i < len(data):
        if data[i] == 0:
            break
        if i + 2 > len(data):
            raise ValueError("truncated LPP header")
        channel, kind, value, end = _decode_entry(data, i)
        info = LPP_TYPES[kind]
        out.append({"channel": channel, "type": kind, "name": info[0], "value": value})
        i = end
    return out


def parse_entries(data):
    """Parse a complete LPP buffer into (channel, type, value) tuples."""
    data = bytes(data)
    out = []
    i = 0
    while i < len(data):
        if data[i] == 0:
            raise ValueError("invalid LPP channel 0")
        if i + 2 > len(data):
            raise ValueError("truncated LPP header")
        channel, kind, value, end = _decode_entry(data, i)
        out.append((channel, kind, value))
        i = end
    return out


def merge(*chunks):
    """Concatenate LPP chunks (or bytes) into one telemetry payload."""
    out = bytearray()
    for chunk in chunks:
        if chunk:
            out.extend(bytes(chunk))
    return bytes(out)