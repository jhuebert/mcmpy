"""MeshCore companion binary protocol over TCP/streams.

Implements the same wire framing and command/response codes as MeshCore
companion firmware and OpenHop's CompanionFrameServer:

    inbound  (app -> radio): 0x3C + u16 LE length + payload
    outbound (radio -> app): 0x3E + u16 LE length + payload

Supported commands: APP_START, DEVICE_QUERY, GET_DEVICE_TIME/SET_DEVICE_TIME,
GET_CONTACTS, GET_CONTACT_BY_KEY, ADD_UPDATE_CONTACT, REMOVE_CONTACT,
GET_CHANNEL/SET_CHANNEL, SET_ADVERT_NAME, SET_ADVERT_LATLON,
SET_RADIO_PARAMS, SET_RADIO_TX_POWER, GET_STATS, GET_BATT_AND_STORAGE,
SYNC_NEXT_MESSAGE (empty until message queue exists), HAS_CONNECTION, LOGOUT,
GET/SET_CUSTOM_VAR, SEND_RAW_PACKET (meshcore_py extension) and
RUN_CLI_COMMAND (meshcore_py extension, admin only).

Message crypto/encryption (direct text, group text, signed adverts) is not
implemented yet, so those commands return RESP_CODE_ERR / UNSUPPORTED_CMD.
"""

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

import struct
import time

try:
    import binascii

    def _unhex(text):
        return binascii.unhexlify(text)

except ImportError:  # pragma: no cover
    def _unhex(text):
        return bytes.fromhex(text)


from ._constants import VERSION

FRAME_INBOUND_PREFIX = 0x3C
FRAME_OUTBOUND_PREFIX = 0x3E
MAX_FRAME_SIZE = 172
MAX_PAYLOAD_SIZE = 169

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
CMD_GET_BATT_AND_STORAGE = 20
CMD_DEVICE_QUERY = 22
CMD_SEND_RAW_DATA = 25
CMD_HAS_CONNECTION = 28
CMD_LOGOUT = 29
CMD_GET_CONTACT_BY_KEY = 30
CMD_GET_CHANNEL = 31
CMD_SET_CHANNEL = 32
CMD_GET_CUSTOM_VARS = 40
CMD_SET_CUSTOM_VAR = 41
CMD_SEND_BINARY_REQ = 50
CMD_GET_STATS = 56
CMD_SEND_CHANNEL_DATA = 62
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
RESP_CODE_BATT_AND_STORAGE = 12
RESP_CODE_DEVICE_INFO = 13
RESP_CODE_CHANNEL_INFO = 18
RESP_CODE_CUSTOM_VARS = 21
RESP_CODE_STATS = 24
RESP_CODE_CLI_REPLY = 29

# Push codes
PUSH_CODE_ADVERT = 0x80

# Error codes
ERR_CODE_UNSUPPORTED_CMD = 1
ERR_CODE_NOT_FOUND = 2
ERR_CODE_TABLE_FULL = 3
ERR_CODE_BAD_STATE = 4
ERR_CODE_ILLEGAL_ARG = 6

FIRMWARE_VER_CODE = 11
ADV_TYPE_CHAT = 1
MAX_CONTACTS = 32
MAX_CHANNELS = 8
MAX_TX_POWER = 22
STATS_TYPE_CORE = 0
STATS_TYPE_RADIO = 1
STATS_TYPE_PACKETS = 2


def _pad(data, n):
    data = bytes(data)
    if len(data) >= n:
        return data[:n]
    return data + b"\x00" * (n - len(data))


def _decode_str(raw):
    return raw.split(b"\x00")[0].decode("utf-8", "replace")


def _clamp(v, lo, hi):
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _signed_byte(b):
    return b - 256 if b >= 128 else b


async def _sleep_ms(ms):
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


def _create_task(coro):
    try:
        return asyncio.create_task(coro)
    except AttributeError:  # pragma: no cover
        return asyncio.ensure_future(coro)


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


class MemoryByteTransport:
    def __init__(self, q_in, q_out):
        self._q_in = q_in
        self._q_out = q_out
        self._buf = bytearray()

    @staticmethod
    def pair():
        q1 = asyncio.Queue()
        q2 = asyncio.Queue()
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

    def close(self):
        try:
            self._q_out.put_nowait(None)
        except Exception:
            pass


class MeshCoreCompanionSession:
    def __init__(self, runtime, transport, admin=False, max_queue=64):
        self.runtime = runtime
        self.transport = transport
        self.admin = admin
        self.max_queue = max_queue
        self._outbox = []
        self._closing = False
        self._writer_task = None
        self._time_offset = 0
        self.last_snr = 0.0
        self.last_rssi = 0
        self.dropped_frames = 0

    # -- output -----------------------------------------------------------

    def _enqueue(self, payload, drop_oldest=False):
        if drop_oldest and len(self._outbox) >= self.max_queue:
            self._outbox.pop(0)
            self.dropped_frames += 1
        self._outbox.append(payload)

    async def _writer_loop(self):
        while not self._closing:
            if self._outbox:
                payload = self._outbox.pop(0)
                if len(payload) > 255:
                    payload = payload[:255]
                frame = struct.pack("<BH", FRAME_OUTBOUND_PREFIX, len(payload)) + payload
                try:
                    await self.transport.write(frame)
                except Exception:
                    self._closing = True
                    break
            else:
                await _sleep_ms(2)

    def _on_runtime_event(self, kind, pkt):
        if kind == "rx":
            self.last_snr = pkt.snr
            self.last_rssi = pkt.rssi
            # Short advert push: 0x80 + 32-byte pubkey.
            if pkt.payload_type == 0x04 and len(pkt.payload) >= 32:
                self._enqueue(bytes((PUSH_CODE_ADVERT,)) + bytes(pkt.payload[:32]), drop_oldest=True)

    # -- framing helpers --------------------------------------------------

    @staticmethod
    def _ok():
        return bytes((RESP_CODE_OK,))

    @staticmethod
    def _err(code=ERR_CODE_ILLEGAL_ARG):
        return bytes((RESP_CODE_ERR, code & 0xFF))

    def _self_info_frame(self):
        rt = self.runtime
        name = rt.name.encode("utf-8", "replace")[:32]
        frame = bytearray(
            (
                RESP_CODE_SELF_INFO,
                ADV_TYPE_CHAT,
                int(rt.tx_power) & 0xFF,
                MAX_TX_POWER,
            )
        )
        frame.extend(bytes(rt.pubkey[:32]))
        frame.extend(struct.pack("<ii", int(rt.latitude), int(rt.longitude)))
        frame.extend(bytes((0, 0, 0, 0)))  # multi_acks, loc policy, telemetry, manual_add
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
        frame.extend(struct.pack("<I", 0))  # ble pin
        frame.extend(_pad(b"2026-12-18", 12))
        frame.extend(_pad(b"mcmpy", 40))
        frame.extend(_pad(VERSION.encode("utf-8", "replace"), 20))
        frame.extend(bytes((0, 0)))  # client_repeat, path_hash_mode
        return bytes(frame)

    def _contact_frame(self, c):
        name = c.name.encode("utf-8", "replace")[:32]
        frame = bytearray((RESP_CODE_CONTACT,))
        frame.extend(_pad(c.pubkey, 32))
        frame.append(int(c.type) & 0xFF)
        frame.append(int(c.flags) & 0xFF)
        frame.append(0xFF)  # out_path_len unknown
        frame.extend(b"\x00" * 64)
        frame.extend(_pad(name, 32))
        last = int(c.last_seen) & 0xFFFFFFFF
        frame.extend(struct.pack("<IiiI", last, 0, 0, last))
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
        return name, psk[:16]

    def _base_time(self):
        try:
            return int(time.time())
        except Exception:
            return int(self.runtime.now_ms // 1000)

    def _device_time(self):
        return (self._base_time() + self._time_offset) & 0xFFFFFFFF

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
        return [self._self_info_frame()]

    def _cmd_4(self, data):  # GET_CONTACTS
        since = struct.unpack("<I", data[:4])[0] if len(data) >= 4 else 0
        contacts = []
        for c in self.runtime.contacts():
            if since and c.last_seen <= since:
                continue
            contacts.append(c)
        frames = [bytes((RESP_CODE_CONTACTS_START,)) + struct.pack("<I", len(contacts))]
        most_recent = 0
        for c in contacts:
            frames.append(self._contact_frame(c))
            if c.last_seen > most_recent:
                most_recent = c.last_seen
        frames.append(bytes((RESP_CODE_END_OF_CONTACTS,)) + struct.pack("<I", most_recent & 0xFFFFFFFF))
        return frames

    def _cmd_5(self, data):  # GET_DEVICE_TIME
        return [bytes((RESP_CODE_CURR_TIME,)) + struct.pack("<I", self._device_time())]

    def _cmd_6(self, data):  # SET_DEVICE_TIME
        if len(data) < 4:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        secs = struct.unpack("<I", data[:4])[0]
        self._time_offset = (secs - self._base_time()) & 0xFFFFFFFF
        if self._time_offset >= 0x80000000:
            self._time_offset -= 0x100000000
        return [self._ok()]

    def _cmd_8(self, data):  # SET_ADVERT_NAME
        self.runtime.set_name(_decode_str(data))
        return [self._ok()]

    def _cmd_9(self, data):  # ADD_UPDATE_CONTACT
        if len(data) < 36:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        pubkey = bytes(data[0:32])
        adv_type = data[32]
        flags = data[33]
        name_start = 35 + 64
        name = _decode_str(data[name_start : name_start + 32]) if len(data) > name_start else ""
        last_advert = 0
        if len(data) >= name_start + 36:
            last_advert = struct.unpack_from("<I", data, name_start + 32)[0]
        rc = self.runtime.add_contact(pubkey, name, adv_type, flags, last_seen=last_advert)
        return [self._ok() if rc >= 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_10(self, data):  # SYNC_NEXT_MESSAGE
        return [bytes((RESP_CODE_NO_MORE_MESSAGES,))]

    def _cmd_11(self, data):  # SET_RADIO_PARAMS
        if len(data) < 10:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        freq_khz, bw, sf, cr = struct.unpack("<IIBB", data[:10])
        ok = self.runtime.set_radio_params(freq_khz, bw, sf, cr)
        return [self._ok() if ok else self._err(ERR_CODE_ILLEGAL_ARG)]

    def _cmd_12(self, data):  # SET_RADIO_TX_POWER
        if len(data) < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        power = _signed_byte(data[0])
        ok = self.runtime.set_tx_power(power)
        return [self._ok() if ok else self._err(ERR_CODE_ILLEGAL_ARG)]

    def _cmd_14(self, data):  # SET_ADVERT_LATLON
        if len(data) < 8:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        lat, lon = struct.unpack("<ii", data[:8])
        self.runtime.latitude = lat
        self.runtime.longitude = lon
        return [self._ok()]

    def _cmd_15(self, data):  # REMOVE_CONTACT
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        ok = self.runtime.remove_contact(bytes(data[:32]))
        return [self._ok() if ok else self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_20(self, data):  # GET_BATT_AND_STORAGE
        frame = bytes((RESP_CODE_BATT_AND_STORAGE,)) + struct.pack(
            "<HII",
            int(self.runtime.battery_mv) & 0xFFFF,
            int(self.runtime.storage_used_kb) & 0xFFFFFFFF,
            int(self.runtime.storage_total_kb) & 0xFFFFFFFF,
        )
        return [frame]

    def _cmd_22(self, data):  # DEVICE_QUERY
        return [self._device_info_frame()]

    def _cmd_28(self, data):  # HAS_CONNECTION
        return [self._ok()]

    def _cmd_29(self, data):  # LOGOUT
        return [self._ok()]

    def _cmd_30(self, data):  # GET_CONTACT_BY_KEY
        if len(data) < 32:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        c = self.runtime.contact_find(bytes(data[:32]))
        return [self._contact_frame(c)] if c is not None else [self._err(ERR_CODE_NOT_FOUND)]

    def _cmd_31(self, data):  # GET_CHANNEL
        if len(data) == 0:
            frames = []
            for idx in range(MAX_CHANNELS):
                name, secret = self._channel_info(idx)
                frames.append(self._channel_frame(idx, name, secret))
            return frames
        idx = data[0]
        if idx >= MAX_CHANNELS:
            return [self._err(ERR_CODE_NOT_FOUND)]
        name, secret = self._channel_info(idx)
        return [self._channel_frame(idx, name, secret)]

    def _cmd_32(self, data):  # SET_CHANNEL
        if len(data) < 34:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        idx = data[0]
        name = _decode_str(data[1:33]).strip()
        try:
            if len(data) >= 97:
                secret = _unhex(data[33:97].decode("ascii"))
            elif len(data) >= 65:
                secret = bytes(data[33:65])
            elif len(data) >= 49:
                secret = bytes(data[33:49])
            else:
                return [self._err(ERR_CODE_ILLEGAL_ARG)]
        except Exception:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        if idx >= MAX_CHANNELS:
            return [self._err(ERR_CODE_NOT_FOUND)]
        ok = self.runtime.set_channel_at(idx, name, secret)
        return [self._ok() if ok else [self._err(ERR_CODE_NOT_FOUND)][0]]

    def _cmd_40(self, data):  # GET_CUSTOM_VARS
        parts = []
        for key in self.runtime.kv_list():
            if key.startswith("custom."):
                val = self.runtime.kv_get(key)
                if val is not None:
                    parts.append("%s:%s" % (key[7:], val.decode("utf-8", "replace")))
        text = ",".join(parts)[:140]
        return [bytes((RESP_CODE_CUSTOM_VARS,)) + text.encode("utf-8", "replace")]

    def _cmd_41(self, data):  # SET_CUSTOM_VAR
        text = _decode_str(data)
        sep = text.find(":")
        if sep < 1:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        self.runtime.kv_set("custom." + text[:sep], text[sep + 1 :].encode())
        return [self._ok()]

    def _cmd_56(self, data):  # GET_STATS
        stats_type = data[0] if len(data) >= 1 else STATS_TYPE_PACKETS
        st = self.runtime.stats()
        if stats_type == STATS_TYPE_CORE:
            uptime = (self.runtime.now_ms // 1000) & 0xFFFFFFFF
            errors = min(len(self.runtime.errors()), 0xFFFF)
            frame = struct.pack(
                "<BBHIHB",
                RESP_CODE_STATS,
                STATS_TYPE_CORE,
                int(self.runtime.battery_mv) & 0xFFFF,
                uptime,
                errors,
                0,
            )
            return [frame]
        if stats_type == STATS_TYPE_RADIO:
            tx_air = (st["tx_airtime_ms"] // 1000) & 0xFFFFFFFF
            frame = struct.pack(
                "<BBhbbII",
                RESP_CODE_STATS,
                STATS_TYPE_RADIO,
                0,
                _clamp(int(self.last_rssi), -128, 127),
                _clamp(int(self.last_snr * 4), -128, 127),
                tx_air,
                0,
            )
            return [frame]
        if stats_type == STATS_TYPE_PACKETS:
            frame = struct.pack(
                "<BBIIIIIII",
                RESP_CODE_STATS,
                STATS_TYPE_PACKETS,
                st["rx_total"] & 0xFFFFFFFF,
                st["tx_total"] & 0xFFFFFFFF,
                0,
                0,
                0,
                0,
                0,
            )
            return [frame]
        return [self._err(ERR_CODE_ILLEGAL_ARG)]

    def _cmd_65(self, data):  # SEND_RAW_PACKET (meshcore_py extension)
        if len(data) < 2:
            return [self._err(ERR_CODE_ILLEGAL_ARG)]
        priority = data[0]
        raw = bytes(data[1:])
        rc = self.runtime.send_raw(raw, priority=priority)
        return [self._ok() if rc == 0 else self._err(ERR_CODE_TABLE_FULL)]

    def _cmd_66(self, data):  # RUN_CLI_COMMAND (meshcore_py extension)
        if not self.admin:
            return [self._err(ERR_CODE_UNSUPPORTED_CMD)]
        line = _decode_str(data)
        out = self.runtime.run_command(line, admin=self.admin)
        if isinstance(out, str):
            out = out.encode("utf-8", "replace")
        return [bytes((RESP_CODE_CLI_REPLY,)) + bytes(out)[:168]]

    # -- session loop -----------------------------------------------------

    async def run(self):
        self.runtime.add_event_listener(self._on_runtime_event)
        self._writer_task = _create_task(self._writer_loop())
        try:
            while True:
                prefix = await self.transport.read_exact(1)
                if prefix is None:
                    break
                if prefix[0] != FRAME_INBOUND_PREFIX:
                    continue  # discard junk until frame start
                len_bytes = await self.transport.read_exact(2)
                if len_bytes is None:
                    break
                length = struct.unpack("<H", len_bytes)[0]
                if length > MAX_FRAME_SIZE:
                    break
                payload = await self.transport.read_exact(length)
                if payload is None:
                    break
                for frame in self.handle_payload(payload):
                    self._enqueue(frame)
        finally:
            self.runtime.remove_event_listener(self._on_runtime_event)
            self._closing = True
            if self._writer_task is not None:
                try:
                    await self._writer_task
                except Exception:
                    pass
            try:
                self.transport.close()
            except Exception:
                pass


async def start_meshcore_tcp_server(runtime, host="0.0.0.0", port=5000, admin=False, on_session=None):
    """Start a MeshCore companion frame-protocol TCP endpoint."""

    async def _client(reader, writer):
        transport = StreamByteTransport(reader, writer)
        session = MeshCoreCompanionSession(runtime, transport, admin=admin)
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

    return await asyncio.start_server(_client, host, port)
