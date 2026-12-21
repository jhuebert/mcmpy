"""Shared helpers for companion frame protocol tests (CPython + MicroPython)."""

import asyncio
import struct


def frame(payload):
    return b"<" + struct.pack("<H", len(payload)) + payload


async def read_frame(transport):
    prefix = await asyncio.wait_for(transport.read_exact(1), timeout=2)
    assert prefix == b">", prefix
    n = struct.unpack("<H", await asyncio.wait_for(transport.read_exact(2), timeout=2))[0]
    return await asyncio.wait_for(transport.read_exact(n), timeout=2)
