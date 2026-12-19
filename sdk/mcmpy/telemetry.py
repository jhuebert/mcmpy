"""CayenneLPP telemetry helpers (MeshCore-compatible sensor payloads).

Encoders return bytes ``channel(1) | type(1) | value(N)`` in big-endian LPP
format. Decoders return a list of ``{"channel", "type", "name", "value"}``
dicts. MicroPython-compatible (no struct format >f or float packing).
"""

# type -> (name, kind, length)
LPP_TYPES = {
    0x00: ("digital_input", "u8", 1),
    0x01: ("digital_output", "u8", 1),
    0x02: ("analog_input", "s16_0.01", 2),
    0x03: ("analog_output", "s16_0.01", 2),
    0x65: ("illuminance", "u16", 2),
    0x66: ("presence", "u8", 1),
    0x67: ("temperature", "s16_0.1", 2),
    0x68: ("humidity", "u8_0.5", 1),
    0x71: ("accelerometer", "accel", 6),
    0x73: ("barometer", "u16_0.1", 2),
    0x74: ("voltage", "u16_0.01", 2),
    0x75: ("current", "u16_0.001", 2),
    0x78: ("percentage", "u8", 1),
    0x79: ("altitude", "s16_1", 2),
    0x88: ("gps", "gps", 9),
}

NAME_TO_TYPE = {v[0]: k for k, v in LPP_TYPES.items()}


def _s24(v):
    if v < 0:
        v += 1 << 24
    v &= 0xFFFFFF
    return bytes(((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF))


def _u16(v):
    v = int(v)
    if v < 0:
        v = 0
    elif v > 0xFFFF:
        v = 0xFFFF
    return bytes(((v >> 8) & 0xFF, v & 0xFF))


def _s16(v):
    v = int(v)
    if v < -32768:
        v = -32768
    elif v > 32767:
        v = 32767
    if v < 0:
        v += 0x10000
    return bytes(((v >> 8) & 0xFF, v & 0xFF))


def _clamp_u8(v):
    v = int(v)
    return 0 if v < 0 else (255 if v > 255 else v)


def encode_voltage(channel, volts):
    return bytes((channel & 0xFF, 0x74)) + _u16(int(round(volts * 100)))


def encode_current(channel, amps):
    return bytes((channel & 0xFF, 0x75)) + _u16(int(round(amps * 1000)))


def encode_temperature(channel, celsius):
    return bytes((channel & 0xFF, 0x67)) + _s16(int(round(celsius * 10)))


def encode_humidity(channel, percent):
    return bytes((channel & 0xFF, 0x68)) + bytes((_clamp_u8(int(round(percent * 2))),))


def encode_percentage(channel, percent):
    return bytes((channel & 0xFF, 0x78)) + bytes((_clamp_u8(int(round(percent))),))


def encode_altitude(channel, meters):
    return bytes((channel & 0xFF, 0x79)) + _s16(int(round(meters)))


def encode_analog(channel, value):
    return bytes((channel & 0xFF, 0x02)) + _s16(int(round(value * 100)))


def encode_digital(channel, value):
    return bytes((channel & 0xFF, 0x00, 1 if value else 0))


def encode_presence(channel, value):
    return bytes((channel & 0xFF, 0x66, 1 if value else 0))


def encode_illuminance(channel, lux):
    return bytes((channel & 0xFF, 0x65)) + _u16(int(round(lux)))


def encode_barometer(channel, hpa):
    return bytes((channel & 0xFF, 0x73)) + _u16(int(round(hpa * 10)))


def encode_gps(channel, lat, lon, alt=0.0):
    lat_i = int(round(lat * 10000))
    lon_i = int(round(lon * 10000))
    alt_i = int(round(alt * 100))
    return bytes((channel & 0xFF, 0x88)) + _s24(lat_i) + _s24(lon_i) + _s24(alt_i)


def encode_accelerometer(channel, x, y, z):
    return (
        bytes((channel & 0xFF, 0x71))
        + _s16(int(round(x * 1000)))
        + _s16(int(round(y * 1000)))
        + _s16(int(round(z * 1000)))
    )


def encode(channel, kind, value, *args):
    """Encode by sensor name or LPP type byte."""
    if isinstance(kind, str):
        kind = NAME_TO_TYPE[kind]
    if kind == 0x74:
        return encode_voltage(channel, value)
    if kind == 0x75:
        return encode_current(channel, value)
    if kind == 0x67:
        return encode_temperature(channel, value)
    if kind == 0x68:
        return encode_humidity(channel, value)
    if kind == 0x78:
        return encode_percentage(channel, value)
    if kind == 0x79:
        return encode_altitude(channel, value)
    if kind == 0x02:
        return encode_analog(channel, value)
    if kind == 0x03:
        return bytes((channel & 0xFF, 0x03)) + _s16(int(round(value * 100)))
    if kind == 0x00:
        return encode_digital(channel, value)
    if kind == 0x01:
        return bytes((channel & 0xFF, 0x01, 1 if value else 0))
    if kind == 0x66:
        return encode_presence(channel, value)
    if kind == 0x65:
        return encode_illuminance(channel, value)
    if kind == 0x73:
        return encode_barometer(channel, value)
    if kind == 0x88:
        return encode_gps(channel, value, args[0], args[1] if len(args) > 1 else 0.0)
    if kind == 0x71:
        return encode_accelerometer(channel, value, args[0], args[1])
    raise ValueError("unsupported LPP type 0x%02x" % kind)


def _read_signed(bs):
    v = 0
    for b in bs:
        v = (v << 8) | b
    bits = len(bs) * 8
    if v & (1 << (bits - 1)):
        v -= 1 << bits
    return v


def _read_unsigned(bs):
    v = 0
    for b in bs:
        v = (v << 8) | b
    return v


def decode(data):
    """Decode a CayenneLPP buffer into a list of sensor dicts."""
    data = bytes(data)
    out = []
    i = 0
    while i < len(data):
        if i + 2 > len(data):
            raise ValueError("truncated LPP header")
        channel = data[i]
        ltype = data[i + 1]
        info = LPP_TYPES.get(ltype)
        if info is None:
            raise ValueError("unknown LPP type 0x%02x" % ltype)
        name, kind, length = info
        start = i + 2
        end = start + length
        if end > len(data):
            raise ValueError("truncated LPP value for %s" % name)
        raw = data[start:end]
        if kind == "u8":
            value = raw[0]
        elif kind == "u8_0.5":
            value = raw[0] / 2.0
        elif kind == "u16":
            value = _read_unsigned(raw)
        elif kind == "u16_0.01":
            value = _read_unsigned(raw) / 100.0
        elif kind == "u16_0.001":
            value = _read_unsigned(raw) / 1000.0
        elif kind == "u16_0.1":
            value = _read_unsigned(raw) / 10.0
        elif kind == "s16_0.01":
            value = _read_signed(raw) / 100.0
        elif kind == "s16_0.1":
            value = _read_signed(raw) / 10.0
        elif kind == "s16_1":
            value = _read_signed(raw)
        elif kind == "accel":
            value = (
                _read_signed(raw[0:2]) / 1000.0,
                _read_signed(raw[2:4]) / 1000.0,
                _read_signed(raw[4:6]) / 1000.0,
            )
        elif kind == "gps":
            value = (
                _read_signed(raw[0:3]) / 10000.0,
                _read_signed(raw[3:6]) / 10000.0,
                _read_signed(raw[6:9]) / 100.0,
            )
        else:
            value = raw
        out.append({"channel": channel, "type": ltype, "name": name, "value": value})
        i = end
    return out


def merge(*chunks):
    """Concatenate LPP chunks (or bytes) into one telemetry payload."""
    out = bytearray()
    for chunk in chunks:
        if chunk:
            out.extend(bytes(chunk))
    return bytes(out)
