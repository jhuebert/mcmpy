# MicroPython unix-port smoke test for crypto, identity, adverts and messaging.
# The MicroPython module hosts one kernel at a time, so two-node exchanges are
# driven by swapping node snapshots around captured wire frames.
import struct
import mcmpy as mesh
from mcmpy._runtime import Runtime
import _mcmpy
from mcmpy import telemetry as lpp

seed_a = bytes(range(32))
seed_b = bytes(range(32, 64))
pub_a = _mcmpy.crypto_ed25519_public(seed_a)
pub_b = _mcmpy.crypto_ed25519_public(seed_b)
assert len(pub_a) == 32 and pub_a != pub_b

# CayenneLPP telemetry helpers.
assert lpp.decode(lpp.encode(1, mesh.LPP_VOLTAGE, 4.1))[0]["value"] == 4.1
assert lpp.decode(lpp.encode(2, mesh.LPP_TEMPERATURE, 21.5))[0]["value"] == 21.5
assert lpp.decode(lpp.encode(3, mesh.LPP_GPS, 40.7128, -74.006, 10.5))[0]["name"] == "gps"
x, y, z = lpp.decode(lpp.encode(4, mesh.LPP_ACCELEROMETER, (0.1, -0.2, 9.81)))[0]["value"]
assert abs(x - 0.1) < 0.001 and abs(y + 0.2) < 0.001 and abs(z - 9.81) < 0.01

# Stateless crypto primitives.
sig = _mcmpy.crypto_ed25519_sign(seed_a, b"msg")
assert len(sig) == 64 and _mcmpy.crypto_verify(pub_a, b"msg", sig)
assert not _mcmpy.crypto_verify(pub_a, b"msg!", sig)
ss_ab = _mcmpy.crypto_ed25519_shared_secret(seed_a, pub_b)
ss_ba = _mcmpy.crypto_ed25519_shared_secret(seed_b, pub_a)
assert ss_ab == ss_ba and len(ss_ab) == 32
ct = _mcmpy.crypto_encrypt_then_mac(bytes(32), b"hello")
assert len(ct) == 18 and _mcmpy.crypto_mac_then_decrypt(bytes(32), ct)[:5] == b"hello"
bad = ct[:-1] + bytes((ct[-1] ^ 1,))
assert _mcmpy.crypto_mac_then_decrypt(bytes(32), bad) is None

# Runtime identity + snapshot persistence.
rt = Runtime(name="alice", seed=seed_a)
assert rt.pubkey == pub_a and rt.backend.can_sign()
assert rt.backend.verify(pub_a, b"msg", rt.backend.sign(b"msg"))
assert rt.backend.shared_secret(pub_b) == ss_ab

# Node telemetry service: typed provider, raw provider and battery refresh.
mesh.battery.set_voltage_mv(4000)
rt.telemetry.add_typed(
    lambda: 21.5,
    channel=2,
    kind=mesh.LPP_TEMPERATURE,
    permission=mesh.TELEM_PERM_ENVIRONMENT,
)
rt.telemetry.add_raw(
    lambda: lpp.encode(3, mesh.LPP_SWITCH, 1),
    permission=mesh.TELEM_PERM_ENVIRONMENT,
)
payload = rt.telemetry.build_payload(mesh.TELEM_PERM_ENVIRONMENT)
assert [item["type"] for item in lpp.decode(payload)] == [
    mesh.LPP_VOLTAGE, mesh.LPP_TEMPERATURE, mesh.LPP_SWITCH
]
assert rt.battery_mv == 4000
assert rt.telemetry.remove(channel=2)
assert not rt.telemetry.remove(channel=1, kind=mesh.LPP_VOLTAGE)
mesh.battery.set_voltage_mv(None)
snap_alice = rt.snapshot()
copy = Runtime(name="copy")
assert copy.restore(snap_alice) and copy.pubkey == pub_a and copy.backend.can_sign()

# Build full node snapshots for two virtual nodes.
alice = Runtime(name="alice", seed=seed_a)
alice.add_channel("home", psk=b"0123456789abcdef")
alice.add_contact(pub_b, "bob", 1, 0)
alice.start(0)
snap_alice = alice.snapshot()

bob = Runtime(name="bob", seed=seed_b)
bob.add_channel("home", psk=b"0123456789abcdef")
bob.add_contact(pub_a, "alice", 1, 0)
bob.start(0)
snap_bob = bob.snapshot()

tx = []
rt = Runtime(name="alice", seed=seed_a)
rt.set_tx_hook(lambda frame, airtime: tx.append(frame))
rt.restore(snap_alice)
rt.start(0)


def swap(snap):
    assert rt.restore(snap)
    rt.now_ms = 0
    rt.step(rt.now_ms)


def find_tx(frames, ptype):
    for f in frames:
        if mesh.Packet(f).payload_type == ptype:
            return f
    raise AssertionError("no tx frame with type %d" % ptype)


def deliver(frame, now=10, snr_q4=-20):
    assert rt.backend.inject_rx(frame, snr_q4, -70, now) >= 0
    rt.step(now)


# Channel text.
del tx[:]
res = rt.send_channel_message("home", "hello", timestamp=100)
assert res.success and res.payload[0] == rt.channel_at(0)[1]
rt.step(rt.now_ms)
assert len(tx) == 1
wire = tx[0]
swap(snap_bob)
deliver(wire)
msg = rt.next_message()
assert msg.kind == "channel" and msg.sender == "alice" and msg.text == "hello" and msg.timestamp == 100, msg

# Contact text (flood), PATH-encoded ACK, and direct path learning.
swap(snap_alice)
del tx[:]
res = rt.send_message(rt.contact_find(pub_b), "direct msg", timestamp=200)
assert res.success and res.ack != 0 and res.is_flood
rt.step(rt.now_ms)
assert len(tx) == 1
wire = tx[0]
swap(snap_bob)
deliver(wire)
msg = rt.next_message()
assert msg.kind == "contact" and msg.text == "direct msg", msg
del tx[:]
rt.step(rt.now_ms + 200)  # ACK path-return delay
ack_wire = find_tx(tx, mesh.PacketType.PATH)
swap(snap_alice)
deliver(ack_wire)
assert rt.messaging.acks_received == 1
assert rt.contact_find(pub_b).out_path_len == 0

# Advert send + verification + auto contact.
rt.latitude = 12345
rt.longitude = -67890
del tx[:]
adv = rt.send_advert(timestamp=300)
assert adv.success
rt.step(rt.now_ms)
adv_wire = find_tx(tx, mesh.PacketType.ADVERT)
parsed = rt.messaging.parse_advert(adv.payload)
assert parsed["name"] == "alice" and parsed["lat"] == 12345
assert rt.messaging.verify_advert(parsed)
swap(snap_bob)
deliver(adv_wire)
assert rt.messaging.received_adverts == 1
contact = rt.contact_find(pub_a)
assert contact is not None and contact.name == "alice" and contact.latitude == 12345

# Channel data.
swap(snap_alice)
del tx[:]
res = rt.send_channel_data("home", 0xFFFF, b"\x01\x02")
assert res.success
rt.step(rt.now_ms)
wire = tx[0]
swap(snap_bob)
deliver(wire)
msg = rt.next_message()
assert msg.kind == "channel_data" and msg.data == b"\x01\x02"

# Request / response future (owner info answered by bob).
swap(snap_alice)
rt.messaging.clear_inbox()
res = rt.send_request(rt.contact_find(pub_b), bytes((7,)))
assert res is not None
fut = rt.messaging._pending_requests[res.tag]
rt.step(rt.now_ms)
wire = tx[-1]
swap(snap_bob)
deliver(wire)
del tx[:]
rt.step(rt.now_ms + 300)
resp_wire = find_tx(tx, mesh.PacketType.PATH)
swap(snap_alice)
deliver(resp_wire)
assert fut.done and fut.result is not None and fut.result.startswith(b"mcmpy "), fut.result
print("MicroPython messaging smoke test: OK")
