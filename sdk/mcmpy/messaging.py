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
import struct
import time

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

from ._constants import (
    ACK,
    ADVERT,
    FLOOD,
    GRP_DATA,
    GRP_TXT,
    PAYLOAD_ACK,
    PAYLOAD_ADVERT,
    PAYLOAD_GRP_DATA,
    PAYLOAD_GRP_TXT,
    PAYLOAD_MULTIPART,
    PAYLOAD_PATH,
    PAYLOAD_REQ,
    PAYLOAD_RESPONSE,
    PAYLOAD_TXT_MSG,
    PATH,
    REQ,
    RESPONSE,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_FLOOD,
    TXT,
)
from ._model import Advert, format_path, split_channel_text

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

MAX_ADVERT_DATA_SIZE = 96
MAX_TEXT_LEN = 133
MAX_GROUP_DATA_LENGTH = 165
OUT_PATH_UNKNOWN = 0xFF

REQ_TYPE_GET_STATUS = 0x01
REQ_TYPE_KEEP_ALIVE = 0x02
REQ_TYPE_GET_TELEMETRY_DATA = 0x03
REQ_TYPE_GET_OWNER_INFO = 0x07
RESP_SERVER_LOGIN_OK = 0

DEFAULT_FLOOD_TIMEOUT_MS = 8000
DEFAULT_DIRECT_TIMEOUT_MS = 3000
ACK_DELAY_MS = 200
RESPONSE_DELAY_MS = 300


async def _sleep_ms(ms):
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


def _now_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _channel_secret32(psk):
    """Pad a channel PSK to MeshCore's 32-byte GroupChannel.secret."""
    psk = bytes(psk or b"")
    if len(psk) >= 32:
        return psk[:32]
    return psk + b"\x00" * (32 - len(psk))


def _path_byte_len(encoded):
    if encoded == OUT_PATH_UNKNOWN or encoded >= 0xC0:
        return 0
    hash_size = (encoded >> 6) + 1
    count = encoded & 0x3F
    return hash_size * count


def _encoded_path_len(path, hash_size):
    count = len(path) // hash_size
    return ((hash_size - 1) << 6) | (count & 0x3F)


def _snr_byte(snr):
    v = int(round(snr * 4))
    if v < -128:
        v = -128
    elif v > 127:
        v = 127
    return v & 0xFF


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

    async def wait(self, timeout_ms=10000):
        start = _now_ms()
        while not self.done:
            if _now_ms() - start >= timeout_ms:
                return None
            await _sleep_ms(10)
        return self.result


class RequestFuture(AckFuture):
    """Awaitable completion handle for a request/response exchange."""

    __slots__ = ("tag", "kind")

    def __init__(self, tag, created_ms=0, kind="binary"):
        AckFuture.__init__(self, tag, created_ms)
        self.tag = tag
        self.kind = kind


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

    # -- listeners / events ----------------------------------------------

    def add_listener(self, fn):
        if fn not in self._listeners:
            self._listeners.append(fn)
        return fn

    def remove_listener(self, fn):
        try:
            self._listeners.remove(fn)
        except ValueError:
            pass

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
        for idx in range(8):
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
        if fut is not None:
            fut.resolve(ack_bytes)
        self._emit(
            "ack",
            {
                "ack": ack_int,
                "ack_bytes": bytes(ack_bytes),
                "peer": bytes(from_pubkey),
                "matched": fut is not None,
            },
        )

    def _register_request(self, tag, kind="binary"):
        fut = RequestFuture(tag, _now_ms(), kind)
        self._pending_requests[tag] = fut
        return fut

    def expire_pending(self, now_ms=None):
        now = _now_ms() if now_ms is None else now_ms
        for table in (self._pending_acks, self._pending_requests):
            for key in list(table.keys()):
                fut = table[key]
                if fut.done or now - fut.created_ms > 60000:
                    table.pop(key, None)
        for key in list(self._pending_anon.keys()):
            fut = self._pending_anon[key]["fut"]
            if fut.done or now - fut.created_ms > 60000:
                self._pending_anon.pop(key, None)
                self._pending_requests.pop(key, None)
        for pubkey, entry in list(self._pending_logins.items()):
            fut = entry["fut"]
            if fut.done or now - fut.created_ms > 60000:
                self._pending_logins.pop(pubkey, None)
                self._pending_requests.pop(entry["tag"], None)
                self._pending_anon.pop(entry["tag"], None)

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
    ):
        rt = self.runtime
        if adv_type is None:
            adv_type = ADV_TYPE_CHAT
        if name is None:
            name = rt.name
        if lat is None:
            lat = rt.latitude
        if lon is None:
            lon = rt.longitude
        ts = self._timestamp(timestamp)
        appdata = self.encode_advert_data(adv_type, name, lat, lon, feature1, feature2)
        body = bytes(rt.pubkey) + struct.pack("<I", ts) + appdata
        sig = rt.backend.sign(body)
        if sig is None:
            raise RuntimeError("identity has no private key")
        payload = bytes(rt.pubkey) + struct.pack("<I", ts) + bytes(sig) + appdata
        route = FLOOD if flood else 2  # DIRECT (zero-hop when path is empty)
        rc = rt.send(payload, route=route, payload_type=ADVERT, delay_ms=delay_ms)
        return SendResult(rc == 0, is_flood=bool(flood), payload=payload, timeout_ms=0)

    def _handle_advert(self, pkt):
        try:
            adv = self.parse_advert(pkt.payload)
        except Exception:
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
        if adv["name"]:
            rt = self.runtime
            existing = rt.contact_find(adv["pubkey"])
            flags = existing.flags if existing is not None else 0
            now = self._timestamp()
            rt.add_contact(
                adv["pubkey"],
                adv["name"],
                adv["adv_type"],
                flags,
                last_seen=now,
                latitude=adv["lat"] if adv["has_location"] else 0,
                longitude=adv["lon"] if adv["has_location"] else 0,
                last_advert=adv["timestamp"],
            )
            adv["contact"] = rt.contact_find(adv["pubkey"])
        self._emit("advert", adv)

    # -- sending messages -------------------------------------------------

    def _contact_route(self, contact):
        if contact is not None and contact.out_path_len != OUT_PATH_UNKNOWN:
            hash_size = (contact.out_path_len >> 6) + 1
            return False, contact.out_path, hash_size
        return True, b"", 1

    def _send_encrypted(self, contact, payload_type, plaintext, delay_ms=0):
        rt = self.runtime
        secret = rt.backend.shared_secret(contact.pubkey)
        if secret is None:
            raise RuntimeError("identity has no private key")
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            raise RuntimeError("encryption failed")
        payload = bytes((contact.pubkey[0], rt.pubkey[0])) + enc
        is_flood, path, hash_size = self._contact_route(contact)
        route = FLOOD if is_flood else 2  # DIRECT
        rc = rt.send(
            payload,
            route=route,
            payload_type=payload_type,
            path=path,
            path_hash_size=hash_size,
            delay_ms=delay_ms,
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
                contact, TXT, plaintext, delay_ms
            )
        except Exception:
            return SendResult(False)
        timeout_ms = DEFAULT_FLOOD_TIMEOUT_MS if is_flood else DEFAULT_DIRECT_TIMEOUT_MS + (
            _path_byte_len(contact.out_path_len) * 250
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
        idx, name, chash, psk = info
        ts = self._timestamp(timestamp)
        if sender_name is None:
            sender_name = rt.name
        if isinstance(text, str):
            text = text.encode("utf-8", "replace")
        content = ("%s: " % sender_name).encode("utf-8", "replace") + bytes(text)
        plaintext = struct.pack("<IB", ts, 0) + content
        secret = _channel_secret32(psk)
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            return SendResult(False)
        payload = bytes((chash,)) + enc
        is_flood = path is None
        if is_flood:
            rc = rt.send(payload, route=FLOOD, payload_type=GRP_TXT, delay_ms=delay_ms)
            path = b""
            hash_size = 1
        else:
            hash_size = path_hash_size
            rc = rt.send(
                payload,
                route=2,
                payload_type=GRP_TXT,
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

    def send_channel_data(
        self,
        channel,
        data_type,
        data=b"",
        path=None,
        path_hash_size=1,
        delay_ms=0,
    ):
        rt = self.runtime
        info = self._find_channel(channel)
        if info is None:
            return SendResult(False)
        idx, name, chash, psk = info
        data = bytes(data or b"")
        if data_type == 0 or data_type > 0xFFFF or len(data) > MAX_GROUP_DATA_LENGTH:
            return SendResult(False)
        plaintext = struct.pack("<HB", data_type, len(data)) + data
        secret = _channel_secret32(psk)
        enc = rt.backend.encrypt_then_mac(secret, plaintext)
        if enc is None:
            return SendResult(False)
        payload = bytes((chash,)) + enc
        is_flood = path is None
        if is_flood:
            rc = rt.send(payload, route=FLOOD, payload_type=GRP_DATA, delay_ms=delay_ms)
            path = b""
            hash_size = 1
        else:
            hash_size = path_hash_size
            rc = rt.send(
                payload,
                route=2,
                payload_type=GRP_DATA,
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

    # -- requests / responses --------------------------------------------

    def send_request(self, peer, request, timeout_ms=DEFAULT_FLOOD_TIMEOUT_MS, delay_ms=0, force_flood=False, kind="binary"):
        contact = self._resolve_contact(peer)
        if contact is None:
            return None
        if isinstance(request, int):
            req_data = bytes((request & 0xFF,))
        else:
            req_data = bytes(request)
        if len(req_data) > 160:
            return None
        tag = self._next_tag()
        plaintext = struct.pack("<I", tag) + req_data
        if force_flood:
            contact = _ContactView(contact, b"", OUT_PATH_UNKNOWN)
        try:
            rc, payload, is_flood, path, hash_size, secret = self._send_encrypted(
                contact, REQ, plaintext, delay_ms
            )
        except Exception:
            return None
        if rc != 0:
            return None
        fut = self._register_request(tag, kind)
        timeout = timeout_ms if is_flood else min(timeout_ms, DEFAULT_DIRECT_TIMEOUT_MS + _path_byte_len(contact.out_path_len) * 250)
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

    def send_response(self, peer, tag, data=b"", delay_ms=RESPONSE_DELAY_MS):
        contact = self._resolve_contact(peer)
        if contact is None:
            return SendResult(False)
        plaintext = struct.pack("<I", tag & 0xFFFFFFFF) + bytes(data or b"")
        try:
            rc, payload, is_flood, path, hash_size, secret = self._send_encrypted(
                contact, RESPONSE, plaintext, delay_ms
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

    def send_anon_request(
        self,
        peer,
        data=b"",
        timeout_ms=DEFAULT_FLOOD_TIMEOUT_MS,
        delay_ms=0,
        force_flood=False,
        kind="binary",
    ):
        """Send an anonymous encrypted request (ANON_REQ) to a pubkey.

        Works for peers not in the contact table; responses are matched via
        the pending anonymous shared secret.
        """
        rt = self.runtime
        contact = None
        if hasattr(peer, "pubkey"):
            pubkey = bytes(peer.pubkey)
            contact = rt.contact_find(pubkey)
        elif isinstance(peer, (bytes, bytearray, memoryview)) and len(peer) == 32:
            pubkey = bytes(peer)
            contact = rt.contact_find(pubkey)
        else:
            contact = self._resolve_contact(peer)
            if contact is None:
                return None
            pubkey = bytes(contact.pubkey)
        secret = rt.backend.shared_secret(pubkey)
        if secret is None:
            return None
        tag = self._next_tag()
        plaintext = struct.pack("<I", tag) + bytes(data or b"")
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
            hash_size = (contact.out_path_len >> 6) + 1
        route = FLOOD if is_flood else 2
        rc = rt.send(
            payload,
            route=route,
            payload_type=0x07,  # ANON_REQ
            path=path,
            path_hash_size=hash_size,
            delay_ms=delay_ms,
        )
        if rc != 0:
            return None
        fut = self._register_request(tag, kind)
        self._pending_anon[tag] = {"pubkey": pubkey, "secret": secret, "fut": fut}
        timeout = timeout_ms if is_flood else min(timeout_ms, DEFAULT_DIRECT_TIMEOUT_MS + _path_byte_len(contact.out_path_len) * 250)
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

    def send_login(
        self,
        peer,
        password,
        sync_since=0,
        timeout_ms=DEFAULT_FLOOD_TIMEOUT_MS,
        delay_ms=0,
        force_flood=False,
    ):
        """Send a MeshCore ANON_REQ login to a room server/repeater/sensor.

        Room servers expect ``timestamp, sync_since, password``; other roles
        expect ``timestamp, password``. The response is matched by peer key
        because MeshCore login replies echo the server timestamp instead of the
        request timestamp.
        """
        rt = self.runtime
        contact = None
        if hasattr(peer, "pubkey"):
            pubkey = bytes(peer.pubkey)
            contact = rt.contact_find(pubkey)
        elif isinstance(peer, (bytes, bytearray, memoryview)) and len(peer) == 32:
            pubkey = bytes(peer)
            contact = rt.contact_find(pubkey)
        else:
            contact = self._resolve_contact(peer)
            if contact is None:
                return None
            pubkey = bytes(contact.pubkey)
        secret = rt.backend.shared_secret(pubkey)
        if secret is None:
            return None
        if isinstance(password, str):
            password = password.encode("utf-8", "replace")
        else:
            password = bytes(password or b"")
        password = password[:15]
        tag = self._next_tag()
        if contact is not None and contact.type == ADV_TYPE_ROOM:
            plaintext = struct.pack("<II", tag, int(sync_since) & 0xFFFFFFFF) + password
        else:
            plaintext = struct.pack("<I", tag) + password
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
            hash_size = (contact.out_path_len >> 6) + 1
        route = FLOOD if is_flood else 2
        rc = rt.send(
            payload,
            route=route,
            payload_type=0x07,  # ANON_REQ
            path=path,
            path_hash_size=hash_size,
            delay_ms=delay_ms,
        )
        if rc != 0:
            return None
        fut = self._register_request(tag, "login")
        self._pending_anon[tag] = {"pubkey": pubkey, "secret": secret, "fut": fut}
        self._pending_logins[pubkey] = {"tag": tag, "fut": fut}
        timeout = timeout_ms if is_flood else min(timeout_ms, DEFAULT_DIRECT_TIMEOUT_MS + _path_byte_len(contact.out_path_len) * 250)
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

    def _builtin_request_reply(self, req_data):
        """Default answers for status/telemetry/owner-info requests."""
        if not req_data:
            return None
        req_type = req_data[0]
        rt = self.runtime
        if req_type == REQ_TYPE_GET_OWNER_INFO:
            from ._constants import VERSION

            return ("mcmpy %s\n%s\n%s" % (VERSION, rt.name, rt.name)).encode()
        if req_type == REQ_TYPE_GET_STATUS:
            st = rt.stats()
            uptime = (rt.now_ms // 1000) & 0xFFFFFFFF
            snr_q4 = max(-32768, min(32767, int(round(self.last_snr * 4))))
            rssi = max(-32768, min(32767, int(self.last_rssi)))
            return struct.pack(
                "<HHhhIIIIIIIIHhHHII",
                int(rt.battery_mv) & 0xFFFF,
                0,
                0,
                rssi,
                st["rx_total"] & 0xFFFFFFFF,
                st["tx_total"] & 0xFFFFFFFF,
                (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF,
                uptime,
                st["tx_total"] & 0xFFFFFFFF,
                0,
                st["rx_valid"] & 0xFFFFFFFF,
                st["rx_direct_forwarded"] & 0xFFFFFFFF,
                min(len(rt.errors()), 0xFFFF),
                snr_q4,
                0,
                st["rx_dup"] & 0xFFFF,
                0,
                0,
            )
        if req_type == REQ_TYPE_GET_TELEMETRY_DATA:
            # Minimal CayenneLPP: channel 1 voltage (0.01 V units).
            mv = int(rt.battery_mv)
            if mv < 0:
                mv = 0
            elif mv > 655350:
                mv = 655350
            extra = getattr(rt, "telemetry_lpp", b"") or b""
            return bytes((1, 0x74)) + struct.pack(">H", mv // 10) + bytes(extra)
        return None

    async def request(self, peer, request, timeout_ms=DEFAULT_FLOOD_TIMEOUT_MS, delay_ms=0):
        """Send a request and await the response bytes (or None on timeout)."""
        res = self.send_request(peer, request, timeout_ms=timeout_ms, delay_ms=delay_ms)
        if res is None:
            return None
        fut = self._pending_requests.get(res.tag)
        if fut is None:
            return None
        start = _now_ms()
        while not fut.done:
            if _now_ms() - start >= timeout_ms:
                self._pending_requests.pop(res.tag, None)
                return None
            await _sleep_ms(10)
        return fut.result

    async def wait_ack(self, ack_int, timeout_ms=10000):
        fut = self._pending_acks.get(ack_int)
        if fut is None:
            return None
        return await fut.wait(timeout_ms)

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
            # Multipart ACK: first byte is (remaining << 4) | PAYLOAD_TYPE_ACK,
            # followed by the ACK bytes.
            payload = pkt.payload
            if len(payload) >= 5 and (payload[0] & 0x0F) == PAYLOAD_ACK:
                ack_int = struct.unpack_from("<I", payload, 1)[0]
                self._resolve_ack(ack_int, payload[1:5], b"")
        elif ptype == 0x07:  # ANON_REQ
            self._handle_anon_req(pkt)
        elif ptype == 0x0B:  # CONTROL
            is_flood = pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)
            path_len = ((pkt.path_hash_size - 1) << 6) | (pkt.path_hash_count & 0x3F) if is_flood else OUT_PATH_UNKNOWN
            self._emit(
                "control",
                {
                    "data": bytes(pkt.payload),
                    "snr": pkt.snr,
                    "rssi": pkt.rssi,
                    "path_len": path_len,
                    "raw": pkt.raw,
                },
            )
        elif ptype == 0x09:  # TRACE
            payload = pkt.payload
            if len(payload) >= 9:
                tag, auth = struct.unpack_from("<II", payload, 0)
                flags = payload[8]
                self._emit(
                    "trace",
                    {
                        "tag": tag,
                        "auth": auth,
                        "flags": flags,
                        "data": bytes(payload[9:]),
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
        path_len_enc = ((pkt.path_hash_size - 1) << 6) | (pkt.path_hash_count & 0x3F)
        data = bytes((path_len_enc,)) + bytes(pkt.path) + bytes((extra_type & 0x0F,)) + bytes(extra)
        enc = rt.backend.encrypt_then_mac(secret, data)
        if enc is None:
            return False
        payload = bytes((contact.pubkey[0], rt.pubkey[0])) + enc
        return rt.send(payload, route=FLOOD, payload_type=PATH, delay_ms=delay_ms) == 0

    def _send_ack(self, pkt, contact, secret, ack_bytes, delay_ms=ACK_DELAY_MS):
        if pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD):
            return self._send_path_return(pkt, contact, secret, ACK, ack_bytes, delay_ms)
        if getattr(self.runtime, "multi_acks", 0):
            # MeshCore multi_ack: direct path sends a multipart ACK first, then
            # the final normal ACK 300 ms later.
            multi = bytes(((1 << 4) | PAYLOAD_ACK,)) + bytes(ack_bytes)
            self.runtime.reply(
                pkt, multi, payload_type=PAYLOAD_MULTIPART, delay_ms=delay_ms
            )
            delay_ms += 300
        return self.runtime.reply(pkt, ack_bytes, payload_type=ACK, delay_ms=delay_ms) == 0

    def _handle_datagram(self, pkt):
        result = self._decrypt_datagram(pkt)
        if result is None:
            return
        contact, secret, dec = result
        ptype = pkt.payload_type
        is_flood = pkt.route in (ROUTE_FLOOD, ROUTE_TRANSPORT_FLOOD)
        path_len = ((pkt.path_hash_size - 1) << 6) | (pkt.path_hash_count & 0x3F) if is_flood else OUT_PATH_UNKNOWN

        if ptype == PATH:
            if len(dec) < 2:
                return
            path_len_enc = dec[0]
            if path_len_enc >= 0xC0:
                return
            hash_size = (path_len_enc >> 6) + 1
            count = path_len_enc & 0x3F
            nbytes = hash_size * count
            if 1 + nbytes > len(dec):
                return
            out_path = dec[1 : 1 + nbytes]
            extra_type = dec[1 + nbytes] & 0x0F if len(dec) > 1 + nbytes else 0
            extra = dec[2 + nbytes :] if len(dec) > 2 + nbytes else b""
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
            if extra_type == ACK and len(extra) >= 4:
                ack_int = struct.unpack_from("<I", extra, 0)[0]
                self._resolve_ack(ack_int, extra[:4], contact.pubkey)
            elif extra_type == RESPONSE and len(extra) >= 4:
                self._handle_response(contact, extra)
            return

        if ptype == TXT:
            if len(dec) < 5:
                return
            ts, flags = struct.unpack_from("<IB", dec, 0)
            attempt = flags & 0x03
            txt_type = (flags >> 2) & 0x3F
            if txt_type == TXT_TYPE_SIGNED_PLAIN:
                if len(dec) < 9:
                    return
                signed_prefix = dec[5:9]
                raw_text = dec[9:]
            else:
                signed_prefix = None
                raw_text = dec[5:]
            nul = raw_text.find(b"\x00")
            if nul >= 0:
                raw_text = raw_text[:nul]
            text = raw_text.decode("utf-8", "replace")
            self.decrypted_messages += 1
            msg = Message(
                "contact",
                pubkey=contact.pubkey,
                contact_name=contact.name,
                sender=contact.name,
                raw_text=text,
                txt_type=txt_type,
                timestamp=ts,
                attempt=attempt,
                text=text,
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
            if signed_prefix is not None:
                msg.data = bytes(signed_prefix)
            self._queue_message(msg)
            if txt_type == TXT_TYPE_PLAIN:
                ack_base = struct.pack("<IB", ts, flags) + raw_text
                ack = hashlib.sha256(ack_base + bytes(contact.pubkey)).digest()[:4]
                self._send_ack(pkt, contact, secret, ack)
            elif txt_type == TXT_TYPE_SIGNED_PLAIN:
                ack_base = struct.pack("<IB", ts, flags) + bytes(signed_prefix) + raw_text
                ack = hashlib.sha256(ack_base + bytes(self.runtime.pubkey)).digest()[:4]
                self._send_ack(pkt, contact, secret, ack)
            return

        if ptype == REQ:
            if len(dec) < 4:
                return
            tag = struct.unpack_from("<I", dec, 0)[0]
            req_data = dec[4:]
            self.decrypted_messages += 1
            handled = self._emit(
                "request",
                {
                    "peer": contact.pubkey,
                    "contact": contact,
                    "tag": tag,
                    "data": bytes(req_data),
                    "snr": pkt.snr,
                    "rssi": pkt.rssi,
                    "raw": pkt.raw,
                    "is_flood": is_flood,
                },
            )
            # Built-in owner-info/status/telemetry requests are answered
            # automatically unless an app request handler returns True.
            reply_data = None if handled else self._builtin_request_reply(req_data)
            if reply_data is not None:
                reply = struct.pack("<I", tag) + reply_data
                if is_flood:
                    self._send_path_return(pkt, contact, secret, RESPONSE, reply, RESPONSE_DELAY_MS)
                else:
                    self.send_response(contact, tag, reply_data, delay_ms=RESPONSE_DELAY_MS)
            return

        if ptype == RESPONSE:
            self._handle_response(contact, dec)

    def _handle_response(self, contact, dec):
        if len(dec) < 4:
            return
        tag = struct.unpack_from("<I", dec, 0)[0]
        data = dec[4:]
        self.decrypted_messages += 1
        kind = "binary"
        login = self._pending_logins.get(contact.pubkey)
        if login is not None:
            fut = login["fut"]
            self._pending_logins.pop(contact.pubkey, None)
            self._pending_requests.pop(login["tag"], None)
            self._pending_anon.pop(login["tag"], None)
            if not fut.done:
                fut.resolve(bytes(data))
                kind = "login"
            else:
                fut = None
        else:
            fut = self._pending_requests.pop(tag, None)
            self._pending_anon.pop(tag, None)
            if fut is not None:
                fut.resolve(bytes(data))
                kind = getattr(fut, "kind", "binary")
        self._emit(
            "response",
            {
                "peer": contact.pubkey,
                "contact": contact,
                "tag": tag,
                "data": bytes(data),
                "matched": fut is not None,
                "kind": kind,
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
        handled = self._emit(
            "request",
            {
                "peer": sender_pub,
                "contact": contact,
                "tag": tag,
                "data": bytes(req_data),
                "snr": pkt.snr,
                "rssi": pkt.rssi,
                "raw": pkt.raw,
                "anon": True,
                "is_flood": is_flood,
            },
        )
        reply_data = None if handled else self._builtin_request_reply(req_data)
        if reply_data is not None:
            reply = struct.pack("<I", tag) + reply_data
            self._send_path_return(pkt, peer, secret, RESPONSE, reply, RESPONSE_DELAY_MS)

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
        path_len = ((pkt.path_hash_size - 1) << 6) | (pkt.path_hash_count & 0x3F) if is_flood else OUT_PATH_UNKNOWN
        if pkt.payload_type == GRP_TXT:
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
                Message(
                    "channel",
                    channel_idx=idx,
                    channel_name=name,
                    txt_type=txt_type,
                    timestamp=ts,
                    text=raw_text.decode("utf-8", "replace"),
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
            )
            return
        if pkt.payload_type == GRP_DATA:
            if len(dec) < 3:
                return
            data_type, dlen = struct.unpack_from("<HB", dec, 0)
            if 3 + dlen > len(dec):
                return
            self.decrypted_messages += 1
            self._queue_message(
                Message(
                    "channel_data",
                    channel_idx=idx,
                    channel_name=name,
                    data_type=data_type,
                    data=dec[3 : 3 + dlen],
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
