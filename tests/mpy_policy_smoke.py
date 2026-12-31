# MicroPython unix-port smoke test for Python stage policies and adaptive checks.
import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy._runtime import Runtime


def inject(rt, now, payload, ptype=mesh.PacketType.RAW_CUSTOM):
    raw = mesh.build_packet(mesh.Route.DIRECT, ptype, payload)
    return rt.backend.inject_rx(raw, -20, -70, now)


rt = Runtime(name="mpy-policy")
rt.add_channel("home", psk=b"secret")
seen = []


@rt.listen(
    flt.Events.RX,
    when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
)
def on_raw(ctx):
    seen.append(ctx.source.payload)


rt.start(0)

rt.set_policy(
    flt.Stages.ADMIT,
    flt.AdmissionPolicy(
        operator=("user", flt.FilterPolicy(rules=[
            flt.Rule(
                "drop-prefix",
                flt.Predicate(
                    lambda facts: bytes(facts.get(flt.Field.PACKET_PAYLOAD)).startswith(b"spam")
                ),
                flt.Action(flt.ActionKind.DROP),
            )
        ]))
    ),
)
assert inject(rt, 10, b"spam1") == mesh.RX_DROPPED_GATE
assert inject(rt, 20, b"good1") == mesh.RX_LOCAL
rt.step(20)
assert seen == [b"good1"], seen
assert rt.stats()["gate_drops"] == 1
rt.remove_policy(flt.Stages.ADMIT)

# Drop channel hash via an admission condition.
rt.set_policy(
    flt.Stages.ADMIT,
    flt.AdmissionPolicy(
        operator=("user", flt.FilterPolicy(rules=[
            flt.Rule(
                "home-channel",
                flt.All([
                    flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                    flt.ValueMatch(flt.Field.CHANNEL_HASH, flt.Operator.IS, 0x2B),
                ]),
                flt.Action(flt.ActionKind.DROP),
            )
        ]))
    ),
)
assert inject(rt, 30, b"\x2bgrp", mesh.PacketType.GRP_TXT) == mesh.RX_DROPPED_GATE
assert inject(rt, 31, b"\x41grp", mesh.PacketType.GRP_TXT) == mesh.RX_LOCAL
rt.remove_policy(flt.Stages.ADMIT)

# Adaptive rate limit commits only accepted traffic.
rt.set_policy(
    flt.Stages.ADMIT,
    flt.AdmissionPolicy(adaptive=[flt.RateLimitCheck(1, window_ms=1000)]),
)
assert inject(rt, 100, b"r1") == mesh.RX_LOCAL
rt.step(100)
assert inject(rt, 200, b"r2") == mesh.RX_DROPPED_GATE
assert inject(rt, 1200, b"r3") == mesh.RX_LOCAL
rt.remove_policy(flt.Stages.ADMIT)

# Battery gate uses facts from the node.
rt.set_policy(
    flt.Stages.ADMIT,
    flt.AdmissionPolicy(adaptive=[flt.BatteryGateCheck(3300)]),
)
rt.battery_mv = 3000
assert inject(rt, 2000, b"low") == mesh.RX_DROPPED_GATE
rt.battery_mv = 3500
assert inject(rt, 2010, b"ok") == mesh.RX_LOCAL
rt.remove_policy(flt.Stages.ADMIT)
assert rt.policy(flt.Stages.ADMIT) is None

# Responder policy and template captures work on the unix port too.
facts = flt.Facts()
facts.set(flt.Field.TEXT, "cmd status")
decision = flt.FilterPolicy(rules=[
    flt.Rule(
        "capture",
        flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, r"^cmd (\w+)$", capture="arg"),
        flt.Action(
            flt.ActionKind.REPLY,
            reply=flt.ReplyTemplate([
                flt.TemplatePart.literal("ok "),
                flt.TemplatePart.capture("arg", 1),
            ]),
        ),
    )
]).evaluate(facts)
assert decision.matched and decision.replies[0].render(facts, decision.captures) == "ok status"
print("MicroPython policy smoke test: OK")
