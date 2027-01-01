"""MeshCore companion binary protocol over TCP/streams.

Implements the same wire framing and command/response codes as MeshCore
companion firmware and OpenHop's CompanionFrameServer:

    inbound  (app -> radio): 0x3C + u16 LE length + payload
    outbound (radio -> app): 0x3E + u16 LE length + payload

Supported commands: APP_START, DEVICE_QUERY, GET_DEVICE_TIME/SET_DEVICE_TIME,
GET_CONTACTS, GET_CONTACT_BY_KEY, ADD_UPDATE_CONTACT, REMOVE_CONTACT,
GET_CHANNEL/SET_CHANNEL, SET_ADVERT_NAME, SET_ADVERT_LATLON,
SEND_SELF_ADVERT, SEND_TXT_MSG, SEND_CHANNEL_TXT_MSG, SEND_CHANNEL_DATA,
SYNC_NEXT_MESSAGE, RESET_PATH, SEND_BINARY_REQ, SEND_TRACE_PATH,
SEND_RAW_DATA, SET_RADIO_PARAMS, SET_RADIO_TX_POWER, GET_STATS,
GET_BATT_AND_STORAGE, HAS_CONNECTION, LOGOUT, GET/SET_CUSTOM_VAR,
SEND_RAW_PACKET (meshcore_py extension) and RUN_CLI_COMMAND (meshcore_py
extension, admin only).
"""

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import socket
except ImportError:  # pragma: no cover
    socket = None

import os
import struct
import time

try:
    import binascii

    def _unhex(text):
        return binascii.unhexlify(text)

except ImportError:  # pragma: no cover
    def _unhex(text):
        return bytes.fromhex(text)


from ._config import (
    ACL_FILENAME,
    ADVERTS_FILENAME,
    BLE_SECRETS_FILENAME,
    CONFIG_FILENAME,
    config_file_path,
)
from ._constants import RX_FLAG_DUPLICATE, VERSION
from ._model import (
    OUT_PATH_UNKNOWN,
    Packet,
    build_packet,
    decode_path_len,
    encode_path_len,
    parse_packet,
)
from .util import _elapsed, _mono_ms, _sleep_ms, _spawn
from . import clock as _clock
from . import radio as _radio


def _hex_bytes(data):
    try:
        return binascii.hexlify(bytes(data)).decode()
    except Exception:
        return "".join("%02x" % byte for byte in bytes(data))


FRAME_INBOUND_PREFIX = 0x3C
FRAME_OUTBOUND_PREFIX = 0x3E
MAX_FRAME_SIZE = 176
MAX_PAYLOAD_SIZE = 176

# Commands (app -> radio)
CMD_APP_START = 1
CMD_SEND_TXT_MSG = 2
CMD_SEND_CHANNEL_TXT_MSG = 3
CMD_GET_CONTACTS = 4
CMD_GET_DEVICE_TIME = 5
CMD_SET_DEVICE_TIME = 6
CMD_SEND_SELF_ADVERT = 7
CMD_SET_ADVERT_NAME = 8
CMD_ADD_UPDATE_CONTACT = 9
CMD_SYNC_NEXT_MESSAGE = 10
CMD_SET_RADIO_PARAMS = 11
CMD_SET_RADIO_TX_POWER = 12
CMD_RESET_PATH = 13
CMD_SET_ADVERT_LATLON = 14
CMD_REMOVE_CONTACT = 15
CMD_SHARE_CONTACT = 16
CMD_EXPORT_CONTACT = 17
CMD_IMPORT_CONTACT = 18
CMD_REBOOT = 19
CMD_GET_BATT_AND_STORAGE = 20
CMD_SET_TUNING_PARAMS = 21
CMD_DEVICE_QUERY = 22
CMD_EXPORT_PRIVATE_KEY = 23
CMD_IMPORT_PRIVATE_KEY = 24
CMD_SEND_RAW_DATA = 25
CMD_SEND_LOGIN = 26
CMD_SEND_STATUS_REQ = 27
CMD_HAS_CONNECTION = 28
CMD_LOGOUT = 29
CMD_GET_CONTACT_BY_KEY = 30
CMD_GET_CHANNEL = 31
CMD_SET_CHANNEL = 32
CMD_SIGN_START = 33
CMD_SIGN_DATA = 34
CMD_SIGN_FINISH = 35
CMD_SEND_TRACE_PATH = 36
CMD_SET_DEVICE_PIN = 37
CMD_SET_OTHER_PARAMS = 38
CMD_SEND_TELEMETRY_REQ = 39
CMD_GET_CUSTOM_VARS = 40
CMD_SET_CUSTOM_VAR = 41
CMD_GET_ADVERT_PATH = 42
CMD_GET_TUNING_PARAMS = 43
CMD_SEND_BINARY_REQ = 50
CMD_FACTORY_RESET = 51
CMD_SEND_PATH_DISCOVERY_REQ = 52
CMD_SET_FLOOD_SCOPE = 54
CMD_SEND_CONTROL_DATA = 55
CMD_GET_STATS = 56
CMD_SEND_ANON_REQ = 57
CMD_SET_AUTOADD_CONFIG = 58
CMD_GET_AUTOADD_CONFIG = 59
CMD_GET_ALLOWED_REPEAT_FREQ = 60
CMD_SET_PATH_HASH_MODE = 61
CMD_SEND_CHANNEL_DATA = 62
CMD_SET_DEFAULT_FLOOD_SCOPE = 63
CMD_GET_DEFAULT_FLOOD_SCOPE = 64
CMD_SEND_RAW_PACKET = 65
CMD_RUN_CLI_COMMAND = 66

# Response codes
RESP_CODE_OK = 0
RESP_CODE_ERR = 1
RESP_CODE_CONTACTS_START = 2
RESP_CODE_CONTACT = 3
RESP_CODE_END_OF_CONTACTS = 4
RESP_CODE_SELF_INFO = 5
RESP_CODE_SENT = 6
RESP_CODE_CONTACT_MSG_RECV = 7
RESP_CODE_CHANNEL_MSG_RECV = 8
RESP_CODE_CURR_TIME = 9
RESP_CODE_NO_MORE_MESSAGES = 10
RESP_CODE_EXPORT_CONTACT = 11
RESP_CODE_BATT_AND_STORAGE = 12
RESP_CODE_DEVICE_INFO = 13
RESP_CODE_PRIVATE_KEY = 14
RESP_CODE_DISABLED = 15
RESP_CODE_CONTACT_MSG_RECV_V3 = 16
RESP_CODE_CHANNEL_MSG_RECV_V3 = 17
RESP_CODE_CHANNEL_INFO = 18
RESP_CODE_SIGN_START = 19
RESP_CODE_SIGNATURE = 20
RESP_CODE_CUSTOM_VARS = 21
RESP_CODE_ADVERT_PATH = 22
RESP_CODE_TUNING_PARAMS = 23
RESP_CODE_STATS = 24
RESP_CODE_AUTOADD_CONFIG = 25
RESP_CODE_ALLOWED_REPEAT_FREQ = 26
RESP_CODE_CHANNEL_DATA_RECV = 27
RESP_CODE_DEFAULT_FLOOD_SCOPE = 28
RESP_CODE_CLI_REPLY = 29

# Push codes
PUSH_CODE_ADVERT = 0x80
PUSH_CODE_PATH_UPDATED = 0x81
PUSH_CODE_SEND_CONFIRMED = 0x82
PUSH_CODE_MSG_WAITING = 0x83
PUSH_CODE_RAW_DATA = 0x84
PUSH_CODE_LOGIN_SUCCESS = 0x85
PUSH_CODE_LOGIN_FAIL = 0x86
PUSH_CODE_STATUS_RESPONSE = 0x87
PUSH_CODE_LOG_RX_DATA = 0x88
PUSH_CODE_TRACE_DATA = 0x89
PUSH_CODE_NEW_ADVERT = 0x8A
PUSH_CODE_TELEMETRY_RESPONSE = 0x8B
PUSH_CODE_BINARY_RESPONSE = 0x8C
PUSH_CODE_PATH_DISCOVERY_RESPONSE = 0x8D
PUSH_CODE_CONTROL_DATA = 0x8E
PUSH_CODE_CONTACT_DELETED = 0x8F
PUSH_CODE_CONTACTS_FULL = 0x90

# Error codes
ERR_CODE_UNSUPPORTED_CMD = 1
ERR_CODE_NOT_FOUND = 2
ERR_CODE_TABLE_FULL = 3
ERR_CODE_BAD_STATE = 4
ERR_CODE_FILE_IO_ERROR = 5
ERR_CODE_ILLEGAL_ARG = 6

FIRMWARE_VER_CODE = 14
ADV_TYPE_CHAT = 1
# Kernel ceilings (MCMPY_MAX_CHANNELS and contact table cap in src/mcmpy_kernel.c).
# Upstream MeshCore's companion_radio default is MAX_CONTACTS = 100; DEVICE_INFO
# encodes it as the half-count byte 50.
# Upstream MeshCore companion builds expose at most MAX_GROUP_CHANNELS = 40
# channel slots through this protocol, and the phone app expects 1..40.
MAX_CONTACTS = 100
MAX_CHANNELS = 40
MAX_TX_POWER = 22
MAX_CHANNEL_DATA_LENGTH = 167
MAX_GROUP_DATA_LENGTH = 165
MAX_TEXT_LEN = 160
MAX_SIGN_DATA_LEN = 8192
STATS_TYPE_CORE = 0
STATS_TYPE_RADIO = 1
STATS_TYPE_PACKETS = 2
REPEAT_FREQ_RANGES = ((433000, 433000), (869495, 869495), (918000, 918000))


def _pad(data, n):
    data = bytes(data)
    if len(data) >= n:
        return data[:n]
    return data + b"\x00" * (n - len(data))


def _decode_str(raw):
    return raw.split(b"\x00")[0].decode("utf-8", "replace")


def _clip_utf8_bytes(text, max_bytes):
    if not isinstance(text, str):
        text = str(text)
    raw = text.encode("utf-8", "replace")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", "ignore")


def _clip_encoded_utf8(raw, max_bytes):
    raw = bytes(raw)
    if len(raw) <= max_bytes:
        return raw
    return raw[:max_bytes].decode("utf-8", "ignore").encode("utf-8")


def _clamp(v, lo, hi):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _signed_byte(b):
    return b - 256 if b >= 128 else b


def _rand4():
    try:
        return bytes(os.urandom(4))
    except Exception:
        return struct.pack("<I", int(time.time()) & 0xFFFFFFFF)


class SessionACL:
    """Per-session access control for the companion protocol.

    ``admin`` enables the CLI extension. ``read_only`` denies every mutating
    command (including sends). ``allow_secrets`` controls whether GET_CHANNEL
    returns real channel secrets or zeroed placeholders.
    """

    __slots__ = (
        "admin",
        "read_only",
        "allow_secrets",
        "allow_writes",
        "allow_contacts_write",
        "allow_channels_write",
        "allow_radio_write",
        "allow_send",
        "allow_config",
        "allow_cli",
    )

    def __init__(
        self,
        admin=False,
        read_only=False,
        allow_secrets=True,
        allow_writes=True,
        allow_contacts_write=None,
        allow_channels_write=None,
        allow_radio_write=None,
        allow_send=None,
        allow_config=None,
        allow_cli=None,
    ):
        self.admin = bool(admin)
        self.read_only = bool(read_only)
        self.allow_secrets = bool(allow_secrets)
        writes = bool(allow_writes) and not self.read_only
        self.allow_writes = writes

        def _gate(value):
            return writes if value is None else (bool(value) and writes)

        self.allow_contacts_write = _gate(allow_contacts_write)
        self.allow_channels_write = _gate(allow_channels_write)
        self.allow_radio_write = _gate(allow_radio_write)
        self.allow_send = _gate(allow_send)
        self.allow_config = _gate(allow_config)
        cli = self.admin and not self.read_only
        self.allow_cli = cli if allow_cli is None else (bool(allow_cli) and cli)


def create_tls_context(cert_path, key_path):
    """Build a server-side TLS context from PEM cert/key files."""
    import ssl

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    return ctx


class StreamByteTransport:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    async def read_exact(self, n):
        if n == 0:
            return b""
        try:
            return await self.reader.readexactly(n)
        except Exception:
            return None

    async def write(self, data):
        self.writer.write(data)
        await self.writer.drain()

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass
        # MicroPython's Stream.close() is a no-op (only wait_closed()
        # closes the socket, and its extra_info has no "socket" key;
        # the socket is the .s attribute), so close it directly or
        # server-side eviction/rejection would leave the client open.
        sock = getattr(self.writer, "s", None)
        if sock is None:
            try:
                sock = self.writer.get_extra_info("socket")
            except Exception:
                sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


class _MemoryQueue:
    """Minimal async FIFO that works on MicroPython and CPython asyncio."""

    def __init__(self):
        self._items = []

    async def put(self, item):
        self._items.append(item)

    def put_nowait(self, item):
        self._items.append(item)

    async def get(self):
        while not self._items:
            await _sleep_ms(1)
        return self._items.pop(0)


class MemoryByteTransport:
    def __init__(self, q_in, q_out):
        self._q_in = q_in
        self._q_out = q_out
        self._buf = bytearray()

    @staticmethod
    def pair():
        q1 = _MemoryQueue()
        q2 = _MemoryQueue()
        return MemoryByteTransport(q1, q2), MemoryByteTransport(q2, q1)

    async def read_exact(self, n):
        while len(self._buf) < n:
            chunk = await self._q_in.get()
            if chunk is None:
                return None
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        self._buf = self._buf[n:]
        return out

    async def write(self, data):
        await self._q_out.put(bytes(data))

    def write_nowait(self, data):
        self._q_out.put_nowait(bytes(data))

    def close(self):
        # Wake the peer reader (EOF) and any local reader blocked in
        # read_exact, so server-side eviction ends the local session too.
        for q in (self._q_out, self._q_in):
            try:
                q.put_nowait(None)
            except Exception:
                pass


class MeshCoreCompanionSession:
    def __init__(
        self,
        runtime,
        transport,
        admin=False,
        max_queue=64,
        acl=None,
        idle_timeout=None,
        role=None,
        heartbeat_interval_s=None,
        holds_network=False,
    ):
        self.runtime = runtime
        self.transport = transport
        self.acl = acl if acl is not None else SessionACL(admin=admin)
        self.admin = self.acl.admin
        self.role = role or ("admin" if self.admin else "client")
        self.idle_timeout = idle_timeout
        self.holds_network = bool(holds_network)
        # OpenHop TCP heartbeat: CURR_TIME frame after this many idle
        # seconds (None/0 disables). BLE sessions leave it off.
        self.heartbeat_interval_s = heartbeat_interval_s or 0
        self.timed_out = False
        self.max_queue = max_queue
        self._outbox = []
        self._closing = False
        self._write_event = None
        self._writer_task = None
        self._time_offset = 0
        self.app_target_ver = 0
        self.last_snr = 0.0
        self.last_rssi = 0
        self.dropped_frames = 0
        self.rejected = False  # True if run() refused the single companion slot
        self._sign_buf = None
        self._connections = {}

    # -- output -----------------------------------------------------------

    def _enqueue(self, payload, drop_oldest=False):
        if self.max_queue and len(self._outbox) >= self.max_queue:
            if drop_oldest:
                self._outbox.pop(0)
            else:
                self.dropped_frames += 1
                return False
            self.dropped_frames += 1
        self._outbox.append(payload)
        event = self._write_event
        if event is not None:
            event.set()
        return True

    async def _writer_loop(self):
        last_write_ms = _mono_ms()
        event = self._write_event
        while not self._closing:
            if event is not None:
                event.clear()
            payload = None
            wait_ms = None
            if self._outbox:
                payload = self._outbox.pop(0)
            elif self.heartbeat_interval_s:
                # OpenHop heartbeat: CURR_TIME frame when the outbound
                # queue has been idle for the heartbeat interval.
                interval_ms = int(self.heartbeat_interval_s * 1000)
                elapsed = _elapsed(last_write_ms, _mono_ms())
                if elapsed >= interval_ms:
                    payload = bytes((RESP_CODE_CURR_TIME,)) + struct.pack(
                        "<I", self._device_time()
                    )
                else:
                    wait_ms = interval_ms - elapsed
            if payload is not None:
                if len(payload) > MAX_PAYLOAD_SIZE:
                    self.dropped_frames += 1
                    continue
                frame = struct.pack("<BH", FRAME_OUTBOUND_PREFIX, len(payload)) + payload
                try:
                    await self.transport.write(frame)
                    last_write_ms = _mono_ms()
                except Exception:
                    self._closing = True
                    # Close the transport so a reader blocked waiting for
                    # the next frame wakes up and the session can end.
                    try:
                        self.transport.close()
                    except Exception:
                        pass
                    break
                continue
            # Block until new output is queued, the heartbeat is due, or the
            # session closes. Polling the outbox here wakes the CPU constantly
            # and prevents automatic light sleep while a client is connected.
            if event is None:
                await _sleep_ms(wait_ms if wait_ms is not None and wait_ms < 100 else 100)
            elif wait_ms is None:
                await event.wait()
            else:
                try:
                    wait_for_ms = getattr(asyncio, "wait_for_ms", None)
                    if wait_for_ms is not None:
                        await wait_for_ms(event.wait(), wait_ms)
                    else:
                        await asyncio.wait_for(event.wait(), wait_ms / 1000.0)
                except Exception:
                    pass

    def _on_runtime_event(self, kind, pkt):
        if kind == "rx":
            self.last_snr = pkt.snr
            self.last_rssi = pkt.rssi
            snr_b = _clamp(int(round(pkt.snr * 4)), -128, 127) & 0xFF
            rssi_b = _clamp(int(pkt.rssi), -128, 127) & 0xFF
            # RF log push: 0x88 + snr/rssi + raw frame (official logRxRaw).
            raw = bytes(pkt.raw)
            if len(raw) + 3 <= MAX_PAYLOAD_SIZE:
                self._enqueue(
                    bytes((PUSH_CODE_LOG_RX_DATA, snr_b, rssi_b)) + raw,
                    drop_oldest=True,
                )
            if pkt.flags & RX_FLAG_DUPLICATE:
                return
            # Raw custom payload push: 0x84 + snr/rssi/0xFF + payload.
            # MeshCore only delivers direct-route RAW_CUSTOM packets to the host.
            if pkt.payload_type == 0x0F and pkt.is_direct:
                data = bytes(pkt.payload)[: MAX_PAYLOAD_SIZE - 4]
                self._enqueue(
                    bytes((PUSH_CODE_RAW_DATA, snr_b, rssi_b, 0xFF)) + data,
                    drop_oldest=True,
                )

    def _on_message_event(self, kind, obj):
        if kind == "message":
            self._enqueue(bytes((PUSH_CODE_MSG_WAITING,)), drop_oldest=True)
        elif kind == "advert":
            contact = obj.get("contact") if isinstance(obj, dict) else None
            if (
                obj.get("verified")
                and contact is not None
                and not obj.get("ignored")
                and not obj.get("stale")
            ):
                if obj.get("is_new"):
                    frame = bytearray(self._contact_frame(contact))
                    frame[0] = PUSH_CODE_NEW_ADVERT
                    self._enqueue(bytes(frame), drop_oldest=True)
                else:
                    self._enqueue(
                        bytes((PUSH_CODE_ADVERT,)) + _pad(contact.pubkey, 32),
                        drop_oldest=True,
                    )
        elif kind == "ack":
            if isinstance(obj, dict) and obj.get("matched"):
                ack = int(obj.get("ack", 0)) & 0xFFFFFFFF
                trip = int(obj.get("trip_ms", 0)) & 0xFFFFFFFF
                self._enqueue(
                    bytes((PUSH_CODE_SEND_CONFIRMED,)) + struct.pack("<II", ack, trip),
                    drop_oldest=True,
                )
        elif kind == "path":
            if isinstance(obj, dict):
                peer = bytes(obj.get("peer", b""))[:32]
                self._enqueue(bytes((PUSH_CODE_PATH_UPDATED,)) + peer, drop_oldest=True)
        elif kind == "response":
            if isinstance(obj, dict):
                tag = int(obj.get("tag", 0)) & 0xFFFFFFFF
                data = bytes(obj.get("data", b""))
                peer = bytes(obj.get("peer", b""))[:6]
                rkind = obj.get("kind", "binary")
                if rkind == "status":
                    frame = bytes((PUSH_CODE_STATUS_RESPONSE, 0)) + _pad(peer, 6) + data
                elif rkind == "telemetry":
                    frame = self._telemetry_response_frame(peer, data)
                elif rkind == "path_discovery":
                    contact = self.runtime.contact_find(obj.get("peer", b""))
                    if contact is not None and contact.out_path_len != OUT_PATH_UNKNOWN:
                        out_enc = contact.out_path_len & 0xFF
                        hs, cnt = decode_path_len(out_enc)
                        out_path = bytes(contact.out_path)[: hs * cnt]
                    else:
                        out_enc = 0
                        out_path = b""
                    in_path = bytes(obj.get("in_path", b""))
                    in_enc = int(obj.get("in_path_len_enc", 0)) & 0xFF
                    frame = (
                        bytes((PUSH_CODE_PATH_DISCOVERY_RESPONSE, 0))
                        + _pad(peer, 6)
                        + bytes((out_enc,))
                        + out_path
                        + bytes((in_enc,))
                        + in_path
                    )
                elif rkind == "login":
                    legacy_ok = data[:2] == b"OK"
                    server_ok = (not legacy_ok) and bool(data) and data[0] == 0
                    if legacy_ok:
                        frame = (
                            bytes((PUSH_CODE_LOGIN_SUCCESS, 0))
                            + _pad(peer, 6)
                        )
                    elif server_ok:
                        perm_flag = data[2] if len(data) >= 4 else 0
                        acl_perms = data[3] if len(data) >= 4 else 0
                        fw_level = data[8] if len(data) >= 9 else FIRMWARE_VER_CODE
                        keepalive = (data[1] * 16) if len(data) >= 2 else 0
                        pubkey = bytes(obj.get("peer", b""))
                        if keepalive > 0:
                            self._connections[pubkey] = (
                                self.runtime.now_ms + keepalive * 1000
                            )
                        frame = (
                            bytes((PUSH_CODE_LOGIN_SUCCESS, perm_flag))
                            + _pad(peer, 6)
                            + struct.pack("<I", tag)
                            + bytes((acl_perms, fw_level))
                        )
                    else:
                        frame = bytes((PUSH_CODE_LOGIN_FAIL, 0)) + _pad(peer, 6)
                else:
                    frame = bytes((PUSH_CODE_BINARY_RESPONSE, 0)) + struct.pack("<I", tag) + data
                self._enqueue(frame, drop_oldest=True)
        elif kind == "trace":
            if isinstance(obj, dict):
                flags = int(obj.get("flags", 0)) & 0xFF
                path_hashes = bytes(obj.get("path_hashes", obj.get("data", b"")))
                path_snrs = bytes(obj.get("path_snrs", b""))
                path_len = int(obj.get("path_len", len(path_hashes))) & 0xFF
                tag = int(obj.get("tag", 0)) & 0xFFFFFFFF
                auth = int(obj.get("auth", 0)) & 0xFFFFFFFF
                final_snr = int(obj.get("final_snr_q4", 0)) & 0xFF
                snr_len = len(path_snrs)
                if 12 + len(path_hashes) + snr_len + 1 > MAX_PAYLOAD_SIZE:
                    return
                frame = (
                    bytes((PUSH_CODE_TRACE_DATA, 0, path_len & 0xFF, flags))
                    + struct.pack("<II", tag, auth)
                    + path_hashes
                    + path_snrs
                    + bytes((final_snr,))
                )
                self._enqueue(frame, drop_oldest=True)
        elif kind == "control":
            if isinstance(obj, dict):
                data = bytes(obj.get("data", b""))[: MAX_PAYLOAD_SIZE - 4]
                snr_b = _clamp(int(round(obj.get("snr", 0) * 4)), -128, 127) & 0xFF
                rssi_b = _clamp(int(obj.get("rssi", 0)), -128, 127) & 0xFF
                plen = int(obj.get("path_len", 0)) & 0xFF
                self._enqueue(
                    bytes((PUSH_CODE_CONTROL_DATA, snr_b, rssi_b, plen)) + data,
                    drop_oldest=True,
                )

    # -- framing helpers --------------------------------------------------

    @staticmethod
    def _ok():
        return bytes((RESP_CODE_OK,))

    @staticmethod
    def _err(code=ERR_CODE_ILLEGAL_ARG):
        return bytes((RESP_CODE_ERR, code & 0xFF))

    def _deny(self):
        return [self._err(ERR_CODE_UNSUPPORTED_CMD)]

    async def _read_exact(self, n):
        if not self.idle_timeout or asyncio is None:
            return await self.transport.read_exact(n)
        wait_for = getattr(asyncio, "wait_for", None)
        if wait_for is None:
            return await self.transport.read_exact(n)
        try:
            return await wait_for(self.transport.read_exact(n), self.idle_timeout)
        except Exception:
            self.timed_out = True
            return None

    def _self_info_frame(self):
        rt = self.runtime
        name = rt.name.encode("utf-8", "replace")[:32]
        frame = bytearray(
            (
                RESP_CODE_SELF_INFO,
                int(getattr(rt, "adv_type", ADV_TYPE_CHAT)) & 0x0F,
                int(rt.tx_power) & 0xFF,
                MAX_TX_POWER,
            )
        )
        frame.extend(bytes(rt.pubkey[:32]))
        frame.extend(struct.pack("<ii", int(rt.latitude), int(rt.longitude)))
        tm = int(getattr(rt, "telemetry_modes", 0)) & 0x3F
        telemetry = ((tm >> 4) & 3) << 4 | ((tm >> 2) & 3) << 2 | (tm & 3)
        frame.extend(
            bytes(
                (
                    int(getattr(rt, "multi_acks", 0)) & 0xFF,
                    int(getattr(rt, "advert_loc_policy", 0)) & 0xFF,
                    telemetry & 0xFF,
                    int(getattr(rt, "manual_add_contacts", 0)) & 0xFF,
                )
            )
        )
        frame.extend(struct.pack("<II", int(rt.freq_khz), int(rt.bw_hz)))
        frame.extend(bytes((int(rt.sf), int(rt.cr))))
        frame.extend(name)
        return bytes(frame)

    def _device_info_frame(self):
        frame = bytearray(
            (
                RESP_CODE_DEVICE_INFO,
                FIRMWARE_VER_CODE,
                min(MAX_CONTACTS // 2, 255),
                min(MAX_CHANNELS, 255),
            )
        )
        node = getattr(self.runtime, "_node", None)
        if node is not None and hasattr(node, "ble_pin"):
            ble_pin = node.ble_pin()
        else:
            ble_pin = int(getattr(self.runtime, "ble_pin", 0) or 0)
        frame.extend(struct.pack("<I", int(ble_pin) & 0xFFFFFFFF))
        frame.extend(_pad(b"2026-12-18", 12))
        frame.extend(_pad(self._device_model(), 40))
        frame.extend(_pad(VERSION.encode("utf-8", "replace"), 20))
        frame.extend(
            bytes(
                (
                    1 if getattr(self.runtime, "repeat_en", 0) else 0,
                    int(getattr(self.runtime, "path_hash_mode", 0)) & 0xFF,
                )
            )
        )
        return bytes(frame)

    def _device_model(self):
        # Upstream reports the board manufacturer/model here. Combine the
        # mcmpy name with the embedded board profile name when available
        # (for example "mcmpy Seeed XIAO ESP32-S3 + Wio-SX1262").
        try:
            from .boards import embedded_profile

            profile = embedded_profile()
            board = profile.get("name") if profile else None
        except Exception:
            board = None
        if board:
            return ("mcmpy " + str(board)).encode("utf-8", "replace")[:40]
        return b"mcmpy"

    def _contact_frame(self, c):
        name = c.name.encode("utf-8", "replace")[:32]
        out_path_len = getattr(c, "out_path_len", 0xFF)
        out_path = bytes(getattr(c, "out_path", b"") or b"")
        if out_path_len == 0xFF:
            out_path = b""
            opl_byte = 0xFF
        else:
            opl_byte = out_path_len & 0xFF
            hash_size, count = decode_path_len(out_path_len)
            out_path = out_path[: hash_size * count]
        frame = bytearray((RESP_CODE_CONTACT,))
        frame.extend(_pad(c.pubkey, 32))
        frame.append(int(c.type) & 0xFF)
        frame.append(int(c.flags) & 0xFF)
        frame.append(opl_byte)
        frame.extend(_pad(out_path, 64))
        frame.extend(_pad(name, 32))
        lastmod = int(getattr(c, "lastmod", 0) or c.last_seen) & 0xFFFFFFFF
        last_advert = int(getattr(c, "last_advert", 0) or 0) & 0xFFFFFFFF
        lat = int(getattr(c, "latitude", 0) or 0)
        lon = int(getattr(c, "longitude", 0) or 0)
        frame.extend(struct.pack("<IiiI", last_advert, lat, lon, lastmod))
        return bytes(frame)

    def _channel_frame(self, idx, name, secret):
        frame = bytearray((RESP_CODE_CHANNEL_INFO, idx & 0xFF))
        frame.extend(_pad(name.encode("utf-8", "replace") if isinstance(name, str) else name, 32))
        frame.extend(_pad(secret or b"", 16))
        return bytes(frame)

    def _channel_info(self, idx):
        info = self.runtime.channel_at(idx)
        if info is None:
            return "", b""
        name, _hash, psk = info
        if not name:
            return "", b""
        return name, (bytes(psk) + b"\x00" * 16)[:16]

    def _base_time(self):
        try:
            return int(time.time())
        except Exception:
            return int(_clock.uptime_seconds())

    def _device_time(self):
        try:
            return int(self.runtime.now_seconds()) & 0xFFFFFFFF
        except Exception:
            return (self._base_time() + self._time_offset) & 0xFFFFFFFF

    def _persist(self):
        try:
            self.runtime.persist_settings()
        except Exception:
            try:
                self.runtime.mark_dirty()
            except Exception:
                pass

    @staticmethod
    def _sent_frame(ack, flooded, timeout_ms):
        return bytes((RESP_CODE_SENT, 1 if flooded else 0)) + struct.pack(
            "<II", ack & 0xFFFFFFFF, timeout_ms & 0xFFFFFFFF
        )

    # -- command dispatch -------------------------------------------------

    def handle_payload(self, payload):
        """Process one companion command payload and return response frames."""
        if not payload:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        cmd = payload[0]
        data = payload[1:]
        try:
            handler = getattr(self, "_cmd_%d" % cmd, None)
            if handler is None:
                return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
            return handler(data)
        except Exception:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]

    def _cmd_1(self, data):  # APP_START
        if len(data) < 7:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        return [self._self_info_frame()]

    def _cmd_2(self, data):  # SEND_TXT_MSG
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 13:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        txt_type = data[0]
        attempt = data[1]
        timestamp = struct.unpack_from("<I", data, 2)[0]
        prefix = bytes(data[6:12])
        text = _decode_str(data[12:]).rstrip("\x00")
        contact = self.runtime.contact_find(prefix)
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        if txt_type not in (0, 1, 3):
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        track_ack = txt_type == 0
        result = self.runtime.messaging.send_contact_text(
            contact,
            text,
            txt_type=txt_type,
            attempt=attempt,
            timestamp=timestamp if track_ack else None,
            track_ack=track_ack,
        )
        expected_ack = result.ack if track_ack else 0
        if not result.success:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(expected_ack, result.is_flood, result.timeout_ms)]

    def _cmd_3(self, data):  # SEND_CHANNEL_TXT_MSG
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 6:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        txt_type = data[0]
        channel_idx = data[1]
        timestamp = struct.unpack_from("<I", data, 2)[0]
        text = _decode_str(data[6:]).rstrip("\x00")
        if txt_type != 0:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        info = self.runtime.channel_at(channel_idx)
        if info is None or not info[0]:
            return [self._err(ERR_CODE_NOT_FOUND)]
        result = self.runtime.messaging.send_channel_text(
            channel_idx, text, timestamp=timestamp
        )
        return [self._ok() if result.success else self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_4(self, data):  # GET_CONTACTS
        since = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
        all_contacts = self.runtime.contacts()
        contacts = []
        for c in all_contacts:
            eff_lastmod = int(getattr(c, "lastmod", 0) or c.last_seen)
            if since and eff_lastmod <= since:
                continue
            contacts.append(c)
        frames = [
            bytes((RESP_CODE_CONTACTS_START,))
            + struct.pack("<I", len(all_contacts))
        ]
        most_recent = 0
        for c in contacts:
            frames.append(self._contact_frame(c))
            eff_lastmod = int(getattr(c, "lastmod", 0) or c.last_seen)
            if eff_lastmod > most_recent:
                most_recent = eff_lastmod
        frames.append(
            bytes((RESP_CODE_END_OF_CONTACTS,))
            + struct.pack("<I", most_recent & 0xFFFFFFFF)
        )
        return frames

    def _cmd_5(self, data):  # GET_DEVICE_TIME
        return [bytes((RESP_CODE_CURR_TIME,)) + struct.pack("<I", self._device_time())]

    def _cmd_6(self, data):  # SET_DEVICE_TIME
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 4:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        secs = struct.unpack("<I", data[:4])[0]
        if secs < self._device_time():
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self._time_offset = (secs - self._base_time()) & 0xFFFFFFFF
        if self._time_offset >= 0x80000000:
            self._time_offset -= 0x100000000
        try:
            self.runtime.set_clock(secs)
        except Exception:
            pass
        return [self._ok()]

    def _cmd_7(self, data):  # SEND_SELF_ADVERT
        if not self.acl.allow_send:
            return self._deny()
        flood = len(data) >= 1 and data[0] == 1
        try:
            result = self.runtime.messaging.send_advert(
                adv_type=getattr(self.runtime, "adv_type", ADV_TYPE_CHAT),
                flood=flood,
            )
        except Exception:
            return [self._err(ERR_CODE_BAD_STATE)]
        return [self._ok() if result.success else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_8(self, data):  # SET_ADVERT_NAME
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 1:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        name = _clip_utf8_bytes(_decode_str(data), 31)
        node = getattr(self.runtime, "_node", None)
        if node is not None and hasattr(node, "name"):
            try:
                node.name(name)
            except ValueError:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
        else:
            self.runtime.set_name(name)
        self._persist()
        return [self._ok()]

    def _cmd_9(self, data):  # ADD_UPDATE_CONTACT
        if not self.acl.allow_contacts_write:
            return self._deny()
        if len(data) < 35:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[0:32])
        if self.runtime.backend.is_small_order(pubkey):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        adv_type = data[32]
        flags = data[33]
        opl = data[34]
        out_path = b""
        if opl != OUT_PATH_UNKNOWN:
            decoded = decode_path_len(opl)
            if decoded is None:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            hash_size, count = decoded
            nbytes = hash_size * count
            if nbytes > 64 or len(data) < 35 + nbytes:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            out_path = bytes(data[35 : 35 + nbytes])
        name_start = 35 + 64
        name = (
            _clip_utf8_bytes(_decode_str(data[name_start : name_start + 32]), 31)
            if len(data) > name_start
            else ""
        )
        has_extra = len(data) >= name_start + 36
        last_advert = 0
        if has_extra:
            last_advert = struct.unpack_from("<I", data, name_start + 32)[0]
        has_latlon = len(data) >= name_start + 44
        lat = 0
        lon = 0
        if has_latlon:
            lat, lon = struct.unpack_from("<ii", data, name_start + 36)
        lastmod = None
        if len(data) >= name_start + 48:
            lastmod = struct.unpack_from("<I", data, name_start + 44)[0]
        existing = self.runtime.contact_find(pubkey)
        meta_kwargs = {
            "last_seen": last_advert
            if has_extra
            else (existing.last_seen if existing is not None else 0),
            "out_path": out_path,
            "out_path_len": opl,
            "lastmod": lastmod
            if lastmod is not None
            else (existing.lastmod if existing is not None else self._device_time()),
        }
        if has_extra:
            if existing is not None and last_advert <= existing.last_advert:
                last_advert = existing.last_advert
                meta_kwargs["last_seen"] = existing.last_seen
            meta_kwargs["last_advert"] = last_advert
        elif existing is not None:
            meta_kwargs["last_advert"] = existing.last_advert
        if has_latlon:
            meta_kwargs["latitude"] = lat
            meta_kwargs["longitude"] = lon
        elif existing is not None:
            meta_kwargs["latitude"] = existing.latitude
            meta_kwargs["longitude"] = existing.longitude
        rc = self.runtime.add_contact(pubkey, name, adv_type, flags, **meta_kwargs)
        if rc < 0:
            return [self._err(ERR_CODE_TABLE_FULL)]
        self._persist()
        return [self._ok()]

    def _cmd_10(self, data):  # SYNC_NEXT_MESSAGE
        msg = self.runtime.next_message()
        if msg is None:
            return [bytes((RESP_CODE_NO_MORE_MESSAGES,))]
        return [self._message_frame(msg)]

    def _message_frame(self, msg):
        snr_byte = _clamp(int(round(msg.snr * 4)), -128, 127) & 0xFF
        path_len = 0xFF if not msg.is_flood else (msg.path_len & 0xFF)
        if msg.kind == "channel_data":
            payload = bytes(msg.data)[:MAX_CHANNEL_DATA_LENGTH]
            return (
                bytes(
                    (
                        RESP_CODE_CHANNEL_DATA_RECV,
                        snr_byte,
                        0,
                        0,
                        msg.channel_idx & 0xFF,
                        path_len,
                    )
                )
                + struct.pack("<H", msg.data_type & 0xFFFF)
                + bytes((len(payload),))
                + payload
            )
        if msg.kind == "channel":
            raw_text = getattr(msg, "raw_text", None)
            if raw_text is not None and raw_text != "":
                text = raw_text.encode("utf-8", "replace")
            elif msg.sender:
                text = (msg.sender + ": " + msg.text).encode("utf-8", "replace")
            else:
                text = msg.text.encode("utf-8", "replace")
            if self.app_target_ver >= 3:
                head = bytes(
                    (
                        RESP_CODE_CHANNEL_MSG_RECV_V3,
                        snr_byte,
                        0,
                        0,
                        msg.channel_idx & 0xFF,
                        path_len,
                        msg.txt_type & 0xFF,
                    )
                )
            else:
                head = bytes(
                    (
                        RESP_CODE_CHANNEL_MSG_RECV,
                        msg.channel_idx & 0xFF,
                        path_len,
                        msg.txt_type & 0xFF,
                    )
                )
            tail = struct.pack("<I", msg.timestamp & 0xFFFFFFFF)
            room = MAX_PAYLOAD_SIZE - len(head) - 4
            return head + tail + _clip_encoded_utf8(text, room)
        prefix = _pad(msg.pubkey, 32)[:6]
        text = msg.text.encode("utf-8", "replace")
        if self.app_target_ver >= 3:
            head = bytes((RESP_CODE_CONTACT_MSG_RECV_V3, snr_byte, 0, 0)) + prefix
        else:
            head = bytes((RESP_CODE_CONTACT_MSG_RECV,)) + prefix
        head += bytes((path_len, msg.txt_type & 0xFF)) + struct.pack("<I", msg.timestamp & 0xFFFFFFFF)
        if msg.txt_type == 2 and len(msg.data) >= 4:
            head += bytes(msg.data[:4])
        room = MAX_PAYLOAD_SIZE - len(head)
        return head + _clip_encoded_utf8(text, room)

    def _cmd_11(self, data):  # SET_RADIO_PARAMS
        if not self.acl.allow_radio_write:
            return self._deny()
        if len(data) < 10:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        freq_khz, bw, sf, cr = struct.unpack("<IIBB", data[:10])
        repeat = data[10] if len(data) >= 11 else 0
        if not _radio._valid_params(freq_khz, bw, sf, cr, 150000):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        if repeat:
            allowed = False
            for lo, hi in REPEAT_FREQ_RANGES:
                if lo <= freq_khz <= hi:
                    allowed = True
                    break
            if not allowed:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
        try:
            result = _radio.update_config(
                {"freq_khz": freq_khz, "bw_hz": bw, "sf": sf, "cr": cr}
            )
        except (TypeError, ValueError, OSError):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.apply_radio_settings(result["radio"])
        self.runtime.repeat_en = 1 if repeat else 0
        try:
            self.runtime.set_forwarding(bool(self.runtime.repeat_en))
        except Exception:
            pass
        self._persist()
        return [self._ok()]

    def _cmd_12(self, data):  # SET_RADIO_TX_POWER
        if not self.acl.allow_radio_write:
            return self._deny()
        if len(data) < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        power = _signed_byte(data[0])
        if power < -9 or power > MAX_TX_POWER:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        try:
            result = _radio.update_config({"tx_power": power})
        except (TypeError, ValueError, OSError):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.apply_radio_settings(result["radio"])
        return [self._ok()]

    def _cmd_13(self, data):  # RESET_PATH
        if not self.acl.allow_contacts_write:
            return self._deny()
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        pubkey = bytes(data[:32])
        contact = self.runtime.contact_find(pubkey)
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        ok = self.runtime.set_contact_meta(
            pubkey, out_path=b"", out_path_len=OUT_PATH_UNKNOWN, lastmod=self._device_time()
        )
        if ok:
            self._persist()
        return [self._ok() if ok else self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_14(self, data):  # SET_ADVERT_LATLON
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 8:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        lat, lon = struct.unpack("<ii", data[:8])
        if lat < -90000000 or lat > 90000000 or lon < -180000000 or lon > 180000000:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.set_position_microdegrees(lat, lon)
        self._persist()
        return [self._ok()]

    def _cmd_15(self, data):  # REMOVE_CONTACT
        if not self.acl.allow_contacts_write:
            return self._deny()
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        pubkey = bytes(data[:32])
        ok = self.runtime.remove_contact(pubkey)
        if ok:
            try:
                self.runtime.messaging._advert_blobs.pop(pubkey, None)
                if hasattr(self.runtime, "persist_advert_blobs"):
                    self.runtime.persist_advert_blobs()
            except Exception:
                pass
            self._persist()
        return [self._ok() if ok else self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_16(self, data):  # SHARE_CONTACT
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        pubkey = bytes(data[:32])
        if self.runtime.contact_find(pubkey) is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        blob = self.runtime.messaging._advert_blobs.get(pubkey)
        if not blob:
            return [self._err(ERR_CODE_TABLE_FULL)]
        try:
            payload = parse_packet(blob)["payload"]
            header = (3 & 0x03) | ((0x04 & 0x0F) << 2)
            frame = bytes((header,)) + b"\x00\x00\x00\x00\x00" + payload
            rc = self.runtime.send_raw(frame)
        except Exception:
            rc = -1
        return [self._ok() if rc == 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_17(self, data):  # EXPORT_CONTACT
        if len(data) < 32:
            # Export SELF as a flood advert packet.
            try:
                rt = self.runtime
                ts = rt.messaging._timestamp()
                adv_type = getattr(rt, "adv_type", ADV_TYPE_CHAT)
                has_loc = bool(getattr(rt, "advert_loc_policy", 0))
                appdata = rt.messaging.encode_advert_data(
                    adv_type, rt.name, rt.latitude, rt.longitude, has_location=has_loc
                )
                body = bytes(rt.pubkey) + struct.pack("<I", ts) + appdata
                sig = rt.backend.sign(body)
                if sig is None:
                    return [self._err(ERR_CODE_TABLE_FULL)]
                payload = bytes(rt.pubkey) + struct.pack("<I", ts) + bytes(sig) + appdata
                frame = build_packet(1, 0x04, payload)
            except Exception:
                return [self._err(ERR_CODE_TABLE_FULL)]
            return [bytes((RESP_CODE_EXPORT_CONTACT,)) + frame]
        pubkey = bytes(data[:32])
        if self.runtime.contact_find(pubkey) is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        blob = self.runtime.messaging._advert_blobs.get(pubkey)
        if not blob:
            return [self._err(ERR_CODE_NOT_FOUND)]
        return [bytes((RESP_CODE_EXPORT_CONTACT,)) + bytes(blob)]

    def _cmd_18(self, data):  # IMPORT_CONTACT
        if not self.acl.allow_contacts_write:
            return self._deny()
        if len(data) < 98:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        try:
            raw = bytes(data)
            parsed = parse_packet(raw)
            if parsed["payload_type"] != 0x04:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            # MeshCore importContact() feeds the raw advert through its
            # normal flood-advert receive path (loopback).
            if parsed["route"] != 1:
                header = (1 & 0x03) | ((0x04 & 0x0F) << 2) | ((parsed["payload_version"] & 0x03) << 6)
                enc = encode_path_len(parsed["path_hash_size"], parsed["path_hash_count"])
                raw = (
                    bytes((header, enc))
                    + bytes(parsed["path"])
                    + bytes(parsed["payload"])
                )
            self.runtime.messaging._handle_advert(Packet(raw))
            self._persist()
        except Exception:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        return [self._ok()]

    def _cmd_19(self, data):  # REBOOT
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 6 or bytes(data[:6]) != b"reboot":
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        self._persist()
        try:
            self.runtime.reboot()
        except Exception:
            pass
        return []

    def _cmd_20(self, data):  # GET_BATT_AND_STORAGE
        try:
            self.runtime.refresh_battery()
        except Exception:
            pass
        try:
            self.runtime.refresh_storage()
        except Exception:
            pass
        frame = bytes((RESP_CODE_BATT_AND_STORAGE,)) + struct.pack(
            "<HII",
            int(self.runtime.battery_mv) & 0xFFFF,
            int(self.runtime.storage_used_kb) & 0xFFFFFFFF,
            int(self.runtime.storage_total_kb) & 0xFFFFFFFF,
        )
        return [frame]

    def _cmd_21(self, data):  # SET_TUNING_PARAMS
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 8:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        rx_ms, af_ms = struct.unpack_from("<II", data, 0)
        self.runtime.tuning_rx_ms = rx_ms
        self.runtime.rx_delay_base = rx_ms / 1000.0
        try:
            result = _radio.update_config(
                {"tx_duty_cycle": 100.0 / (af_ms / 1000.0 + 1.0)}
            )
        except (TypeError, ValueError, OSError):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.apply_radio_settings(result["radio"])
        self._persist()
        return [self._ok()]

    def _cmd_22(self, data):  # DEVICE_QUERY
        if len(data) < 1:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        self.app_target_ver = data[0]
        return [self._device_info_frame()]

    def _cmd_23(self, data):  # EXPORT_PRIVATE_KEY
        if not self.acl.allow_secrets:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        key = self.runtime.export_private_key()
        if not key or len(key) != 64:
            return [bytes((RESP_CODE_DISABLED,))]
        return [bytes((RESP_CODE_PRIVATE_KEY,)) + bytes(key)]

    def _cmd_24(self, data):  # IMPORT_PRIVATE_KEY
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 64:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        key = bytes(data[:64])
        if not self.runtime.import_private_key(key):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self._persist()
        return [self._ok()]

    def _cmd_25(self, data):  # SEND_RAW_DATA
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 5:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        path_len_enc = data[0]
        decoded = decode_path_len(path_len_enc)
        if decoded is None:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        hash_size, count = decoded
        nbytes = hash_size * count
        if nbytes > 64:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        if 1 + nbytes + 4 > len(data):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        path = bytes(data[1 : 1 + nbytes])
        payload = bytes(data[1 + nbytes :])
        rc = self.runtime.send(
            payload,
            route=2,
            payload_type=0x0F,
            path=path,
            path_hash_size=hash_size,
        )
        return [self._ok() if rc == 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_26(self, data):  # SEND_LOGIN
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 32:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[:32])
        if self.runtime.backend.is_small_order(pubkey):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        contact = self.runtime.contact_find(pubkey)
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        password = _decode_str(data[32:]).rstrip("\x00")
        sync_since = int(getattr(contact, "sync_since", 0) or 0)
        result = self.runtime.messaging.send_login(
            contact,
            password.encode("utf-8", "replace"),
            sync_since=sync_since,
        )
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        tag = struct.unpack("<I", pubkey[:4])[0]
        return [self._sent_frame(tag, result.is_flood, result.timeout_ms)]

    def _cmd_27(self, data):  # SEND_STATUS_REQ
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 32:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        contact = self.runtime.contact_find(bytes(data[:32]))
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        req = bytes((1, 0, 0, 0, 0)) + _rand4()
        result = self.runtime.messaging.send_request(contact, req, kind="status")
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(result.tag, result.is_flood, result.timeout_ms)]

    def _cmd_28(self, data):  # HAS_CONNECTION
        if len(data) < 32:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[:32])
        until = self._connections.get(pubkey, 0)
        if until and self.runtime.now_ms <= until:
            return [self._ok()]
        self._connections.pop(pubkey, None)
        return [self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_29(self, data):  # LOGOUT
        if len(data) < 32:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        self._connections.pop(bytes(data[:32]), None)
        return [self._ok()]

    def _cmd_30(self, data):  # GET_CONTACT_BY_KEY
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        c = self.runtime.contact_find(bytes(data[:32]))
        return [self._contact_frame(c)] if c is not None else [self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_31(self, data):  # GET_CHANNEL
        def _secret_for(name, secret):
            if not self.acl.allow_secrets:
                return b""
            return secret

        if len(data) == 0:
            frames = []
            for idx in range(MAX_CHANNELS):
                name, secret = self._channel_info(idx)
                frames.append(self._channel_frame(idx, name, _secret_for(name, secret)))
            return frames
        idx = data[0]
        if idx >= MAX_CHANNELS:
            return [self._err(ERR_CODE_NOT_FOUND)]
        name, secret = self._channel_info(idx)
        return [self._channel_frame(idx, name, _secret_for(name, secret))]

    def _cmd_32(self, data):  # SET_CHANNEL
        if not self.acl.allow_channels_write:
            return self._deny()
        if len(data) >= 65:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        if len(data) < 49:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        idx = data[0]
        name = _decode_str(data[1:33])
        secret = bytes(data[33:49])
        if idx >= MAX_CHANNELS:
            return [self._err(ERR_CODE_NOT_FOUND)]
        ok = self.runtime.set_channel_at(idx, name, secret)
        if ok:
            self._persist()
        return [self._ok() if ok else self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_33(self, data):  # SIGN_START
        self._sign_buf = bytearray()
        return [
            bytes((RESP_CODE_SIGN_START, 0))
            + struct.pack("<I", MAX_SIGN_DATA_LEN)
        ]

    def _cmd_34(self, data):  # SIGN_DATA
        if self._sign_buf is None:
            return [self._err(ERR_CODE_BAD_STATE)]
        if len(data) < 1:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        if len(self._sign_buf) + len(data) > MAX_SIGN_DATA_LEN:
            return [self._err(ERR_CODE_TABLE_FULL)]
        self._sign_buf.extend(data)
        return [self._ok()]

    def _cmd_35(self, data):  # SIGN_FINISH
        if self._sign_buf is None:
            return [self._err(ERR_CODE_BAD_STATE)]
        buf = bytes(self._sign_buf)
        self._sign_buf = None
        sig = self.runtime.backend.sign(buf)
        if sig is None:
            return [self._err(ERR_CODE_BAD_STATE)]
        return [bytes((RESP_CODE_SIGNATURE,)) + bytes(sig)]

    def _cmd_36(self, data):  # SEND_TRACE_PATH
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 10:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        if len(data) - 9 >= 179:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        tag, auth_code = struct.unpack_from("<II", data, 0)
        flags = data[8]
        path_bytes = bytes(data[9:])
        path_sz = flags & 0x03
        hash_size = 1 << path_sz
        if len(path_bytes) % hash_size != 0 or (len(path_bytes) >> path_sz) > 64:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        payload = struct.pack("<IIB", tag, auth_code, flags) + path_bytes
        rc = self.runtime.send(payload, route=2, payload_type=0x09)
        if rc != 0:
            return [self._err(ERR_CODE_TABLE_FULL)]
        timeout_ms = 5000 + len(path_bytes) * 200
        return [self._sent_frame(tag, False, timeout_ms)]

    def _cmd_37(self, data):  # SET_DEVICE_PIN
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 4:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pin = struct.unpack_from("<I", data, 0)[0]
        if pin != 0 and not (100000 <= pin <= 999999):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        node = getattr(self.runtime, "_node", None)
        if node is not None and hasattr(node, "ble_pin"):
            try:
                node.ble_pin(pin)
            except ValueError:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
        else:
            self.runtime.ble_pin = pin
        self._persist()
        return [self._ok()]

    def _cmd_38(self, data):  # SET_OTHER_PARAMS
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        rt = self.runtime
        rt.manual_add_contacts = data[0] & 0xFF
        if len(data) >= 2:
            rt.telemetry_modes = data[1] & 0x3F
        if len(data) >= 3:
            rt.advert_loc_policy = data[2] & 0xFF
        if len(data) >= 4:
            rt.multi_acks = 1 if data[3] else 0
        self._persist()
        return [self._ok()]

    def _telemetry_response_frame(self, peer, payload):
        return (
            bytes((PUSH_CODE_TELEMETRY_RESPONSE, 0))
            + _pad(peer, 6)
            + bytes(payload)
        )

    def _cmd_39(self, data):  # SEND_TELEMETRY_REQ
        if not self.acl.allow_send:
            return self._deny()
        if len(data) == 3:
            # 'self' telemetry request
            lpp = self.runtime.telemetry.build_self_payload()
            return [self._telemetry_response_frame(self.runtime.pubkey, lpp)]
        if len(data) < 35:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[3:35])
        contact = self.runtime.contact_find(pubkey)
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        req = bytes((3, 0, 0, 0, 0)) + _rand4()
        result = self.runtime.messaging.send_request(contact, req, kind="telemetry")
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(result.tag, result.is_flood, result.timeout_ms)]

    def _cmd_40(self, data):  # GET_CUSTOM_VARS
        # Built-in phone-GPS variables (upstream exposes these when a GPS
        # source is present; here they gate app-supplied location updates).
        # WiFi variables are deliberately not exposed: WiFi is device-wide
        # and managed in device configuration, not per companion.
        values = {}
        for key in self.runtime.kv_list():
            if key.startswith("custom."):
                name = key[7:]
                if name.startswith("wifi."):
                    continue
                val = self.runtime.kv_get(key)
                if val is not None:
                    values[name] = val.decode("utf-8", "replace")
        parts = []
        for name in ("gps", "gps_interval"):
            parts.append("%s:%s" % (name, values.get(name, "0")))
            if name in values:
                del values[name]
        for name, val in values.items():
            parts.append("%s:%s" % (name, val))
        out = bytearray()
        for part in parts:
            if len(out) >= 140:
                break
            entry = part.encode("utf-8", "replace")
            sep = b"," if out else b""
            if 1 + len(out) + len(sep) + len(entry) > MAX_PAYLOAD_SIZE:
                break
            out.extend(sep)
            out.extend(entry)
        return [bytes((RESP_CODE_CUSTOM_VARS,)) + bytes(out)]

    def _cmd_41(self, data):  # SET_CUSTOM_VAR
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 3:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        text = _decode_str(data)
        sep = text.find(":")
        if sep < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        name, value = text[:sep], text[sep + 1 :]
        if name.startswith("wifi."):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        if name == "gps" and value not in ("0", "1"):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        if name == "gps_interval":
            try:
                secs = int(value)
            except ValueError:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            if secs < 0 or secs > 86400:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            value = str(secs)
        if not self.runtime.kv_set("custom." + name, value.encode()):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self._persist()
        return [self._ok()]

    def _cmd_42(self, data):  # GET_ADVERT_PATH
        if len(data) < 33:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        prefix = bytes(data[1:33])
        table = getattr(self.runtime, "advert_paths", None) or {}
        entry = table.get(prefix[:7])
        if entry is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        plen = int(entry.get("path_len", 0)) & 0xFF
        path = bytes(entry.get("path", b""))
        recv_ts = int(entry.get("recv_timestamp", 0)) & 0xFFFFFFFF
        frame = bytes((RESP_CODE_ADVERT_PATH,)) + struct.pack("<I", recv_ts) + bytes((plen,)) + path
        return [frame]

    def _cmd_43(self, data):  # GET_TUNING_PARAMS
        frame = bytes((RESP_CODE_TUNING_PARAMS,)) + struct.pack(
            "<II",
            int(float(getattr(self.runtime, "rx_delay_base", 0.0)) * 1000) & 0xFFFFFFFF,
            int(float(getattr(self.runtime, "airtime_factor", 0.0)) * 1000) & 0xFFFFFFFF,
        )
        return [frame]

    def _cmd_50(self, data):  # SEND_BINARY_REQ
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 33:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[:32])
        req_data = bytes(data[32:])
        contact = self.runtime.contact_find(pubkey)
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        result = self.runtime.messaging.send_request(contact, req_data)
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(result.tag, result.is_flood, result.timeout_ms)]

    def _cmd_51(self, data):  # FACTORY_RESET
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 5 or bytes(data[:5]) != b"reset":
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        try:
            path = getattr(self.runtime, "config_path", None)
            if path:
                for filename in (
                    CONFIG_FILENAME,
                    ACL_FILENAME,
                    ADVERTS_FILENAME,
                    BLE_SECRETS_FILENAME,
                ):
                    target = config_file_path(path, filename)
                    for suffix in ("", ".bak", ".tmp"):
                        try:
                            os.remove(target + suffix)
                        except Exception:
                            pass
                target_dir = path.rstrip("/") if path != "/" else path
                try:
                    os.rmdir(target_dir)
                except Exception:
                    pass
            # Do not re-save the erased config from the reboot callback or the
            # autosave flush before the reset happens.
            node = getattr(self.runtime, "_node", None)
            if node is not None:
                try:
                    node.config().autosave(False)
                except Exception:
                    pass
                node._runtime_dirty = False
            self.runtime._save_node_config = None
            self.runtime._save_advert_blobs = None
            self.runtime.clear_dirty()
            self.runtime.after(1.0, self.runtime.reboot)
        except Exception:
            pass
        return [self._ok()]

    def _cmd_52(self, data):  # SEND_PATH_DISCOVERY_REQ
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 33 or data[0] != 0:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        contact = self.runtime.contact_find(bytes(data[1:33]))
        if contact is None:
            return [self._err(ERR_CODE_NOT_FOUND)]
        req = bytes((3, 0xFE, 0, 0, 0)) + _rand4()
        result = self.runtime.messaging.send_request(
            contact, req, force_flood=True, kind="path_discovery"
        )
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(result.tag, True, result.timeout_ms)]

    def _cmd_54(self, data):  # SET_FLOOD_SCOPE
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 1:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        subtype = data[0]
        if subtype == 0:
            if len(data) >= 17:
                key = bytes(data[1:17])
            else:
                key = b"\x00" * 16
            self.runtime.flood_scope_key = _pad(key, 16)
            self.runtime.send_unscoped = False
        elif subtype == 1:
            self.runtime.send_unscoped = True
        else:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        return [self._ok()]

    def _cmd_55(self, data):  # SEND_CONTROL_DATA
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 1 or (data[0] & 0x80) == 0:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        rc = self.runtime.send(bytes(data), route=2, payload_type=0x0B)
        return [self._ok() if rc == 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_56(self, data):  # GET_STATS
        if len(data) < 1:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        stats_type = data[0]
        st = self.runtime.stats()
        if stats_type == STATS_TYPE_CORE:
            uptime = int(_clock.uptime_seconds()) & 0xFFFFFFFF
            errors = min(len(self.runtime.errors()), 0xFFFF)
            queue_len = min(255, max(0, int(st.get("tx_queue_len", 0) or 0)))
            frame = struct.pack(
                "<BBHIHB",
                RESP_CODE_STATS,
                STATS_TYPE_CORE,
                int(self.runtime.battery_mv) & 0xFFFF,
                uptime,
                errors,
                queue_len,
            )
            return [frame]
        if stats_type == STATS_TYPE_RADIO:
            tx_air = (int(st.get("tx_airtime_ms", 0) or 0) // 1000) & 0xFFFFFFFF
            rx_air = (int(st.get("rx_airtime_ms", 0) or 0) // 1000) & 0xFFFFFFFF
            noise = int(_radio.status().get("noise_floor_dbm", 0) or 0)
            noise = max(-32768, min(32767, noise))
            frame = struct.pack(
                "<BBhbbII",
                RESP_CODE_STATS,
                STATS_TYPE_RADIO,
                noise,
                _clamp(int(self.last_rssi), -128, 127),
                _clamp(int(self.last_snr * 4), -128, 127),
                tx_air,
                rx_air,
            )
            return [frame]
        if stats_type == STATS_TYPE_PACKETS:
            rx_total = int(st.get("rx_total", 0) or 0) & 0xFFFFFFFF
            tx_total = int(st.get("tx_total", 0) or 0) & 0xFFFFFFFF
            tx_flood = int(st.get("tx_flood", 0) or 0) & 0xFFFFFFFF
            tx_direct = int(st.get("tx_direct", 0) or 0) & 0xFFFFFFFF
            rx_flood = int(st.get("rx_flood", 0) or 0) & 0xFFFFFFFF
            rx_direct = max(0, int(st.get("rx_valid", 0) or 0) - int(rx_flood)) & 0xFFFFFFFF
            rx_errors = int(st.get("rx_errors", 0) or 0) & 0xFFFFFFFF
            frame = struct.pack(
                "<BBIIIIIII",
                RESP_CODE_STATS,
                STATS_TYPE_PACKETS,
                rx_total,
                tx_total,
                tx_flood,
                tx_direct,
                rx_flood,
                rx_direct,
                rx_errors,
            )
            return [frame]
        return [self._err(ERR_CODE_ILLEGAL_ARG)]

    def _cmd_57(self, data):  # SEND_ANON_REQ
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 33:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        pubkey = bytes(data[:32])
        if self.runtime.backend.is_small_order(pubkey):
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        contact = self.runtime.contact_find(pubkey)
        result = self.runtime.messaging.send_anon_request(
            pubkey,
            bytes(data[32:]),
            kind="binary",
            zero_hop=(contact is None),
        )
        if result is None:
            return [self._err(ERR_CODE_TABLE_FULL)]
        return [self._sent_frame(result.tag, result.is_flood, result.timeout_ms)]

    def _cmd_58(self, data):  # SET_AUTOADD_CONFIG
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.autoadd_config = data[0] & 0xFF
        if len(data) >= 2:
            hops = data[1]
            if hops > 64:
                hops = 64
            self.runtime.autoadd_max_hops = hops
        self._persist()
        return [self._ok()]

    def _cmd_59(self, data):  # GET_AUTOADD_CONFIG
        return [
            bytes(
                (
                    RESP_CODE_AUTOADD_CONFIG,
                    int(getattr(self.runtime, "autoadd_config", 0)) & 0xFF,
                    int(getattr(self.runtime, "autoadd_max_hops", 0)) & 0xFF,
                )
            )
        ]

    def _cmd_60(self, data):  # GET_ALLOWED_REPEAT_FREQ
        frame = bytearray((RESP_CODE_ALLOWED_REPEAT_FREQ,))
        for lo, hi in REPEAT_FREQ_RANGES:
            frame.extend(struct.pack("<II", lo, hi))
        return [bytes(frame)]

    def _cmd_61(self, data):  # SET_PATH_HASH_MODE
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 2 or data[0] != 0:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        if data[1] >= 3:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.path_hash_mode = data[1]
        self._persist()
        return [self._ok()]

    def _cmd_62(self, data):  # SEND_CHANNEL_DATA
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 4:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        channel_idx = data[0]
        path_len_enc = data[1]
        info = self.runtime.channel_at(channel_idx)
        if info is None or not info[0]:
            return [self._err(ERR_CODE_NOT_FOUND)]
        offset = 2
        path = None
        hash_size = 1
        if path_len_enc != OUT_PATH_UNKNOWN:
            decoded = decode_path_len(path_len_enc)
            if decoded is None:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            hash_size, count = decoded
            nbytes = hash_size * count
            if nbytes > 64 or len(data) < offset + nbytes + 2:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
            path = bytes(data[offset : offset + nbytes])
            offset += nbytes
        if len(data) < offset + 2:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        data_type = struct.unpack_from("<H", data, offset)[0]
        payload = bytes(data[offset + 2 :])
        if data_type == 0:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        if len(payload) > MAX_GROUP_DATA_LENGTH:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        result = self.runtime.messaging.send_channel_data(
            channel_idx,
            data_type,
            payload,
            path=path,
            path_hash_size=hash_size,
        )
        return [self._ok() if result.success else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_63(self, data):  # SET_DEFAULT_FLOOD_SCOPE
        if not self.acl.allow_config:
            return self._deny()
        if len(data) < 47:
            self.runtime.default_scope_name = ""
            self.runtime.default_scope_key = b"\x00" * 16
            self._persist()
            return [self._ok()]
        name = _decode_str(data[:31])
        key = bytes(data[31:47])
        if not name or len(name) >= 31:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.default_scope_name = name
        self.runtime.default_scope_key = _pad(key, 16)
        self._persist()
        return [self._ok()]

    def _cmd_64(self, data):  # GET_DEFAULT_FLOOD_SCOPE
        name = getattr(self.runtime, "default_scope_name", "")
        if not name:
            return [bytes((RESP_CODE_DEFAULT_FLOOD_SCOPE,))]
        frame = (
            bytes((RESP_CODE_DEFAULT_FLOOD_SCOPE,))
            + _pad(name.encode("utf-8", "replace"), 31)
            + _pad(getattr(self.runtime, "default_scope_key", b""), 16)
        )
        return [frame]

    def _cmd_65(self, data):  # SEND_RAW_PACKET
        if not self.acl.allow_send:
            return self._deny()
        if len(data) < 3:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        priority = data[0]
        raw = bytes(data[1:])
        try:
            parse_packet(raw)
        except Exception:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        rc = self.runtime.send_raw(raw, priority=priority)
        return [self._ok() if rc == 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_66(self, data):  # RUN_CLI_COMMAND
        if len(data) < 2:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        line = _decode_str(data)
        # Clients may prefix a two-character correlation tag and "|";
        # the reply preserves it (upstream companion CLI behavior).
        prefix, core = "", line
        if len(line) > 3 and line[2] == "|":
            prefix, core = line[:3], line[3:]
        if not self.acl.allow_cli:
            # Private key access on a direct client mirrors the binary
            # CMD_EXPORT/IMPORT_PRIVATE_KEY gating (allow_secrets for get,
            # allow_config for set) without opening the full CLI.
            is_prv_get = core == "get prv.key"
            is_prv_set = core.startswith("set prv.key ")
            if is_prv_set and not self.acl.allow_config:
                return self._deny()
            if not self.acl.allow_secrets or not (is_prv_get or is_prv_set):
                return self._deny()
            out = self.runtime.run_command(
                core, admin=self.admin, role=self.role, allow_secrets=True
            )
        else:
            out = self.runtime.run_command(
                core, admin=self.admin, role=self.role, allow_secrets=self.acl.allow_secrets
            )
        if isinstance(out, str):
            out = out.encode("utf-8", "replace")
        return [bytes((RESP_CODE_CLI_REPLY,)) + (prefix.encode("utf-8") + bytes(out))[:168]]

    # -- session loop -----------------------------------------------------

    async def run(self):
        if not self.runtime.acquire_companion(self):
            # One companion connection total across all transports/listeners.
            self.rejected = True
            try:
                self.transport.close()
            except Exception:
                pass
            return
        self.runtime.add_event_listener(self._on_runtime_event)
        self.runtime.add_message_listener(self._on_message_event)
        if self.holds_network:
            try:
                from . import net

                net.session_begin()
            except Exception:
                pass
        if asyncio is not None:
            self._write_event = asyncio.Event()
        self._writer_task = _spawn(self._writer_loop())
        try:
            while True:
                prefix = await self._read_exact(1)
                if prefix is None:
                    break
                try:
                    from . import net

                    net.touch_activity()
                except Exception:
                    pass
                if prefix[0] != FRAME_INBOUND_PREFIX:
                    continue  # discard junk until frame start
                len_bytes = await self._read_exact(2)
                if len_bytes is None:
                    break
                length = struct.unpack("<H", len_bytes)[0]
                if length > MAX_FRAME_SIZE:
                    break
                payload = await self._read_exact(length)
                if payload is None:
                    break
                for frame in self.handle_payload(payload):
                    self._enqueue(frame)
        finally:
            self.runtime.remove_event_listener(self._on_runtime_event)
            self.runtime.remove_message_listener(self._on_message_event)
            self._closing = True
            if self._write_event is not None:
                self._write_event.set()
            if self._writer_task is not None:
                try:
                    await self._writer_task
                except Exception:
                    pass
            try:
                self.transport.close()
            except Exception:
                pass
            if self.holds_network:
                try:
                    from . import net

                    net.session_end()
                except Exception:
                    pass
            self.runtime.release_companion(self)


async def _evict_active_companion(runtime):
    """Close the active companion session and wait for its slot to clear."""
    if not runtime.has_companion():
        return True
    active = runtime.active_companion()
    if active is not None:
        try:
            active.transport.close()
        except Exception:
            pass
    for _ in range(200):
        if not runtime.has_companion():
            return True
        await _sleep_ms(10)
    return not runtime.has_companion()


def list_local_companions():
    """Return live local companions that expose TCP and/or BLE."""
    from . import _device
    from .node import Companion

    entries = []
    for node in _device.get_device().nodes:
        if not isinstance(node, Companion):
            continue
        if node.port is None and not node.ble:
            continue
        runtime = node.runtime
        entries.append(
            {
                "pubkey": _hex_bytes(runtime.pubkey),
                "name": str(runtime.name),
                "port": node.port,
                "ble": bool(node.ble),
                "ble_name": node.ble_name() if node.ble else "",
                "role": node.role,
                "admin": bool(node.admin),
                "read_only": bool(node.read_only),
                "allow_secrets": bool(node.allow_secrets),
                "allow_cli": bool(node.admin and not node.read_only),
            }
        )
    return entries


class LocalCompanionClient:
    """In-process companion client attached through the normal session slot."""

    def __init__(self, transport, session, task, meta):
        self._transport = transport
        self._session = session
        self._task = task
        self.meta = meta
        self._closed = False

    async def read_frame(self):
        """Return the next outbound companion payload, or None on close."""
        transport = self._transport
        while not self._closed:
            prefix = await transport.read_exact(1)
            if prefix is None:
                self._closed = True
                return None
            if prefix[0] != FRAME_OUTBOUND_PREFIX:
                continue
            raw_len = await transport.read_exact(2)
            if raw_len is None:
                self._closed = True
                return None
            length = struct.unpack("<H", raw_len)[0]
            if length > MAX_FRAME_SIZE:
                self._closed = True
                return None
            payload = await transport.read_exact(length)
            if payload is None:
                self._closed = True
                return None
            return payload
        return None

    def send(self, payload):
        """Queue one inbound companion payload."""
        if self._closed:
            raise RuntimeError("local companion connection is closed")
        payload = bytes(payload)
        if not payload or len(payload) > MAX_PAYLOAD_SIZE:
            raise ValueError("companion payload must be 1..%d bytes" % MAX_PAYLOAD_SIZE)
        frame = (
            bytes((FRAME_INBOUND_PREFIX,))
            + struct.pack("<H", len(payload))
            + payload
        )
        self._transport.write_nowait(frame)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._transport.close()


async def open_local_companion(pubkey):
    """Open an in-process client to a local companion by public key."""
    from . import _device
    from .node import Companion

    wanted = str(pubkey).lower()
    target = None
    for node in _device.get_device().nodes:
        if not isinstance(node, Companion):
            continue
        if node.port is None and not node.ble:
            continue
        if _hex_bytes(node.runtime.pubkey) == wanted:
            target = node
            break
    if target is None:
        raise ValueError("local companion not found")

    runtime = target.runtime
    if not await _evict_active_companion(runtime):
        raise RuntimeError("companion is busy")

    server_transport, client_transport = MemoryByteTransport.pair()
    acl = SessionACL(
        admin=target.admin,
        read_only=target.read_only,
        allow_secrets=target.allow_secrets,
    )
    session = MeshCoreCompanionSession(
        runtime,
        server_transport,
        acl=acl,
        role=target.role,
        idle_timeout=target.idle_timeout_s or None,
        # The browser bridge has its own keepalives and cannot correlate an
        # unsolicited CURR_TIME frame with the command currently in flight.
        heartbeat_interval_s=0,
        holds_network=False,
    )
    task = _spawn(session.run())
    for _ in range(200):
        if session.rejected:
            break
        if runtime.active_companion() is session:
            break
        await _sleep_ms(1)
    if session.rejected or runtime.active_companion() is not session:
        client_transport.close()
        raise RuntimeError("companion is busy")
    meta = {
        "pubkey": wanted,
        "name": str(runtime.name),
        "port": target.port,
        "ble": bool(target.ble),
        "ble_name": target.ble_name() if target.ble else "",
        "role": target.role,
        "admin": bool(target.admin),
        "read_only": bool(target.read_only),
        "allow_secrets": bool(target.allow_secrets),
        "allow_cli": bool(target.admin and not target.read_only),
    }
    return LocalCompanionClient(client_transport, session, task, meta)


class CompanionTcpServer:
    """Wrapper around an asyncio server with session accounting.

    At most one companion session runs per runtime (see
    ``Runtime.acquire_companion``). A new connection evicts the active
    session whatever transport holds the slot (OpenHop-style newest
    client wins), so a reconnecting client can reclaim the slot from a
    stale session; a connection that still cannot claim the slot is
    closed and counted in ``rejected``.
    """

    def __init__(self, server):
        self._server = server
        self.sessions = []
        self.rejected = 0
        self._closed = False

    @property
    def sockets(self):
        return self._server.sockets

    def active_count(self):
        return len(self.sessions)

    def close(self):
        self._closed = True
        # Drop the active client too, like OpenHop's stop(): closing the
        # listening socket alone leaves the session (and slot) occupied.
        for session in list(self.sessions):
            try:
                session.transport.close()
            except Exception:
                pass
        return self._server.close()

    async def wait_closed(self):
        return await self._server.wait_closed()

    def __getattr__(self, name):
        return getattr(self._server, name)


def _configure_tcp_socket(writer):
    """Set low-latency and keepalive options where the port supports them.

    Matches OpenHop's CompanionFrameServer: TCP_NODELAY keeps small
    response frames from being delayed by Nagle coalescing, and
    SO_KEEPALIVE lets the stack notice dead peers. Every step is guarded
    because socket constants and setsockopt support vary by port.
    """
    if socket is None:
        return
    sock = getattr(writer, "s", None)
    if sock is None:
        try:
            sock = writer.get_extra_info("socket")
        except Exception:
            return
    if sock is None:
        return
    if hasattr(socket, "IPPROTO_TCP") and hasattr(socket, "TCP_NODELAY"):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
    if hasattr(socket, "SOL_SOCKET") and hasattr(socket, "SO_KEEPALIVE"):
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        except Exception:
            pass


async def start_meshcore_tcp_server(
    runtime,
    host="0.0.0.0",
    port=5000,
    admin=False,
    on_session=None,
    idle_timeout=None,
    acl=None,
    ssl=None,
    role=None,
    heartbeat_interval_s=15,
):
    """Start a MeshCore companion frame-protocol TCP endpoint.

    Only one companion connection exists at a time per runtime, across all
    listeners and the BLE service. A new connection evicts the active
    session whatever transport holds the slot (OpenHop-style newest
    client wins), so a reconnecting client can reclaim the slot from a
    stale session; a connection that still cannot claim the slot is
    closed immediately and counted in ``server.rejected``.
    Multiple listeners on different ports may still be started (e.g. one
    per ACL), but they take turns owning the connection. ``acl`` sets the
    default SessionACL (derived from ``admin`` if omitted); ``ssl`` is an
    optional TLS server context passed to ``asyncio.start_server``;
    ``heartbeat_interval_s`` (default 15, OpenHop) sends an unsolicited
    CURR_TIME frame after that many idle seconds (0/None disables).
    """
    wrapper = None

    async def _client(reader, writer):
        if not await _evict_active_companion(runtime):
            wrapper.rejected += 1
            try:
                writer.close()
            except Exception:
                pass
            return
        _configure_tcp_socket(writer)
        transport = StreamByteTransport(reader, writer)
        session = MeshCoreCompanionSession(
            runtime,
            transport,
            admin=admin,
            acl=acl,
            idle_timeout=idle_timeout,
            role=role,
            heartbeat_interval_s=heartbeat_interval_s,
            holds_network=True,
        )
        wrapper.sessions.append(session)
        if on_session is not None:
            try:
                on_session(session)
            except Exception:
                pass
        try:
            await session.run()
        except Exception:
            try:
                transport.close()
            except Exception:
                pass
        finally:
            try:
                wrapper.sessions.remove(session)
            except ValueError:
                pass

    kwargs = {}
    if ssl is not None:
        kwargs["ssl"] = ssl
    try:
        server = await asyncio.start_server(_client, host, port, **kwargs)
    except TypeError:
        if ssl is not None:
            raise RuntimeError("TLS is not supported by this asyncio implementation")
        server = await asyncio.start_server(_client, host, port)
    wrapper = CompanionTcpServer(server)
    return wrapper
