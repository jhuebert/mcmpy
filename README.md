# mcmpy

**A complete MeshCore node platform for ESP32 LoRa boards: browser-based manager, installable apps, and hackable MicroPython nodes.**

mcmpy turns supported ESP32-S3 LoRa boards into MeshCore nodes you can manage
from a browser and extend in ordinary MicroPython. A portable C kernel owns the
radio fast path and protocol state, a frozen `mcmpy` SDK provides `Repeater`,
`Companion` and device services, and firmware includes a built-in offline
manager for files, apps and shared WiFi and LoRa settings.

One radio can run a repeater, multiple companions, and headless bots or
sensors at the same time. Every received frame fans out to each node, and each
node decides what to decrypt, handle or forward. Underneath, nodes speak
MeshCore wire framing and the companion protocol over TCP and BLE, so existing
MeshCore clients and other nodes can join the same mesh.

<p align="center">
  <img src="docs/images/manager/apps.png" alt="mcmpy manager showing installed apps" width="360">
  <img src="docs/images/repeater/home.png" alt="mcmpy Repeater home dashboard" width="360">
  <img src="docs/images/companions/companions.png" alt="mcmpy Companions companion manager" width="360">
</p>

## What you can do

- **No command line needed for normal use.** Flash a board image, open the
  built-in manager over WiFi, and install apps from a zip.
- **Enable and manage apps from your phone or desktop.** Several standalone
  apps can run together on one shared radio, each with private configs and
  nodes, and apps are enabled or disabled on reboot. Install, update, back up,
  restore, roll back and uninstall apps from the manager.
- **Use apps that are ready to run.** Repeater, Companions, Bots, the BBS,
  Observer and Stats are installable bundles with first-party web consoles,
  plus focused starter examples under `examples/`.
- **Configure WiFi and LoRa once.** Manager mode owns shared WiFi settings and
  mode (AP only, STA only with fallback AP, or AP + STA) plus the global LoRa
  radio config (frequency, bandwidth, SF, CR, TX power, preamble, TX duty
  cycle, CAD/LBT and safe RX power saving presets), and apps reuse them.
- **Tune power for solar and battery nodes.** Device-wide power settings
  control CPU frequency and tickless light sleep, idle loop cadence, BLE
  timing and modem sleep, WiFi power-save/TX power, and RX power saving/gain.
  The `wifi_auto_stop` switch lets WiFi stop after 120 seconds idle while
  network-required apps keep WiFi up. Admin CLI can toggle WiFi and configure
  STA/AP modes remotely.
- **Build your own app.** Write Python with the mcmpy SDK, package it as a zip,
  and install it from the manager.
- **Share one radio across nodes.** Run a repeater next to a companion, keep a
  private channel local, or add a sensor or bot with no network endpoint.
- **Works offline.** Manager, launcher and app assets are served by the device,
  with no CDN or internet connection required. The built-in launcher on port
  `80` is the station home while apps run, linking to every running app web UI
  and sharing the same password, profile menu and chrome.

## Quick start

The full walkthrough is in the [user guide](docs/user-guide.md). The short
version:

1. **Download the release files.** Pick the firmware for your board and the
   app zips you want.
2. **Flash the firmware** over USB. Normal updates keep `/config` and installed
   apps. ESP32 boards use serial flashing.
3. **Open manager mode.** Join the `mcmpy-manager` access point with passphrase
   `mcmpy-setup`, then open `http://192.168.4.1/`.
4. **Create the manager password**, then open **Device** to save your home
   WiFi network and choose the WiFi mode. Reboot and reach the manager at its
   new IP address.
5. **Open Apps**, choose **Install app**, pick a zip, enable it, and reboot.
   The device opens the launcher at `http://<device-ip>/` with links to running
   apps. Apps use 100-port blocks: Repeater at `http://<device-ip>:8000/`,
   Companions at `:8100/`, Bots at `:8200/`, BBS at `:8300/`, Observer at
   `:8400/`, Stats at `:8500/`, AI Chat at `:8600/` and Companion Client at
   `:8700/`. An app manifest declares its optional web UI `port`; headless apps
   appear without a link. One shared manager-owned password and SSO cookie cover
   manager, launcher and all apps.

## Manager mode

Firmware includes manager mode as a built-in fallback when no app is enabled or
an app needs recovery. It owns files, apps, shared WiFi and shared LoRa radio
settings while it is running, and never runs at the same time as enabled apps.
The built-in read-only **launcher** runs on the same port (`80`) while enabled
apps run, lists the running apps and links to their web UIs, and is the page
manager opens after rebooting into apps. Apps are standalone
packages: enabling any number of them starts them together on the next boot,
each with its own configs, module namespace and nodes. An app that fails to
start is cleaned up and skipped, and repeated failures quarantine only that
app.

- **Apps**: install bundles, enable or disable apps, back up app files plus
  configs, restore backups, or uninstall with an option to keep or delete
  configs.
- **Files**: browse one filesystem root, including `/apps` and `/config`.
  Upload files or folders, edit text files, create folders, extract or download
  zips, and copy, move or delete items in bulk.
- **Device**: board and software details, storage usage, firmware OTA upload
  and rollback, manager password and reboot.
- **WiFi**: shared WiFi mode, setup access point, home network settings,
  station modem sleep (default Min modem sleep) and WiFi TX power.
- **LoRa**: shared radio tuning, TX duty cycle, CAD/LBT, RX power saving and
  RX boosted gain, applied live to the radio hardware and to every node.
- **Power**: device-wide CPU, tickless light sleep, idle tick, BLE timing/TX
  power/modem sleep and WiFi-stop settings with Plugged in, Battery, Minimum
  power, Fast response and Max performance presets plus automatic Custom
  matching, and network-required apps holding WiFi up while they run.
- **Recovery and return**: apps with a UI offer **Return to manager** in the
  shared profile menu, and redirect to manager mode automatically after the
  reboot. Manager mode also wins when no enabled app can start, startup with
  no enabled app, or the board recovery button gesture.

## Ready-to-run apps

Apps are standalone packages in [`apps/`](apps/) with an `app.json` manifest,
`__init__.py` and an entry module defining `setup(app)`. Release zips are
published with firmware images. See [`apps/README.md`](apps/README.md) for the
app format, `AppContext`, packaging tool and authoring guidance.

| App | What it does |
|---|---|
| [`apps/repeater/`](apps/repeater/README.md) | Repeater console on `8000` with identity, forwarding, filters, traffic and diagnostics |
| [`apps/companions/`](apps/companions/README.md) | Companion manager on `8100` for multiple companions, TCP/BLE endpoints and adverts |
| [`apps/bot/`](apps/bot/README.md) | Named local channel bots with regex rules, reply substitutions, pacing and a web UI on `8200` |
| [`apps/bbs/`](apps/bbs/README.md) | Direct-message BBS with accounts, rooms, Mail, blocking, moderation and an operator web console on `8300` |
| [`apps/observer/`](apps/observer/README.md) | Receive-only observer on `8400` with six MQTT/WebSocket uplinks and passive neighbour publication |
| [`apps/stats/`](apps/stats/README.md) | Read-only device and kernel diagnostics dashboard on `8500` for system, memory, flash, radio, network, traffic and resource usage |
| [`apps/aichat/`](apps/aichat/README.md) | Headless channel AI companion on `8600` with an OpenAI-compatible model, tool-calling turns, bounded memory and relative wake-ups |
| [`apps/companion_client/`](apps/companion_client/README.md) | Chat-first browser client on `8700` for local companions, through an in-process session with no client storage |

Focused starter example app packages live under [`examples/`](examples/):
`repeater`, `companion_ble`, `companion_tcp` and `python_cli`.

App configs are scoped by app id under `/config/apps/<id>/`, so apps do not
collide. Device-wide LoRa, network, power and manager settings stay directly
under `/config/` and are managed in manager mode. Any number of enabled apps run
together, each unaware of the others and unable to reach another app's nodes;
shared platform services such as WiFi start on demand and are shared safely.

## How updates work

- **App updates** use the same **Install app** flow with a newer zip for the
  same app id. The existing `/config/apps/<id>/` directory is kept and the
  replaced app files are removed. If the enabled app changed, reboot when
  prompted. Take a manager backup first if you may need to restore the older
  app files and configs.
- **Backup and restore** exports app files and configs in one zip. Restoring
  replaces the app and config tree after a secrets warning.
- **Firmware updates** can be installed from **Device -> Firmware** in manager
  mode using the board's `.ota` release file. The image streams into the
  inactive OTA slot, is verified, and boots on the next reboot; the previous
  slot stays available for rollback. You can also flash the USB `.bin` image
  over serial without erasing to preserve `/config` and installed apps. The
  manager UI is part of the firmware, so it updates with the image.
- Moving an older non-OTA layout to the OTA partition table requires one USB
  flash with erase. Back up apps and configs first, then restore them after
  flashing; later USB and OTA updates preserve LittleFS.

## Supported boards

Run `tools/build_image.sh --list` for the current board matrix. Board profiles
and radio details live in [boards/README.md](boards/README.md) and
[docs/radio.md](docs/radio.md).

| Board | Hardware | USB image | OTA package |
|---|---|---|---|
| `xiao_s3_wio` | Seeed XIAO ESP32-S3 + Wio-SX1262 | `mcmpy-xiao_s3_wio.bin` | `mcmpy-xiao_s3_wio.ota` |
| `heltec_v3` | Heltec WiFi LoRa 32 V3 | `mcmpy-heltec_v3.bin` | `mcmpy-heltec_v3.ota` |
| `heltec_v4` | Heltec V4 | `mcmpy-heltec_v4.bin` | `mcmpy-heltec_v4.ota` |
| `heltec_v42` | Heltec V4.2 | `mcmpy-heltec_v42.bin` | `mcmpy-heltec_v42.ota` |
| `heltec_v43` | Heltec V4.3 | `mcmpy-heltec_v43.bin` | `mcmpy-heltec_v43.ota` |
| `heltec_v4_r8` | Heltec V4-R8 | `mcmpy-heltec_v4_r8.bin` | `mcmpy-heltec_v4_r8.ota` |

## Build your own app

A minimal app is an `app.json` manifest, an `__init__.py`, and a `main.py`
entry module defining `setup(app)`:

```python
def setup(app):
    rpt = app.Repeater("hilltop")
    rpt.admin_password("change-me")
```

Set the manifest `entry` to the extensionless module path `main` and list
`__init__.py` and `main.py` in the manifest `files` array. Web apps can
subclass `mesh.web.WebApp` for shared auth, lifecycle routes, snapshots and
shared `/mcmpy-ui.css`/`/mcmpy-ui.js` assets, then build on the optional
[web UI foundation](docs/webui.md). Pack it with
`tools/package_app.py my-app` (compiled to `.mpy` by default; add `--no-mpy`
for source), then install the zip from manager mode. Static assets served
through `http.StaticFiles` can be listed with `"compress": true` to store and
serve them gzipped with ETags.
Apps can use typed `Config` objects, typed event listeners, stage policies, responders, commands, filtering, telemetry,
MQTT, HTTP and multiple nodes on one radio. See
[docs/api.md](docs/api.md) and [docs/examples.md](docs/examples.md) for the
full SDK surface and recipes.

## Developer quickstart

Requirements are `gcc`, `make`, `python3` and `git`.

```bash
git clone https://github.com/jhuebert/mcmpy.git
cd mcmpy
make test-c test-py
```

The full `make test` gate also builds the MicroPython unix port and runs the
frozen-SDK smoke tests. To build and flash a board image:

```bash
tools/build_image.sh --list
source "$IDF_PATH/export.sh"
tools/build_image.sh xiao_s3_wio
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
```

ESP32 builds need ESP-IDF exported. See [docs/quickstart.md](docs/quickstart.md)
for build prerequisites, flashing details, app packaging,
deployments and client connection steps.

## How it fits together

- **C kernel**: portable C owns identity keys, contacts, channels and PSKs,
  KV, dedup, forwarding policy, outbound queue, timers, event ring and stats.
  No hidden clock or hot-path allocation. See
  [docs/architecture.md](docs/architecture.md).
- **Radio layer**: the SX1262 driver sits behind one HAL and radio loop, with
  shared global tuning, TX duty cycle, CAD/LBT and guarded RX power saving
  presets, plus board profiles for SPI pins, RF switches, FEM truth tables, PA
  limits and battery ADC calibration. See [docs/radio.md](docs/radio.md).
- **Frozen SDK**: `Repeater`, `Companion`, `Config`, `Packet`, `Message` and
  device decorators live in `sdk/mcmpy/` and are frozen into firmware. Apps
  live under `/apps/<id>/` on LittleFS, and firmware freezes the boot hook plus
  manager mode.
- **Companion protocol**: binary MeshCore framing, encrypted messaging, ACKs,
  adverts, path discovery, telemetry, pushes, TCP/BLE transports, TLS and ACLs
  live in [docs/companion.md](docs/companion.md).
- **Persistence**: core node state and typed config are saved atomically as
  flat JSON; packets, inboxes, pending ACKs, dedup caches, session state and
  stats stay in RAM. See [docs/api.md](docs/api.md) for the memory model.

## Documentation

| I want to... | Start here |
|---|---|
| Flash my board, use the manager and install apps | [docs/user-guide.md](docs/user-guide.md) |
| Build, flash from source, package apps or connect a client | [docs/quickstart.md](docs/quickstart.md) |
| Learn about the Repeater app | [apps/repeater/README.md](apps/repeater/README.md) |
| Learn about the Companions app | [apps/companions/README.md](apps/companions/README.md) |
| Learn about the channel Bots app | [apps/bot/README.md](apps/bot/README.md) |
| Learn about the Observer app | [apps/observer/README.md](apps/observer/README.md) |
| Learn about the Stats app | [apps/stats/README.md](apps/stats/README.md) |
| Learn about the AI Chat app | [apps/aichat/README.md](apps/aichat/README.md) |
| Use the web client for local companions | [apps/companion_client/README.md](apps/companion_client/README.md) |
| Author an app or package a starter | [apps/README.md](apps/README.md) |
| Use the SDK API and decorators | [docs/api.md](docs/api.md) |
| Copy focused recipes for bots, filters, MQTT, telemetry and more | [docs/examples.md](docs/examples.md) |
| Use the shared app CSS tokens, components, icons and browser helpers | [docs/webui.md](docs/webui.md) |
| Understand companion commands, pushes, TCP/BLE, TLS and ACLs | [docs/companion.md](docs/companion.md) |
| Work on radio drivers and board profiles | [docs/radio.md](docs/radio.md), [boards/README.md](boards/README.md) |
| Understand layers, ownership rules, memory model and footprints | [docs/architecture.md](docs/architecture.md) |
| Check status, hardware validation and scope | [docs/roadmap.md](docs/roadmap.md) |

## Status and scope

mcmpy is in active development. Wire framing and companion protocol interop
with MeshCore are compatibility targets; full MeshCore feature parity is not.
Hardware validation status, remaining work and deliberate exclusions live in
[docs/roadmap.md](docs/roadmap.md).
