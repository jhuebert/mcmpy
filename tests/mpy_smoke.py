# Run inside MicroPython (unix port) with the mcmpy module + frozen SDK.
# Exercises the internal kernel runtime directly (not a public SDK surface).
import asyncio
import mcmpy as mesh
from mcmpy._model import build_packet
from mcmpy._runtime import Runtime
from mcmpy import filtering as flt

rt = Runtime()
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


def drop_packet(facts):
    payload = bytes(facts.get(flt.Field.PACKET_PAYLOAD))
    gate_seen.append(payload)
    return payload == b"drop"


rt.set_policy(
    flt.Stages.ADMIT,
    flt.AdmissionPolicy(
        operator=flt.FilterPolicy(rules=[
            flt.Rule("drop", flt.Predicate(drop_packet), flt.Action(flt.ActionKind.DROP))
        ])
    ),
)


@rt.listen(
    flt.Events.RX,
    when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
)
def on_raw(ctx):
    pkt = ctx.source
    seen.append(pkt.payload)
    if pkt.payload == b"hello":
        rt.reply(pkt, b"echo")


@rt.listen(
    flt.Events.RX,
    when=flt.All([
        flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
        flt.ValueMatch(flt.Field.CHANNEL_HASH, flt.Operator.IS, 0x2B),
    ]),
)
def on_home(ctx):
    seen.append(("home", ctx.source.payload))


@rt.listen(
    flt.Events.RX,
    when=flt.All([
        flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_DATA),
        flt.ValueMatch(flt.Field.CHANNEL_HASH, flt.Operator.IS, 0x2B),
    ]),
)
async def on_async(ctx):
    pkt = ctx.source
    await asyncio.sleep_ms(0)
    async_seen.append(pkt.payload)
    rt.reply(pkt, b"async-ack", payload_type=mesh.PacketType.RAW_CUSTOM)


@rt.every(seconds=0.1)
def every_tick():
    timer_hits.append("tick")


@rt.after(seconds=0.25)
def once_tick():
    timer_hits.append("once")


@rt.command("ping")
def ping(ctx):
    ctx.reply("pong " + ctx.args)


rt.start(0)

# Gate drops a packet and does not forward it.
status = rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"drop"), -20, -50, 0)
assert status == mesh.RX_DROPPED_GATE
rt.step(0)
assert len(tx) == 0
assert gate_seen == [b"drop"]

# A passing packet is forwarded and delivered to the handler, which replies.
status = rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"hello"), -20, -50, 10)
assert status == mesh.RX_OK
rt.step(10)
assert seen == [b"hello"]
assert rt.stats()["rx_forwarded"] == 1
rt.step(2000)
assert len(tx) == 2  # forward + reply
assert timer_hits.count("once") == 1
assert timer_hits.count("tick") >= 1

# Channel filtering: only the matching channel hash reaches the handler.
rt.step(2100)
rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x2bhello"), 0, -50, 2100)
rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x99no"), 0, -50, 2100)
rt.step(2100)
assert seen[-1] == ("home", b"\x2bhello")
assert seen.count(("home", b"\x2bhello")) == 1

# Timers registered through the core scheduler (every 100 ms, one-shot at 250 ms).
timer_hits[:] = []
for t in range(2200, 2600, 10):
    rt.step(t)
assert timer_hits.count("tick") == 4
assert timer_hits.count("once") == 0

# CLI commands
assert rt.run_command("ping hi") == "pong hi"
assert "stats" in rt.run_command("help")

# Async handler (run_for drives the event loop with virtual time).
rt.step(5000)
async_seen[:] = []
before_tx = len(tx)
rt.backend.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_DATA, b"\x2bdata"), 0, -50, 5000)
asyncio.run(rt.run_for(100, 5))
assert async_seen == [b"\x2bdata"], async_seen
rt.step(6000)
assert len(tx) > before_tx

print("MicroPython smoke test: OK")
