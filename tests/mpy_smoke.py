# Run inside MicroPython (unix port) with the mcmpy module + frozen SDK.
import asyncio
import mcmpy as mesh
from mcmpy._model import build_packet
from mcmpy._runtime import get_runtime

rt = get_runtime()
assert rt.name == "mcmpy"

# Core-owned state
ch = rt.add_channel("home", psk=b"secret")
assert ch.hash == 0x2B
assert rt.channel("home").hash == 0x2B
assert rt.add_contact(b"\x01" * 32, "alice", 1, 0) == 0
assert rt.contacts()[0].name == "alice"
assert rt.contact_find(b"\x01\x01").name == "alice"
assert rt.kv_set("boot", b"ok")
assert rt.kv_get("boot") == b"ok"

tx = []
rt.set_tx_hook(lambda frame, airtime: tx.append((bytes(frame), airtime)))

seen = []
timer_hits = []
gate_seen = []
async_seen = []


@mesh.gate("rx", types=mesh.RAW_CUSTOM, budget_ms=20)
def filter_pkt(pkt):
    gate_seen.append(pkt.payload)
    return mesh.DROP if pkt.payload == b"drop" else mesh.PASS


@mesh.on("rx", types=mesh.RAW_CUSTOM)
def on_raw(pkt):
    seen.append(pkt.payload)
    if pkt.payload == b"hello":
        mesh.reply(pkt, b"echo")


@mesh.on("rx", types=mesh.GRP_TXT, channel=mesh.Channel("home"))
def on_home(pkt):
    seen.append(("home", pkt.payload))


@mesh.on("rx", types=mesh.GRP_DATA, channel="home")
async def on_async(pkt):
    await asyncio.sleep_ms(0)
    async_seen.append(pkt.payload)
    mesh.reply(pkt, b"async-ack", payload_type=mesh.RAW_CUSTOM)


@mesh.every(seconds=0.1)
def every_tick():
    timer_hits.append("tick")


@mesh.after(seconds=0.25)
def once_tick():
    timer_hits.append("once")


@mesh.command("ping")
def ping(args):
    return "pong " + args


with rt:
    cfg = mesh.Config("demo", topic=mesh.Str("meshcore/demo"), interval=mesh.Int(30, min=1))

mesh.start(0)

# Gate drops a packet and does not forward it.
status = rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"drop"), -20, -50, 0)
assert status == mesh.RX_DROPPED_GATE
mesh.step(0)
assert len(tx) == 0
assert gate_seen == [b"drop"]

# A passing packet is forwarded and delivered to the handler, which replies.
status = rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"hello"), -20, -50, 10)
assert status == mesh.RX_OK
mesh.step(10)
assert seen == [b"hello"]
assert rt.stats()["rx_forwarded"] == 1
mesh.step(2000)
assert len(tx) == 2  # forward + reply
assert timer_hits.count("once") == 1
assert timer_hits.count("tick") >= 1

# Channel filtering: only the matching channel hash reaches the handler.
mesh.step(2100)
rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.GRP_TXT, b"\x2bhello"), 0, -50, 2100)
rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.GRP_TXT, b"\x99no"), 0, -50, 2100)
mesh.step(2100)
assert seen[-1] == ("home", b"\x2bhello")
assert seen.count(("home", b"\x2bhello")) == 1

# Timers registered through the core scheduler (every 100 ms, one-shot at 250 ms).
timer_hits[:] = []
for t in range(2200, 2600, 10):
    mesh.step(t)
assert timer_hits.count("tick") == 4
assert timer_hits.count("once") == 0

# Config + CLI
assert mesh.run_command("get demo.topic") == "meshcore/demo"
assert mesh.run_command("set demo.topic home/mesh") == "ok demo.topic = home/mesh"
assert cfg.topic == "home/mesh"
assert mesh.kv_get("demo.topic") == b"home/mesh"
assert mesh.run_command("ping hi") == "pong hi"
assert "stats" in mesh.run_command("help")

# Async handler (run_for drives the event loop with virtual time).
mesh.step(5000)
async_seen[:] = []
before_tx = len(tx)
rt.backend.inject_rx(build_packet(mesh.FLOOD, mesh.GRP_DATA, b"\x2bdata"), 0, -50, 5000)
asyncio.run(rt.run_for(100, 5))
assert async_seen == [b"\x2bdata"], async_seen
mesh.step(6000)
assert len(tx) > before_tx

print("MicroPython smoke test: OK")
