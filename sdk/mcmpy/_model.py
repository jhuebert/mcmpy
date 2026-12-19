"""Lightweight core-owned handles and packet parsing."""

from ._constants import (
    PAYLOAD_GRP_DATA,
    PAYLOAD_GRP_TXT,
    PAYLOAD_TRACE,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
)


def parse_packet(raw):
    """Parse a MeshCore wire frame into a plain dict (no copies beyond slices)."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise TypeError("raw must be bytes-like")
    raw = bytes(raw)
    n = len(raw)
    if n < 2:
        raise ValueError("packet too short")
    i = 0
    header = raw[i]
    i += 1
    route = header & 0x03
    payload_type = (header >> 2) & 0x0F
    payload_version = (header >> 6) & 0x03
    transport = b""
    if route in (ROUTE_TRANSPORT_FLOOD, ROUTE_TRANSPORT_DIRECT):
        if i + 4 > n:
            raise ValueError("truncated transport codes")
        transport = raw[i : i + 4]
        i += 4
    if i >= n:
        raise ValueError("missing path_len")
    path_len_enc = raw[i]
    i += 1
    hash_size = (path_len_enc >> 6) + 1
    count = path_len_enc & 0x3F
    if hash_size == 4:
        raise ValueError("reserved path hash size")
    path_bytes = count * hash_size
    if i + path_bytes >= n:
        raise ValueError("truncated path or payload")
    path = raw[i : i + path_bytes]
    i += path_bytes
    payload = raw[i:]
    if len(payload) > 184:
        raise ValueError("payload too long")
    return {
        "header": header,
        "route": route,
        "payload_type": payload_type,
        "payload_version": payload_version,
        "transport": transport,
        "path": path,
        "path_hash_size": hash_size,
        "path_hash_count": count,
        "payload": payload,
        "raw": raw,
    }


def build_packet(route, payload_type, payload=b"", path=b"", path_hash_size=1, payload_version=0):
    """Build a MeshCore wire frame."""
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TypeError("payload must be bytes-like")
    payload = bytes(payload)
    if len(payload) > 184:
        raise ValueError("payload too long")
    if path_hash_size < 1 or path_hash_size > 3:
        raise ValueError("path_hash_size must be 1..3")
    path = bytes(path)
    if len(path) % path_hash_size != 0:
        raise ValueError("path length must be a multiple of path_hash_size")
    count = len(path) // path_hash_size
    if count > 63 or len(path) > 64:
        raise ValueError("path too long")
    header = (route & 0x03) | ((payload_type & 0x0F) << 2) | ((payload_version & 0x03) << 6)
    out = bytearray()
    out.append(header)
    # Transport codes are only emitted for raw frames built by callers; this
    # helper creates packets without transport codes.
    out.append(((path_hash_size - 1) << 6) | count)
    out.extend(path)
    out.extend(payload)
    return bytes(out)


class Packet:
    """A received or transmitted packet. Owns a copy of the wire bytes."""

    __slots__ = (
        "raw",
        "route",
        "payload_type",
        "payload_version",
        "transport",
        "path",
        "path_hash_size",
        "path_hash_count",
        "payload",
        "snr_q4",
        "rssi",
        "timestamp_ms",
        "flags",
        "detail",
    )

    def __init__(self, raw, snr_q4=0, rssi=0, timestamp_ms=0, flags=0, detail=0):
        parsed = parse_packet(raw)
        self.raw = parsed["raw"]
        self.route = parsed["route"]
        self.payload_type = parsed["payload_type"]
        self.payload_version = parsed["payload_version"]
        self.transport = parsed["transport"]
        self.path = parsed["path"]
        self.path_hash_size = parsed["path_hash_size"]
        self.path_hash_count = parsed["path_hash_count"]
        self.payload = parsed["payload"]
        self.snr_q4 = snr_q4
        self.rssi = rssi
        self.timestamp_ms = timestamp_ms
        self.flags = flags
        self.detail = detail

    @property
    def snr(self):
        return self.snr_q4 / 4.0

    @property
    def channel_hash(self):
        if self.payload_type in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA) and len(self.payload) > 0:
            return self.payload[0]
        return None

    @property
    def forwarded(self):
        return bool(self.flags & 0x01)

    @property
    def dropped(self):
        return bool(self.flags & 0x02)

    def __repr__(self):
        return "<Packet type=0x%02x route=%d path=%d payload=%d snr=%.1f>" % (
            self.payload_type,
            self.route,
            self.path_hash_count,
            len(self.payload),
            self.snr,
        )


class Contact:
    """Handle to a contact owned by the C kernel."""

    __slots__ = (
        "pubkey",
        "name",
        "type",
        "flags",
        "last_seen",
        "out_path",
        "out_path_len",
        "latitude",
        "longitude",
        "last_advert",
    )

    def __init__(
        self,
        pubkey,
        name,
        type=0,
        flags=0,
        last_seen=0,
        out_path=b"",
        out_path_len=0xFF,
        latitude=0,
        longitude=0,
        last_advert=0,
    ):
        self.pubkey = bytes(pubkey)
        self.name = name
        self.type = type
        self.flags = flags
        self.last_seen = last_seen
        self.out_path = bytes(out_path)
        self.out_path_len = out_path_len
        self.latitude = latitude
        self.longitude = longitude
        self.last_advert = last_advert

    @property
    def pubkey_prefix(self):
        return self.pubkey[:8]

    def __repr__(self):
        return "<Contact %s %s>" % (self.name, self.pubkey[:4].hex() if hasattr(self.pubkey, "hex") else "")


class Channel:
    """Reference to a core-owned channel.

    ``Channel("home")`` resolves by name when the runtime starts. The PSK stays
    in the C kernel; apps only receive the channel handle and its 1-byte hash.
    """

    __slots__ = ("name", "hash")

    def __init__(self, name, hash=None):
        self.name = name
        self.hash = hash

    def __eq__(self, other):
        if isinstance(other, Channel):
            return self.name == other.name
        if isinstance(other, str):
            return self.name == other
        return False

    def __hash__(self):
        return hash(self.name)

    def __repr__(self):
        if self.hash is None:
            return "<Channel %s>" % self.name
        return "<Channel %s hash=0x%02x>" % (self.name, self.hash)
