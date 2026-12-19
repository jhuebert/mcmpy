"""Mesh-native signed app bundle distribution (management node -> repeaters).

Uses RAW_CUSTOM packets with a small stop-and-wait chunk protocol:

    magic "MPKG" | ver | type | xfer_id | chunk_index | chunk_count |
    total_len | bundle_sha8 | nonce | payload

    START (1)  manager -> receiver (chunk_count, total_len, sha8)
    ACK   (3)  receiver -> manager (chunk_index = next expected chunk)
    CHUNK (2)  manager -> receiver (chunk payload, <= 128 bytes)
    DONE  (4)  receiver -> manager (status byte + JSON result)
    ABORT (5)  either direction (optional text payload)

The receiver reassembles into a bounded buffer, verifies the full bundle via
``mcmpy.bundle.install_bundle`` (Ed25519 signature + digests + path checks) and
reloads the app through the supervisor. Retries use a fresh nonce so the
kernel dedup ring does not drop retransmitted frames; receivers cache recent
completion results so a lost DONE frame can be retried.
"""

import hashlib
import struct

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

from ._constants import RAW_CUSTOM
from .bundle import install_bundle, parse_bundle
from .messaging import _now_ms, _sleep_ms

DIST_MAGIC = b"MPKG"
DIST_VERSION = 1
HEADER_FMT = "<4sBBHHHI8sH"
HEADER_SIZE = struct.calcsize(HEADER_FMT)
DEFAULT_CHUNK_SIZE = 128
MAX_BUNDLE_SIZE = 256 * 1024
MAX_CHUNKS = 2048
_XFER_SEQ = 0

TYPE_START = 1
TYPE_CHUNK = 2
TYPE_ACK = 3
TYPE_DONE = 4
TYPE_ABORT = 5

DONE_OK = 0
DONE_ERR = 1


def _sha8(data):
    return hashlib.sha256(bytes(data)).digest()[:8]


def pack_frame(msg_type, xfer_id, chunk_index, chunk_count, total_len, sha8, nonce, payload=b""):
    return (
        struct.pack(
            HEADER_FMT,
            DIST_MAGIC,
            DIST_VERSION,
            msg_type,
            xfer_id & 0xFFFF,
            chunk_index & 0xFFFF,
            chunk_count & 0xFFFF,
            total_len & 0xFFFFFFFF,
            (bytes(sha8) + b"\x00" * 8)[:8],
            nonce & 0xFFFF,
        )
        + bytes(payload or b"")
    )


def parse_frame(data):
    data = bytes(data)
    if len(data) < HEADER_SIZE:
        return None
    fields = struct.unpack_from(HEADER_FMT, data, 0)
    magic, ver, msg_type, xfer_id, chunk_index, chunk_count, total_len, sha8, nonce = fields
    if magic != DIST_MAGIC or ver != DIST_VERSION:
        return None
    return {
        "type": msg_type,
        "xfer_id": xfer_id,
        "chunk_index": chunk_index,
        "chunk_count": chunk_count,
        "total_len": total_len,
        "sha8": sha8,
        "nonce": nonce,
        "payload": data[HEADER_SIZE:],
    }


class BundleReceiver:
    """Receives distributed bundles, verifies/installs them, and replies."""

    def __init__(
        self,
        runtime,
        apps_dir="/apps",
        allowed_signers=None,
        supervisor=None,
        allow_unsigned=False,
        max_size=MAX_BUNDLE_SIZE,
        chunk_size=DEFAULT_CHUNK_SIZE,
        on_installed=None,
    ):
        self.runtime = runtime
        self.apps_dir = apps_dir
        self.allowed_signers = list(allowed_signers or [])
        self.supervisor = supervisor
        self.allow_unsigned = bool(allow_unsigned)
        self.max_size = max_size
        self.chunk_size = chunk_size
        self.on_installed = on_installed
        self.active = None
        self.completed = {}
        self.installed = 0
        self.rejected = 0
        self._handler = self._on_packet
        self._registered = False
        self.start()

    def start(self):
        if not self._registered:
            self.runtime.on("rx", self._handler, types=RAW_CUSTOM)
            self._registered = True
        return self

    def stop(self):
        if self._registered:
            self.runtime.remove_handler(self._handler, "rx")
            self._registered = False

    def _reply(self, pkt, frame):
        self.runtime.reply(pkt, frame, payload_type=RAW_CUSTOM)

    def _cached_done(self, xfer_id):
        entry = self.completed.get(xfer_id)
        if entry is None:
            return None
        if _now_ms() - entry[0] > 60000:
            self.completed.pop(xfer_id, None)
            return None
        return entry[1]

    def _remember_done(self, xfer_id, frame):
        self.completed[xfer_id] = (_now_ms(), frame)
        while len(self.completed) > 4:
            oldest = None
            for key in self.completed:
                oldest = key
                break
            if oldest is None:
                break
            self.completed.pop(oldest, None)

    def _on_packet(self, pkt):
        frame = parse_frame(pkt.payload)
        if frame is None:
            return
        msg_type = frame["type"]
        xfer_id = frame["xfer_id"]
        if msg_type == TYPE_ABORT:
            if self.active is not None and self.active["xfer_id"] == xfer_id:
                self.active = None
            return
        if msg_type not in (TYPE_START, TYPE_CHUNK):
            return
        cached = self._cached_done(xfer_id)
        if cached is not None:
            self._reply(pkt, cached)
            return

        if msg_type == TYPE_START:
            total = frame["total_len"]
            count = frame["chunk_count"]
            cs = self.chunk_size
            if len(frame["payload"]) >= 2:
                cs = struct.unpack_from("<H", frame["payload"], 0)[0]
            max_chunk = 184 - HEADER_SIZE
            expected_count = (total + cs - 1) // cs if total and cs else 0
            if (
                cs <= 0
                or cs > max_chunk
                or total <= 0
                or total > self.max_size
                or count == 0
                or count != expected_count
                or count > MAX_CHUNKS
            ):
                self.rejected += 1
                abort = pack_frame(
                    TYPE_ABORT,
                    xfer_id,
                    0,
                    count,
                    total,
                    frame["sha8"],
                    frame["nonce"],
                    b"bad transfer size",
                )
                self._reply(pkt, abort)
                return
            if self.active is not None and self.active["xfer_id"] == xfer_id:
                # Retransmitted START: report current progress.
                ack = pack_frame(
                    TYPE_ACK,
                    xfer_id,
                    self.active["expected"],
                    self.active["chunk_count"],
                    self.active["total_len"],
                    self.active["sha8"],
                    frame["nonce"],
                )
                self._reply(pkt, ack)
                return
            self.active = {
                "xfer_id": xfer_id,
                "total_len": total,
                "chunk_count": count,
                "chunk_size": cs,
                "sha8": frame["sha8"],
                "buffer": bytearray(),
                "expected": 0,
            }
            ack = pack_frame(
                TYPE_ACK, xfer_id, 0, count, total, frame["sha8"], frame["nonce"]
            )
            self._reply(pkt, ack)
            return

        # CHUNK
        active = self.active
        if active is None or active["xfer_id"] != xfer_id:
            return
        idx = frame["chunk_index"]
        if idx != active["expected"]:
            # Duplicate or out-of-order chunk: tell the sender where we are.
            ack = pack_frame(
                TYPE_ACK,
                xfer_id,
                active["expected"],
                active["chunk_count"],
                active["total_len"],
                active["sha8"],
                frame["nonce"],
            )
            self._reply(pkt, ack)
            return
        payload = frame["payload"]
        remaining = active["total_len"] - len(active["buffer"])
        if len(payload) == 0 or len(payload) > active["chunk_size"] or len(payload) > remaining:
            self.rejected += 1
            self.active = None
            abort = pack_frame(
                TYPE_ABORT,
                xfer_id,
                idx,
                active["chunk_count"],
                active["total_len"],
                active["sha8"],
                frame["nonce"],
                b"bad chunk length",
            )
            self._reply(pkt, abort)
            return
        active["buffer"].extend(payload)
        active["expected"] += 1
        if active["expected"] < active["chunk_count"]:
            ack = pack_frame(
                TYPE_ACK,
                xfer_id,
                active["expected"],
                active["chunk_count"],
                active["total_len"],
                active["sha8"],
                frame["nonce"],
            )
            self._reply(pkt, ack)
            return

        # Last chunk received: verify digest and install.
        data = bytes(active["buffer"])
        self.active = None
        result = {"ok": False, "error": "digest mismatch", "name": "", "version": "", "status": "rejected"}
        if len(data) == active["total_len"] and _sha8(data) == active["sha8"]:
            try:
                parse_bundle(data)
                info = install_bundle(
                    self.runtime,
                    self.apps_dir,
                    data,
                    allowed_signers=self.allowed_signers,
                    allow_unsigned=self.allow_unsigned,
                    supervisor=self.supervisor,
                )
                result = {
                    "ok": info.get("status") in ("loaded", "installed"),
                    "name": info.get("name", ""),
                    "version": info.get("version", ""),
                    "status": info.get("status", "installed"),
                    "error": info.get("error", ""),
                }
                if result["ok"]:
                    self.installed += 1
                    if self.on_installed is not None:
                        try:
                            self.on_installed(info)
                        except Exception:
                            pass
                else:
                    self.rejected += 1
            except Exception as exc:
                result["error"] = repr(exc)
                self.rejected += 1
        else:
            self.rejected += 1
        max_msg = 184 - HEADER_SIZE - 1
        msg = json.dumps(result).encode("utf-8")
        if len(msg) > max_msg:
            result = dict(result)
            result["error"] = str(result.get("error", ""))[:40]
            result["status"] = str(result.get("status", ""))[:12]
            result["name"] = str(result.get("name", ""))[:16]
            result["version"] = str(result.get("version", ""))[:12]
            msg = json.dumps(result).encode("utf-8")
        if len(msg) > max_msg:
            msg = json.dumps({"ok": bool(result.get("ok")), "status": "error"}).encode("utf-8")
        done = pack_frame(
            TYPE_DONE,
            xfer_id,
            active["chunk_count"],
            active["chunk_count"],
            active["total_len"],
            active["sha8"],
            frame["nonce"],
            bytes((DONE_OK if result["ok"] else DONE_ERR,)) + msg,
        )
        self._remember_done(xfer_id, done)
        self._reply(pkt, done)


async def distribute_bundle(
    runtime,
    bundle,
    chunk_size=DEFAULT_CHUNK_SIZE,
    timeout_ms=5000,
    retries=3,
    route=None,
):
    """Send a signed bundle over the mesh and wait for install confirmation.

    Returns a dict with ``success``, ``status``, ``name``, ``version`` and
    ``error`` keys (plus ``chunks`` sent/retransmission counts).
    """
    bundle = bytes(bundle)
    if not bundle:
        return {"success": False, "error": "empty bundle"}
    try:
        parse_bundle(bundle)  # structural check before sending
    except Exception as exc:
        return {"success": False, "error": repr(exc), "chunks": 0, "retransmits": 0}
    chunk_size = int(chunk_size)
    if chunk_size <= 0 or HEADER_SIZE + chunk_size > 184:
        return {"success": False, "error": "invalid chunk size"}
    total = len(bundle)
    count = (total + chunk_size - 1) // chunk_size
    if count > MAX_CHUNKS:
        return {"success": False, "error": "bundle too large"}
    global _XFER_SEQ
    _XFER_SEQ = (_XFER_SEQ + 1) & 0xFFFF
    xfer_id = ((_now_ms() & 0xFFFF) ^ (_XFER_SEQ * 0x9E37) ^ (len(bundle) << 3)) & 0xFFFF
    if xfer_id == 0:
        xfer_id = 1
    sha8 = _sha8(bundle)
    nonce = 0
    state = {"reply": None}

    def _listener(kind, pkt):
        if kind != "rx" or pkt.payload_type != RAW_CUSTOM:
            return
        frame = parse_frame(pkt.payload)
        if frame is None or frame["xfer_id"] != xfer_id:
            return
        if frame["type"] in (TYPE_ACK, TYPE_DONE, TYPE_ABORT):
            state["reply"] = frame

    runtime.add_event_listener(_listener)

    def _send(msg_type, idx, payload=b""):
        nonlocal nonce
        nonce = (nonce + 1) & 0xFFFF
        if nonce == 0:
            nonce = 1
        frame = pack_frame(
            msg_type, xfer_id, idx, count, total, sha8, nonce, payload
        )
        r = route if route is not None else 1  # FLOOD
        return runtime.send(frame, route=r, payload_type=RAW_CUSTOM) == 0

    async def _wait_reply():
        deadline = _now_ms() + timeout_ms
        while _now_ms() < deadline:
            if state["reply"] is not None:
                reply = state["reply"]
                state["reply"] = None
                return reply
            await _sleep_ms(10)
        return None

    sent = 0
    retransmits = 0
    try:
        # START handshake (retry on timeout; receiver reports next expected chunk).
        next_chunk = 0
        started = False
        for _ in range(retries + 1):
            if not _send(TYPE_START, 0, struct.pack("<H", chunk_size)):
                return {"success": False, "error": "send failed"}
            reply = await _wait_reply()
            if reply is None:
                retransmits += 1
                continue
            if reply["type"] == TYPE_ABORT:
                return {
                    "success": False,
                    "error": reply["payload"].decode("utf-8", "replace") or "aborted",
                    "chunks": sent,
                    "retransmits": retransmits,
                }
            if reply["type"] == TYPE_DONE:
                return _decode_done(reply, sent, retransmits)
            if reply["type"] == TYPE_ACK:
                next_chunk = reply["chunk_index"]
                if next_chunk > count:
                    next_chunk = 0
                started = True
                break
        if not started:
            return {"success": False, "error": "start timeout", "chunks": 0, "retransmits": retransmits}

        while next_chunk < count:
            chunk = bundle[next_chunk * chunk_size : (next_chunk + 1) * chunk_size]
            accepted = False
            for _ in range(retries + 1):
                if not _send(TYPE_CHUNK, next_chunk, chunk):
                    return {"success": False, "error": "send failed", "chunks": sent, "retransmits": retransmits}
                sent += 1
                reply = await _wait_reply()
                if reply is None:
                    retransmits += 1
                    continue
                if reply["type"] == TYPE_ABORT:
                    return {
                        "success": False,
                        "error": reply["payload"].decode("utf-8", "replace") or "aborted",
                        "chunks": sent,
                        "retransmits": retransmits,
                    }
                if reply["type"] == TYPE_DONE:
                    return _decode_done(reply, sent, retransmits)
                if reply["type"] == TYPE_ACK:
                    nxt = reply["chunk_index"]
                    if nxt > next_chunk:
                        next_chunk = nxt
                        accepted = True
                        break
                    # Receiver is still at next_chunk: retransmit same chunk.
                    retransmits += 1
            if not accepted:
                return {
                    "success": False,
                    "error": "chunk %d timeout" % next_chunk,
                    "chunks": sent,
                    "retransmits": retransmits,
                }
        # All chunks accepted; wait for DONE (retransmit last chunk if DONE lost).
        last = count - 1
        chunk = bundle[last * chunk_size :]
        for _ in range(retries + 1):
            reply = await _wait_reply()
            if reply is not None:
                if reply["type"] == TYPE_DONE:
                    return _decode_done(reply, sent, retransmits)
                if reply["type"] == TYPE_ABORT:
                    return {
                        "success": False,
                        "error": reply["payload"].decode("utf-8", "replace") or "aborted",
                        "chunks": sent,
                        "retransmits": retransmits,
                    }
            if not _send(TYPE_CHUNK, last, chunk):
                return {"success": False, "error": "send failed", "chunks": sent, "retransmits": retransmits}
            sent += 1
            retransmits += 1
        return {"success": False, "error": "done timeout", "chunks": sent, "retransmits": retransmits}
    finally:
        runtime.remove_event_listener(_listener)


def _decode_done(reply, sent, retransmits):
    payload = reply["payload"]
    if not payload:
        return {"success": False, "error": "empty done payload", "chunks": sent, "retransmits": retransmits}
    status = payload[0]
    try:
        result = json.loads(payload[1:].decode("utf-8"))
    except Exception:
        result = {"ok": status == DONE_OK, "status": "unknown", "error": ""}
    result = dict(result)
    result["success"] = bool(status == DONE_OK and result.get("ok", True))
    result.setdefault("status", "loaded" if result["success"] else "rejected")
    result["chunks"] = sent
    result["retransmits"] = retransmits
    return result
