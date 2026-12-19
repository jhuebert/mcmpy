# mcmpy

**MeshCore MicroPython — a hackable repeater runtime.**

`mcmpy` splits a MeshCore repeater into a small real-time **C kernel** and a
frozen **MicroPython app layer**. The kernel owns the radio-facing hot path and
all protocol state; users extend the repeater with ordinary MicroPython files
and standard APIs (`machine`, `asyncio`, `network`, `ubluetooth`, sensors, ...).

> Status: **v0.2 complete (hardware validation pending), v0.3/v0.4 features landing**. The C kernel, frozen SDK, CPython virtual mesh,
> MicroPython unix-port build, SX1262 driver + kernel radio loop, MicroPython
> radio glue + board profile loader (tested against a simulated SPI radio),
> state snapshots, app supervisor with safe mode, Ed25519/X25519/AES protocol
> crypto + encrypted messaging/adverts, atomic snapshot auto-save, C-side
> event subscriptions, and the MeshCore companion binary protocol over TCP,
> in-memory and BLE transports, optional TLS, per-session ACLs and
> single-companion-connection enforcement, declarative C RX policies, SX1262 low-power duty cycle, signed app
> bundles with rollback + mesh-native bundle distribution, background runtime/
> REPL + opt-in WebREPL, and hardware image build scripts
> (RP2040 kernel `.uf2` builds locally) work today. On-air validation and
> base-firmware OTA are next (see [docs/roadmap.md](docs/roadmap.md)).

## Why this split

- **RAM/flash first.** Contacts, channels/PSKs, dedup, packet queues, timers and
  config live in the C kernel (~24 KB static state). Python gets lightweight
  handles, not shadow copies. The SDK and supervisor are frozen bytecode; user
  apps are small `.mpy` files on LittleFS.
- **Fast path stays fast.** The C kernel parses MeshCore wire frames, dedups,
  appends the repeater hash, computes airtime/forwarding delay and schedules TX
  without Python. Gates run synchronously with a hard time budget; events are
  delivered to async/sync handlers.
- **Apps are just MicroPython.** One small `mcmpy` module exposes decorators,
  core-owned objects, config schemas, timers and CLI commands. The supervisor
  discovers `/apps/*/app.json`, validates manifests/capabilities/channels,
  supports reload/enable/disable and enters safe mode after repeated failed
  boots. Everything else is standard MicroPython.
- **Not a blind clone.** MeshCore wire forwarding is compatible where it
  matters, but pieces that do not make sense in a scriptable MCU runtime can be
  changed or omitted (Radio2/time-sliced radio is deliberately out of v1).

## Quick start (no hardware needed)

Requirements: `gcc`, `make`, `python3`, `git`.

```bash
# C kernel + SDK tests (uses libmcmpy.so via ctypes)
make test-c test-py

# Build MicroPython unix port with _mcmpy + frozen SDK, run smoke test
tools/build_mpy_unix.sh
build/micropython tests/mpy_smoke.py

# See a virtual 3-node mesh with the example apps
python3 tools/sim_demo.py

# Build a hardware image (RP2040 kernel .uf2; ESP32 needs ESP-IDF)
tools/build_image.sh --list
tools/build_image.sh waveshare_rp2040_lora
```

`tools/build_mpy_unix.sh` clones MicroPython (and its submodules) into
`build/micropython-src` on first run, or set `MICROPYTHON_DIR` to reuse a
checkout. Run everything with `make test`.

## What runs by default: nothing

This is intentional. A freshly flashed image contains only MicroPython, the
`_mcmpy` C kernel/module and the frozen `mcmpy` SDK — no `main.py` is
shipped, so the node boots to the serial REPL with the radio uninitialized:
no repeater forwarding, no companion listener, no apps loaded. The firmware
is the platform; the node's personality is whatever `/main.py` you write
(you *are* the firmware configuration). Copy a board profile to the device
(`boards/<id>.json` → `/boards/<id>.json`); `mesh.init_radio()` auto-detects
it (pass an id like `"heltec_v3"` if several are present).

The fundamental API is three node types. Radio bring-up, identity,
persistence (snapshot load + auto-save), channels/contacts and the run loop
are built into the node objects. With a single board profile in `/boards/`
the node initializes the radio itself at `run()` time — the common cases
are one-liners:

```python
import mcmpy as mesh

mesh.Repeater(
    name="hilltop",
    seed=bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"),
    position=(45.5, -122.5),
    regions=["#oma"],
).run_with_repl()
```

Omit `seed=` to autogenerate an identity (it is persisted on first boot, so
it stays stable). Explicit radio control is available when wanted:
`mesh.init_radio()` returns a handle whose `set_settings(...)` /
`set_tx_power(...)` values apply to nodes created afterwards (or pass
`freq_khz=`/`bw_hz=`/`sf=`/`cr=`/`tx_power=` to the node constructor). A
companion is the same shape, declaratively:

```python
mesh.Companion(
    name="my-node",
    seed=bytes.fromhex("..."),
    channels={"home": b"public shared secret", "private": b"only the two of us"},
    contacts=[(bytes.fromhex("aa" * 32), "alice"), (bytes.fromhex("bb" * 32), "bob")],
).run_with_repl()  # TCP by default; transport="ble" for BLE (ESP32 only)
```

And a bot is a node with channel commands:

```python
mesh.Bot(
    name="botnode", channel="home", psk=b"correct horse battery staple",
    commands={"!ping": "pong"},
).run_with_repl()
```

Each node persists to `/config/state.bin` automatically: state loads on
construction and dirty state auto-saves every 30s (including contacts added
later by a connected companion client). The lower-level `Runtime`, the
`Supervisor` app machinery and the example apps under `apps/` remain
available for advanced use, but none of them are needed for the cases above.
BLE needs a `connected` (ESP32) image; the RP2040 `kernel` image has no
WiFi/BLE/TLS. See [docs/api.md](docs/api.md) ("Simple node API").

## Write an app

For custom behaviour beyond the node types above, attach handlers to a node
(`@node.on(...)`, `@node.every(...)`, `node.command(...)`) or use the
module-level default-runtime helpers below. Config/handlers registered on a
node live on its runtime (`node.runtime`).

```python
# /apps/my_app.py
import mcmpy as mesh

HOME = mesh.Channel("home")  # core-owned channel handle; PSK never leaves C

CONFIG = mesh.Config(
    "my_app",
    min_snr=mesh.Float(-12.0),
    topic=mesh.Str("meshcore/home"),
)

@mesh.gate("rx", types=mesh.TXT, channel=HOME, budget_ms=2)
def filter(pkt):
    return mesh.DROP if pkt.snr < CONFIG.min_snr else mesh.PASS

@mesh.on("rx", types=mesh.TXT, channel=HOME)
async def on_message(pkt):
    # A slow await here does not block the C forwarding path.
    mesh.reply(pkt, b"ack")

@mesh.every(seconds=60)
def heartbeat():
    mesh.send(b"alive", payload_type=mesh.RAW_CUSTOM)

@mesh.command("my_app")
def status(args):
    return "min_snr=%s" % CONFIG.min_snr
```

Config is automatically exposed over the CLI/companion command bridge:

```text
> get my_app.min_snr
-12.0
> set my_app.min_snr -10
ok my_app.min_snr = -10.0
```

Try the same code against a virtual mesh on CPython:

```python
from mcmpy.sim import VirtualMesh

sim = VirtualMesh()
a = sim.add_node("alice")
b = sim.add_node("bob")
# register handlers inside `with node:` ...
a.send(b"hello", payload_type=0x0F)
sim.run_for(3000, step_ms=10)
```

## Repository layout

```
include/mcmpy.h        C kernel public API
src/                   portable C kernel (packet, SHA-256, dedup, forwarding, scheduler, state)
micropython/mcmpy/     _mcmpy MicroPython C module + build files
micropython/manifest.py frozen SDK manifest
sdk/mcmpy/             frozen Python SDK (decorators, runtime, config, simulator)
apps/                  example apps (filter, bot, scheduler, MQTT/HA bridge, companion)
boards/                board profiles and image flavors
tests/                 C kernel tests, CPython SDK/simulator tests, MicroPython smoke test
docs/                  architecture, API, companion design, roadmap
tools/                 build helpers
```

## Companion TCP endpoint

`apps/companion_tcp.py` exposes the **MeshCore companion binary protocol**
over TCP — the same framing and command/response codes used by MeshCore
companion TCP devices and OpenHop's `CompanionFrameServer`:

```text
inbound  (app -> radio): 0x3C '<' + u16 LE length + payload
outbound (radio -> app): 0x3E '>' + u16 LE length + payload
```

Supported today: APP_START/SELF_INFO, DEVICE_QUERY/DEVICE_INFO, contacts
(get/add/remove/by-key), channels (get/set, including secrets), device time,
signed self adverts, encrypted direct/group text and channel data, message
sync/pushes (MSG_WAITING, SEND_CONFIRMED, NEW_ADVERT, PATH_UPDATED, binary
responses), binary requests, trace path, radio params/tx power, stats,
battery/storage, custom vars, raw packet send and the CLI command extension
(admin). A separate JSON-lines session (`mcmpy.companion`) remains as an
optional debug front-end.

See [docs/companion.md](docs/companion.md) for details and security notes.

## Design documents

- [Architecture](docs/architecture.md) — kernel/userspace split, ownership, timing, memory.
- [API guide](docs/api.md) — decorators, handles, crypto/messaging APIs, config, commands, snapshots, simulator.
- [Apps and supervisor](docs/apps.md) — app layout, manifest, safe mode, reload/disable.
- [Radio layer](docs/radio.md) — SX1262 HAL/driver/loop and board wiring.
- [Companion services](docs/companion.md) — TCP/in-memory/BLE sessions, MeshCore binary protocol, security notes.
- [Roadmap](docs/roadmap.md) — phases from v0.1 to a hardware repeater runtime.

## License

MIT — see [LICENSE](LICENSE).
