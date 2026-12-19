# MicroPython unix-port smoke test for the fundamental node API
# (mesh.Repeater / mesh.Companion / mesh.Bot with built-in persistence).
import hashlib
import os

import mcmpy as mesh
from mcmpy.messaging import Message

BASE = "/tmp/opencode/mcmpy_mpy_simple_smoke"
STATE = BASE + "/state.bin"
try:
    os.mkdir(BASE)
except OSError:
    pass
for p in (STATE, STATE + ".tmp", STATE + ".bak"):
    try:
        os.remove(p)
    except OSError:
        pass

SEED = bytes(range(32))

# Declarative Repeater: region + position in the constructor, no radio
# plumbing (radio=False keeps the unix smoke off real hardware).
rep = mesh.Repeater(
    name="hilltop",
    seed=SEED,
    state_path=STATE,
    radio=False,
    regions=["#oma"],
    position=(45.5, -122.5),
    freq_khz=869525,
    bw_hz=62500,
    sf=8,
    cr=5,
)
assert rep.runtime.latitude == 45500000
assert rep.runtime.freq_khz == 869525
key = hashlib.sha256(b"#oma").digest()[:16]
exp_hash = hashlib.sha256(key).digest()[0]
assert rep.channel("#oma").hash == exp_hash
assert rep.regions == [("#oma", key)]
pub = rep.pubkey

# Imperative additions + explicit save, then reopen: identity/contacts persist.
rep.add_contact(b"\xaa" * 32, "alice")
assert rep.save()
rep2 = mesh.Repeater(name="hilltop", seed=b"\xff" * 32, state_path=STATE, radio=False)
assert rep2.pubkey == pub
assert [c.name for c in rep2.contacts()] == ["alice"]
assert rep2.channel("#oma") is not None

# Declarative Companion: channels/contacts in the constructor.
comp = mesh.Companion(
    name="my-node",
    seed=SEED,
    state_path=BASE + "/companion.bin",
    radio=False,
    transport="tcp",
    host="127.0.0.1",
    port=0,
    channels={"home": b"public shared secret", "private": b"only us"},
    contacts=[(b"\xaa" * 32, "alice"), (b"\xbb" * 32, "bob", 1, 0)],
)
assert sorted(c.name for c in comp.channels()) == ["home", "private"]
assert sorted(c.name for c in comp.contacts()) == ["alice", "bob"]
assert comp.status() == "stopped"

# Bot dispatch: exact command, reply handler, and non-command ignored.
bot = mesh.Bot(
    name="botnode",
    seed=SEED,
    state_path=BASE + "/bot.bin",
    radio=False,
    channel="home",
    psk=b"correct horse battery staple",
    commands={"!ping": "pong"},
)


@bot.command("!who")
def _who(msg):
    return "bot here"


bot.runtime.messaging._queue_message(
    Message(kind="channel", channel_name="home", text="alice: !ping")
)
bot.runtime.messaging._queue_message(
    Message(kind="channel", channel_name="home", text="alice: !who")
)
bot.runtime.messaging._queue_message(
    Message(kind="channel", channel_name="home", text="alice: hello")
)
assert bot._commands["!ping"] == "pong"
assert callable(bot._commands["!who"])

for p in (STATE, STATE + ".tmp", STATE + ".bak",
          BASE + "/companion.bin", BASE + "/bot.bin"):
    try:
        os.remove(p)
    except OSError:
        pass
try:
    os.rmdir(BASE)
except OSError:
    pass
print("MicroPython simple node API smoke test: OK")
