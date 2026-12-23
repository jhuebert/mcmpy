# mcmpy

**A complete MeshCore node platform for supported LoRa boards: browser-based manager, installable apps, and hackable MicroPython nodes.**

mcmpy turns supported ESP32-S3, nRF52840 and RP2040 LoRa boards into MeshCore
nodes you can manage from a browser and extend in ordinary MicroPython. A
portable C kernel owns the radio fast path and protocol state, a frozen
`mcmpy` SDK provides `Repeater`, `Companion` and device services, and
connected firmware includes a built-in offline manager for files, apps and
shared WiFi settings.

One radio can run a repeater, multiple companions, and headless bots or
sensors at the same time. Every received frame fans out to each node, and each
node decides what to decrypt, handle or forward. Underneath, nodes speak
MeshCore wire framing and the companion protocol over TCP and BLE, so existing
MeshCore clients and other nodes can join the same mesh.

<p align="center">
  <img src="docs/images/manager/apps.png" alt="mcmpy manager showing installed apps" width="360">
  <img src="docs/images/webui/home.png" alt="mcmpy WebUI home dashboard" width="360">
</p>

## What you can do

- **No command line needed for normal use.** Flash a connected image, open
  the built-in manager over WiFi or Bluetooth, and install apps from a zip.
- **Switch and manage apps from your phone or desktop.** One active app at a
  time, with install, update, backup, restore, rollback and uninstall actions.
- **Use apps that are ready to run.** The full WebUI, room server, DM BBS and
  starter repeater and companion apps are all installable bundles.
- **Configure WiFi once.** Manager mode owns shared WiFi settings and mode
  (AP only, STA only with fallback AP, or AP + STA), and apps reuse them.
- **Build your own app.** Write Python with the mcmpy SDK, package it as a zip,
  and install it from the manager.
- **Share one radio across nodes.** Run a repeater next to a companion, keep a
  private channel local, or add a sensor or bot with no network endpoint.
- **Works offline.** Manager assets are served by the device or loaded from a
  local HTML file, with no CDN or internet connection required.

## Quick start

The full walkthrough is in the [user guide](docs/user-guide.md). The short
version:

1. **Download the release files.** Pick the firmware for your board, the app
   zips you want, and for BLE-only boards the local `mcmpy-manager.html`.
2. **Flash the firmware** over USB. Normal updates keep `/config` and installed
   apps. ESP32 boards use serial flashing; T1000-E uses its UF2 drive.
3. **Open manager mode.**
   - WiFi boards: join the `mcmpy-manager` access point with passphrase
     `mcmpy-setup`, then open `http://192.168.4.1/`.
   - BLE-only boards: open `mcmpy-manager.html` in Chrome or Edge and connect
     over Bluetooth. The default pairing PIN is `123456`.
4. **Create the manager password**, then open **Device** to save your home
   WiFi network and choose the WiFi mode. Reboot and reach the manager at its
   new IP address.
5. **Open Apps**, choose **Install app**, pick a zip, activate it, and reboot.
   The WebUI app serves at `http://<device-ip>:8080/`.

## Manager mode

Connected images include manager mode as a built-in fallback when no app is
active or an app needs recovery. It owns files, apps, and shared WiFi while it
is running, and never runs at the same time as an installed app.

- **Apps**: install bundles, activate an app, back up app files plus configs,
  restore backups, roll back to the previous version, or uninstall with an
  option to keep or delete configs.
- **Files**: browse one filesystem root, including `/apps` and `/config`.
  Upload files or folders, edit text files, create folders, extract or download
  zips, and copy, move or delete items in bulk.
- **Device**: board and software details, storage usage, manager password,
  shared WiFi mode, station and access-point settings, and reboot.
- **Recovery and return**: apps with a UI should offer a **Return to manager**
  action. Manager mode also wins after an app startup failure, repeated failed
  boots, startup with no active app, or the board recovery button gesture.

## Ready-to-run apps

Apps are directories in [`apps/`](apps/) with an `app.json` manifest and a
`main.py` entry. Release zips are published with firmware images. See
[`apps/README.md`](apps/README.md) for the app format, packaging tool and
authoring guidance.

| App | Features | What it does |
|---|---|---|
| [`apps/webui/`](apps/webui/README.md) | `wifi` | Offline station console with Home, Network, Messages, Traffic and Configure |
| [`apps/room_server/`](apps/room_server/) | none | MeshCore-compatible room server with login, posts, signed pushes and CLI |
| [`apps/bbs/`](apps/bbs/) | none | Persistent direct-message BBS bot |
| [`apps/repeater/`](apps/repeater/) | none | Starter MeshCore repeater |
| [`apps/companion_ble/`](apps/companion_ble/) | `ble` | Starter BLE companion |
| [`apps/companion_tcp/`](apps/companion_tcp/) | `wifi` | Starter TCP companion using shared WiFi settings |
| [`apps/repeater_companion/`](apps/repeater_companion/) | `ble` | Starter repeater and companion sharing one radio |
| [`apps/repeater_remote_admin/`](apps/repeater_remote_admin/) | none | Starter repeater with password-gated admin commands |

App configs are scoped by app id under `/config/apps/<id>/`, so apps do not
collide. Device-wide radio, network and manager settings stay directly under
`/config/` and are shared with manager mode.

## How updates work

- **App updates** use the same **Install app** flow with a newer zip for the
  same app id. The existing `/config/apps/<id>/` directory is kept, and the
  replaced version is moved to `/apps/.previous/<id>/` for **Rollback**. If the
  active app changed, reboot when prompted.
- **Backup and restore** exports app files and configs in one zip. Restoring
  replaces the app and config tree after a secrets warning.
- **Firmware updates** are USB flashes of a newer connected image. Flashing
  without erasing preserves `/config` and installed apps. The manager UI is
  part of the firmware, so it updates with the image.
- **BLE-only manager page**: `dist/mcmpy-manager.html` is a local file. Replace
  it with the version from the new release when the manager UI changes.
- There is no browser-based firmware OTA yet. See
  [docs/roadmap.md](docs/roadmap.md).

## Supported boards

Run `tools/build_image.sh --list` for the current board matrix. Board profiles
and radio details live in [boards/README.md](boards/README.md) and
[docs/radio.md](docs/radio.md).

| Board | Hardware | Image | Manager |
|---|---|---|---|
| `xiao_s3_wio` | Seeed XIAO ESP32-S3 + Wio-SX1262 | `connected` | WiFi and BLE |
| `heltec_v3` | Heltec WiFi LoRa 32 V3 | `connected` | WiFi and BLE |
| `heltec_v4` | Heltec V4 | `connected` | WiFi and BLE |
| `heltec_v42` | Heltec V4.2 | `connected` | WiFi and BLE |
| `heltec_v43` | Heltec V4.3 | `connected` | WiFi and BLE |
| `heltec_v4_r8` | Heltec V4-R8 | `connected` | WiFi and BLE |
| `t1000e` | Seeed T1000-E (nRF52840 + LR1110) | `connected` | BLE only, local HTML page |
| `waveshare_rp2040_lora` | Waveshare RP2040 LoRa | `kernel` | Legacy `/main.py` development flow |

## Build your own app

A minimal app is an `app.json` manifest plus a `main.py` entry:

```python
import mcmpy as mesh

rpt = mesh.Repeater("hilltop")
rpt.admin_password("change-me")

mesh.run()
```

Set the manifest `entry` to the extensionless path `main` and list `main.py`
in the manifest `files` array. Pack it with `tools/package_app.py my-app`
(compiled to `.mpy` by default; add `--no-mpy` for source), then install the
zip from manager mode. Static assets served through `http.StaticFiles` can be
listed with `"compress": true` to store and serve them gzipped with ETags.
Apps can use typed `Config` objects, decorators, gates, commands, telemetry,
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
tools/build_image.sh xiao_s3_wio --image connected
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
```

ESP32 builds need ESP-IDF exported; nRF52840 builds need an Arm toolchain.
See [docs/quickstart.md](docs/quickstart.md) for build prerequisites, flashing
details, app packaging, legacy `/main.py` deployments and client connection
steps.

## How it fits together

- **C kernel**: portable C owns identity keys, contacts, channels and PSKs,
  KV, dedup, forwarding policy, outbound queue, timers, event ring and stats.
  No hidden clock or hot-path allocation. See
  [docs/architecture.md](docs/architecture.md).
- **Radio layer**: SX1262 and LR1110 drivers sit behind one HAL and radio loop,
  with board profiles for SPI pins, RF switches, FEM truth tables, PA limits
  and battery ADC calibration. See [docs/radio.md](docs/radio.md).
- **Frozen SDK**: `Repeater`, `Companion`, `Config`, `Packet`, `Message` and
  device decorators live in `sdk/mcmpy/` and are frozen into firmware. Apps
  live under `/apps/<id>/` on LittleFS, and connected images freeze the boot
  hook plus manager mode.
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
| Learn about the WebUI app | [apps/webui/README.md](apps/webui/README.md) |
| Author an app or package a starter | [apps/README.md](apps/README.md) |
| Use the SDK API and decorators | [docs/api.md](docs/api.md) |
| Copy focused recipes for bots, filters, MQTT, telemetry and more | [docs/examples.md](docs/examples.md) |
| Understand companion commands, pushes, TCP/BLE, TLS and ACLs | [docs/companion.md](docs/companion.md) |
| Work on radio drivers and board profiles | [docs/radio.md](docs/radio.md), [boards/README.md](boards/README.md) |
| Understand layers, ownership rules, memory model and footprints | [docs/architecture.md](docs/architecture.md) |
| Check status, hardware validation and scope | [docs/roadmap.md](docs/roadmap.md) |

## Status and scope

mcmpy is in active development. Wire framing and companion protocol interop
with MeshCore are compatibility targets; full MeshCore feature parity is not.
Hardware validation status, remaining work and deliberate exclusions live in
[docs/roadmap.md](docs/roadmap.md).
