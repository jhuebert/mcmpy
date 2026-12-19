# MicroPython unix-port smoke test for background runtime / REPL helpers.
# The main thread only polls synchronously (like a REPL); it must not run a
# second asyncio loop concurrently with the background runtime loop.
import time
import mcmpy as mesh

rt = mesh.Runtime(name="mpy-repl")
seen = []


@rt.on("rx", types=mesh.RAW_CUSTOM)
def on_raw(pkt):
    seen.append(pkt.payload)


rt.run_background(step_ms=5)
for _ in range(200):
    if rt.started and rt.is_running():
        break
    time.sleep_ms(5)
assert rt.started and rt.is_running()
raw = mesh.build_packet(mesh.DIRECT, mesh.RAW_CUSTOM, b"bg")
rt.backend.inject_rx(raw, -20, -50, 0)
for _ in range(200):
    if seen:
        break
    time.sleep_ms(5)
assert seen == [b"bg"], seen
rt.stop()
for _ in range(200):
    if not rt.is_running():
        break
    time.sleep_ms(5)
assert not rt.is_running()
print("MicroPython REPL smoke test: OK")
