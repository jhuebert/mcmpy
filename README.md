# mcmpy

**MeshCore MicroPython — a hackable MeshCore runtime.**

`mcmpy` splits a MeshCore node into a portable **C kernel** and a frozen
**MicroPython SDK**. A device has one global SX1262 radio and can run multiple
logical nodes (one `Repeater` plus multiple `Companion`s, including headless
bots/sensors) sharing that radio. Each node owns its identity, channels,
contacts and persistent config; RX frames fan out to every node and nodes
behave independently.

> Status: **v0.3 SDK redesign (hardware validation pending)**. C kernel,
> multi-kernel `_mcmpy` module, SX1262 driver/radio loop, crypto/messaging,
> companion binary protocol (TCP/BLE/TLS/ACL), persistence, signed app
> bundles, mesh bundle distribution, policies, REPL/WebREPL and hardware image
> build scripts work. See [docs/roadmap.md](docs/roadmap.md).

## Why this split

- **RAM/flash first.** Device services are global (`radio`, `clock`,
  `battery`); nodes have dynamic Python state and per-node kernel handles
  allocated only when created. User apps are small files on LittleFS; the SDK
  is frozen bytecode.
- **Fast path stays fast.** The C kernel parses MeshCore frames, dedups,
  forwards and schedules TX without Python. Gates run synchronously with a
  time budget; async handlers run as tasks.
- **Config is first-class.** Generic `Config` objects are typed, schema-backed
  persistent documents (fields are handles: `cfg.min_snr.get()/set()/schema()`)
  and fixed core node configs (`RepeaterConfig`/`CompanionConfig`) own the
  node state schema. Autosave is on by default.
- **Small core, user code owns policy.** The SDK ships generic utilities
  (`mcmpy.util`: rate limiter, hysteresis, bounded queue, median, jitter) and
  optional async network helpers (`mcmpy.net`, `mcmpy.mqtt`), not feature
  objects. Bots, filters, battery gates, mesh clock sync, MQTT observers and
  Home Assistant bridges are ordinary app code.

## Quick start (no hardware needed)

Requirements: `gcc`, `make`, `python3`, `git`.

New here? See [docs/quickstart.md](docs/quickstart.md) for the streamlined
prebuilt-firmware -> flash/deploy -> `main.py` -> companion-client flow
(`tools/deploy.sh`, `templates/`, `tools/companion_ping.py`).

```bash
# C kernel + SDK tests (uses libmcmpy.so via ctypes)
make test-c test-py

# Build MicroPython unix port with _mcmpy + frozen SDK, run all smoke tests
MICROPYTHON_DIR=/path/to/micropython make test-mpy

# Virtual mesh demo
python3 tools/sim_demo.py

# Hardware image build (RP2040 kernel .uf2; ESP32 needs ESP-IDF)
tools/build_image.sh --list
tools/build_image.sh waveshare_rp2040_lora

# Deploy a prebuilt/built image + main.py to a board
tools/deploy.sh waveshare_rp2040_lora --main templates/main_repeater.py
```

`tools/build_mpy_unix.sh` clones MicroPython into `build/micropython-src` on
first run, or set `MICROPYTHON_DIR` to reuse a checkout. Run everything with
`make test`.

## What runs by default: nothing

A freshly flashed image contains only MicroPython, the `_mcmpy` C module and
the frozen `mcmpy` SDK — no `main.py` is shipped. The node boots to the serial
REPL with the radio uninitialized; `/main.py` is the node's personality. Board
profiles are frozen into each image at build time (`tools/build_image.sh
<board>`), so no `/boards/<id>.json` file needs to be copied to the device; a
single `/boards/*.json` file still overrides it for custom boards.

The fundamental API is `Repeater` and `Companion`, both extending abstract
`BaseNode`. Radio tuning is device-global:

```python
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

rConfig = mesh.RepeaterConfig("rpt_config")
rpt = mesh.Repeater(rConfig)
if rConfig.is_empty():
    rpt.name("hilltop")
    rpt.private_key(bytes.fromhex("..."))
    rpt.set_position(45.5, -122.5)
    rpt.add_region("#oma")
    rpt.add_channel("#test")

@rpt.gate("forward")
def forward_gate(pkt):
    return mesh.DROP if pkt.snr < -15.0 else mesh.PASS

app_cfg = mesh.Config(
    "app_settings",
    min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold"),
)

mesh.run()  # or mesh.run_with_repl(); setup above is ordinary top-to-bottom code
```

A companion (TCP port, BLE, or headless with the default
`port=None, ble=False`) uses the same fixed-config/template shape. TCP/BLE
servers start and stop automatically with the node. There is no `Bot` node
type: a bot is a headless `Companion` with message handlers. **Multiple
companions and one repeater may be created on the same device**; each RX frame
is fanned out to all nodes through the shared radio.

```python
cConfig = mesh.CompanionConfig("c1_config")
c1 = mesh.Companion(cConfig, port=5000, ble=False)
if cConfig.is_empty():
    c1.name("c1")
    c1.private_key(bytes.fromhex("..."))
    c1.add_channel("home", psk=b"correct horse battery staple")
    c1.add_contact("alice", bytes.fromhex("aa" * 32))

bot = mesh.Companion(mesh.CompanionConfig("bot_config"))  # headless defaults
bot.add_channel("#test")

@bot.on("message", channel="#test")
def on_test(msg):
    if (msg.text or "").strip().lower() == "!ping":
        msg.reply("pong")
```

Config is independent and generic: it can be used standalone for user
settings, has typed field handles (`get/set/schema`), validates `min/max`,
and autosaves by default (dirty state is flushed at node/device start, on
mutations, and clean stop; explicit `.save()` is only for immediate durability
or standalone configs). Node state is persisted in its `RepeaterConfig` /
`CompanionConfig` file (default `/config/<name>.json`). Messages/packets/queues
are RAM-only and never written to flash.

## Device-level vs node-level API

Device-wide events and timers live on `mesh`:

```python
@mesh.boot
def start(): ...
@mesh.every(seconds=5)
def tick(): ...
@mesh.on("rx")        # every parsed RX frame, shared read-only Packet
def capture_rx(pkt): ...
@mesh.on("tx")
def capture_tx(pkt): ...
@mesh.on("advert")    # verified/unverified Advert (attribute + dict access)
def clock_sync(adv): ...
```

Node-local behaviour lives on the node:

```python
@node.on("message", channel="#test", kind="channel")
def on_msg(msg):
    # msg.sender, msg.text (body without "sender: "), msg.channel, msg.hops, msg.path_text()
    msg.reply("pong")
@node.gate("forward", budget_ms=2)   # or gate("rx")
def filter(pkt): return mesh.PASS
@node.command("interval", role="admin")
def set_interval(args): ...
```

`gate("forward")` can inspect a node-local read-only packet view with
decrypted fields (`pkt.channel`, `pkt.sender`, `pkt.text`, plus `pkt.region`
and raw `channel_hash`, `src_hash`, `hops`, `path`, `path_hash_size`,
`payload_len`, `snr`, `rssi`). Content fields exist when this node has the
matching channel key; direct-routed group traffic is not decrypted for content
rules. Gates return `mesh.PASS`, `mesh.DROP`, or `mesh.FORWARD` (terminal
allow). `gate("rx")` drops local processing/forwarding; `gate("forward")`
skips relaying while local handlers still run.

Commands use string roles: `@node.command("x", role="admin")`,
`roles=("admin", "operator")`, or no role for any command-capable caller.

## Write an app / examples

The Supervisor/apps machinery (`mcmpy.supervisor`, `/apps/*/app.json`) remains
available as an advanced option, but simple nodes do not need it.
`docs/examples.md` contains focused examples for:

- `#test` chat bot companion
- battery-gated repeater
- mesh clock sync from signed adverts
- hard-coded forwarding filters (full MeshCore filter input coverage)
- CLI commands that update typed config / runtime state
- MQTT observer (user app; not baked into firmware)
- Home Assistant send/receive over MQTT
- web server + ESP32 mDNS hostname
- sensor telemetry companion
- repeater + private ops companion sharing one radio
- client-controlled GPIO companion
- MQTT command bridge and GPS/NTP time beacon

MicroPython networking notes: WiFi/`network` is ESP32/port-specific
(RP2040 Waveshare kernel image has no WiFi/BLE); connected images freeze the
standard micropython-lib networking bundle (`umqtt.simple`/`umqtt.robust`,
`ntptime`, `webrepl`, `requests`); the optional async helpers
`mcmpy.net` (`connect_wifi`, `sync_time`, `hostname`) and `mcmpy.mqtt`
(`Client` with async connect/subscribe/next_message and QoS 0 publish) are
available for non-blocking bridges; ESP32 has mDNS hostname responder/`.local`
queries built in; web servers can use `asyncio.start_server`.

## Advanced Runtime API

The legacy `Runtime` API (`with rt:` + module-level `@mesh.on/@mesh.every`,
`rt.step()`, `VirtualMesh`) remains for tests, the simulator and custom
multi-app setups. `Runtime` is also the escape hatch behind `node.runtime`.
See [docs/api.md](docs/api.md) for both surfaces and [docs/examples.md](docs/examples.md).
