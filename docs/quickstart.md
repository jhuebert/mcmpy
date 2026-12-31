# Developer quickstart

This guide is for building firmware from source, flashing from a development
machine, packaging apps, running tests and connecting MeshCore clients. If you
just want to install and use apps on a board, start with the
[user guide](user-guide.md).

## Board image matrix

| Board | MCU | USB image | OTA package |
|---|---|---|---|
| `heltec_v3` | ESP32-S3 | `mcmpy-heltec_v3.bin` | `mcmpy-heltec_v3.ota` |
| `heltec_v4` | ESP32-S3 | `mcmpy-heltec_v4.bin` | `mcmpy-heltec_v4.ota` |
| `heltec_v42` | ESP32-S3 | `mcmpy-heltec_v42.bin` | `mcmpy-heltec_v42.ota` |
| `heltec_v43` | ESP32-S3 | `mcmpy-heltec_v43.bin` | `mcmpy-heltec_v43.ota` |
| `heltec_v4_r8` | ESP32-S3 | `mcmpy-heltec_v4_r8.bin` | `mcmpy-heltec_v4_r8.ota` |
| `xiao_s3_wio` | ESP32-S3 | `mcmpy-xiao_s3_wio.bin` | `mcmpy-xiao_s3_wio.ota` |

Run `tools/build_image.sh --list` for the current board list. Every image
includes manager mode, the frozen boot hook and the full SDK. Board wiring,
profile schema and measured footprints live in [docs/radio.md](radio.md) and
[boards/README.md](../boards/README.md).

## Build firmware

Requirements are `gcc`, `make`, `python3` and `git`. ESP32 builds need ESP-IDF
exported. Builds are pinned to the MicroPython release in `micropython.version`,
currently `v1.29.0`; `tools/_micropython.sh` clones that tag into `build/` or
validates an existing `MICROPYTHON_DIR` checkout. The firmware CI uses ESP-IDF
`v5.4.2`.

```bash
source "$IDF_PATH/export.sh"
tools/build_image.sh xiao_s3_wio
tools/build_image.sh heltec_v42
```

Images are written to `dist/mcmpy-<board>.bin` (USB image) and
`dist/mcmpy-<board>.ota` (manager OTA package). The OTA package is a small
header with board id, version, size and SHA-256 plus the raw
`micropython.bin`; `tools/package_ota.py` builds it directly from an app image.
The selected board profile is embedded as `_mcmpy_board`, so no
`/boards/*.json` file needs to be copied to the device. A single
`/boards/*.json` file on the device still overrides the embedded profile.

Images freeze the full SDK plus micropython-lib `ssl`, `requests` and `mip`.
Builds generate the frozen manager and launcher assets from `manager/` and
`launcher/` as gzip-compressed byte constants for the HTML, CSS and JS, with
the favicon plain, and generate the shared app browser assets from `webui/`
(`mcmpy-ui.css`, `mcmpy-ui.js`, `mcmpy-icons.svg`) as gzip-compressed frozen
constants.
`tools/build_app_bundles.py` builds the compiled installable app zips into
`dist/`.

## Flash a board

`tools/deploy.sh` finds a prebuilt `dist/` image or builds one with `--build`,
flashes the board and resets it. It uses esptool for ESP32 and `mpremote` when
copying files.

```bash
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
tools/deploy.sh heltec_v42 --port /dev/ttyUSB0
```

Pass `--firmware FILE` to flash a downloaded release artifact directly.
Without `--erase`, flashing updates firmware only and preserves LittleFS
files, including `/config` and installed apps. `--erase` erases ESP flash and
wipes configs and apps. `--file LOCAL:DEST` copies individual files with
`mpremote`. Installed apps are packages under `/apps/<id>/` managed from
manager mode or uploaded with `--file`; there is no legacy `/main.py` boot
path.

Manual flashing works the same way:

```bash
esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash 0x0 dist/mcmpy-xiao_s3_wio.bin
```

Board flashing notes:

- Most ESP32-S3 boards use native USB-CDC on `/dev/ttyACM0`. Heltec V3 uses a
  CP2102 bridge on `/dev/ttyUSB0`.
- XIAO ESP32-S3 images use the USB Serial/JTAG console, not TinyUSB CDC, so
  esptool resets the board into ROM download mode without holding BOOT. First
  flash on a board without that console may require holding BOOT while
  plugging USB.
- TinyUSB CDC builds ignore CDC line states. Hold the front B button by the
  USB-C port, tap R once, then release B to enter download mode.

The partition table uses two OTA app slots (`ota_0`, `ota_1`) and `otadata`.
Moving a device from an older single-slot image changes the LittleFS offset,
so erase flash once for that migration after backing up apps and configs.
Afterward, USB flashes without erase and OTA updates preserve LittleFS.

After flashing, open manager mode as described in the
[user guide](user-guide.md): connect to the `mcmpy-manager` setup AP at
`http://192.168.4.1/` (in STA-only mode the setup AP returns automatically
while the saved home network is unreachable).

## Develop and package apps

Apps are standalone Python packages under [`apps/`](../apps/), each with an
`app.json` manifest, `__init__.py` and an entry module that defines
`setup(app)`. Required manifest fields are `id`, `name`, `version`,
`api_version`, `entry` and `files`; `description` is optional. `id` is a valid
lowercase Python package identifier (`a-z`, `0-9`, `_`, starting with a
letter). `entry` is an extensionless module path, for example `main` for
`main.py`; validation rejects `.py`, `.mpy` and non-identifier segments.
`files` is the complete packaging list: each item is `{"path": "..."}`,
optionally with `"compress": true` for static assets served through
`http.StaticFiles`. `http.StaticFiles(root)` derives its static whitelist from
the manifest's listed non-Python files (plus `/` and `/favicon.ico` aliases). It must list `__init__.py` and `<entry>.py`. Unlisted
files are never packaged. Starter example app packages live under
[`examples/`](../examples/) and can be installed as is or copied as a starting
point; premier installable apps live under [`apps/`](../apps/). See
[apps/README.md](../apps/README.md) for the app format, `AppContext` API,
return-to-manager guidance, port blocks and the app table.

```bash
cp -r examples/repeater my_app
# edit my_app/app.json (including its files list) and my_app/main.py setup(app)
tools/package_app.py my_app
# upload dist/mcmpy-app-my_app-<version>.zip from manager mode: Apps -> Install app
```

Listed Python files are compiled to `.mpy` by default; pass `--no-mpy` to
package source `.py` files. Files marked `compress: true` are stored as
`.gz` files and served with `Content-Encoding: gzip`, ETags and `304`
validation; uncompressed static files are also served with ETags. The manifest
is unchanged either way and installed apps can contain `.py` or `.mpy` files.
The tool builds the pinned MicroPython `mpy-cross` on demand; set `MPY_CROSS`
to use a specific binary. It also rejects imports outside the app package or
frozen SDK/platform modules. Manager mode validates the manifest, SDK API
version and entry file before installing. App configs created through
`app.config()` or app-owned node persistence are scoped under
`/config/apps/<app-id>/`; device-wide LoRa, network and manager settings stay
under `/config/radio/`, `/config/network/` and `/config/manager/` and are
managed in manager mode (WiFi and LoRa views). Apps are
standalone packages: helper modules import within their own package, no app
depends on another, and several enabled apps run together on one shared device
loop. Shared WiFi mode and credentials are provisioned in manager mode, and
apps request shared startup with `await net.ensure_started(...)` without
overriding the saved hostname. Manager mode owns the shared web password and
SSO cookie through `mesh.auth`; web apps use `mesh.web` session helpers and
accept the shared cookie or `Authorization: Bearer <token>` without coupling to
each other. App UI port blocks are 100 apart: Repeater `8000`, Companions `8100`
(TCP endpoints `8101-8199`), Bots `8200`, BBS `8300`, Observer `8400`,
Stats `8500`, AI Chat `8600` and Companion Client `8700`.
Every app under `apps/` ships an offline web UI with system fonts, shared SDK
tokens, components, browser helpers and icons, and the shared responsive
navigation, topbar, auth flow and dialogs, with **Return to manager** in the
profile menu. Manager mode uses the same shared web foundation. See
[docs/webui.md](webui.md) for the optional UI foundation. There is no legacy
`/main.py` boot path; install an app package or use the REPL for development.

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
from manager mode. Firmware updates
can run over HTTP from manager mode using the board `.ota` file, or over USB
with the same flash flow as installation without erasing:

```bash
tools/deploy.sh xiao_s3_wio --firmware ~/Downloads/mcmpy-xiao_s3_wio.bin \
  --port /dev/ttyACM0
```

OTA writes the inactive slot, verifies the package SHA-256, and confirms the
new image from the boot hook before app code runs; unconfirmed images roll back
through the ESP-IDF bootloader. Manual rollback from the manager switches back
to the previous slot. Normal flashing preserves `/config` and LittleFS files.
Do not use `--erase` or `erase_flash` unless you want a factory reset or are
migrating an older single-slot layout to the OTA partition table. Manager UI
assets update with the firmware. User-facing update steps are in
[user-guide.md](user-guide.md).
