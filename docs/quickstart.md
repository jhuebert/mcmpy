# Quickstart: firmware to running node

This is the shortest path from a supported board to a running repeater and/or
companion node with a client connected.

## 1. Get firmware (prebuilt or build once)

Prebuilt images are attached to GitHub releases by
`.github/workflows/release.yml`, run manually from Actions with a version (use
`dry_run` to build without tagging or publishing):

| Board | Image | Artifact |
|---|---|---|
| `waveshare_rp2040_lora` | `kernel` | `mcmpy-waveshare_rp2040_lora-kernel.uf2` |
| `heltec_v3` | `connected` | `mcmpy-heltec_v3-connected.bin` |
| `heltec_v4` | `connected` | `mcmpy-heltec_v4-connected.bin` |
| `heltec_v42` | `connected` | `mcmpy-heltec_v42-connected.bin` |
| `heltec_v43` | `connected` | `mcmpy-heltec_v43-connected.bin` |
| `heltec_v4_r8` | `connected` | `mcmpy-heltec_v4_r8-connected.bin` |
| `xiao_s3_wio` | `connected` | `mcmpy-xiao_s3_wio-connected.bin` |
| `t1000e` | `connected` | `mcmpy-t1000e-connected.uf2` |

Place a downloaded artifact in `dist/` (expected names are shown in the table)
so `tools/deploy.sh` can use it directly, or build locally:

```bash
tools/build_image.sh waveshare_rp2040_lora
# ESP32 needs ESP-IDF exported (idf.py in PATH):
source "$IDF_PATH/export.sh"
tools/build_image.sh heltec_v42 --image connected
tools/build_image.sh xiao_s3_wio --image connected
# nRF52840 (T1000-E) needs Arm GCC; S140 7.3.0 is downloaded if missing:
tools/build_image.sh t1000e --image connected
```

Builds are pinned to the MicroPython release in `micropython.version`
(currently `v1.29.0`), tracked by Renovate in `renovate.json`;
`tools/build_image.sh` clones that tag or rejects a mismatched
`MICROPYTHON_DIR` checkout. The firmware CI uses ESP-IDF `v5.4.2`.

The selected `boards/<id>.json` profile is frozen into each image, so no
`/boards/` file needs to be copied to the device. A single
`/boards/<id>.json` file on the device still overrides the embedded profile
(e.g. custom board revision).

## 2. Flash and deploy `/main.py`

`tools/deploy.sh` finds (or builds) the image, flashes it, copies `/main.py`
(and optional helper files) with `mpremote`, and resets the board:

```bash
# RP2040: hold BOOTSEL while plugging USB; deploy lets go and copies files
tools/deploy.sh waveshare_rp2040_lora --main templates/main_repeater.py

# Heltec V3 (UART REPL through CP2102 -> /dev/ttyUSB0)
tools/deploy.sh heltec_v3 --main templates/main_companion_ble.py --port /dev/ttyUSB0

# Heltec V4/V4.2/V4.3/V4-R8 (native USB-CDC -> /dev/ttyACM0)
tools/deploy.sh heltec_v42 --main templates/main_repeater.py --port /dev/ttyACM0

# Seeed XIAO ESP32-S3 + Wio-SX1262 (native USB-CDC -> /dev/ttyACM0)
tools/deploy.sh xiao_s3_wio --main templates/main_repeater.py --port /dev/ttyACM0

# Seeed T1000-E (nRF52840 + LR1110; UF2 bootloader drive labelled T1000-E)
tools/deploy.sh t1000e --main templates/main_companion_ble.py --port /dev/ttyACM0
```

Useful options: `--build` (rebuild even if `dist/` has an image), `--erase`
(erase ESP flash first), `--no-flash` (copy files to an already-flashed
device), `--image connected`, `--file LOCAL:DEST` (copy extra files, e.g.
`--file helpers.py:helpers.py`), `--dry-run`.

Manual equivalent for ESP32:

```bash
esptool.py --chip esp32s3 --port /dev/ttyUSB0 write_flash 0x0 \
  dist/mcmpy-heltec_v3-connected.bin
mpremote connect /dev/ttyUSB0 cp main.py :main.py
mpremote connect /dev/ttyUSB0 reset
```

For RP2040 copy the `.uf2` to the `RPI-RP2` mass-storage drive, then use
`mpremote cp main.py :main.py`. For T1000-E, enter its UF2 bootloader so the
`T1000-E` drive appears, copy the `.uf2` there, then copy `/main.py` with
`mpremote`; the app UF2 starts at `0x27000` and preserves the factory
SoftDevice/MBR and UF2 bootloader layout (if you erased the SoftDevice region,
restore S140 7.3.0 before the app).

## 3. Pick or edit a starter `main.py`

Templates in `templates/` run at top level (no `if __name__ == "__main__"`
guard; copy them directly to `/main.py`) and demonstrate the core personalities:

| Template | Use |
|---|---|
| `main_repeater.py` | basic MeshCore repeater (matches upstream firmware defaults) |
| `main_companion_ble.py` | basic MeshCore BLE companion |
| `main_companion_tcp.py` | basic MeshCore TCP/WiFi companion |
| `main_repeater_companion.py` | repeater + companion sharing one radio |
| `main_repeater_remote_admin.py` | repeater with password-protected remote commands |

More complete runnable examples live in `examples/` and can be deployed the
same way (`--main examples/<name>.py`):

| Example | Use |
|---|---|
| `examples/webui/` | Premier offline WebUI on port 8080 (`main.py` + `index.html`/`style.css`/`app.js` deployed to `/webui/`): configure repeater/radio/mesh live, browser chat and packet monitor, diagnostics, add/remove companions and pick the BLE companion (topology applies on reboot) |
| `examples/room_server.py` | MeshCore-compatible room server companion (login, posts, push sync, CLI) |
| `examples/bbs.py` | persistent direct-message BBS bot |
| `examples/python_cli.py` | admin-only `py` command over companion/repeater CLI |

`RadioConfig` defaults match what an upstream MeshCore firmware flashes with:
869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm, automatic preamble (32
symbols at SF8), repeater advert type (Repeater), Chat advert type for the
companion, and repeater admin password `password` (change it). The templates
use these defaults until changed through a MeshCore client, repeater CLI
`set radio`/`set freq`/`set tx`, or `radio.config()`. Radio tuning persists in
`/config/radio/config.json`; change the frequency there or through a client
for your region instead of redeclaring it in `/main.py`.

The **Repeater core** owns its periodic advert schedule: zero-hop adverts
every 120 s and flood adverts every 47 h by default, with no advert on boot.
Configure per repeater via `rpt.advert_interval(seconds)` (0 disables) and
`rpt.flood_advert_interval(seconds)` (0 disables). **Companions never
auto-advertise** on boot or periodically. No template/example registers advert
timers, but manual `send_advert()` calls and custom app `@mesh.every` /
`@mesh.after` timers remain available.

`Companion("name", port=..., ble=...)` configures its endpoints; both default to
`port=None, ble=False` (headless companion). TCP/BLE servers start and stop
automatically with the node, with no boot handler or manual server code needed.
For connected boards, `net.configure(sta_ssid=..., sta_password=...,
ap_ssid=..., ap_password=...)` brings up WiFi STA, AP, or both simultaneously
when `mesh.run()` starts. Set `WIFI_SSID` / `WIFI_PASSWORD` and/or `AP_SSID` /
`AP_PASSWORD` in the connected templates, plus channels, regions, ports and
`COMPANION_ADMIN` as needed. Node identities are generated and persisted
automatically on first boot if `private_key()` is not called; flat JSON
config and learned state live in `/config/<name>/config.json`, and radio
settings live in `/config/radio/config.json` (unknown keys are ignored on
load, new fields get defaults and are saved).

`mesh.run()` runs the asyncio device loop headless. Use
`mesh.run_with_repl()` to keep the serial REPL interactive on ports with a
thread (`_thread`); otherwise Ctrl-C interrupts the loop for maintenance.

## 4. Connect a client to a companion

The companion node exposes the MeshCore binary companion protocol:

- **TCP**: `Companion(..., port=5000)` binds `0.0.0.0:5000` and starts the
  server automatically on node boot (configure WiFi STA via `net.configure` or
  `await net.connect_wifi(...)` so it is reachable on the LAN).
- **BLE**: `Companion(..., ble=True)` exposes the NUS companion service
  automatically (one BLE-enabled companion max per device; only one connection
  total per companion across TCP/BLE). Defaults are `port=None, ble=False`.
  ESP32 builds use `bluetooth`/`ubluetooth`; T1000-E (nRF52840) falls back to
  the port's `ubluepy` API. Heltec V4 family, XIAO S3 WIO and T1000-E use
  `/dev/ttyACM0` (native USB-CDC); Heltec V3 uses CP2102 `/dev/ttyUSB0`. First
  XIAO flash may require holding BOOT while plugging USB.
- **WiFi STA + AP**: `net.start_ap(ssid, password=None, channel=None)` starts
  a SoftAP, `await net.start_sta(ssid, password)` connects STA, and both can
  run simultaneously on ESP32 (`net.wifi_status()["mode"] == "sta+ap"`).
  `net.configure(...)` does it automatically at `mesh.run()` boot.
- `admin=True` is the default and enables the companion CLI extension
  (`RUN_CLI_COMMAND`); pass `admin=False` and use ACL/TLS for untrusted
  networks.

Quick host-side smoke test (stdlib only):

```bash
python3 tools/companion_ping.py 192.168.1.50 --port 5000
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "stats"
# examples/python_cli.py also exposes: --cli "py 1 + 2"
```

Then connect the MeshCore mobile app (BLE) or `meshcore-cli`/`meshcore_py`
(TCP) to the same endpoint.

## 5. Reach the repeater from a client

A `Repeater` is an RF node, not a TCP/BLE server. The path is:

```text
client -> Companion (TCP/BLE) -> shared radio -> RF mesh -> Repeater
```

The Repeater core advertises automatically (default zero-hop every 120 s and
flood every 47 h; no boot advert; configure with `rpt.advert_interval()` /
`rpt.flood_advert_interval()`). Manual `rpt.send_advert()` calls and custom
app-level timers using `@mesh.every` / `@mesh.after` remain fully supported
(including when core intervals are set to 0). Companions never auto-advertise;
a client can request an advert explicitly (`SEND_SELF_ADVERT`), or app code
can call `rpt.send_advert()` on demand. Let the client learn/add the repeater
contact from an advert, then send direct messages or requests.
The repeater core implements the MeshCore repeater server protocol: password
logins (admin/read-only/guest), status/telemetry/owner-info/ACL/neighbours
requests, anonymous owner/regions/clock discovery, discovery control traffic,
and remote CLI commands (`get`/`set` radio, name, owner, regions, advert,
password, etc.) so the official client apps can configure it over RF. Custom
remote commands can also be handled in app code — see
`templates/main_repeater_remote_admin.py` for a password-gated direct-message
command handler (`"<password> status"`, etc.).

Note: on real hardware, a companion's local transmission is not looped back
into other nodes on the same radio. A client connected to a co-located
companion reaches repeaters on other devices over RF; it does not reach the
co-located repeater node without a second radio/device or an explicit bridge.

## Board capacity notes

On **Seeed XIAO ESP32-S3 + Wio-SX1262** (`xiao_s3_wio` connected image) the
board definition enables the full 8 MB octal PSRAM (`CONFIG_SPIRAM=y`,
`CONFIG_SPIRAM_MODE_OCT=y`, `CONFIG_SPIRAM_USE_MALLOC=y`) and MicroPython's
split GC heap grows into PSRAM on demand. Physical flash size is detected at
boot (8 MB standard or 16 MB XIAO Plus), and the 3 MB factory app partition
leaves the remaining flash for LittleFS (~4.9 MiB on 8 MB, ~12.9 MiB on
16 MB). **Heltec V4/V4.2/V4.3/V4-R8** use 16 MB flash, a 4 MB factory app
partition (~2.2 MB free) and remaining flash for LittleFS (~11.5 MiB); the
V4/V4.2 boards use GC1109 FEM control (`pa_power`/`csd`/`cps`), V4.3/R8 use
KCT8103L (`pa_power`/`csd`/`ctx`), and V4-R8 uses octal 8 MB PSRAM.
**T1000-E** uses a 1 MB nRF52840 flash layout: S140 softdevice/MBR
`0x0-0x27000`, ~692 KiB app slot `0x27000-0xD4000`, 128 KiB LittleFS
`0xD4000-0xF4000`, and 48 KiB UF2 bootloader `0xF4000-0x100000`, with the
LR1110 LoRa radio on SPI and internal DIO RF switch truth table.

See the measured footprint table in the [README](../README.md#hardware-images-and-measured-footprints).

On a running node you can inspect live capacity with:

```python
import gc, os, esp
gc.collect()
print("flash bytes:", esp.flash_size())
print("GC heap alloc/free:", gc.mem_alloc(), gc.mem_free())
st = os.statvfs("/")
print("FS blocks/free:", st[2] * st[1], st[3] * st[1])
```

`gc.mem_free()` with `MICROPY_GC_SPLIT_HEAP_AUTO` reflects the current heap
region; it grows into free internal RAM/PSRAM when allocations need more.

## 6. Updating a node to newer mcmpy firmware

**Firmware update only, preserving `/main.py`, `/config/` and other files:**

```bash
# ESP32-S3 (Heltec or XIAO) — pass the downloaded release artifact or put it in dist/
tools/deploy.sh xiao_s3_wio --firmware ~/Downloads/mcmpy-xiao_s3_wio-connected.bin \
  --port /dev/ttyACM0
tools/deploy.sh heltec_v42 --firmware ~/Downloads/mcmpy-heltec_v42-connected.bin \
  --port /dev/ttyACM0

# RP2040 — hold BOOTSEL, then copy the UF2 via the deploy helper or drag-and-drop
tools/deploy.sh waveshare_rp2040_lora --firmware ~/Downloads/mcmpy-waveshare_rp2040_lora-kernel.uf2

# T1000-E — enter the UF2 bootloader (T1000-E drive), then copy the UF2
tools/deploy.sh t1000e --firmware ~/Downloads/mcmpy-t1000e-connected.uf2
```

That is the whole update: no `--main` means no files are overwritten; the
embedded board profile travels with the image; node config/state in `/config/`
and LittleFS files survive normal flashing (do not pass `--erase` /
erase_flash unless you want a factory reset). esptool also auto-resets the
board after flashing.

XIAO ESP32-S3 images use the USB Serial/JTAG console (not TinyUSB CDC;
see `boards/micropython/esp32/xiao_s3_wio`), so esptool resets the board
into ROM download mode over CDC line states by itself: flashing or
updating a XIAO needs no BOOT button press. TinyUSB CDC builds ignore
those line states and cannot be auto-reset (software pad-hold tricks do
not survive ROM strap sampling either); for those, hold the front B
button by the USB-C port, tap R once, then release B to enter download
mode manually.

- App changes only (`/main.py`, helper files): rerun `tools/deploy.sh <board>
  --main main.py --no-flash` (or `mpremote cp`); no firmware flash needed.
- Kernel images (`waveshare_rp2040_lora`) freeze the core SDK without the
  companion transports (`meshcore_companion`, `ble_companion`) or network
  extras; connected ESP32 images include the full SDK plus the standard
  micropython-lib networking modules. Connected nRF52840/T1000-E images are
  BLE-only and omit socket/network modules. There are no legacy Supervisor or
  app-bundle surfaces to flash or manage.
