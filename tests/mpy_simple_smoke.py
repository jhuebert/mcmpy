# MicroPython unix-port smoke test for the new SDK surface.
import hashlib
import os

import mcmpy as mesh
from mcmpy import _config as config_mod
from mcmpy import battery, clock, util
from mcmpy import filtering as flt
from mcmpy.messaging import Message

BASE = "/tmp/opencode/mcmpy_mpy_simple_smoke"
config_mod._CONFIG_ROOT = BASE
try:
    os.mkdir(BASE)
except OSError:
    pass


def clean(name):
    p = BASE + "/" + name
    for filename in ("config.json", "acl.json", "adverts.json"):
        for suffix in ("", ".tmp", ".bak"):
            try:
                os.remove(p + "/" + filename + suffix)
            except OSError:
                pass
    try:
        os.rmdir(p)
    except OSError:
        pass
    return p


clean("hilltop")
clean("radio")
clean("smoke")
clean("comp")
clean("peer")
SEED = bytes(range(32))

# Generic typed Config: field handles, schema, autosave default true.
CFG = mesh.Config(
    "smoke",
    threshold=mesh.Float(-10.0, min=-30.0, max=10.0, help="threshold"),
    label=mesh.Str("hi", max_len=8),
    flag=mesh.Bool(True),
    raw=mesh.Bytes(b"ab", max_len=4),
)
try:
    os.stat(BASE + "/smoke/config.json")
    raise AssertionError("construction alone should not write")
except OSError:
    pass
assert CFG.threshold.get() == -10.0
assert CFG.threshold.schema()["type"] == "float"
CFG.threshold.set(-5.0)
assert "config.json" in os.listdir(BASE + "/smoke")
assert CFG.label.get() == "hi"
assert CFG.flag.get() is True
assert CFG.raw.get() == b"ab"
try:
    CFG.threshold.set(99.0)
    raise AssertionError("range not validated")
except ValueError:
    pass

# Device services and utilities.
rcfg = mesh.radio.config()
assert rcfg.path == BASE + "/radio/"
assert rcfg.freq_khz.get() == 869618
assert rcfg.bw_hz.get() == 62500
assert rcfg.sf.get() == 8
assert rcfg.cr.get() == 5
assert rcfg.tx_power.get() == 22
assert rcfg.preamble.get() == 0
assert rcfg.tx_duty_cycle.get() == 50.0
assert rcfg.cad_enabled.get() is True
assert rcfg.int_thresh.get() == 0
assert rcfg.agc_reset_interval.get() == 0
assert rcfg.rx_power_saving.get() == "off"
assert mesh.radio.status()["sf"] == 8
assert mesh.radio.status()["cr"] == 5
assert mesh.radio.status()["preamble"] == 32
assert mesh.radio.status()["preamble_auto"] is True
rcfg.sf.set(9)
assert mesh.radio.status()["preamble"] == 16
rcfg.sf.set(8)
assert mesh.radio.status()["preamble"] == 32
rcfg.preamble.set(12)
assert mesh.radio.status()["preamble"] == 12
assert mesh.radio.status()["preamble_auto"] is False
rcfg.preamble.set(0)
assert mesh.radio.status()["preamble"] == 32
assert mesh.radio.status()["preamble_auto"] is True
assert mesh.radio.status()["tx_duty_cycle"] == 50.0
assert mesh.radio.status()["airtime_factor"] == 1.0
assert mesh.radio.status()["cad_enabled"] is True
assert mesh.radio.status()["int_thresh"] == 0
assert mesh.radio.status()["agc_reset_interval"] == 0
rcfg.int_thresh.set(12)
rcfg.agc_reset_interval.set(32)
assert mesh.radio.status()["int_thresh"] == 12
assert mesh.radio.status()["agc_reset_interval"] == 32
rcfg.tx_duty_cycle.set(10.0)
assert mesh.radio.status()["airtime_factor"] == 9.0
rcfg.cad_enabled.set(False)
assert mesh.radio.status()["cad_enabled"] is False
rcfg.rx_power_saving.set("balanced")
assert mesh.radio.status()["rx_power_saving"] == "balanced"
assert mesh.radio.status()["rx_power_saving_rx_us"] > 0
assert mesh.radio.status()["rx_power_saving_sleep_us"] > 0
rcfg.rx_power_saving.set("off")
rcfg.tx_duty_cycle.set(50.0)
rcfg.cad_enabled.set(True)
rcfg.int_thresh.set(0)
rcfg.agc_reset_interval.set(0)
assert mesh.radio.status()["rx_power_saving"] == "off"
assert "config.json" in os.listdir(BASE + "/radio")
battery.set_voltage_mv(3456)
assert battery.voltage_mv() == 3456
clock.set_unix(1700000000)
assert clock.now_seconds() >= 1700000000
sw = util.Hysteresis(3300, 3500, samples=3)
assert not sw.update(3200) and not sw.update(3200) and sw.update(3200)
assert sw.active
q = util.Queue(2)
q.push(1)
q.push(2)
q.push(3)
assert len(q) == 2 and q.pop() == 2
assert util.median([3, 1, 2]) == 2
assert util.average([2, 4, 6]) == 4
assert util.average([]) is None

# Repeater node provisioning with fixed config + autosave.
mesh.reset()
rep = mesh.Repeater("hilltop")
assert rep.name() == "hilltop"
assert rep.config().name.get() == "hilltop"
assert "airtime_factor" not in rep.config().schema()
assert "cad_enabled" not in rep.config().schema()
assert "int_thresh" not in rep.config().schema()
assert "agc_reset_interval" not in rep.config().schema()
rep.private_key(SEED)
rep.set_position(45.5, -122.5)
rep.add_region("#oma")
rep.add_channel("#test")
rep.add_contact("alice", b"\xaa" * 32)
rep.autoadd_config(0x1F)
rep.manual_add_contacts(3)
assert rep.autoadd_config() == 0x1F
assert rep.manual_add_contacts() == 3
assert rep.config().autoadd_config.get() == 0x1F
assert rep.name() == "hilltop"
assert rep.pubkey == rep.runtime.backend.ed25519_public(SEED)
key = hashlib.sha256(b"#oma").digest()[:16]
assert rep.channel("#oma").hash == hashlib.sha256(key).digest()[0]
assert rep.regions == [("#oma", key)]
assert rep.contact("alice").pubkey == b"\xaa" * 32
pub = rep.pubkey

# Reload from persisted config.
mesh.reset()
rep2 = mesh.Repeater("hilltop")
assert rep2.pubkey == pub
assert rep2.name() == "hilltop"
assert rep2.position() == (45.5, -122.5)
assert rep2.autoadd_config() == 0x1F
assert rep2.manual_add_contacts() == 3
assert rep2.channel("#oma") is not None
assert rep2.contact("alice") is not None

# Headless companion shares the radio; message fan-out and global events.
mesh.reset()
comp = mesh.Companion("comp")  # defaults: port=None, ble=False (headless)
assert comp.port is None and comp.ble is False
assert "headless" in comp.status()
comp.ble_pin(654321)
assert comp.ble_pin() == 654321
assert comp.config().ble_pin.get() == 654321
comp.name("my-node")
comp.private_key(SEED)
comp.add_channel("home", psk=b"public shared secret")
assert comp.channel("home") is not None

peer = mesh.Companion("peer")
peer.name("peer")
peer.private_key(bytes(range(32, 64)))
peer.add_channel("home", psk=b"public shared secret")

seen = []
boots = []


@peer.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "home"),
)
def on_home(ctx):
    msg = ctx.source
    seen.append((msg.sender, msg.text, msg.channel))


@mesh.boot
def on_boot():
    boots.append(1)


@mesh.listen(flt.Events.DEVICE_TX)
def on_tx_global(ctx):
    pass


mesh.get_device().simulate_air = True
mesh.get_device().start(0)
comp.send_channel_message("home", "!ping")
mesh.get_device().run_for(2500, step_ms=50)
assert boots == [1]
assert seen == [("my-node", "!ping", "home")], seen

# Message helper surface.
msg = Message("channel", channel_name="home", text="alice: hello", runtime=comp.runtime)
assert msg.sender == "alice" and msg.text == "hello"
assert msg.channel == "home"
msg2 = Message("channel", channel_name="home", text="alice: !ping",
               path=b"\x01\x02", path_hash_size=1)
assert msg2.path_text() == "01 02" and msg2.hops == 2

# Packet helper surface + immutability.
pkt = mesh.Packet(
    mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.GRP_TXT, b"\x2bhello", path=b"\x01\x02"),
    -20, -80, 0,
)
assert pkt.is_flood and pkt.is_group and pkt.hops == 2
assert pkt.payload_type_name == "GRP_TXT"
assert pkt.path_text() == "01 02"
try:
    pkt.raw = b"x"
    raise AssertionError("Packet should be read-only")
except AttributeError:
    pass

for name in ("hilltop", "radio", "comp", "peer", "smoke"):
    clean(name)
try:
    os.rmdir(BASE)
except OSError:
    pass
print("MicroPython simple node API smoke test: OK")
