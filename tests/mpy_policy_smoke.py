# MicroPython unix-port smoke test for the C declarative policy engine.
import mcmpy as mesh
from mcmpy._runtime import Runtime


def inject(rt, now, payload, ptype=mesh.RAW_CUSTOM):
    raw = mesh.build_packet(mesh.DIRECT, ptype, payload)
    return rt.backend.inject_rx(raw, -20, -70, now)


rt = Runtime(name="mpy-policy")
rt.add_channel("home", psk=b"secret")
seen = []


@rt.on("rx", types=mesh.RAW_CUSTOM)
def on_raw(pkt):
    seen.append(pkt.payload)


rt.start(0)

assert rt.drop_prefix(b"spam") == 0
assert inject(rt, 10, b"spam1") == mesh.RX_DROPPED_GATE
assert inject(rt, 20, b"good1") == mesh.RX_LOCAL
rt.step(20)
assert seen == [b"good1"], seen
assert rt.stats()["gate_drops"] == 1

rt.clear_policies()
assert rt.drop_channel("home") == 0
assert inject(rt, 30, b"\x2bgrp", mesh.GRP_TXT) == mesh.RX_DROPPED_GATE
assert inject(rt, 31, b"\x41grp", mesh.GRP_TXT) == mesh.RX_LOCAL
rt.clear_policies()

assert rt.rate_limit(1, window_ms=1000) == 0
assert inject(rt, 100, b"r1") == mesh.RX_LOCAL
assert inject(rt, 200, b"r2") == mesh.RX_DROPPED_GATE
assert inject(rt, 1200, b"r3") == mesh.RX_LOCAL
rt.clear_policies()

assert rt.battery_gate(3300) == 0
rt.battery_mv = 3000
rt.step(0)
assert inject(rt, 2000, b"low") == mesh.RX_DROPPED_GATE
rt.battery_mv = 3500
rt.step(0)
assert inject(rt, 2010, b"ok") == mesh.RX_LOCAL
rt.clear_policies()
assert rt.policy_count() == 0
print("MicroPython policy smoke test: OK")
