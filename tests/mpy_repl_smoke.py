# MicroPython unix-port smoke test for background device loop / REPL helpers.
# The main thread only polls synchronously (like a REPL); it must not run a
# second asyncio loop concurrently with the background device loop.
import time
import mcmpy as mesh
from mcmpy import filtering as flt

mesh.reset()
seen = []


@mesh.listen(
    flt.Events.DEVICE_RX,
    when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
)
def on_raw(ctx):
    seen.append(ctx.source.payload)


mesh.run_background(step_ms=5)
dev = mesh.get_device()
for _ in range(200):
    if dev._started and dev.is_running():
        break
    time.sleep_ms(5)
assert dev._started and dev.is_running()
raw = mesh.build_packet(mesh.Route.DIRECT, mesh.PacketType.RAW_CUSTOM, b"bg")
dev.inject_rx(raw, -20, -50)
for _ in range(200):
    if seen:
        break
    time.sleep_ms(5)
assert seen == [b"bg"], seen
mesh.stop()
for _ in range(200):
    if not dev.is_running():
        break
    time.sleep_ms(5)
assert not dev.is_running()
print("MicroPython REPL smoke test: OK")
