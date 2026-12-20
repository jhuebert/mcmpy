# mcmpy

**MeshCore MicroPython — a hackable MeshCore runtime.**

`mcmpy` splits a MeshCore node into a portable **C kernel** and a frozen
**MicroPython SDK**. A device has one global SX1262 or LR1110 radio and can
run multiple logical nodes (one `Repeater` plus multiple `Companion`s,
including headless bots/sensors) sharing that radio. Each node owns its
identity, channels, contacts and persistent config; RX frames fan out to
every node and nodes behave independently.

> Status: **v0.3 SDK redesign (hardware validation pending)**. C kernel,
> multi-kernel `_mcmpy` module, SX1262 + LR1110 drivers/radio loop,
> crypto/messaging, companion binary protocol (TCP/BLE/TLS/ACL), persistence,
> policies, REPL and hardware image build scripts work (MicroPython is pinned
> by `micropython.version` and updated by Renovate). Supported profiles
> include Heltec V3/V4/V4.2/V4.3/V4-R8, Seeed XIAO ESP32-S3 + Wio-SX1262,
> Seeed T1000-E (nRF52840 + LR1110) and Waveshare RP2040-LoRa. Legacy
> Supervisor/app-bundle surfaces have been removed. See
> [docs/roadmap.md](docs/roadmap.md).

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

# Hardware image build (RP2040 kernel .uf2; ESP32 needs ESP-IDF; nRF uses Arm GCC)
tools/build_image.sh --list
tools/build_image.sh waveshare_rp2040_lora

# Deploy a prebuilt/built image + main.py to a board
tools/deploy.sh waveshare_rp2040_lora --main templates/main_repeater.py
```

`tools/build_image.sh` clones the exact MicroPython tag from
`micropython.version` into `build/micropython-src` on first run, or set
`MICROPYTHON_DIR` to reuse a checkout at that tag (a mismatched tag is
rejected). Renovate tracks the MicroPython GitHub release via `renovate.json`.
Run everything with `make test`.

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
or standalone configs). Config files are flat JSON key/value objects (no
wrapper/header): unknown/deleted keys are ignored on load and dropped on the
next save, new fields get defaults and are written, and `Bytes` values are hex
strings. Node state is persisted in its `RepeaterConfig` / `CompanionConfig`
file (default `/config/<name>.json`). Messages/packets/queues are RAM-only and
never written to flash.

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

There is no Supervisor or app-bundle layer: nodes are ordinary Python in
`/main.py` plus any helper files you copy to LittleFS. `docs/examples.md`
contains focused examples for:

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

Runnable examples live in `examples/`:
- `examples/room_server.py` — MeshCore-compatible room server built as a
  headless `Companion(..., adv_type=ADV_TYPE_ROOM)`: room login, 32-post ring,
  signed post pushes/ACK sync, room admin CLI (`room.post`, RF CLI commands).
- `examples/bbs.py` — lightweight persistent direct-message BBS bot with
  `post` / `read` / `latest` / `del` commands over contact DMs.
- `examples/python_cli.py` — registers an admin-only `py` CLI command that
  evals/execs MicroPython in a persistent namespace via the companion
  `RUN_CLI_COMMAND` extension (or `node.run_command`); works on a Repeater too.

MicroPython networking notes: WiFi/`network` is ESP32/port-specific
(RP2040 Waveshare kernel image has no WiFi/BLE; nRF52840/T1000-E connected
images are BLE-only); connected ESP32 images freeze the standard
micropython-lib networking bundle (`umqtt.simple`/`umqtt.robust`, `ntptime`,
`webrepl`, `requests`); the optional async helpers
`mcmpy.net` (`connect_wifi`, `sync_time`, `hostname`) and `mcmpy.mqtt`
(`Client` with async connect/subscribe/next_message and QoS 0 publish) are
available for non-blocking bridges; ESP32 has mDNS hostname responder/`.local`
queries built in; web servers can use `asyncio.start_server`.

## Hardware images and measured footprints

Prebuilt firmware is built by `.github/workflows/firmware.yml` for RP2040,
ESP32-S3 and nRF52840 profiles. `tools/build_image.sh --list` shows every
profile; each image freezes the selected `boards/<id>.json` profile.

Connected-image measurements from a clean build with pinned MicroPython
`v1.29.0` (ESP32 via ESP-IDF `v5.4.2`, Arm GCC 14.2.1 for nRF52840):

| Board | Artifact | Flash app used / free | Static RAM used / free |
|---|---|---|---|
| `xiao_s3_wio` | `mcmpy-xiao_s3_wio-connected.bin` (2,068,144 B full image) | 2,002,608 / 1,143,120 B (of 3 MiB factory app) | DIRAM 148,811 / 192,949 B (of 341,760 B); IRAM 16,383 / 1 B (of 16,384 B) |
| `heltec_v42` | `mcmpy-heltec_v42-connected.bin` (2,013,568 B full image) | 1,948,032 / 2,246,272 B (of 4 MiB factory app) | DIRAM 145,367 / 196,393 B (of 341,760 B); IRAM 16,383 / 1 B (of 16,384 B) |
| `t1000e` | `mcmpy-t1000e-connected.uf2` (997,888 B) | 498,716 / 209,892 B (of 708,608 B / 0xAD000 app slot) | data+bss 6,276 B used of 204,800 B app RAM (198,524 B free; 8 KiB stack + 190,332 B GC heap) |

For ESP32 boards, "full image" includes bootloader and partition table and
the connected image is `micropython.bin` at offset `0x10000`; the remaining
flash becomes LittleFS at runtime. For `t1000e`, the app slot is
`0x27000-0xD4000`, followed by a 128 KiB LittleFS partition
(`0xD4000-0xF4000`) and a 48 KiB UF2 bootloader.

The internal engine behind the device/node API lives in `mcmpy._runtime` and
is used by tests and the CPython/simulator backend; it is not part of the
public SDK surface. See [docs/api.md](docs/api.md) and
[docs/examples.md](docs/examples.md).
