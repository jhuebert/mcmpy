"""Binary container format for mcmpy firmware OTA packages.

A package is a small header followed by the raw ESP32 app image
(``micropython.bin``).  The header carries exact board identity, firmware
version, payload size and SHA-256 so the manager can reject a wrong-board,
oversized or corrupted upload before switching boot slots.
"""

import struct

MAGIC = b"MCMPYOTA"
FORMAT_VERSION = 1
CORE_FORMAT = "<8sBBBI32s"
CORE_SIZE = struct.calcsize(CORE_FORMAT)
MAX_BOARD_ID = 48
MAX_VERSION = 32
MAX_HEADER_SIZE = CORE_SIZE + MAX_BOARD_ID + MAX_VERSION


def _text_bytes(value, label, max_len):
    if not isinstance(value, str) or not value:
        raise ValueError("%s must be a non-empty string" % label)
    try:
        raw = value.encode()
    except Exception:
        raise ValueError("%s must be ASCII text" % label)
    if len(raw) > max_len:
        raise ValueError("%s is too long (max %d bytes)" % (label, max_len))
    for byte in raw:
        if byte < 32 or byte > 126:
            raise ValueError("%s must be printable ASCII text" % label)
    return raw


def pack_header(board_id, version, payload_size, sha256):
    board = _text_bytes(board_id, "board id", MAX_BOARD_ID)
    ver = _text_bytes(version, "firmware version", MAX_VERSION)
    if isinstance(payload_size, bool) or not isinstance(payload_size, int):
        raise ValueError("payload size must be an integer")
    if payload_size < 1 or payload_size > 0xFFFFFFFF:
        raise ValueError("payload size is out of range")
    if not isinstance(sha256, (bytes, bytearray)) or len(sha256) != 32:
        raise ValueError("payload SHA-256 must be 32 bytes")
    core = struct.pack(
        CORE_FORMAT,
        MAGIC,
        FORMAT_VERSION,
        len(board),
        len(ver),
        payload_size,
        bytes(sha256),
    )
    return core + board + ver


def parse_header(data):
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError("firmware header must be bytes")
    raw = bytes(data)
    if len(raw) < CORE_SIZE:
        raise ValueError("firmware header is truncated")
    magic, fmt, board_len, version_len, payload_size, sha256 = struct.unpack(
        CORE_FORMAT, raw[:CORE_SIZE]
    )
    if magic != MAGIC:
        raise ValueError("not an mcmpy firmware package")
    if fmt != FORMAT_VERSION:
        raise ValueError("unsupported firmware package format %d" % fmt)
    if board_len < 1 or board_len > MAX_BOARD_ID:
        raise ValueError("invalid board id length in firmware header")
    if version_len < 1 or version_len > MAX_VERSION:
        raise ValueError("invalid version length in firmware header")
    header_size = CORE_SIZE + board_len + version_len
    if len(raw) < header_size:
        raise ValueError("firmware header is truncated")
    if len(raw) > header_size:
        raise ValueError("firmware header has trailing data")
    board_raw = raw[CORE_SIZE:CORE_SIZE + board_len]
    version_raw = raw[CORE_SIZE + board_len:header_size]
    for byte in board_raw:
        if byte < 32 or byte > 126:
            raise ValueError("board id in firmware header is not ASCII text")
    for byte in version_raw:
        if byte < 32 or byte > 126:
            raise ValueError("version in firmware header is not ASCII text")
    if payload_size < 1:
        raise ValueError("firmware payload size must be positive")
    return {
        "board": board_raw.decode(),
        "version": version_raw.decode(),
        "payload_size": payload_size,
        "sha256": sha256,
        "header_size": header_size,
    }
