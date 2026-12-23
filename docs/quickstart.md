# Developer quickstart

This guide is for building firmware from source, flashing from a development
machine, packaging apps, running tests and connecting MeshCore clients. If you
just want to install and use apps on a board, start with the
[user guide](user-guide.md).

## Board image matrix

| Board | MCU | Image | Artifact |
|---|---|---|---|
| `waveshare_rp2040_lora` | RP2040 | `kernel` | `mcmpy-waveshare_rp2040_lora-kernel.uf2` |
| `heltec_v3` | ESP32-S3 | `connected` | `mcmpy-heltec_v3-connected.bin` |
| `heltec_v4` | ESP32-S3 | `connected` | `mcmpy-heltec_v4-connected.bin` |
| `heltec_v42` | ESP32-S3 | `connected` | `mcmpy-heltec_v42-connected.bin` |
| `heltec_v43` | ESP32-S3 | `connected` | `mcmpy-heltec_v43-connected.bin` |
| `heltec_v4_r8` | ESP32-S3 | `connected` | `mcmpy-heltec_v4_r8-connected.bin` |
| `xiao_s3_wio` | ESP32-S3 | `connected` | `mcmpy-xiao_s3_wio-connected.bin` |
| `t1000e` | nRF52840 | `connected` | `mcmpy-t1000e-connected.uf2` |

Run `tools/build_image.sh --list` for the current board list. Connected images
include manager mode and the frozen boot hook. Kernel images omit companion
transports and networking. Board wiring, profile schema and measured footprints
live in [docs/radio.md](radio.md) and [boards/README.md](../boards/README.md).

## Build firmware

Requirements are `gcc`, `make`, `python3` and `git`. ESP32 builds need ESP-IDF
exported; nRF52840 builds need an Arm embedded toolchain. Builds are pinned to
the MicroPython release in `micropython.version`, currently `v1.29.0`;
`tools/_micropython.sh` clones that tag into `build/` or validates an existing
`MICROPYTHON_DIR` checkout. The firmware CI uses ESP-IDF `v5.4.2`.

```bash
# RP2040 kernel image
tools/build_image.sh waveshare_rp2040_lora

# ESP32-S3 connected image
source "$IDF_PATH/export.sh"
tools/build_image.sh xiao_s3_wio --image connected
tools/build_image.sh heltec_v42 --image connected

# nRF52840 T1000-E connected image (S140 7.3.0 downloaded if missing)
tools/build_image.sh t1000e --image connected
```

Images are written to `dist/mcmpy-<board>-<image>.<ext>`. The selected board
profile is embedded as `_mcmpy_board`, so no `/boards/*.json` file needs to be
copied to the device. A single `/boards/*.json` file on the device still
overrides the embedded profile.

Connected ESP32 images freeze the full SDK plus the micropython-lib networking
bundle; nRF52840 connected images are BLE-only. Connected builds generate the
frozen manager assets from `manager/` as gzip-compressed byte constants for
the HTML, CSS and JS, with the favicon plain. `tools/build_app_bundles.py`
builds the compiled installable app zips and the standalone BLE manager page
into `dist/`.

## Flash a board

`tools/deploy.sh` finds a prebuilt `dist/` image or builds one with `--build`,
flashes the board and resets it. It uses esptool for ESP32, a UF2 drive for
T1000-E and RP2040, and `mpremote` when copying files.

```bash
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
tools/deploy.sh heltec_v42 --port /dev/ttyUSB0
tools/deploy.sh t1000e
tools/deploy.sh waveshare_rp2040_lora
```

Pass `--firmware FILE` to flash a downloaded release artifact directly.
Without `--erase` and without `--main`, flashing updates firmware only and
preserves LittleFS files, including `/config` and installed apps. `--erase`
erases ESP flash and wipes configs and apps. `--main FILE` copies a legacy
`/main.py`; `--file LOCAL:DEST` copies individual files with `mpremote`.

Manual flashing works the same way:

```bash
esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash 0x0 dist/mcmpy-xiao_s3_wio-connected.bin
```

Copy `dist/mcmpy-t1000e-connected.uf2` or
`dist/mcmpy-waveshare_rp2040_lora-kernel.uf2` to the `T1000-E` or `RPI-RP2`
drive respectively. The T1000-E UF2 starts at `0x27000` and preserves the
factory SoftDevice/MBR and UF2 bootloader layout. If the SoftDevice region was
erased, restore S140 7.3.0 before flashing the app.

Board flashing notes:

- Most ESP32-S3 boards use native USB-CDC on `/dev/ttyACM0`. Heltec V3 uses a
  CP2102 bridge on `/dev/ttyUSB0`.
- XIAO ESP32-S3 images use the USB Serial/JTAG console, not TinyUSB CDC, so
  esptool resets the board into ROM download mode without holding BOOT. First
  flash on a board without that console may require holding BOOT while
  plugging USB.
- TinyUSB CDC builds ignore CDC line states. Hold the front B button by the
  USB-C port, tap R once, then release B to enter download mode.
- RP2040 Waveshare LoRa uses BOOTSEL and the `RPI-RP2` drive. Kernel images
  have no manager mode and use the legacy `/main.py` flow.

After flashing a connected image, open manager mode as described in the
[user guide](user-guide.md): connect to the `mcmpy-manager` setup AP at
`http://192.168.4.1/` on WiFi boards (in STA-only mode the setup AP returns
automatically while the saved home network is unreachable), or use the local
`mcmpy-manager.html` page over BLE on T1000-E.

## Develop and package apps

Apps are installable directories under [`apps/`](../apps/), each with an
`app.json` manifest and its entry file. Required manifest fields are `id`,
`name`, `version`, `api_version`, `entry` and `files`; `description` and
`features` are optional. `entry` is extensionless, for example `main` for
`main.py`; validation rejects `.py` and `.mpy` suffixes. `files` is the
complete packaging list: each item is `{"path": "..."}`, optionally with
`"compress": true` for static assets served through `http.StaticFiles`.
Unlisted files are never packaged. Starter apps can be installed as is or
copied as a starting point. See [apps/README.md](../apps/README.md) for the
app format, return-to-manager guidance and the app table.

```bash
cp -r apps/repeater my-app
# edit my-app/app.json (including its files list) and my-app/main.py
tools/package_app.py my-app
# upload dist/mcmpy-app-my-app-<version>.zip from manager mode: Apps -> Install app
```

Listed Python files are compiled to `.mpy` by default; pass `--no-mpy` to
package source `.py` files. Files marked `compress: true` are stored as
`.gz` files and served with `Content-Encoding: gzip`, ETags and `304`
validation; uncompressed static files are also served with ETags. The manifest
is unchanged either way and installed apps can contain `.py` or `.mpy` files.
The tool builds the pinned MicroPython `mpy-cross` on demand; set `MPY_CROSS`
to use a specific binary. Manager mode validates the manifest, required
features, SDK API version and entry file before installing. App configs created
through `mesh.Config` or node persistence are scoped under
`/config/apps/<app-id>/`; device-wide radio, network and manager settings stay
under `/config/radio/`, `/config/network/` and `/config/manager/`. Shared WiFi
mode and credentials are provisioned in manager mode, and apps can consume
them with `net.configure(**net.saved_config())` or `await net.start_saved()`.

For kernel RP2040 images or legacy development without an active app, copy an
entry to `/main.py`:

```bash
tools/deploy.sh waveshare_rp2040_lora --main apps/repeater/main.py
```

An active app under `/apps/<id>/` takes precedence over a legacy `/main.py`.
`/main.py` still boots normally when no app is active.

## Develop on the host

The distraction-free test loop uses the C library and CPython SDK without
hardware:

```bash
make test-c test-py
```

The full gate also builds the MicroPython unix port with the frozen SDK and
runs every smoke test:

```bash
make test
```

`tests/virtual_mesh.py` provides a deterministic multi-node radio simulation
over the same C kernel through ctypes. The CPython `mcmpy` SDK selects
`CtypesBackend` and loads `build/libmcmpy.so`; MicroPython devices use the
compiled `_mcmpy` module. SDK, apps and examples must remain compatible with
both CPython tests and MicroPython. Keep optional imports guarded
(`json`/`ujson`, `asyncio`, `bluetooth`, `network`, `socket`).

To add or change kernel capabilities, update the matching C module, backend
ctypes layouts, MicroPython binding, manifest and tests together. See
[docs/architecture.md](architecture.md) for ownership rules and
[docs/api.md](api.md) for the public SDK.

## Connect a client to a companion

A companion node exposes the MeshCore binary companion protocol over TCP, BLE
or an in-memory transport. TCP and BLE servers start and stop automatically
with the node, with no boot handler needed.

```python
import mcmpy as mesh
from mcmpy import net

net.configure(**net.saved_config())

comp = mesh.Companion("gateway", port=5000, ble=True)
mesh.run()
```

A `Repeater` is an RF node, not a TCP or BLE server. The path to a repeater is
`client -> Companion (TCP/BLE) -> shared radio -> RF mesh -> Repeater`. Run a
companion beside the repeater when a local TCP or BLE endpoint is needed.
On real hardware a companion's own RF transmission is not looped back into a
co-located repeater; use a second node or an explicit bridge to test locally.

Host-side smoke test:

```bash
python3 tools/companion_ping.py 192.168.1.50 --port 5000
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "stats"
```

Connect with the MeshCore mobile app over BLE, or `meshcore-cli`,
`meshcore_py` or any companion client over TCP. `admin=True` is the default and
enables the companion CLI extension; use `admin=False` and ACL/TLS for
untrusted networks. See [docs/companion.md](companion.md) for commands,
pushes, TLS and session ACLs.

Repeater nodes implement the MeshCore repeater server protocol: password
logins, status, telemetry, owner info, ACL and neighbours requests, discovery,
and remote CLI commands. The repeater core owns periodic adverts (zero-hop off
by default, flood every 47 hours, none on boot). Custom app timers and manual
adverts remain available.

## Update firmware and apps

App-only changes do not need a firmware flash: install or update the app zip
from manager mode, or copy `/main.py` for legacy deployments. Firmware updates
use the same flash flow as installation without erasing:

```bash
tools/deploy.sh xiao_s3_wio --firmware ~/Downloads/mcmpy-xiao_s3_wio-connected.bin \
  --port /dev/ttyACM0
tools/deploy.sh t1000e --firmware ~/Downloads/mcmpy-t1000e-connected.uf2
```

Normal flashing preserves `/config` and LittleFS files. Do not use `--erase`
or `erase_flash` unless you want a factory reset. Manager UI assets update with
the firmware on WiFi boards; BLE-only boards should replace their local
`mcmpy-manager.html` from the matching release. User-facing update steps are in
[user-guide.md](user-guide.md).
