# MicroPython unix-port smoke test for the MeshCore binary companion protocol.
import asyncio
import struct
import mcmpy as mesh
from mcmpy._runtime import Runtime
from mcmpy.meshcore_companion import (
    CMD_APP_START,
    CMD_DEVICE_QUERY,
    CMD_GET_AUTOADD_CONFIG,
    CMD_GET_CHANNEL,
    CMD_GET_CONTACTS,
    CMD_GET_DEFAULT_FLOOD_SCOPE,
    CMD_GET_TUNING_PARAMS,
    CMD_RUN_CLI_COMMAND,
    CMD_SET_ADVERT_NAME,
    CMD_SET_AUTOADD_CONFIG,
    CMD_SET_CHANNEL,
    CMD_SET_DEFAULT_FLOOD_SCOPE,
    CMD_SET_DEVICE_PIN,
    CMD_SET_PATH_HASH_MODE,
    CMD_SET_TUNING_PARAMS,
    MeshCoreCompanionSession,
    MemoryByteTransport,
    SessionACL,
    start_meshcore_tcp_server,
)

from _helpers import frame, start_on_free_port

rt = Runtime(name="mpy-mc")
assert rt.set_radio_params(869525, 62500, 8, 5)
assert rt.set_tx_power(22)
rt.add_channel("home", psk=b"secret")
rt.add_contact(b"\x11" * 32, "alice", 1, 0, last_seen=100)
rt.start(0)


async def read_frame(transport):
    prefix = await transport.read_exact(1)
    assert prefix == b">", prefix
    n = struct.unpack("<H", await transport.read_exact(2))[0]
    return await transport.read_exact(n)


async def test_memory():
    server_t, client_t = MemoryByteTransport.pair()
    session = MeshCoreCompanionSession(rt, server_t, admin=True)
    task = asyncio.create_task(session.run())

    await client_t.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
    f = await read_frame(client_t)
    assert f[0] == 5 and f[4:36] == rt.pubkey and f[58:] == b"mpy-mc", f
    assert struct.unpack("<II", f[48:56]) == (869525, 62500)
    assert (f[56], f[57]) == (8, 5)

    await client_t.write(frame(bytes((CMD_DEVICE_QUERY, 3))))
    f = await read_frame(client_t)
    assert f[0] == 13 and f[1] == 14 and f[2] == 127 and f[3] == 40 and len(f) == 82

    secret = bytes(range(16))
    name = b"chan1" + b"\x00" * 27
    await client_t.write(frame(bytes((CMD_SET_CHANNEL, 1)) + name + secret))
    assert await read_frame(client_t) == b"\x00"
    await client_t.write(frame(bytes((CMD_GET_CHANNEL, 1))))
    f = await read_frame(client_t)
    assert f[0] == 18 and f[1] == 1 and f[2:34].rstrip(b"\x00") == b"chan1"
    assert f[34:50] == secret
    info = rt.channel_at(1)
    assert info[0] == "chan1" and info[2] == secret
    await client_t.write(frame(bytes((CMD_SET_CHANNEL, 39)) + b"chan39" + b"\x00" * 26 + secret))
    assert await read_frame(client_t) == b"\x00"
    await client_t.write(frame(bytes((CMD_GET_CHANNEL, 39))))
    f = await read_frame(client_t)
    assert f[0] == 18 and f[1] == 39 and f[2:34].rstrip(b"\x00") == b"chan39"
    await client_t.write(frame(bytes((CMD_GET_CHANNEL, 40))))
    f = await read_frame(client_t)
    assert f[0] == 1, f

    await client_t.write(frame(bytes((CMD_GET_CONTACTS,)) + b"\x00\x00\x00\x00"))
    start = await read_frame(client_t)
    contact = await read_frame(client_t)
    end = await read_frame(client_t)
    assert start[0] == 2 and struct.unpack("<I", start[1:5])[0] == 1
    assert contact[0] == 3 and contact[1:33] == b"\x11" * 32
    assert contact[100:132].rstrip(b"\x00") == b"alice"
    assert end[0] == 4 and struct.unpack("<I", end[1:5])[0] == 100

    await client_t.write(frame(bytes((CMD_RUN_CLI_COMMAND,)) + b"stats"))
    f = await read_frame(client_t)
    assert f[0] == 29 and b"rx_total=" in f[1:], f

    client_t.close()
    await task


async def test_tcp():
    server, port = await start_on_free_port(
        lambda host, port: start_meshcore_tcp_server(rt, host, port, admin=False),
        "127.0.0.1",
        54322,
    )
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(frame(bytes((CMD_APP_START, 3)) + b"\x00" * 6))
    await writer.drain()
    assert await reader.readexactly(1) == b">"
    n = struct.unpack("<H", await reader.readexactly(2))[0]
    f = await reader.readexactly(n)
    assert f[0] == 5 and f[4:36] == rt.pubkey
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


def test_acl():
    acl = SessionACL(read_only=True, allow_secrets=False)
    s = MeshCoreCompanionSession(rt, None, acl=acl)
    f = s.handle_payload(bytes((CMD_SET_ADVERT_NAME,)) + b"nope")[0]
    assert f[0] == 1 and f[1] == 1, f
    f = s.handle_payload(bytes((CMD_GET_CHANNEL, 1)))[0]
    assert f[0] == 18 and f[34:50] == b"\x00" * 16, f
    assert rt.name == "mpy-mc"
    admin = MeshCoreCompanionSession(rt, None, admin=True)
    assert admin.handle_payload(bytes((CMD_SET_AUTOADD_CONFIG, 0x1F))) == [b"\x00"]
    assert admin.handle_payload(bytes((CMD_GET_AUTOADD_CONFIG,))) == [bytes((25, 0x1F, 0))]
    assert admin.handle_payload(bytes((CMD_SET_PATH_HASH_MODE, 0, 2))) == [b"\x00"]
    f = admin.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
    assert f[0] == 13 and f[81] == 2, f
    assert admin.handle_payload(bytes((CMD_SET_DEVICE_PIN,)) + struct.pack("<I", 123456)) == [b"\x00"]
    f = admin.handle_payload(bytes((CMD_DEVICE_QUERY, 3)))[0]
    assert struct.unpack_from("<I", f, 4)[0] == 123456
    assert admin.handle_payload(bytes((CMD_SET_TUNING_PARAMS,)) + struct.pack("<II", 1000, 250)) == [b"\x00"]
    f = admin.handle_payload(bytes((CMD_GET_TUNING_PARAMS,)))[0]
    assert f[0] == 23 and struct.unpack_from("<II", f, 1) == (1000, 250)
    payload = b"home" + b"\x00" * 27 + bytes(range(16))
    assert admin.handle_payload(bytes((CMD_SET_DEFAULT_FLOOD_SCOPE,)) + payload) == [b"\x00"]
    f = admin.handle_payload(bytes((CMD_GET_DEFAULT_FLOOD_SCOPE,)))[0]
    assert f[0] == 28 and f[1:5] == b"home" and f[32:48] == bytes(range(16)), f


asyncio.run(test_memory())
asyncio.run(test_tcp())
test_acl()
print("MicroPython MeshCore companion smoke test: OK")
