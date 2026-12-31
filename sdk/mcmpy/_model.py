"""Lightweight core-owned handles and packet parsing."""

import hashlib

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
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
)

OUT_PATH_UNKNOWN = 0xFF

_PAYLOAD_TYPE_NAMES = {
    PAYLOAD_REQ: "REQ",
    PAYLOAD_RESPONSE: "RESPONSE",
    PAYLOAD_TXT_MSG: "TXT",
    PAYLOAD_ACK: "ACK",
    PAYLOAD_ADVERT: "ADVERT",
    PAYLOAD_GRP_TXT: "GRP_TXT",
    PAYLOAD_GRP_DATA: "GRP_DATA",
    PAYLOAD_ANON_REQ: "ANON_REQ",
    PAYLOAD_PATH: "PATH",
    PAYLOAD_TRACE: "TRACE",
    PAYLOAD_MULTIPART: "MULTIPART",
    PAYLOAD_CONTROL: "CONTROL",
    PAYLOAD_RAW_CUSTOM: "RAW_CUSTOM",
}


def decode_path_len(encoded):
    """Return ``(hash_size, count)`` for an encoded path length, or None."""
    if encoded == OUT_PATH_UNKNOWN or encoded >= 0xC0:
        return None
    return (encoded >> 6) + 1, encoded & 0x3F


def encode_path_len(hash_size, count):
    """Encode a path hash size (1..3) and hash count into the wire byte."""
    return ((hash_size - 1) << 6) | (count & 0x3F)


def path_byte_len(encoded):
    """Return the path byte count for an encoded path length, or 0."""
    decoded = decode_path_len(encoded)
    if decoded is None:
        return 0
    return decoded[0] * decoded[1]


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
    if payload_version != 0:
        raise ValueError("unsupported packet version")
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
    decoded = decode_path_len(path_len_enc)
    if decoded is None:
        raise ValueError("reserved path hash size")
    hash_size, count = decoded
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
    if payload_version != 0:
        raise ValueError("unsupported packet version")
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
    out.append(encode_path_len(path_hash_size, count))
    out.extend(path)
    out.extend(payload)
    return bytes(out)


def format_path(raw, hash_size=1, max_chars=None, upper=True, sep=" "):
    """Group path bytes by hash size, optionally truncating with ``...``."""
    raw = bytes(raw or b"")
    hash_size = hash_size or 1
    tokens = []
    for i in range(0, len(raw), hash_size):
        token = raw[i : i + hash_size]
        text = token.hex()
        tokens.append(text.upper() if upper else text)
    if not tokens:
        return ""
    if max_chars is None or max_chars <= 0:
        return sep.join(tokens)
    if len(tokens) == 1:
        if len(tokens[0]) <= max_chars:
            return tokens[0]
        return tokens[0][: max(0, max_chars - 3)] + "..."
    kept = []
    truncated = False
    for token in tokens:
        candidate = sep.join(kept + [token])
        if len(candidate) > max_chars:
            truncated = True
            break
        kept.append(token)
    if not truncated:
        return sep.join(kept)
    while kept:
        text = sep.join(kept)
        if len(text) + 4 <= max_chars:
            return text + " ..."
        kept.pop()
    return "..."[:max_chars]


def split_channel_text(raw_text):
    """Split a MeshCore channel text line into (sender, body).

    MeshCore group text conventionally looks like ``"Alice: hello"``.  The
    split is on the first ``": "``; if none exists, on a bare first colon.
    """
    text = raw_text or ""
    idx = text.find(": ")
    if idx >= 0:
        return text[:idx], text[idx + 2 :]
    idx = text.find(":")
    if idx >= 0:
        return text[:idx], text[idx + 1 :]
    return "", text


class Packet:
    """Immutable received or transmitted packet (raw wire data + metadata)."""

    __slots__ = (
        "_raw",
        "_route",
        "_payload_type",
        "_payload_version",
        "_transport",
        "_path",
        "_path_hash_size",
        "_path_hash_count",
        "_payload",
        "_snr_q4",
        "_rssi",
        "_timestamp_ms",
        "_flags",
        "_detail",
        "_channel",
        "_sender",
        "_text",
        "_region",
        "_origin",
        "_frozen",
    )

    def __init__(
        self,
        raw,
        snr_q4=0,
        rssi=0,
        timestamp_ms=0,
        flags=0,
        detail=0,
        channel=None,
        sender=None,
        text=None,
        region=None,
        origin=None,
    ):
        parsed = parse_packet(raw)
        object.__setattr__(self, "_raw", parsed["raw"])
        object.__setattr__(self, "_route", parsed["route"])
        object.__setattr__(self, "_payload_type", parsed["payload_type"])
        object.__setattr__(self, "_payload_version", parsed["payload_version"])
        object.__setattr__(self, "_transport", parsed["transport"])
        object.__setattr__(self, "_path", parsed["path"])
        object.__setattr__(self, "_path_hash_size", parsed["path_hash_size"])
        object.__setattr__(self, "_path_hash_count", parsed["path_hash_count"])
        object.__setattr__(self, "_payload", parsed["payload"])
        object.__setattr__(self, "_snr_q4", snr_q4)
        object.__setattr__(self, "_rssi", rssi)
        object.__setattr__(self, "_timestamp_ms", timestamp_ms)
        object.__setattr__(self, "_flags", flags)
        object.__setattr__(self, "_detail", detail)
        object.__setattr__(self, "_channel", channel)
        object.__setattr__(self, "_sender", sender)
        object.__setattr__(self, "_text", text)
        object.__setattr__(self, "_region", region)
        object.__setattr__(self, "_origin", origin)
        object.__setattr__(self, "_frozen", True)

    def __setattr__(self, name, value):
        if getattr(self, "_frozen", False):
            raise AttributeError("Packet is read-only")
        object.__setattr__(self, name, value)

    raw = property(lambda self: self._raw)
    route = property(lambda self: self._route)
    payload_type = property(lambda self: self._payload_type)
    payload_version = property(lambda self: self._payload_version)
    transport = property(lambda self: self._transport)
    path = property(lambda self: self._path)
    path_hash_size = property(lambda self: self._path_hash_size)
    path_hash_count = property(lambda self: self._path_hash_count)
    payload = property(lambda self: self._payload)
    snr_q4 = property(lambda self: self._snr_q4)
    rssi = property(lambda self: self._rssi)
    timestamp_ms = property(lambda self: self._timestamp_ms)
    flags = property(lambda self: self._flags)
    detail = property(lambda self: self._detail)
    channel = property(lambda self: self._channel)
    sender = property(lambda self: self._sender)
    text = property(lambda self: self._text)
    region = property(lambda self: self._region)
    origin = property(lambda self: self._origin)

    @property
    def snr(self):
        return self._snr_q4 / 4.0

    @property
    def payload_len(self):
        return len(self._payload)

    @property
    def hops(self):
        return self._path_hash_count

    @property
    def is_flood(self):
        return self._route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)

    @property
    def is_direct(self):
        return not self.is_flood

    @property
    def is_group(self):
        return self._payload_type in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA)

    @property
    def route_char(self):
        return "D" if self.is_direct else "F"

    @property
    def payload_type_name(self):
        return _PAYLOAD_TYPE_NAMES.get(self._payload_type, "0x%02X" % self._payload_type)

    @property
    def channel_hash(self):
        if self._payload_type in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA) and len(self._payload) > 0:
            return self._payload[0]
        return None

    @property
    def src_hash(self):
        if (
            self._payload_type in (PAYLOAD_REQ, PAYLOAD_RESPONSE, PAYLOAD_TXT_MSG, PAYLOAD_PATH)
            and len(self._payload) > 1
        ):
            return self._payload[1]
        return None

    @property
    def packet_hash(self):
        digest = hashlib.sha256(bytes((self._payload_type & 0x0F,)))
        if self._payload_type == PAYLOAD_TRACE:
            encoded = encode_path_len(self._path_hash_size, self._path_hash_count)
            digest.update(bytes((encoded & 0xFF, (encoded >> 8) & 0xFF)))
        digest.update(self._payload)
        return digest.digest()[:8]

    @property
    def score(self):
        # Simple RF score in 0..1 (same shape as the firmware score heuristic).
        score = (self.snr + 20.0) / 25.0
        if score < 0.0:
            return 0.0
        if score > 1.0:
            return 1.0
        return score

    @property
    def forwarded(self):
        return bool(self._flags & 0x01)

    @property
    def dropped(self):
        return bool(self._flags & 0x02)

    def path_tokens(self):
        size = self._path_hash_size or 1
        return [self._path[i : i + size] for i in range(0, len(self._path), size)]

    def path_text(self, max_chars=None, upper=True, sep=" "):
        return format_path(
            self._path, self._path_hash_size, max_chars=max_chars, upper=upper, sep=sep
        )

    def __repr__(self):
        return "<Packet type=0x%02x route=%d path=%d payload=%d snr=%.1f>" % (
            self._payload_type,
            self._route,
            self._path_hash_count,
            len(self._payload),
            self.snr,
        )


class Advert(dict):
    """Parsed advert metadata; supports both dict-key and attribute access."""

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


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
        "sync_since",
        "lastmod",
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
        sync_since=0,
        lastmod=0,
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
        self.sync_since = sync_since
        self.lastmod = lastmod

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
