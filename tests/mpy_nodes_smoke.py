# Run inside MicroPython (unix port) to cover dynamic node slots and release.
import _mcmpy
import mcmpy as mesh
from mcmpy._model import build_packet

handles = []
for i in range(10):
    h = _mcmpy.init_seed(bytes((i + 1,)) * 32, "node-%d" % i, 869618, 62500, 8, 5)
    assert isinstance(h, int)
    handles.append(h)
assert len(set(handles)) == 10

pubkeys = []
for h in handles:
    _mcmpy.kernel_select(h)
    pubkeys.append(_mcmpy.pubkey())
assert len(set(pubkeys)) == 10

# Callback table supports handles past the old 8-kernel slot ceiling.
seen = []
high = handles[-1]
_mcmpy.kernel_select(high)


def gate(frame, snr, rssi, route, ptype, ts):
    seen.append(bytes(frame))
    return _mcmpy.ACTION_PASS


_mcmpy.set_gate(gate)
_mcmpy.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"hi"), -20, -50, 0)
assert len(seen) == 1

# Release a kernel, reject its stale handle, and reuse its slot safely.
old_handle = handles[0]
_mcmpy.kernel_select(old_handle)
old_seen = []


def old_gate(frame, snr, rssi, route, ptype, ts):
    old_seen.append(bytes(frame))
    return _mcmpy.ACTION_PASS


_mcmpy.set_gate(old_gate)
_mcmpy.kernel_release(old_handle)
try:
    _mcmpy.kernel_select(old_handle)
    raise AssertionError("stale handle accepted")
except ValueError:
    pass

new_handle = _mcmpy.init_seed(bytes((99,)) * 32, "replacement", 869618, 62500, 8, 5)
assert new_handle != old_handle
try:
    _mcmpy.kernel_select(old_handle)
    raise AssertionError("stale handle accepted after reuse")
except ValueError:
    pass
try:
    _mcmpy.kernel_release(old_handle)
    raise AssertionError("stale release accepted after reuse")
except ValueError:
    pass
_mcmpy.kernel_select(new_handle)
_mcmpy.inject_rx(build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"new"), -20, -50, 0)
assert old_seen == []

# Releasing the non-active replacement and the rest works idempotently by handle.
_mcmpy.kernel_select(high)
_mcmpy.kernel_release(new_handle)
for h in handles[1:]:
    _mcmpy.kernel_release(h)
try:
    _mcmpy.kernel_select(high)
    raise AssertionError("released active handle accepted")
except ValueError:
    pass
_mcmpy.kernel_release(_mcmpy.init_seed(bytes((7,)) * 32, "final", 869618, 62500, 8, 5))

print("MicroPython dynamic node smoke test: OK")
