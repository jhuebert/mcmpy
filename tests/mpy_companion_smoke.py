# MicroPython unix-port smoke test for snapshots and the companion session/TCP.
import asyncio
import json
import mcmpy as mesh
from mcmpy.companion import CompanionSession, MemoryTransport, start_tcp_server

rt = mesh.Runtime(name="mpy-companion")
rt.add_channel("home", psk=b"secret")
rt.add_contact(b"\x05" * 32, "erin", 1, 0)
with rt:
    cfg = mesh.Config("demo", topic=mesh.Str("meshcore/demo"))
rt.start(0)

snap = rt.snapshot()
assert snap is not None and snap[:4] == b"MCMP"
assert rt.restore(snap) is True
assert rt.channel("home").hash == 0x2B
assert rt.kv_get("demo.topic") is None  # config default not persisted until set


async def test_memory_session():
    server_t, client_t = MemoryTransport.pair()
    session = CompanionSession(rt, server_t, admin=True)
    task = asyncio.create_task(session.run())

    async def request(req_id, cmd, args=None):
        msg = {"id": req_id, "cmd": cmd}
        if args is not None:
            msg["args"] = args
        await client_t.write_line(json.dumps(msg).encode())
        while True:
            line = await client_t.read_line()
            assert line is not None
            resp = json.loads(line.decode())
            if "event" in resp:
                continue
            assert resp["id"] == req_id, resp
            return resp

    hello = await request(1, "hello")
    assert hello["ok"] and hello["result"]["name"] == "mpy-companion"
    assert hello["result"]["admin"] is True
    assert (await request(2, "ping"))["result"] == {"pong": True}
    assert (await request(3, "config.get", {"app": "demo", "key": "topic"}))["result"] == "meshcore/demo"
    assert (await request(4, "config.set", {"app": "demo", "key": "topic", "value": "x"}))["result"] == "x"
    assert rt.kv_get("demo.topic") == b"x"
    assert (await request(5, "channels.list"))["result"] == [{"name": "home", "hash": 0x2B}]
    assert (await request(6, "subscribe", {"events": ["rx"]}))["result"] == ["rx"]
    raw = mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"hi")
    rt.backend.inject_rx(raw, 0, -60, 0)
    rt.step(0)
    event = json.loads((await client_t.read_line()).decode())
    assert event["event"] == "packet" and event["kind"] == "rx"
    assert event["data"]["payload"] == b"hi".hex()

    client_t.close()
    await task


async def test_tcp_session():
    server = await start_tcp_server(rt, "127.0.0.1", 54321, admin=False)
    reader, writer = await asyncio.open_connection("127.0.0.1", 54321)
    writer.write(json.dumps({"id": 1, "cmd": "hello"}).encode() + b"\n")
    await writer.drain()
    line = await reader.readline()
    resp = json.loads(line.decode())
    assert resp["ok"] and resp["result"]["name"] == "mpy-companion"
    assert resp["result"]["admin"] is False
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()


asyncio.run(test_memory_session())
asyncio.run(test_tcp_session())
print("MicroPython companion smoke test: OK")
