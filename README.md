# mcmpy

**MeshCore in MicroPython: a fast C kernel, hackable Python nodes, one radio.**

mcmpy turns supported LoRa boards into MeshCore nodes you program in ordinary
MicroPython. A small portable C kernel owns the radio fast path and protocol
state; a frozen `mcmpy` SDK gives you `Repeater` and `Companion` nodes, typed
configuration, device services and decorators. Your node is just `/main.py`
plus any helper files you copy to LittleFS.

One radio can run a repeater, multiple companions and headless bots or sensors
at the same time. Every received frame fans out to each node, and each node
decides what to decrypt, handle or forward. Underneath, nodes speak MeshCore
wire framing and the MeshCore companion protocol over TCP and BLE, so existing
MeshCore clients and other nodes can join the same mesh.

## Why it is fun

- **Small things are tiny.** A repeater is a config object and a node. A
  companion is the same shape with `port=5000` or `ble=True`. A bot is a
  `Companion` with no network endpoint at all.
- **Advanced things are still just Python.** Filter forwarding by SNR, channel,
  sender, text or path length. Add admin commands, typed settings, event
  observers, MQTT bridges, WiFi endpoints and custom telemetry with decorators
  and ordinary functions.
- **One radio, many personalities.** Run a repeater next to a companion, keep
  a private ops channel local while the repeater forwards everything else, or
  put a room server and a sensor on the same board.
- **MeshCore protocol compatibility.** Packet framing, adverts, encrypted group
  and direct messaging, ACKs, path discovery and the companion binary protocol
  are implemented over RF, TCP and BLE.
- **No hardware needed to explore.** The test suite drives the same C kernel
  from CPython through ctypes and a deterministic virtual mesh, so you can
  build and test nodes on your laptop before flashing anything.
- **Built for MCUs.** Protocol state, dedup, forwarding decisions, airtime and
  delay scheduling live in C. User apps stay small on LittleFS; there is no
  app bundle or Supervisor layer to fight.

## A repeater is this small

```python
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

cfg = mesh.RepeaterConfig("hilltop")
rpt = mesh.Repeater(cfg)
if cfg.is_empty():
    rpt.name("hilltop")
    rpt.admin_password("change-me")

mesh.run()
```

That is a working MeshCore repeater. Identity is generated and persisted on
first boot if you do not supply a private key. The repeater core owns its
advert schedule: zero-hop adverts every 120 seconds, flood adverts every 47
hours and none on boot. Change the frequency, region and admin password for
your deployment.

## A companion adds a network endpoint

```python
import mcmpy as mesh
from mcmpy import net, radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)
net.configure(sta_ssid="...", sta_password="...")  # ESP32 connected images

cfg = mesh.CompanionConfig("gateway")
comp = mesh.Companion(cfg, port=5000, ble=True)
if cfg.is_empty():
    comp.name("gateway")

mesh.run()
```

The TCP and BLE servers start and stop automatically with the node; there is
no server setup or boot handler to write. Connect a MeshCore mobile app over
BLE, or `meshcore-cli`, `meshcore_py` or any companion client over TCP:

```bash
python3 tools/companion_ping.py <device-ip> --port 5000
```

`net.configure(...)` can bring up WiFi STA, AP or both on ESP32 connected
images. For untrusted networks, pass `tls_cert`/`tls_key`, set `read_only`,
`allow_secrets` or `idle_timeout_s`, or use the lower-level `SessionACL`
server API.

## A bot is a Companion with no socket

```python
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

cfg = mesh.CompanionConfig("pingbot")
bot = mesh.Companion(cfg)              # port=None, ble=False by default
if cfg.is_empty():
    bot.name("pingbot")
    bot.add_channel("#test")

@bot.on("message", channel="#test")
def on_test(msg):
    if (msg.text or "").strip().lower() == "!ping":
        msg.reply("pong")

mesh.run()
```

Companions never auto-advertise. Call `send_advert()` when you want one, or
let a client request it. For a sensor, set `node.telemetry_lpp` to CayenneLPP
bytes and the built-in telemetry responder does the rest.

## Make it clever

### Filter forwarding in Python

```python
@rpt.gate("forward", budget_ms=1)
def filter(pkt):
    if pkt.channel == "#weather" and pkt.sender == "WeatherStation":
        return mesh.FORWARD            # terminal allow
    if pkt.is_flood and pkt.hops >= 3:
        return mesh.DROP
    if pkt.channel == "#test" and pkt.snr < -12.0:
        return mesh.DROP
    return mesh.PASS
```

Forward gates run synchronously with a hard time budget. They see raw packet
fields always, plus decrypted `channel`, `sender` and `text` when the node has
the channel keys. `DROP` skips forwarding but local handlers still run;
`gate("rx")` drops local handling too. Return `PASS`, `DROP` or `FORWARD`.

### Share the radio with a private ops channel

```python
ops_cfg = mesh.CompanionConfig("edge-ops")
ops = mesh.Companion(ops_cfg)          # headless, co-located with the repeater
if ops_cfg.is_empty():
    ops.name("edge-ops")
    ops.add_channel("ops", psk=bytes.fromhex("00112233445566778899aabbccddeeff"))

OPS_HASH = ops.channel("ops").hash

@rpt.gate("forward")
def keep_ops_local(pkt):
    return mesh.DROP if pkt.channel_hash == OPS_HASH else mesh.PASS

@ops.on("message", channel="ops")
def ops_console(msg):
    if (msg.text or "").strip() == "status":
        msg.reply("all quiet")
```

The repeater never relays the private ops channel, while the headless
companion on the same radio still decrypts and handles it. That is the
multi-node model in one example.

### Typed settings and admin CLI commands

```python
settings = mesh.Config(
    "edge_settings",
    interval=mesh.Int(60, min=5, max=3600),
    label=mesh.Str("edge", max_len=16),
)

@rpt.command("interval", role="admin")
def set_interval(args):
    try:
        settings.interval.set(int(args.strip()))
    except ValueError:
        return "usage: interval <5..3600>"
    return "interval=%d" % settings.interval.get()
```

`Config` fields are typed handles with validation and schema metadata. Changes
autosave to flat JSON atomically, and constructing a config writes nothing.
Commands are exposed through the companion CLI extension when the companion is
created with `admin=True`, and through `node.run_command()`. Roles are named
strings (`role="admin"`, `roles=("admin", "operator")`); the repeater admin
password defaults to `"password"`, so change it.

### Watch the whole device and bridge outside the mesh

```python
from mcmpy import battery

@mesh.every(seconds=30)
def battery_tick():
    print("battery:", battery.voltage_mv(), "mV")

@mesh.on("advert")
def heard_advert(adv):
    if adv.verified:
        print(adv.name, adv.snr)
```

Device-wide `@mesh.on("rx")`, `@mesh.on("tx")` and `@mesh.on("advert")`
handlers see shared immutable packets and adverts. Global services include
`radio`, `clock`, `battery`, optional `net` and `mqtt` helpers, and small
utilities in `util` (rate limiter, hysteresis, bounded queue, median, jitter).
The recipes in [docs/examples.md](docs/examples.md) build an MQTT observer, a
Home Assistant bridge, a web status page, mesh clock sync, a battery-gated
repeater and more.

## Ready-to-run examples

| Path | What it demonstrates |
|---|---|
| [`templates/main_repeater.py`](templates/main_repeater.py) | Basic MeshCore repeater starter |
| [`templates/main_companion.py`](templates/main_companion.py) | Basic TCP/BLE companion starter |
| [`templates/main_repeater_companion.py`](templates/main_repeater_companion.py) | Repeater and companion sharing one radio |
| [`templates/main_repeater_remote_admin.py`](templates/main_repeater_remote_admin.py) | Password-gated remote admin commands |
| [`examples/room_server.py`](examples/room_server.py) | MeshCore-compatible room server with login, posts, signed pushes and CLI |
| [`examples/bbs.py`](examples/bbs.py) | Persistent direct-message BBS bot |
| [`examples/python_cli.py`](examples/python_cli.py) | Admin-only MicroPython `py` command over the companion CLI |

Templates run at top level and can be copied straight to `/main.py`.

## Try it without hardware

Requirements are `gcc`, `make`, `python3` and `git`.

```bash
git clone https://github.com/jhuebert/mcmpy.git
cd mcmpy
make test-c test-py
```

That runs the C kernel and driver tests, then exercises the Python SDK through
ctypes and the virtual mesh. The full `make test` gate also builds the
MicroPython unix port and runs the frozen-SDK smoke tests.

## Flash a board

Prebuilt firmware images are attached to GitHub releases. You can also build
locally and deploy a starter `main.py`:

```bash
tools/build_image.sh --list
tools/build_image.sh waveshare_rp2040_lora
tools/deploy.sh waveshare_rp2040_lora --main templates/main_repeater.py
```

ESP32 builds need ESP-IDF exported; the full walkthrough, per-board port
notes, WiFi/BLE checks and client connection steps are in
[docs/quickstart.md](docs/quickstart.md). Board profiles are frozen into the
image, so no `/boards` file is needed on the device. A single
`/boards/<id>.json` file can still override the embedded profile.

## How it fits together

- **C kernel:** portable C owns identity keys, contacts, channels and PSKs,
  KV, dedup, forwarding policy, outbound queue, timers, event ring and stats.
  No hidden clock or hot-path allocation. See
  [docs/architecture.md](docs/architecture.md).
- **Radio layer:** SX1262 and LR1110 drivers sit behind one HAL and radio loop,
  with board profiles for SPI pins, RF switches, FEM truth tables, PA limits
  and battery ADC calibration. See [docs/radio.md](docs/radio.md).
- **Frozen SDK:** `Repeater`, `Companion`, `Config`, `Packet`, `Message` and
  device decorators live in `sdk/mcmpy/` and are frozen into firmware. The
  daily edit loop is your `/main.py` on LittleFS. See [docs/api.md](docs/api.md).
- **Companion protocol:** binary MeshCore framing, encrypted messaging, ACKs,
  adverts, path discovery, telemetry, pushes, TCP/BLE transports, TLS and ACLs
  live in [docs/companion.md](docs/companion.md).
- **Persistence:** core node state and typed config are saved atomically as
  flat JSON; packets, inboxes, pending ACKs, dedup caches, session state and
  stats stay in RAM. See [docs/api.md](docs/api.md) for the memory model.

## Documentation

| I want to... | Start here |
|---|---|
| Build, flash, deploy and connect a client | [docs/quickstart.md](docs/quickstart.md) |
| Use the SDK API and decorators | [docs/api.md](docs/api.md) |
| Copy focused recipes for bots, filters, MQTT, telemetry and more | [docs/examples.md](docs/examples.md) |
| Understand companion commands, pushes, TCP/BLE, TLS and ACLs | [docs/companion.md](docs/companion.md) |
| Work on radio drivers and board profiles | [docs/radio.md](docs/radio.md), [boards/README.md](boards/README.md) |
| Understand layers, ownership rules and memory model | [docs/architecture.md](docs/architecture.md) |
| Check status, hardware validation and scope | [docs/roadmap.md](docs/roadmap.md) |

## Hardware images and measured footprints

Board profiles cover Heltec V3/V4/V4.2/V4.3/V4-R8, Seeed XIAO ESP32-S3 with
Wio-SX1262, Seeed T1000-E (nRF52840 + LR1110) and Waveshare RP2040 LoRa. Run
`tools/build_image.sh --list` for every target and image flavor (`kernel` or
`connected`). ESP32 connected images include WiFi/BLE/TLS and the frozen
micropython-lib networking bundle; nRF52840 connected images are BLE-only;
the RP2040 kernel image has no network stack.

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

## Status and scope

mcmpy is in active development. Wire framing and companion protocol interop
with MeshCore are compatibility targets; full MeshCore feature parity is not.
Current hardware validation status, remaining work and deliberate exclusions
live in [docs/roadmap.md](docs/roadmap.md).
