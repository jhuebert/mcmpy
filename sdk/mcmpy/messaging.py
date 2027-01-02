"""MeshCore message layer: adverts, encrypted contact/group messaging, ACKs.

All cryptographic primitives and long-lived identity keys live in the C
kernel; this module orchestrates the MeshCore wire payloads on top of the
kernel's crypto/identity API. It is MicroPython-compatible.

Incoming packets are processed automatically by ``Runtime`` when the message
layer is attached (it always is). Decrypted messages are queued for the
companion protocol and emitted as ``message``/``advert``/``ack``/``path``/
``request``/``response`` application events.
"""

import hashlib
import os
import struct
import time

from . import clock as _clock

from ._constants import (
    PAYLOAD_ACK,
    PAYLOAD_ADVERT,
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
    ROUTE_TRANSPORT_FLOOD,
)
from ._model import (
    OUT_PATH_UNKNOWN,
    Advert,
    Packet,
    build_packet,
    decode_path_len,
    encode_path_len,
    format_path,
    path_byte_len,
    split_channel_text,
)
from .util import _add_listener, _mono_ms as _now_ms
from .util import _elapsed, _remove_listener, _sleep_ms

TXT_TYPE_PLAIN = 0
TXT_TYPE_CLI_DATA = 1
TXT_TYPE_SIGNED_PLAIN = 2
TXT_TYPE_CLI_COMMAND = 3

ADV_TYPE_CHAT = 1
ADV_TYPE_REPEATER = 2
ADV_TYPE_ROOM = 3
ADV_TYPE_SENSOR = 4

ADV_LATLON_MASK = 0x10
ADV_FEAT1_MASK = 0x20
ADV_FEAT2_MASK = 0x40
ADV_NAME_MASK = 0x80

MAX_ADVERT_DATA_SIZE = 32
MAX_TEXT_LEN = 160
MAX_GROUP_DATA_LENGTH = 165
MAX_PASSWORD_BYTES = 15


def password_bytes(password, label="password"):
    """Validate a MeshCore login password and return its UTF-8 bytes."""
    if not isinstance(password, str):
        raise ValueError("%s must be a string" % label)
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        raise ValueError(
            "%s must be at most %d bytes" % (label, MAX_PASSWORD_BYTES)
        )
    if b"\x00" in raw:
        raise ValueError("%s must not contain NUL" % label)
    return raw


REQ_TYPE_GET_STATUS = 0x01
REQ_TYPE_KEEP_ALIVE = 0x02
REQ_TYPE_GET_TELEMETRY_DATA = 0x03
REQ_TYPE_GET_ACCESS_LIST = 0x05
REQ_TYPE_GET_NEIGHBOURS = 0x06
REQ_TYPE_GET_OWNER_INFO = 0x07
REQ_TYPE_SUBSCRIBE = 0x08
REQ_TYPE_UNSUBSCRIBE = 0x09
RESP_SERVER_LOGIN_OK = 0

DEFAULT_FLOOD_TIMEOUT_MS = 8000
ACK_DELAY_MS = 200
RESPONSE_DELAY_MS = 300


def _packet_path_len(pkt, is_flood):
    if is_flood:
        return encode_path_len(pkt.path_hash_size, pkt.path_hash_count)
    return OUT_PATH_UNKNOWN


def _lora_airtime_ms(rt, frame_len):
    bw = int(getattr(rt, "bw_hz", 62500) or 62500)
    sf = int(getattr(rt, "sf", 8) or 8)
    cr = int(getattr(rt, "cr", 5) or 5)
    preamble = int(getattr(rt, "preamble", 0) or 0)
    if preamble <= 0:
        preamble = 32 if sf <= 8 else 16
    if bw <= 0:
        return 0
    tsym_ms = ((1 << sf) * 1000.0) / float(bw)
    de = 1 if tsym_ms > 16.0 else 0
    num = 8.0 * float(frame_len) - 4.0 * sf + 28.0 + 16.0
    den = 4.0 * float(sf - 2 * de)
    payload_syms = 0.0
    if num > 0.0 and den > 0.0:
        payload_syms = float(int(num / den) + (1 if num / den > int(num / den) else 0)) * cr
    total_syms = float(preamble) + 4.25 + 8.0 + payload_syms
    return int(total_syms * tsym_ms + 0.5)


def _flood_scope_key(rt, scope_key=None):
    if scope_key is not None:
        sk = bytes(scope_key or b"")
        return sk[:16] if len(sk) >= 16 and any(sk[:16]) else None
    if getattr(rt, "send_unscoped", False):
        return None
    for attr in ("flood_scope_key", "default_scope_key"):
        k = bytes(getattr(rt, attr, b"") or b"")
        if len(k) >= 16 and any(k[:16]):
            return k[:16]
    return None


def _frame_timeout_ms(rt, payload, path, is_flood, path_len_enc=None, scope_key=None):
    transport = 4 if (is_flood and _flood_scope_key(rt, scope_key) is not None) else 0
    frame_len = 1 + transport + 1 + len(path) + len(payload)
    airtime = _lora_airtime_ms(rt, frame_len)
    if is_flood:
        return 500 + int(24.0 * airtime)
    count = 0
    if path_len_enc is not None:
        decoded = decode_path_len(int(path_len_enc))
        if decoded is not None:
            count = decoded[1]
    return 500 + int((airtime * 6.0 + 250) * (count + 1))


def _channel_secret32(psk):
    """Pad a channel PSK to MeshCore's 32-byte GroupChannel.secret."""
    psk = bytes(psk or b"")
    if len(psk) >= 32:
        return psk[:32]
    return psk + b"\x00" * (32 - len(psk))


def _random_byte():
    try:
        return bytes(os.urandom(1))[0]
    except Exception:
        return int(_now_ms()) & 0xFF


def _is_utf8_continuation(byte):
    return (byte & 0xC0) == 0x80


def is_valid_utf8_text_and_padding(data, allow_extended=True):
    """MeshCore 1.19 text validation, including zero padding and ext attempt."""
    data = bytes(data)
    offset = 0
    length = len(data)
    seen_null = False
    null_pos = 0
    while offset < length:
        first = data[offset]
        if seen_null:
            if first == 0:
                offset += 1
            elif allow_extended and offset == null_pos + 1 and first >= 4 and first != 0xFF:
                offset += 1
            else:
                return False
            continue
        if first == 0:
            seen_null = True
            null_pos = offset
            offset += 1
            continue
        if first < 0x20 and first not in (0x09, 0x0A, 0x0D):
            return False
        if first <= 0x7F:
            seq_len = 1
        elif 0xC2 <= first <= 0xDF:
            seq_len = 2
        elif 0xE0 <= first <= 0xEF:
            seq_len = 3
        elif 0xF0 <= first <= 0xF4:
            seq_len = 4
        else:
            return False
        if offset + seq_len > length:
            return False
        for i in range(1, seq_len):
            if not _is_utf8_continuation(data[offset + i]):
                return False
        offset += seq_len
    return True


class ReplyEchoGuard:
    """Bounded FNV-1a guard for recently sent CLI reply plaintexts."""

    SLOTS = 16

    def __init__(self):
        self._hashes = [0] * self.SLOTS
        self._next = 0

    @staticmethod
    def _hash(data):
        value = 2166136261
        for byte in bytes(data):
            value = ((value ^ byte) * 16777619) & 0xFFFFFFFF
        return value or 1

    @staticmethod
    def _extent(plain):
        nul = plain.find(b"\x00", 5)
        return plain if nul < 0 else plain[:nul]

    def note(self, plain):
        self._hashes[self._next] = self._hash(self._extent(bytes(plain)))
        self._next = (self._next + 1) % self.SLOTS

    def matches(self, plain):
        return self._hash(self._extent(bytes(plain))) in self._hashes


class Message:
    """A decrypted inbound message (contact text, channel text or channel data)."""

    __slots__ = (
        "kind",
        "pubkey",
        "contact_name",
        "channel_idx",
        "channel_name",
        "sender",
        "raw_text",
        "txt_type",
        "timestamp",
        "attempt",
        "text",
        "data_type",
        "data",
        "path_len",
        "path",
        "path_hash_size",
        "snr",
        "rssi",
        "timestamp_ms",
        "raw",
        "is_flood",
        "_runtime",
    )

    def __init__(
        self,
        kind,
        pubkey=b"",
        contact_name="",
        channel_idx=0,
        channel_name="",
        sender=None,
        raw_text=None,
        txt_type=TXT_TYPE_PLAIN,
        timestamp=0,
        attempt=0,
        text="",
        data_type=0,
        data=b"",
        path_len=0,
        path=b"",
        path_hash_size=1,
        snr=0.0,
        rssi=0,
        timestamp_ms=0,
        raw=b"",
        is_flood=True,
        runtime=None,
    ):
        self.kind = kind
        self.pubkey = bytes(pubkey)
        self.contact_name = contact_name
        self.channel_idx = channel_idx
        self.channel_name = channel_name
        self.txt_type = txt_type
        self.timestamp = timestamp
        self.attempt = attempt
        self.data_type = data_type
        self.data = bytes(data)
        self.path_len = path_len
        self.path = bytes(path)
        self.path_hash_size = path_hash_size or 1
        self.snr = snr
        self.rssi = rssi
        self.timestamp_ms = timestamp_ms
        self.raw = bytes(raw)
        self.is_flood = is_flood
        self._runtime = runtime
        if raw_text is None:
            raw_text = text or ""
        self.raw_text = raw_text
        if sender is None:
            if kind == "contact":
                sender = contact_name
            elif kind == "channel":
                sender, body = split_channel_text(raw_text)
                text = body
            else:
                sender = ""
        self.sender = sender or ""
        self.text = text or ""

    @property
    def channel(self):
        return self.channel_name

    @property
    def contact(self):
        return self.pubkey

    @property
    def hops(self):
        if self.is_flood:
            if self.path_hash_size:
                return len(self.path) // self.path_hash_size
            return 0
        return len(self.path) // self.path_hash_size if self.path_hash_size else 0

    def path_text(self, max_chars=None, upper=True, sep=" "):
        return format_path(
            self.path, self.path_hash_size, max_chars=max_chars, upper=upper, sep=sep
        )

    def reply(self, text, sender_name=None, delay_ms=0, timestamp=None):
        if self._runtime is None:
            raise RuntimeError("message is not bound to a node runtime")
        rt = self._runtime
        if self.kind in ("channel", "channel_data"):
            return rt.send_channel_message(
                self.channel_name, text, timestamp=timestamp,
                sender_name=sender_name, delay_ms=delay_ms,
            )
        return rt.send_message(
            self.pubkey, text, timestamp=timestamp, delay_ms=delay_ms
        )

    def __repr__(self):
        if self.kind == "contact":
            return "<Message contact=%s sender=%r text=%r>" % (
                self.contact_name, self.sender, self.text
            )
        if self.kind == "channel":
            return "<Message channel=%s sender=%r text=%r>" % (
                self.channel_name, self.sender, self.text
            )
        return "<Message %s type=0x%04x len=%d>" % (self.kind, self.data_type, len(self.data))


class SendResult:
    __slots__ = ("success", "is_flood", "ack", "timeout_ms", "tag", "payload", "path", "path_hash_size")

    def __init__(
        self,
        success,
        is_flood=True,
        ack=0,
        timeout_ms=DEFAULT_FLOOD_TIMEOUT_MS,
        tag=0,
        payload=b"",
        path=b"",
        path_hash_size=1,
    ):
        self.success = success
        self.is_flood = is_flood
        self.ack = ack
        self.timeout_ms = timeout_ms
        self.tag = tag
        self.payload = bytes(payload)
        self.path = bytes(path)
        self.path_hash_size = path_hash_size

    def __bool__(self):
        return bool(self.success)


class AckFuture:
    """Awaitable completion handle for an outgoing message ACK."""

    __slots__ = ("ack", "done", "result", "created_ms")

    def __init__(self, ack, created_ms=0):
        self.ack = ack
        self.done = False
        self.result = None
        self.created_ms = created_ms

    def resolve(self, ack_bytes=None):
        self.done = True
        self.result = ack_bytes


class RequestFuture(AckFuture):
    """Awaitable completion handle for a request/response exchange."""

    __slots__ = ("tag", "kind", "in_path", "in_path_len_enc", "peer")

    def __init__(self, tag, created_ms=0, kind="binary", peer=b""):
        AckFuture.__init__(self, tag, created_ms)
        self.tag = tag
        self.kind = kind
        self.in_path = b""
        self.in_path_len_enc = 0
        self.peer = bytes(peer or b"")


class Messenger:
    """Message-level protocol engine bound to one Runtime."""

    def __init__(self, runtime, max_inbox=None):
        self.runtime = runtime
        self.max_inbox = max_inbox  # None: heap-limited, no fixed count cap
        self.inbox = []
        self._listeners = []
        self._pending_acks = {}
        self._pending_requests = {}
        self._pending_anon = {}
        self._pending_logins = {}
        self._tag_counter = 0
        self._last_timestamp = 0
        self.last_snr = 0.0
        self.last_rssi = 0
        self.received_adverts = 0
        self.rejected_adverts = 0
        self.decrypted_messages = 0
        self.decrypt_failures = 0
        self.acks_received = 0
        self.paths_learned = 0
        self._advert_blobs = {}

    # -- listeners / events ----------------------------------------------

    def add_listener(self, fn):
        return _add_listener(self._listeners, fn)

    def remove_listener(self, fn):
        _remove_listener(self._listeners, fn)

    def _packet_message(self, kind, pkt, is_flood, path_len, **fields):
        fields.update(
            path_len=path_len,
            path=pkt.path,
            path_hash_size=pkt.path_hash_size,
            snr=pkt.snr,
            rssi=pkt.rssi,
            timestamp_ms=pkt.timestamp_ms,
            raw=pkt.raw,
            is_flood=is_flood,
            runtime=self.runtime,
        )
        return Message(kind, **fields)

    def _bump_contact(self, contact):
        self.runtime.add_contact(
            contact.pubkey,
            contact.name,
            contact.type,
            contact.flags,
            last_seen=self._timestamp(),
            lastmod=self._timestamp(),
        )

    def _emit(self, kind, obj):
        handled = False
        for fn in list(self._listeners):
            try:
                if fn(kind, obj) is True:
                    handled = True
            except Exception as exc:
                try:
                    self.runtime._log_error("message_listener", exc)
                except Exception:
                    pass
        try:
            if self.runtime._emit_app_event(kind, obj) is True:
                handled = True
        except Exception as exc:
            try:
                self.runtime._log_error("message_event", exc)
            except Exception:
                pass
        return handled

    # -- helpers ----------------------------------------------------------

    def _timestamp(self, timestamp=None):
        if timestamp is not None:
            return int(timestamp) & 0xFFFFFFFF
        try:
            now = int(self.runtime.now_seconds())
        except Exception:
            now = int(time.time())
        now &= 0xFFFFFFFF
        # MeshCore's getCurrentTimeUnique(): make rapid same-second packets
        # hash-unique so the mesh dedup ring does not drop them.
        if now <= self._last_timestamp:
            now = (self._last_timestamp + 1) & 0xFFFFFFFF
        self._last_timestamp = now
        return now

    def _next_tag(self):
        base = self._timestamp()
        if base <= self._tag_counter:
            base = (self._tag_counter + 1) & 0xFFFFFFFF
        if base == 0:
            base = 1
        self._tag_counter = base
        return base

    def _iter_channels(self):
        # Companion protocol exposes up to 40 channel slots; scan through them
        # so inbound group traffic matches the same set as companion views.
        for idx in range(40):
            info = self.runtime.channel_at(idx)
            if info is None:
                continue
            name, h, psk = info
            if name:
                yield idx, name, h, psk

    def _find_channel(self, channel):
        if isinstance(channel, int):
            info = self.runtime.channel_at(channel)
            if info is None or not info[0]:
                return None
            return channel, info[0], info[1], info[2]
        name = getattr(channel, "name", channel)
        for idx, cname, h, psk in self._iter_channels():
            if cname == name:
                return idx, cname, h, psk
        return None

    def _resolve_contact(self, peer):
        if hasattr(peer, "pubkey"):
            fresh = self.runtime.contact_find(bytes(peer.pubkey))
            return fresh if fresh is not None else peer
        if isinstance(peer, str):
            for c in self.runtime.contacts():
                if c.name == peer:
                    return c
            return None
        if isinstance(peer, (bytes, bytearray, memoryview)):
            return self.runtime.contact_find(bytes(peer))
        return None

    def _queue_message(self, msg):
        self.inbox.append(msg)
        if self.max_inbox is not None and len(self.inbox) > self.max_inbox:
            # Optional soft cap: prefer dropping the oldest channel message.
            dropped = False
            for i, m in enumerate(self.inbox):
                if m.kind != "contact":
                    del self.inbox[i]
                    dropped = True
                    break
            if not dropped:
                self.inbox.pop(0)
        self._emit("message", msg)

    def next_message(self):
        if not self.inbox:
            return None
        return self.inbox.pop(0)

    def pending_messages(self):
        return len(self.inbox)

    def clear_inbox(self):
        self.inbox = []

    def _register_ack(self, ack_int, created_ms=None):
        fut = AckFuture(ack_int, _now_ms() if created_ms is None else created_ms)
        self._pending_acks[ack_int] = fut
        return fut

    def _resolve_ack(self, ack_int, ack_bytes, from_pubkey=b""):
        self.acks_received += 1
        fut = self._pending_acks.pop(ack_int, None)
        trip_ms = 0
        if fut is not None:
            fut.resolve(ack_bytes)
            trip_ms = max(0, int(_elapsed(fut.created_ms, _now_ms()))) & 0xFFFFFFFF
        self._emit(
            "ack",
            {
                "ack": ack_int,
                "ack_bytes": bytes(ack_bytes),
                "peer": bytes(from_pubkey),
                "matched": fut is not None,
                "trip_ms": trip_ms,
            },
        )

    def _register_request(self, tag, kind="binary", peer=b""):
        fut = RequestFuture(tag, _now_ms(), kind, peer)
        self._pending_requests[tag] = fut
        return fut

    # -- adverts ----------------------------------------------------------

    @staticmethod
    def encode_advert_data(
        adv_type=ADV_TYPE_CHAT,
        name="",
        lat=0,
        lon=0,
        feature1=0,
        feature2=0,
        has_location=None,
    ):
        flags = adv_type & 0x0F
        has_loc = bool(lat or lon) if has_location is None else bool(has_location)
        if has_loc:
            flags |= ADV_LATLON_MASK
        if feature1:
            flags |= ADV_FEAT1_MASK
        if feature2:
            flags |= ADV_FEAT2_MASK
        name_bytes = name.encode("utf-8", "replace") if isinstance(name, str) else bytes(name or b"")
        if name_bytes:
            flags |= ADV_NAME_MASK
        out = bytearray((flags,))
        if has_loc:
            out.extend(struct.pack("<ii", int(lat), int(lon)))
        if feature1:
            out.extend(struct.pack("<H", int(feature1) & 0xFFFF))
        if feature2:
            out.extend(struct.pack("<H", int(feature2) & 0xFFFF))
        if name_bytes:
            room = MAX_ADVERT_DATA_SIZE - len(out)
            out.extend(name_bytes[:room])
        return bytes(out)

    @staticmethod
    def parse_advert(payload):
        payload = bytes(payload)
        if len(payload) < 32 + 4 + 64:
            raise ValueError("advert too short")
        pubkey = payload[0:32]
        timestamp = struct.unpack_from("<I", payload, 32)[0]
        signature = payload[36:100]
        appdata = payload[100:]
        if len(appdata) > MAX_ADVERT_DATA_SIZE:
            appdata = appdata[:MAX_ADVERT_DATA_SIZE]
        if not appdata:
            raise ValueError("missing advert appdata")
        flags = appdata[0]
        i = 1
        lat = 0
        lon = 0
        has_loc = bool(flags & ADV_LATLON_MASK)
        if has_loc:
            if i + 8 > len(appdata):
                raise ValueError("truncated advert location")
            lat, lon = struct.unpack_from("<ii", appdata, i)
            i += 8
        feature1 = 0
        feature2 = 0
        if flags & ADV_FEAT1_MASK:
            if i + 2 > len(appdata):
                raise ValueError("truncated advert feature1")
            feature1 = struct.unpack_from("<H", appdata, i)[0]
            i += 2
        if flags & ADV_FEAT2_MASK:
            if i + 2 > len(appdata):
                raise ValueError("truncated advert feature2")
            feature2 = struct.unpack_from("<H", appdata, i)[0]
            i += 2
        name = ""
        if flags & ADV_NAME_MASK and i < len(appdata):
            name = appdata[i:].split(b"\x00")[0].decode("utf-8", "replace")
        return Advert(
            pubkey=pubkey,
            timestamp=timestamp,
            signature=signature,
            appdata=appdata,
            flags=flags,
            adv_type=flags & 0x0F,
            name=name,
            lat=lat,
            lon=lon,
            has_location=has_loc,
            feature1=feature1,
            feature2=feature2,
        )

    def verify_advert(self, adv):
        if isinstance(adv, (bytes, bytearray, memoryview)):
            adv = self.parse_advert(adv)
        signed = adv["pubkey"] + struct.pack("<I", adv["timestamp"]) + adv["appdata"]
        return bool(self.runtime.backend.verify(adv["pubkey"], signed, adv["signature"]))

    def send_advert(
        self,
        adv_type=None,
        name=None,
        lat=None,
        lon=None,
        feature1=0,
        feature2=0,
        flood=True,
        timestamp=None,
        delay_ms=0,
        has_location=None,
    ):
        rt = self.runtime
        if adv_type is None:
            adv_type = getattr(rt, "adv_type", ADV_TYPE_CHAT)
        if name is None:
            name = rt.name
        if lat is None:
            lat = rt.latitude
        if lon is None:
            lon = rt.longitude
        if has_location is None:
            has_location = bool(getattr(rt, "advert_loc_policy", 0))
        ts = self._timestamp(timestamp)
        appdata = self.encode_advert_data(
            adv_type, name, lat, lon, feature1, feature2, has_location=has_location
        )
        body = bytes(rt.pubkey) + struct.pack("<I", ts) + appdata
        sig = rt.backend.sign(body)
        if sig is None:
            raise RuntimeError("identity has no private key")
        payload = bytes(rt.pubkey) + struct.pack("<I", ts) + bytes(sig) + appdata
        route = ROUTE_FLOOD if flood else ROUTE_DIRECT
        if flood:
            # MeshCore self-adverts always use the default flood scope (not
            # the temporary per-message scope override).
            rc = rt.send(
                payload,
                route=route,
                payload_type=PAYLOAD_ADVERT,
                delay_ms=delay_ms,
                scope_key=bytes(getattr(rt, "default_scope_key", b"") or b""),
            )
        else:
            rc = rt.send(payload, route=route, payload_type=PAYLOAD_ADVERT, delay_ms=delay_ms)
        return SendResult(rc == 0, is_flood=bool(flood), payload=payload, timeout_ms=0)

    def _advert_allowed(self, adv_type, path_count):
        rt = self.runtime
        manual = int(getattr(rt, "manual_add_contacts", 0)) & 1
        if manual:
            bit = 0
            if adv_type == ADV_TYPE_CHAT:
                bit = 0x02
            elif adv_type == ADV_TYPE_REPEATER:
                bit = 0x04
            elif adv_type == ADV_TYPE_ROOM:
                bit = 0x08
            elif adv_type == ADV_TYPE_SENSOR:
                bit = 0x10
            if not bit or not (int(getattr(rt, "autoadd_config", 0)) & bit):
                return False
        max_hops = int(getattr(rt, "autoadd_max_hops", 0))
        if max_hops > 0 and path_count >= max_hops:
            return False
        return True

    def _handle_advert(self, pkt):
        try:
            adv = self.parse_advert(pkt.payload)
        except Exception:
            return
        if bytes(adv["pubkey"]) == bytes(self.runtime.pubkey):
            # MeshCore drops adverts from our own identity before verification.
            return
        adv["verified"] = self.verify_advert(adv)
        adv["snr"] = pkt.snr
        adv["rssi"] = pkt.rssi
        adv["raw"] = pkt.raw
        if not adv["verified"]:
            self.rejected_adverts += 1
            self._emit("advert", adv)
            return
        self.received_adverts += 1
        rt = self.runtime
        if adv["adv_type"] == 0:
            adv["ignored"] = True
            self._emit("advert", adv)
            return
        if adv["name"]:
            existing = rt.contact_find(adv["pubkey"])
            if existing is not None and existing.last_advert and adv["timestamp"] <= existing.last_advert:
                # Replay/stale advert: keep existing contact untouched.
                adv["contact"] = existing
                adv["is_new"] = False
                adv["stale"] = True
                self._emit("advert", adv)
                return
            now = self._timestamp()
            is_new = existing is None
            added = False
            if (
                not getattr(rt, "suppress_contact_writes", False)
                and (
                    existing is not None
                    or self._advert_allowed(adv["adv_type"], pkt.path_hash_count)
                )
            ):
                flags = existing.flags if existing is not None else 0
                rc = rt.add_contact(
                    adv["pubkey"],
                    adv["name"],
                    adv["adv_type"],
                    flags,
                    last_seen=now,
                    latitude=adv["lat"] if adv["has_location"] else (existing.latitude if existing else 0),
                    longitude=adv["lon"] if adv["has_location"] else (existing.longitude if existing else 0),
                    last_advert=adv["timestamp"],
                    lastmod=now,
                )
                added = rc >= 0
            if added:
                adv["contact"] = rt.contact_find(adv["pubkey"])
                # Remember the raw signed advert for contact export/share.
                try:
                    if not hasattr(self, "_advert_blobs"):
                        self._advert_blobs = {}
                    self._advert_blobs[bytes(adv["pubkey"])] = build_packet(
                        ROUTE_FLOOD,
                        PAYLOAD_ADVERT,
                        pkt.payload,
                        pkt.path,
                        pkt.path_hash_size,
                    )
                    if hasattr(rt, "persist_advert_blobs"):
                        rt.persist_advert_blobs()
                except Exception:
                    pass
            else:
                from ._model import Contact

                adv["contact"] = existing if existing is not None else Contact(
                    adv["pubkey"],
                    adv["name"],
                    adv["adv_type"],
                    0,
                    now,
                    b"",
                    OUT_PATH_UNKNOWN,
                    adv["lat"] if adv["has_location"] else 0,
                    adv["lon"] if adv["has_location"] else 0,
                    adv["timestamp"],
                )
            adv["is_new"] = is_new
            # Remember the advert path (for companion GET_ADVERT_PATH).
            try:
                hs = int(getattr(pkt, "path_hash_size", 1) or 1)
                cnt = int(getattr(pkt, "path_hash_count", 0) or 0)
                if 1 <= hs <= 3 and cnt * hs <= 64:
                    enc = encode_path_len(hs, cnt)
                    table = getattr(rt, "advert_paths", None)
                    if table is None:
                        table = {}
                        rt.advert_paths = table
                    key = bytes(adv["pubkey"][:7])
                    if key not in table and len(table) >= 16:
                        oldest = None
                        for k, v in table.items():
                            if oldest is None or v.get("recv_timestamp", 0) < table[oldest].get("recv_timestamp", 0):
                                oldest = k
                        if oldest is not None:
                            table.pop(oldest, None)
                    table[key] = {
                        "pubkey": bytes(adv["pubkey"]),
                        "name": adv["name"],
                        "path_len": enc,
                        "path": bytes(pkt.path)[: cnt * hs],
                        "recv_timestamp": int(rt.now_seconds()) & 0xFFFFFFFF,
                    }
            except Exception:
                pass
            # Track zero-hop repeater neighbours (for GET_NEIGHBOURS / CLI).
            # Shared contacts (transport-direct codes {0,0}) are not neighbours.
            is_share = pkt.route == 3 and bytes(pkt.transport) == b"\x00\x00\x00\x00"
            if adv["adv_type"] == ADV_TYPE_REPEATER and pkt.path_hash_count == 0 and not is_share:
                if bytes(adv["pubkey"]) != bytes(rt.pubkey):
                    try:
                        rt.put_neighbor(
                            bytes(adv["pubkey"]),
                            {
                                "pubkey": bytes(adv["pubkey"]),
                                "advert_timestamp": int(adv["timestamp"]) & 0xFFFFFFFF,
                                "heard_timestamp": int(rt.now_seconds()) & 0xFFFFFFFF,
                                "heard_uptime_s": int(_clock.uptime_seconds()),
                                "snr_q4": int(round(adv["snr"] * 4)),
                            },
                        )
                    except Exception:
                        pass
        self._emit("advert", adv)

    # -- sending messages -------------------------------------------------

    def _contact_route(self, contact):
        if contact is not None and contact.out_path_len != OUT_PATH_UNKNOWN:
            hash_size = decode_path_len(contact.out_path_len)[0]
            return False, contact.out_path, hash_size
        return True, b"", 1

    def _reply_scope_key(self, pkt):
        """Transport key for a flooded reply, mirroring MeshCore RoutingPolicy."""
        rt = self.runtime
        dk = bytes(getattr(rt, "default_scope_key", b"") or b"")
        default_key = dk[:16] if len(dk) >= 16 and any(dk[:16]) else b""
        if pkt.route == ROUTE_FLOOD:
            # Unscoped inbound flood: mirror unscoped (wildcard allowed).
            return b""
        if pkt.route == ROUTE_TRANSPORT_FLOOD and len(pkt.transport) >= 2:
            code = struct.unpack_from("<H", pkt.transport, 0)[0]
            if code == 0:
                return b""
            denied = set()
            try:
                raw = rt.kv_get("sys.region_denied")
                if raw:
                    denied = set(x for x in bytes(raw).decode().split(",") if x)
            except Exception:
                pass
            keys = []
            for name, key in getattr(rt, "_regions", {}).items():
                if name in denied:
                    continue
                if len(key) >= 16 and any(key[:16]) and key[:16] not in keys:
                    keys.append(key[:16])
            if default_key and default_key not in keys:
                keys.append(default_key)
            for key in keys:
                try:
                    if rt._transport_code(key, pkt.payload_type, pkt.payload) == code:
                        return key
                except Exception:
                    continue
            return default_key
        return default_key

    def _send_encrypted(self, contact, payload_type, plaintext, delay_ms=0, scope_key=None):
        rt = self.runtime
        secret = rt.backend.shared_secret(contact.pubkey)
        if secret is None:
            raise RuntimeError("identity has no private key")
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            raise RuntimeError("encryption failed")
        payload = bytes((contact.pubkey[0], rt.pubkey[0])) + enc
        is_flood, path, hash_size = self._contact_route(contact)
        route = ROUTE_FLOOD if is_flood else 2  # DIRECT
        rc = rt.send(
            payload,
            route=route,
            payload_type=payload_type,
            path=path,
            path_hash_size=None if is_flood else hash_size,
            delay_ms=delay_ms,
            scope_key=scope_key if is_flood else None,
        )
        return rc, payload, is_flood, path, hash_size, secret

    def send_contact_text(
        self,
        peer,
        text,
        txt_type=TXT_TYPE_PLAIN,
        attempt=0,
        timestamp=None,
        delay_ms=0,
        track_ack=True,
        force_flood=False,
        signed_prefix=None,
    ):
        rt = self.runtime
        contact = self._resolve_contact(peer)
        if contact is None:
            return SendResult(False)
        ts = self._timestamp(timestamp)
        body = text.encode("utf-8", "replace") if isinstance(text, str) else bytes(text)
        if txt_type not in (TXT_TYPE_PLAIN, TXT_TYPE_CLI_DATA, TXT_TYPE_SIGNED_PLAIN, TXT_TYPE_CLI_COMMAND):
            return SendResult(False)
        if txt_type == TXT_TYPE_SIGNED_PLAIN:
            if len(body) > MAX_TEXT_LEN - 9:
                return SendResult(False)
        else:
            max_len = MAX_TEXT_LEN - (2 if attempt > 3 else 0)
            if len(body) > max_len:
                return SendResult(False)
        flags = ((txt_type & 0x3F) << 2) | (attempt & 0x03)
        if txt_type == TXT_TYPE_SIGNED_PLAIN:
            if signed_prefix is None:
                prefix = bytes(rt.pubkey[:4])
            else:
                prefix = (bytes(signed_prefix) + b"\x00\x00\x00\x00")[:4]
            base = struct.pack("<IB", ts, flags) + prefix + body
        else:
            base = struct.pack("<IB", ts, flags) + body
        ack_int = 0
        if txt_type == TXT_TYPE_PLAIN:
            ack_bytes = hashlib.sha256(base + bytes(rt.pubkey)).digest()[:4]
            ack_int = struct.unpack("<I", ack_bytes)[0]
        elif txt_type == TXT_TYPE_SIGNED_PLAIN:
            ack_bytes = hashlib.sha256(base + bytes(contact.pubkey)).digest()[:4]
            ack_int = struct.unpack("<I", ack_bytes)[0]
        plaintext = base
        if attempt > 3:
            plaintext = base + b"\x00" + bytes((attempt & 0xFF,))
        if force_flood:
            contact = _ContactView(contact, b"", OUT_PATH_UNKNOWN)
        try:
            rc, payload, is_flood, path, hash_size, secret = self._send_encrypted(
                contact, PAYLOAD_TXT_MSG, plaintext, delay_ms
            )
        except Exception:
            return SendResult(False)
        timeout_ms = _frame_timeout_ms(
            rt, payload, path, is_flood,
            path_len_enc=contact.out_path_len,
        )
        if ack_int and track_ack:
            self._register_ack(ack_int)
        return SendResult(
            rc == 0,
            is_flood=is_flood,
            ack=ack_int,
            timeout_ms=timeout_ms,
            payload=payload,
            path=path,
            path_hash_size=hash_size,
        )

    def _send_channel_payload(
        self, channel_info, payload_type, plaintext, path, path_hash_size, delay_ms
    ):
        rt = self.runtime
        idx, name, chash, psk = channel_info
        secret = _channel_secret32(psk)
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            return SendResult(False)
        payload = bytes((chash,)) + enc
        is_flood = path is None
        if is_flood:
            rc = rt.send(payload, route=ROUTE_FLOOD, payload_type=payload_type, delay_ms=delay_ms)
            path = b""
            hash_size = 1
        else:
            hash_size = path_hash_size
            rc = rt.send(
                payload,
                route=2,
                payload_type=payload_type,
                path=bytes(path),
                path_hash_size=hash_size,
                delay_ms=delay_ms,
            )
        return SendResult(
            rc == 0,
            is_flood=is_flood,
            timeout_ms=0,
            payload=payload,
            path=bytes(path),
            path_hash_size=hash_size,
        )

    def send_channel_text(
        self,
        channel,
        text,
        timestamp=None,
        sender_name=None,
        path=None,
        path_hash_size=1,
        delay_ms=0,
    ):
        rt = self.runtime
        info = self._find_channel(channel)
        if info is None:
            return SendResult(False)
        ts = self._timestamp(timestamp)
        if sender_name is None:
            sender_name = rt.name
        if isinstance(text, str):
            text = text.encode("utf-8", "replace")
        prefix = ("%s: " % sender_name).encode("utf-8", "replace")
        text = bytes(text)
        room = MAX_TEXT_LEN - len(prefix)
        if room < 0:
            room = 0
        content = prefix + text[:room]
        plaintext = struct.pack("<IB", ts, 0) + content
        return self._send_channel_payload(
            info, PAYLOAD_GRP_TXT, plaintext, path, path_hash_size, delay_ms
        )

    def send_channel_data(
        self,
        channel,
        data_type,
        data=b"",
        path=None,
        path_hash_size=1,
        delay_ms=0,
    ):
        info = self._find_channel(channel)
        if info is None:
            return SendResult(False)
        data = bytes(data or b"")
        if data_type == 0 or data_type > 0xFFFF or len(data) > MAX_GROUP_DATA_LENGTH:
            return SendResult(False)
        plaintext = struct.pack("<HB", data_type, len(data)) + data
        return self._send_channel_payload(
            info, PAYLOAD_GRP_DATA, plaintext, path, path_hash_size, delay_ms
        )

    # -- requests / responses --------------------------------------------

    def send_request(self, peer, request, timeout_ms=None, delay_ms=0, force_flood=False, kind="binary"):
        rt = self.runtime
        contact = self._resolve_contact(peer)
        if contact is None:
            return None
        if isinstance(request, int):
            req_data = bytes((request & 0xFF,))
        else:
            req_data = bytes(request)
        if len(req_data) > 168:
            return None
        tag = self._next_tag()
        plaintext = struct.pack("<I", tag) + req_data
        if force_flood:
            contact = _ContactView(contact, b"", OUT_PATH_UNKNOWN)
        try:
            rc, payload, is_flood, path, hash_size, secret = self._send_encrypted(
                contact, PAYLOAD_REQ, plaintext, delay_ms
            )
        except Exception:
            return None
        if rc != 0:
            return None
        fut = self._register_request(tag, kind, contact.pubkey)
        computed = _frame_timeout_ms(
            rt, payload, path, is_flood, path_len_enc=contact.out_path_len
        )
        timeout = computed if timeout_ms is None else int(timeout_ms)
        return SendResult(
            True,
            is_flood=is_flood,
            ack=tag,
            timeout_ms=timeout,
            tag=tag,
            payload=payload,
            path=path,
            path_hash_size=hash_size,
        )

    def _send_direct_response(self, peer, secret, plaintext, path, path_enc, delay_ms=RESPONSE_DELAY_MS):
        rt = self.runtime
        enc = rt.backend.encrypt_then_mac(secret, bytes(plaintext))
        if enc is None:
            return False
        payload = bytes((peer.pubkey[0], rt.pubkey[0])) + enc
        hash_size = decode_path_len(path_enc)[0]
        route = ROUTE_DIRECT
        return rt.send(
            payload,
            route=route,
            payload_type=PAYLOAD_RESPONSE,
            path=bytes(path),
            path_hash_size=hash_size,
            delay_ms=delay_ms,
        ) == 0

    def send_trace(self, path, hash_size=1, tag=None, auth=0, delay_ms=0):
        """Send a direct TRACE packet through ``path`` (concatenated hash tokens).

        ``hash_size`` is the trace hop width in bytes (1, 2 or 4, matching
        the companion SEND_TRACE_PATH flags encoding). The trace response is
        delivered to ``trace`` event handlers when it returns.
        """
        if hash_size not in (1, 2, 4):
            raise ValueError("trace hash_size must be 1, 2 or 4")
        path = bytes(path or b"")
        if len(path) % hash_size:
            raise ValueError("trace path length must be a multiple of hash_size")
        hops = len(path) // hash_size
        if hops > 64:
            raise ValueError("trace path is too long (max 64 hops)")
        if tag is None:
            tag = self._next_tag()
        flags = {1: 0, 2: 1, 4: 2}[hash_size]
        payload = struct.pack("<IIB", int(tag) & 0xFFFFFFFF, int(auth) & 0xFFFFFFFF, flags) + path
        rc = self.runtime.send(
            payload, route=2, payload_type=PAYLOAD_TRACE, path=b"", delay_ms=delay_ms
        )
        timeout_ms = 5000 + len(path) * 200
        return SendResult(
            rc == 0, is_flood=False, ack=int(tag) & 0xFFFFFFFF,
            timeout_ms=timeout_ms, tag=int(tag) & 0xFFFFFFFF, payload=payload,
        )

    def send_path_discovery(self, peer, timeout_ms=None, delay_ms=0):
        """Send a flood path-discovery request to a contact.

        The response arrives as a ``response`` event with
        ``kind == "path_discovery"`` (and as the return value of
        :meth:`path_discovery` when awaited).
        """
        try:
            rand4 = bytes(os.urandom(4))
        except Exception:
            rand4 = struct.pack("<I", self._timestamp() & 0xFFFFFFFF)
        req = bytes((3, 0xFE, 0, 0, 0)) + rand4
        return self.send_request(
            peer, req, timeout_ms=timeout_ms, delay_ms=delay_ms,
            force_flood=True, kind="path_discovery",
        )

    async def _wait_request(self, tag, timeout_ms):
        fut = self._pending_requests.get(tag)
        if fut is None:
            return None
        start = _now_ms()
        while not fut.done:
            if _elapsed(start, _now_ms()) >= timeout_ms:
                self._pending_requests.pop(tag, None)
                return None
            await _sleep_ms(10)
        return fut

    async def path_discovery(self, peer, timeout_ms=None):
        """Send a path-discovery request and await forward/return path data."""
        contact = self._resolve_contact(peer)
        if contact is None:
            return None
        result = self.send_path_discovery(contact, timeout_ms=timeout_ms)
        if result is None:
            return None
        fut = await self._wait_request(
            result.tag,
            result.timeout_ms if timeout_ms is None else int(timeout_ms),
        )
        if fut is None:
            return None
        fresh = self.runtime.contact_find(contact.pubkey) or contact
        return {
            "peer": bytes(contact.pubkey),
            "contact": fresh,
            "tag": result.tag,
            "data": bytes(fut.result or b""),
            "in_path": bytes(getattr(fut, "in_path", b"") or b""),
            "in_path_len_enc": int(getattr(fut, "in_path_len_enc", 0) or 0),
            "out_path": bytes(getattr(fresh, "out_path", b"") or b""),
            "out_path_len": int(getattr(fresh, "out_path_len", 0xFF)),
        }

    def send_response(self, peer, tag, data=b"", delay_ms=RESPONSE_DELAY_MS, request=None):
        contact = self._resolve_contact(peer)
        if contact is None and request is not None:
            contact = request.get("contact")
        if contact is None:
            pubkey = peer.pubkey if hasattr(peer, "pubkey") else bytes(peer)
            contact = _PeerView(pubkey, "", b"", OUT_PATH_UNKNOWN)
        plaintext = struct.pack("<I", tag & 0xFFFFFFFF) + bytes(data or b"")
        if request is not None:
            route = int(request.get("route", ROUTE_FLOOD))
            if route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
                pkt = Packet(request["raw"]) if request.get("raw") else None
                if pkt is not None:
                    secret = self.runtime.backend.shared_secret(contact.pubkey)
                    if secret is not None:
                        return SendResult(
                            self._send_path_return(
                                pkt, contact, secret, PAYLOAD_RESPONSE, plaintext, delay_ms
                            )
                        )
            rpe = request.get("reply_path_enc")
            if rpe is not None:
                secret = self.runtime.backend.shared_secret(contact.pubkey)
                if secret is not None:
                    rc = self._send_direct_response(
                        contact,
                        secret,
                        plaintext,
                        request.get("reply_path", b""),
                        int(rpe),
                        delay_ms,
                    )
                    return SendResult(bool(rc))
        scope_key = None
        if request is not None and request.get("raw"):
            try:
                scope_key = self._reply_scope_key(Packet(request["raw"]))
            except Exception:
                scope_key = None
        try:
            rc, payload, is_flood, path, hash_size, secret = self._send_encrypted(
                contact, PAYLOAD_RESPONSE, plaintext, delay_ms, scope_key=scope_key
            )
        except Exception:
            return SendResult(False)
        return SendResult(
            rc == 0,
            is_flood=is_flood,
            timeout_ms=0,
            payload=payload,
            path=path,
            path_hash_size=hash_size,
        )

    def _send_response_push(
        self, peer, push_tag, timestamp, lpp, scope_key=None, delay_ms=0,
        out_path=None, out_path_len=None,
    ):
        contact = self._resolve_contact(peer)
        pubkey = peer.pubkey if hasattr(peer, "pubkey") else bytes(peer)
        if contact is None:
            contact = _PeerView(
                pubkey,
                "",
                b"" if out_path is None else bytes(out_path),
                OUT_PATH_UNKNOWN if out_path_len is None else int(out_path_len),
            )
        elif (
            contact.out_path_len == OUT_PATH_UNKNOWN
            and out_path_len is not None
            and int(out_path_len) != OUT_PATH_UNKNOWN
            and decode_path_len(int(out_path_len)) is not None
        ):
            contact = _ContactView(
                contact,
                b"" if out_path is None else bytes(out_path),
                int(out_path_len),
            )
        plaintext = (
            struct.pack(
                "<II", int(push_tag) & 0xFFFFFFFF, int(timestamp) & 0xFFFFFFFF
            )
            + bytes(lpp)
        )
        try:
            rc, _payload, _flood, _path, _hs, _secret = self._send_encrypted(
                contact, PAYLOAD_RESPONSE, plaintext, delay_ms=delay_ms, scope_key=scope_key
            )
        except Exception:
            return False
        return rc == 0

    def _anon_peer(self, peer):
        pubkey, contact = self._resolve_peer_key(peer)
        if pubkey is None:
            return None, None, None
        secret = self.runtime.backend.shared_secret(pubkey)
        if secret is None:
            return None, None, None
        return pubkey, contact, secret

    def _resolve_peer_key(self, peer):
        """Return ``(pubkey, contact)`` for a contact, pubkey or contact name."""
        rt = self.runtime
        if hasattr(peer, "pubkey"):
            pubkey = bytes(peer.pubkey)
            return pubkey, rt.contact_find(pubkey)
        if isinstance(peer, (bytes, bytearray, memoryview)) and len(peer) == 32:
            pubkey = bytes(peer)
            return pubkey, rt.contact_find(pubkey)
        contact = self._resolve_contact(peer)
        if contact is None:
            return None, None
        return bytes(contact.pubkey), contact

    def _send_anon_payload(
        self,
        contact,
        pubkey,
        secret,
        tag,
        plaintext,
        kind,
        timeout_ms,
        delay_ms,
        force_flood,
        zero_hop=False,
    ):
        rt = self.runtime
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            return None
        payload = bytes((pubkey[0],)) + bytes(rt.pubkey) + enc
        is_flood = True
        path = b""
        hash_size = 1
        if contact is not None and not force_flood and contact.out_path_len != OUT_PATH_UNKNOWN:
            is_flood = False
            path = contact.out_path
            hash_size = decode_path_len(contact.out_path_len)[0]
        elif zero_hop and not force_flood:
            is_flood = False
            path = b""
            hash_size = 1
        route = ROUTE_FLOOD if is_flood else 2
        rc = rt.send(
            payload,
            route=route,
            payload_type=0x07,  # ANON_REQ
            path=path,
            path_hash_size=None if is_flood else hash_size,
            delay_ms=delay_ms,
        )
        if rc != 0:
            return None
        fut = self._register_request(tag, kind, pubkey)
        self._pending_anon[tag] = {"pubkey": pubkey, "secret": secret, "fut": fut}
        path_enc = contact.out_path_len if contact is not None else 0
        computed = _frame_timeout_ms(
            rt, payload, path, is_flood, path_len_enc=path_enc
        )
        timeout = computed if timeout_ms is None else int(timeout_ms)
        return SendResult(
            True,
            is_flood=is_flood,
            ack=tag,
            timeout_ms=timeout,
            tag=tag,
            payload=payload,
            path=path,
            path_hash_size=hash_size,
        )

    def send_anon_request(
        self,
        peer,
        data=b"",
        timeout_ms=None,
        delay_ms=0,
        force_flood=False,
        kind="binary",
        zero_hop=False,
    ):
        """Send an anonymous encrypted request (ANON_REQ) to a pubkey.

        Works for peers not in the contact table; responses are matched via
        the pending anonymous shared secret.
        """
        pubkey, contact, secret = self._anon_peer(peer)
        if pubkey is None:
            return None
        tag = self._next_tag()
        plaintext = struct.pack("<I", tag) + bytes(data or b"")
        return self._send_anon_payload(
            contact, pubkey, secret, tag, plaintext, kind,
            timeout_ms, delay_ms, force_flood, zero_hop=zero_hop,
        )

    def send_login(
        self,
        peer,
        password,
        sync_since=None,
        timeout_ms=None,
        delay_ms=0,
        force_flood=False,
    ):
        """Send a MeshCore ANON_REQ login to a room server/repeater/sensor.

        Room servers expect ``timestamp, sync_since, password``; other roles
        expect ``timestamp, password``. The response is matched by peer key
        because MeshCore login replies echo the server timestamp instead of the
        request timestamp.
        """
        pubkey, contact, secret = self._anon_peer(peer)
        if pubkey is None:
            return None
        if isinstance(password, str):
            password = password.encode("utf-8", "replace")
        else:
            password = bytes(password or b"")
        password = password[:MAX_PASSWORD_BYTES]
        if sync_since is None:
            sync_since = int(getattr(contact, "sync_since", 0) or 0) if contact is not None else 0
        tag = self._next_tag()
        if contact is not None and contact.type == ADV_TYPE_ROOM:
            plaintext = struct.pack("<II", tag, int(sync_since) & 0xFFFFFFFF) + password
        else:
            plaintext = struct.pack("<I", tag) + password
        res = self._send_anon_payload(
            contact, pubkey, secret, tag, plaintext, "login",
            timeout_ms, delay_ms, force_flood,
        )
        if res is None:
            return None
        self._pending_logins[pubkey] = {"tag": tag, "fut": self._pending_anon[tag]["fut"]}
        return res

    def _generic_status_payload(self, rt, is_room=False):
        st = rt.stats()
        uptime = int(_clock.uptime_seconds()) & 0xFFFFFFFF
        snr_q4 = max(-32768, min(32767, int(round(self.last_snr * 4))))
        rssi = max(-32768, min(32767, int(self.last_rssi)))
        if rssi <= -200:
            rssi = 0
        err_events = min(len(rt.errors()), 0xFFFF)
        try:
            from . import radio as _radio

            noise_floor = int(_radio.status().get("noise_floor_dbm", 0) or 0)
        except Exception:
            noise_floor = 0
        noise_floor = max(-32768, min(32767, noise_floor))
        recv_flood = int(st.get("rx_flood", 0) or 0)
        recv_direct = max(0, int(st.get("rx_valid", 0) or 0) - recv_flood)
        # ServerStats ends with posted/push counts (16-bit) instead of
        # rx_airtime/recv_errors; the trailing zero fields are identical.
        fmt = "<HHhhIIIIIIIIHhHHHH" if is_room else "<HHhhIIIIIIIIHhHHII"
        tail = (
            (0, 0)
            if is_room
            else ((st.get("rx_airtime_ms", 0) or 0) // 1000, st.get("rx_errors", 0) or 0)
        )
        return struct.pack(
            fmt,
            int(rt.battery_mv) & 0xFFFF,
            int(st.get("tx_queue_len", 0) or 0) & 0xFFFF,
            noise_floor,
            rssi,
            st["rx_total"] & 0xFFFFFFFF,
            st["tx_total"] & 0xFFFFFFFF,
            (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF,
            uptime,
            int(st.get("tx_flood", 0) or 0) & 0xFFFFFFFF,
            int(st.get("tx_direct", 0) or 0) & 0xFFFFFFFF,
            recv_flood & 0xFFFFFFFF,
            recv_direct & 0xFFFFFFFF,
            err_events,
            snr_q4,
            st["rx_dup"] & 0xFFFF,
            0,
            *tail,
        )

    def _builtin_request_reply(self, req_data, contact=None, pkt=None, req=None, anon=False, tag=0):
        """Default answers for status/telemetry/owner-info/login requests.

        Returns the full response plaintext (including any 4-byte timestamp/tag
        prefix) or None when no response should be sent.
        """
        rt = self.runtime
        server = getattr(rt, "_server", None)
        if server is not None:
            try:
                if anon and hasattr(server, "handle_anon_request"):
                    return server.handle_anon_request(req)
                if not anon and hasattr(server, "handle_request"):
                    return server.handle_request(req)
            except Exception as exc:
                try:
                    rt._log_error("server_request", exc)
                except Exception:
                    pass
                return None
        if not req_data:
            return None
        if anon and req_data[0] != REQ_TYPE_GET_OWNER_INFO:
            # Anonymous discovery types 1..3 overlap authenticated REQ
            # status/keep-alive/telemetry types. Plain companions have no
            # repeater discovery server, so do not echo those as REQ replies.
            return None
        req_type = req_data[0]
        if req_type == REQ_TYPE_GET_OWNER_INFO:
            from ._constants import VERSION

            body = ("mcmpy %s\n%s\n%s" % (VERSION, rt.name, rt.name)).encode()
            return struct.pack("<I", tag & 0xFFFFFFFF) + body
        if req_type == REQ_TYPE_GET_STATUS:
            is_room = getattr(rt, "adv_type", 0) == ADV_TYPE_ROOM
            return struct.pack("<I", tag & 0xFFFFFFFF) + self._generic_status_payload(
                rt, is_room=is_room
            )
        if req_type == REQ_TYPE_GET_TELEMETRY_DATA:
            raw = pkt.raw if pkt is not None else (req.get("raw") if req else None)
            outcome = rt.telemetry.handle_request(
                req_data,
                tag=tag,
                contact=contact,
                repeater=False,
                budget=rt.telemetry.response_budget_for_request(raw),
            )
            return outcome.payload if outcome.is_reply else None
        if req_type == REQ_TYPE_KEEP_ALIVE:
            return struct.pack("<I", tag & 0xFFFFFFFF)
        return None

    def send_cli_data(self, contact, reply, avoid_timestamp=None, echo_guard=None):
        if not reply:
            return False
        reply = str(reply)[:160]
        try:
            timestamp = self._timestamp()
            if avoid_timestamp is not None and timestamp == (int(avoid_timestamp) & 0xFFFFFFFF):
                timestamp = (timestamp + 1) & 0xFFFFFFFF
                self._last_timestamp = timestamp
            if echo_guard is not None:
                body = reply.encode("utf-8", "replace")
                echo_guard.note(
                    struct.pack("<IB", timestamp, (TXT_TYPE_CLI_DATA & 0x3F) << 2) + body
                )
            self.send_contact_text(
                contact,
                reply,
                txt_type=TXT_TYPE_CLI_DATA,
                attempt=0,
                timestamp=timestamp,
                delay_ms=600,
                track_ack=False,
            )
            return True
        except Exception:
            return False

    def _handle_peer_cli(self, contact, txt_type, text):
        """Remote CLI from a peer contact, companion-firmware style.

        Only contacts with the remote-CLI-allowed flag (0x10) may run
        commands on a plain companion node; repeater/room server nodes
        use the ACL login path in _server.handle_text instead. Returns
        True when the command was handled (and not queued as a message).
        """
        if txt_type not in (TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND):
            return False
        if contact is None or not (int(getattr(contact, "flags", 0) or 0) & 0x10):
            return False
        self.send_cli_data(contact, self.runtime.run_command(text, role="owner"))
        return True

    def _send_plain_response(self, pkt, peer, secret, plaintext, delay_ms=RESPONSE_DELAY_MS):
        if pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            return self._send_path_return(pkt, peer, secret, PAYLOAD_RESPONSE, plaintext, delay_ms)
        contact = self.runtime.contact_find(peer.pubkey)
        target = contact if contact is not None else peer
        try:
            rc, _payload, _flood, _path, _hs, _secret = self._send_encrypted(
                target, PAYLOAD_RESPONSE, plaintext, delay_ms, scope_key=self._reply_scope_key(pkt)
            )
            return rc == 0
        except Exception:
            return False

    async def request(self, peer, request, timeout_ms=None, delay_ms=0):
        """Send a request and await the response bytes (or None on timeout)."""
        res = self.send_request(peer, request, timeout_ms=timeout_ms, delay_ms=delay_ms)
        if res is None:
            return None
        fut = await self._wait_request(
            res.tag, res.timeout_ms if timeout_ms is None else int(timeout_ms)
        )
        return fut.result if fut is not None else None

    # -- receiving --------------------------------------------------------

    def on_rx_packet(self, pkt):
        ptype = pkt.payload_type
        self.last_snr = pkt.snr
        self.last_rssi = pkt.rssi
        if ptype == PAYLOAD_ADVERT:
            self._handle_advert(pkt)
        elif ptype in (PAYLOAD_TXT_MSG, PAYLOAD_REQ, PAYLOAD_RESPONSE, PAYLOAD_PATH):
            self._handle_datagram(pkt)
        elif ptype in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA):
            self._handle_group(pkt)
        elif ptype == PAYLOAD_ACK:
            if len(pkt.payload) >= 4:
                ack_int = struct.unpack_from("<I", pkt.payload, 0)[0]
                self._resolve_ack(ack_int, pkt.payload[:4], b"")
        elif ptype == PAYLOAD_MULTIPART:
            # Multipart ACK: first byte is (remaining << 4) | PAYLOAD_ACK,
            # followed by the ACK bytes.
            payload = pkt.payload
            if len(payload) >= 5 and (payload[0] & 0x0F) == PAYLOAD_ACK:
                ack_int = struct.unpack_from("<I", payload, 1)[0]
                self._resolve_ack(ack_int, payload[1:5], b"")
        elif ptype == 0x07:  # ANON_REQ
            if getattr(self.runtime, "suppress_requests", False):
                return
            self._handle_anon_req(pkt)
        elif ptype == 0x0B:  # CONTROL
            if getattr(self.runtime, "suppress_requests", False):
                return
            # Only direct zero-hop control packets with the 0x80 bit set are
            # delivered/acted on (matches Mesh::onRecvPacket()).
            if (
                pkt.route not in (ROUTE_DIRECT, 3)
                or pkt.path_hash_count != 0
                or not pkt.payload
                or (pkt.payload[0] & 0x80) == 0
            ):
                return
            path_len = encode_path_len(pkt.path_hash_size, pkt.path_hash_count)
            req = {
                "data": bytes(pkt.payload),
                "snr": pkt.snr,
                "rssi": pkt.rssi,
                "snr_q4": pkt.snr_q4,
                "path_len": path_len,
                "raw": pkt.raw,
                "route": pkt.route,
                "path": bytes(pkt.path),
                "path_hash_count": pkt.path_hash_count,
                "path_hash_size": pkt.path_hash_size,
            }
            self._emit("control", req)
            server = getattr(self.runtime, "_server", None)
            if server is not None and hasattr(server, "handle_control"):
                try:
                    server.handle_control(req)
                except Exception as exc:
                    try:
                        self.runtime._log_error("server_control", exc)
                    except Exception:
                        pass
        elif ptype == PAYLOAD_TRACE:
            self._handle_trace(pkt)

    def _handle_trace(self, pkt):
        payload = pkt.payload
        if len(payload) < 9:
            return
        if pkt.route not in (ROUTE_DIRECT, 3):
            return
        tag, auth = struct.unpack_from("<II", payload, 0)
        flags = payload[8]
        path_sz = flags & 0x03
        hash_size = 1 << path_sz
        trace_path = bytes(payload[9:])
        count = int(pkt.path_hash_count)
        offset = count * hash_size
        rt = self.runtime
        if offset < len(trace_path):
            if trace_path[offset : offset + hash_size] == bytes(rt.pubkey[:hash_size]):
                if getattr(rt, "_forwarding_enabled", True) or getattr(rt, "repeat_en", 0):
                    new_path = bytes(pkt.path) + bytes((int(pkt.snr_q4) & 0xFF,))
                    rt.send(
                        payload,
                        route=ROUTE_DIRECT,
                        payload_type=PAYLOAD_TRACE,
                        path=new_path,
                        path_hash_size=1,
                    )
            return
        self._emit(
            "trace",
            {
                "tag": tag,
                "auth": auth,
                "flags": flags,
                "data": trace_path,
                "path_hashes": trace_path,
                "path_snrs": bytes(pkt.path[:count]),
                "path_len": len(trace_path),
                "path_snr_len": count,
                "final_snr_q4": int(pkt.snr_q4),
                "snr": pkt.snr,
                "rssi": pkt.rssi,
                "raw": pkt.raw,
            },
        )

    def _decrypt_datagram(self, pkt):
        payload = pkt.payload
        if len(payload) < 2 + 2 + 16:
            return None
        if payload[0] != self.runtime.pubkey[0]:
            return None
        src_hash = payload[1]
        enc = payload[2:]
        for contact in self.runtime.contacts():
            if not contact.pubkey or contact.pubkey[0] != src_hash:
                continue
            secret = self.runtime.backend.shared_secret(contact.pubkey)
            if secret is None:
                continue
            dec = self.runtime.backend.mac_then_decrypt(secret, enc)
            if dec is not None:
                return contact, secret, dec
        # Anonymous responses: try shared secrets from pending ANON_REQ sends.
        for tag, entry in list(self._pending_anon.items()):
            dec = self.runtime.backend.mac_then_decrypt(entry["secret"], enc)
            if dec is not None:
                contact = self.runtime.contact_find(entry["pubkey"])
                if contact is None:
                    contact = _PeerView(entry["pubkey"], "", b"", OUT_PATH_UNKNOWN)
                return contact, entry["secret"], dec
        self.decrypt_failures += 1
        return None

    def _send_path_return(self, pkt, contact, secret, extra_type, extra, delay_ms=ACK_DELAY_MS):
        rt = self.runtime
        path_len_enc = encode_path_len(pkt.path_hash_size, pkt.path_hash_count)
        data = bytes((path_len_enc,)) + bytes(pkt.path) + bytes((extra_type & 0x0F,)) + bytes(extra)
        enc = rt.backend.encrypt_then_mac(secret, data)
        if enc is None:
            return False
        payload = bytes((contact.pubkey[0], rt.pubkey[0])) + enc
        return rt.send(
            payload,
            route=ROUTE_FLOOD,
            payload_type=PAYLOAD_PATH,
            path_hash_size=pkt.path_hash_size,
            delay_ms=delay_ms,
            scope_key=self._reply_scope_key(pkt),
        ) == 0

    def _send_return_path_teach(self, pkt, contact, secret, out_path, out_path_len, delay_ms):
        """Send a reciprocal PATH directly along a known route to ``contact``."""
        rt = self.runtime
        if out_path_len == OUT_PATH_UNKNOWN or out_path_len is None:
            return False
        decoded = decode_path_len(int(out_path_len))
        if decoded is None:
            return False
        hash_size, count = decoded
        nbytes = hash_size * count
        if len(out_path) != nbytes:
            return False
        path_len_enc = encode_path_len(pkt.path_hash_size, pkt.path_hash_count)
        in_bytes = path_byte_len(path_len_enc)
        if in_bytes > len(pkt.path):
            return False
        data = bytes((path_len_enc,)) + bytes(pkt.path[:in_bytes]) + b"\x00"
        enc = rt.backend.encrypt_then_mac(secret, data)
        if enc is None:
            return False
        payload = bytes((contact.pubkey[0], rt.pubkey[0])) + enc
        return rt.send(
            payload,
            route=ROUTE_DIRECT,
            payload_type=PAYLOAD_PATH,
            path=bytes(out_path),
            path_hash_size=hash_size,
            delay_ms=delay_ms,
        ) == 0

    def _send_direct_ack(self, payload, payload_type, contact, delay_ms):
        rt = self.runtime
        out_path_len = contact.out_path_len
        if out_path_len == OUT_PATH_UNKNOWN or out_path_len is None:
            # MeshCore sendAckTo: without a known route the ACK is flooded.
            return rt.send(
                payload,
                route=ROUTE_FLOOD,
                payload_type=payload_type,
                delay_ms=delay_ms,
            ) == 0
        decoded = decode_path_len(int(out_path_len))
        if decoded is None:
            return False
        hash_size, count = decoded
        if len(contact.out_path) != hash_size * count:
            return False
        return rt.send(
            payload,
            route=ROUTE_DIRECT,
            payload_type=payload_type,
            path=bytes(contact.out_path),
            path_hash_size=hash_size,
            delay_ms=delay_ms,
        ) == 0

    def _send_ack(self, pkt, contact, secret, ack_bytes, delay_ms=ACK_DELAY_MS):
        if pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            return self._send_path_return(pkt, contact, secret, PAYLOAD_ACK, ack_bytes, delay_ms)
        fresh = self.runtime.contact_find(contact.pubkey) or contact
        if getattr(self.runtime, "multi_acks", 0):
            # MeshCore multi_ack: a multipart ACK first, then the normal ACK
            # 300 ms later, both along the known contact route (or flood if
            # the route is unknown).
            multi = bytes(((1 << 4) | PAYLOAD_ACK,)) + bytes(ack_bytes)
            self._send_direct_ack(multi, PAYLOAD_MULTIPART, fresh, delay_ms)
            delay_ms += 300
        return self._send_direct_ack(
            bytes(ack_bytes), PAYLOAD_ACK, fresh, delay_ms
        )

    def _handle_datagram(self, pkt):
        if getattr(self.runtime, "suppress_requests", False):
            return
        result = self._decrypt_datagram(pkt)
        if result is None:
            return
        contact, secret, dec = result
        ptype = pkt.payload_type
        is_flood = pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)
        path_len = _packet_path_len(pkt, is_flood)

        if ptype == PAYLOAD_PATH:
            if len(dec) < 2:
                return
            path_len_enc = dec[0]
            decoded = decode_path_len(path_len_enc)
            if decoded is None:
                return
            hash_size, count = decoded
            nbytes = hash_size * count
            if 1 + nbytes > len(dec):
                return
            out_path = dec[1 : 1 + nbytes]
            extra_type = dec[1 + nbytes] & 0x0F if len(dec) > 1 + nbytes else 0
            extra = dec[2 + nbytes :] if len(dec) > 2 + nbytes else b""
            try:
                self._bump_contact(contact)
            except Exception:
                pass
            self.runtime.set_contact_meta(
                contact.pubkey, out_path=out_path, out_path_len=path_len_enc
            )
            self.paths_learned += 1
            self._emit(
                "path",
                {
                    "peer": contact.pubkey,
                    "contact": contact,
                    "out_path": bytes(out_path),
                    "out_path_len": path_len_enc,
                    "extra_type": extra_type,
                    "extra": bytes(extra),
                },
            )
            if extra_type == PAYLOAD_ACK and len(extra) >= 4:
                ack_int = struct.unpack_from("<I", extra, 0)[0]
                self._resolve_ack(ack_int, extra[:4], contact.pubkey)
            elif extra_type == PAYLOAD_RESPONSE and len(extra) >= 4:
                in_path_enc = encode_path_len(pkt.path_hash_size, pkt.path_hash_count)
                self._handle_response(
                    contact, extra, in_path=bytes(pkt.path), in_path_len_enc=in_path_enc
                )
            if is_flood:
                self._send_return_path_teach(
                    pkt, contact, secret, out_path, path_len_enc, 500
                )
            return

        if ptype == PAYLOAD_TXT_MSG:
            if len(dec) < 5:
                return
            ts, flags = struct.unpack_from("<IB", dec, 0)
            attempt = flags & 0x03
            txt_type = (flags >> 2) & 0x3F
            if txt_type == TXT_TYPE_SIGNED_PLAIN:
                if len(dec) < 9:
                    return
                signed_prefix = bytes(dec[5:9])
                text_region = bytes(dec[9:])
            elif txt_type in (TXT_TYPE_PLAIN, TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND):
                signed_prefix = None
                text_region = bytes(dec[5:])
            else:
                return
            server = getattr(self.runtime, "_server", None)
            if server is not None:
                gate = getattr(server, "text_gate", None)
                if gate is not None:
                    try:
                        admitted = bool(gate(contact.pubkey, txt_type))
                    except Exception:
                        admitted = False
                    if not admitted:
                        return
                if len(dec) <= 5:
                    return
            if not is_valid_utf8_text_and_padding(text_region):
                if server is not None and hasattr(server, "note_invalid_text"):
                    try:
                        server.note_invalid_text(contact.pubkey, txt_type)
                    except Exception:
                        pass
                return
            if server is not None and hasattr(server, "echoes_reply"):
                try:
                    if server.echoes_reply(bytes(dec)):
                        return
                except Exception:
                    return
            nul = text_region.find(b"\x00")
            ext_attempt = 0
            if nul >= 0:
                if nul + 1 < len(text_region):
                    ext_attempt = text_region[nul + 1]
                raw_text = text_region[:nul]
            else:
                raw_text = text_region
            text = raw_text.decode("utf-8", "replace")
            self.decrypted_messages += 1
            msg = self._packet_message(
                "contact", pkt, is_flood, path_len,
                pubkey=contact.pubkey,
                contact_name=contact.name,
                sender=contact.name,
                raw_text=text,
                txt_type=txt_type,
                timestamp=ts,
                attempt=attempt,
                text=text,
            )
            if signed_prefix is not None:
                msg.data = signed_prefix
                try:
                    prev_sync = int(getattr(contact, "sync_since", 0) or 0)
                    self._bump_contact(contact)
                    if ts > prev_sync:
                        self.runtime.set_contact_meta(contact.pubkey, sync_since=ts)
                except Exception:
                    pass
            elif txt_type == TXT_TYPE_PLAIN:
                try:
                    self._bump_contact(contact)
                except Exception:
                    pass
            if server is not None:
                handled_text = False
                if hasattr(server, "handle_text"):
                    try:
                        handled_text = bool(
                            server.handle_text(
                                {
                                    "contact": contact,
                                    "peer": contact.pubkey,
                                    "txt_type": txt_type,
                                    "text": text,
                                    "timestamp": ts,
                                    "attempt": attempt,
                                    "is_flood": is_flood,
                                    "plaintext": bytes(dec),
                                    "raw": pkt.raw,
                                }
                            )
                        )
                    except Exception as exc:
                        try:
                            self.runtime._log_error("server_text", exc)
                        except Exception:
                            pass
                if not handled_text:
                    return
                if txt_type == TXT_TYPE_PLAIN:
                    ack_base = struct.pack("<IB", ts, flags) + raw_text
                    ack = (
                        hashlib.sha256(ack_base + bytes(contact.pubkey)).digest()[:4]
                        + bytes((ext_attempt & 0xFF, _random_byte()))
                    )
                    self._send_ack(pkt, contact, secret, ack)
                return
            handled_text = False
            if txt_type in (TXT_TYPE_CLI_DATA, TXT_TYPE_CLI_COMMAND):
                try:
                    handled_text = self._handle_peer_cli(contact, txt_type, text)
                except Exception as exc:
                    try:
                        self.runtime._log_error("peer_cli", exc)
                    except Exception:
                        pass
            if not handled_text:
                self._queue_message(msg)
            if txt_type == TXT_TYPE_PLAIN:
                ack_base = struct.pack("<IB", ts, flags) + raw_text
                ack = (
                    hashlib.sha256(ack_base + bytes(contact.pubkey)).digest()[:4]
                    + bytes((ext_attempt & 0xFF, _random_byte()))
                )
                self._send_ack(pkt, contact, secret, ack)
            elif txt_type == TXT_TYPE_SIGNED_PLAIN:
                ack_base = struct.pack("<IB", ts, flags) + bytes(signed_prefix) + raw_text
                ack = hashlib.sha256(ack_base + bytes(self.runtime.pubkey)).digest()[:4]
                self._send_ack(pkt, contact, secret, ack)
            return

        if ptype == PAYLOAD_REQ:
            if len(dec) < 4:
                return
            tag = struct.unpack_from("<I", dec, 0)[0]
            req_data = dec[4:]
            self.decrypted_messages += 1
            req_info = {
                "peer": contact.pubkey,
                "contact": contact,
                "tag": tag,
                "data": bytes(req_data),
                "snr": pkt.snr,
                "rssi": pkt.rssi,
                "raw": pkt.raw,
                "is_flood": is_flood,
            }
            handled = self._emit("request", dict(req_info))
            # Built-in owner-info/status/telemetry requests are answered
            # automatically unless an app request handler claims them.
            reply = None if handled else self._builtin_request_reply(
                req_data, contact, pkt, req_info, False, tag
            )
            if reply is not None:
                if is_flood:
                    self._send_path_return(pkt, contact, secret, PAYLOAD_RESPONSE, reply, RESPONSE_DELAY_MS)
                else:
                    self._send_plain_response(pkt, contact, secret, reply, RESPONSE_DELAY_MS)
            return

        if ptype == PAYLOAD_RESPONSE:
            if is_flood:
                fresh = self.runtime.contact_find(contact.pubkey) or contact
                if fresh.out_path_len != OUT_PATH_UNKNOWN:
                    self._send_return_path_teach(
                        pkt, fresh, secret, fresh.out_path, fresh.out_path_len, 3000
                    )
            self._handle_response(contact, dec)

    def _handle_response(self, contact, dec, in_path=b"", in_path_len_enc=0):
        if len(dec) < 4:
            return
        tag = struct.unpack_from("<I", dec, 0)[0]
        data = dec[4:]
        self.decrypted_messages += 1
        kind = "binary"
        peer = bytes(contact.pubkey)
        fut = None
        req = self._pending_requests.get(tag)
        if req is not None:
            req_peer = getattr(req, "peer", b"") or peer
            if req_peer == peer:
                fut = self._pending_requests.pop(tag, None)
                self._pending_anon.pop(tag, None)
                fut.in_path = bytes(in_path)
                fut.in_path_len_enc = int(in_path_len_enc)
                fut.resolve(bytes(data))
                kind = getattr(fut, "kind", "binary")
        if fut is None:
            login = self._pending_logins.get(peer)
            if login is not None:
                login_fut = login["fut"]
                self._pending_logins.pop(peer, None)
                self._pending_requests.pop(login["tag"], None)
                self._pending_anon.pop(login["tag"], None)
                if not login_fut.done:
                    login_fut.in_path = bytes(in_path)
                    login_fut.in_path_len_enc = int(in_path_len_enc)
                    login_fut.resolve(bytes(data))
                    fut = login_fut
                    kind = "login"
        if fut is None:
            anon = self._pending_anon.pop(tag, None)
            if anon is not None and bytes(anon.get("pubkey", b"")) == peer:
                anon_fut = anon["fut"]
                anon_fut.in_path = bytes(in_path)
                anon_fut.in_path_len_enc = int(in_path_len_enc)
                anon_fut.resolve(bytes(data))
                fut = anon_fut
                kind = getattr(anon_fut, "kind", "binary")
        self._emit(
            "response",
            {
                "peer": peer,
                "contact": contact,
                "tag": tag,
                "data": bytes(data),
                "matched": fut is not None,
                "kind": kind,
                "in_path": bytes(in_path),
                "in_path_len_enc": in_path_len_enc,
            },
        )

    def _handle_anon_req(self, pkt):
        payload = pkt.payload
        if len(payload) < 1 + 32 + 2 + 16:
            return
        if payload[0] != self.runtime.pubkey[0]:
            return
        sender_pub = bytes(payload[1:33])
        secret = self.runtime.backend.shared_secret(sender_pub)
        if secret is None:
            return
        dec = self.runtime.backend.mac_then_decrypt(secret, payload[33:])
        if dec is None or len(dec) < 4:
            self.decrypt_failures += 1
            return
        tag = struct.unpack_from("<I", dec, 0)[0]
        req_data = dec[4:]
        self.decrypted_messages += 1
        contact = self.runtime.contact_find(sender_pub)
        peer = contact if contact is not None else _PeerView(sender_pub, "", b"", OUT_PATH_UNKNOWN)
        is_flood = pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)
        reply_path_enc = None
        reply_path = b""
        if req_data and req_data[0] in (1, 2, 3) and len(req_data) >= 2:
            enc = req_data[1]
            decoded = decode_path_len(enc)
            if decoded is not None:
                hs, cnt = decoded
                nbytes = hs * cnt
                if nbytes <= 64 and len(req_data) >= 2 + nbytes:
                    reply_path_enc = enc
                    reply_path = bytes(req_data[2 : 2 + nbytes])
        req_info = {
            "peer": sender_pub,
            "contact": contact,
            "tag": tag,
            "data": bytes(req_data),
            "snr": pkt.snr,
            "rssi": pkt.rssi,
            "raw": pkt.raw,
            "anon": True,
            "is_flood": is_flood,
            "path": bytes(pkt.path),
            "path_hash_size": pkt.path_hash_size,
            "path_hash_count": pkt.path_hash_count,
            "route": pkt.route,
            "reply_path_enc": reply_path_enc,
            "reply_path": reply_path,
        }
        handled = self._emit("request", dict(req_info))
        req_info["_reply_path_enc"] = reply_path_enc
        req_info["_reply_path"] = reply_path
        reply = None if handled else self._builtin_request_reply(
            req_data, contact, pkt, req_info, True, tag
        )
        if reply is not None:
            if reply_path_enc is not None and not is_flood:
                self._send_direct_response(
                    peer, secret, reply, reply_path, reply_path_enc, RESPONSE_DELAY_MS
                )
            else:
                self._send_plain_response(pkt, peer, secret, reply, RESPONSE_DELAY_MS)

    def _handle_group(self, pkt):
        payload = pkt.payload
        if len(payload) < 1 + 2 + 16:
            return
        chash = payload[0]
        enc = payload[1:]
        matched = None
        for idx, name, h, psk in self._iter_channels():
            if h != chash:
                continue
            secret = _channel_secret32(psk)
            dec = self.runtime.backend.mac_then_decrypt(secret, enc)
            if dec is not None:
                matched = (idx, name, h, psk, dec)
                break
        if matched is None:
            self.decrypt_failures += 1
            return
        idx, name, h, psk, dec = matched
        is_flood = pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)
        path_len = _packet_path_len(pkt, is_flood)
        if pkt.payload_type == PAYLOAD_GRP_TXT:
            if len(dec) < 5:
                return
            ts, flags = struct.unpack_from("<IB", dec, 0)
            txt_type = (flags >> 2) & 0x3F
            if txt_type != TXT_TYPE_PLAIN:
                return
            raw_text = dec[5:]
            nul = raw_text.find(b"\x00")
            if nul >= 0:
                raw_text = raw_text[:nul]
            self.decrypted_messages += 1
            self._queue_message(
                self._packet_message(
                    "channel", pkt, is_flood, path_len,
                    channel_idx=idx,
                    channel_name=name,
                    txt_type=txt_type,
                    timestamp=ts,
                    text=raw_text.decode("utf-8", "replace"),
                )
            )
            return
        if pkt.payload_type == PAYLOAD_GRP_DATA:
            if len(dec) < 3:
                return
            data_type, dlen = struct.unpack_from("<HB", dec, 0)
            if 3 + dlen > len(dec):
                return
            self.decrypted_messages += 1
            self._queue_message(
                self._packet_message(
                    "channel_data", pkt, is_flood, path_len,
                    channel_idx=idx,
                    channel_name=name,
                    data_type=data_type,
                    data=dec[3 : 3 + dlen],
                )
            )


class _PeerView:
    """Minimal peer handle for anonymous peers not in the contact table."""

    __slots__ = ("pubkey", "name", "out_path", "out_path_len")

    def __init__(self, pubkey, name="", out_path=b"", out_path_len=OUT_PATH_UNKNOWN):
        self.pubkey = bytes(pubkey)
        self.name = name
        self.out_path = bytes(out_path)
        self.out_path_len = out_path_len


class _ContactView:
    """Contact wrapper that overrides the route (used for forced flood)."""

    __slots__ = ("pubkey", "name", "out_path", "out_path_len")

    def __init__(self, contact, out_path, out_path_len):
        self.pubkey = contact.pubkey
        self.name = contact.name
        self.out_path = out_path
        self.out_path_len = out_path_len
