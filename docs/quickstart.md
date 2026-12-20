# Quickstart: firmware to running node

This is the shortest path from a supported board to a running repeater and/or
companion node with a client connected.

## 1. Get firmware (prebuilt or build once)

Prebuilt images are attached to GitHub releases by
`.github/workflows/firmware.yml` on `v*` tags (the workflow can also be run
manually from Actions):

| Board | Image | Artifact |
|---|---|---|
| `waveshare_rp2040_lora` | `kernel` | `mcmpy-waveshare_rp2040_lora-kernel.uf2` |
| `heltec_v3` | `connected` | `mcmpy-heltec_v3-connected.bin` |
| `xiao_s3_wio` | `connected` | `mcmpy-xiao_s3_wio-connected.bin` |

Place a downloaded artifact in `dist/` (expected names are shown in the table)
so `tools/deploy.sh` can use it directly, or build locally:

```bash
tools/build_image.sh waveshare_rp2040_lora
# ESP32 needs ESP-IDF exported (idf.py in PATH):
source "$IDF_PATH/export.sh"
tools/build_image.sh heltec_v3 --image connected
```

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

# ESP32-S3 Heltec V3 (UART REPL through CP2102 -> /dev/ttyUSB0)
tools/deploy.sh heltec_v3 --main templates/main_companion.py --port /dev/ttyUSB0

# Seeed XIAO ESP32-S3 + Wio-SX1262 (native USB-CDC -> /dev/ttyACM0)
tools/deploy.sh xiao_s3_wio --main templates/main_repeater.py --port /dev/ttyACM0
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
`mpremote cp main.py :main.py`.

## 3. Pick or edit a starter `main.py`

Templates in `templates/` demonstrate the core personalities:

| Template | Use |
|---|---|
| `main_repeater.py` | basic MeshCore repeater (matches upstream firmware defaults) |
| `main_companion.py` | basic MeshCore companion (TCP/BLE) |
| `main_repeater_companion.py` | repeater + companion sharing one radio |
| `main_repeater_remote_admin.py` | repeater with password-protected remote commands |

`main_repeater.py` and `main_companion.py` mirror what an upstream MeshCore
firmware flashes with: 869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm,
automatic preamble (32 symbols at SF8), repeater advert type (Repeater), Chat
advert type for the companion, and repeater admin password `password` (change
it). Change the frequency for your region.

The **Repeater core** owns its periodic advert schedule: zero-hop adverts
every 120 s and flood adverts every 47 h by default, with no advert on boot.
Configure per repeater via `rpt.advert_interval(seconds)` (0 disables) and
`rpt.flood_advert_interval(seconds)` (0 disables). **Companions never
auto-advertise** on boot or periodically. No template/example registers advert
timers.

`Companion(cfg, port=..., ble=...)` configures its endpoints; both default to
`port=None, ble=False` (headless companion). TCP/BLE servers start and stop
automatically with the node — no boot handler or manual server code needed.
For connected boards, `net.configure(sta_ssid=..., sta_password=...,
ap_ssid=..., ap_password=...)` brings up WiFi STA, AP, or both simultaneously
when `mesh.run()` starts. Set `WIFI_SSID` / `WIFI_PASSWORD` and/or `AP_SSID` /
`AP_PASSWORD` in the connected templates, plus channels, regions, ports and
`COMPANION_ADMIN` as needed. Node identities are generated and persisted
automatically on first boot if `private_key()` is not called; config and
learned state live in `/config/<name>.json`.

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
  The XIAO S3 WIO uses `/dev/ttyACM0` (native USB-CDC); first flash may
  require holding BOOT while plugging USB.
- **WiFi STA + AP**: `net.start_ap(ssid, password=None, channel=None)` starts
  a SoftAP, `await net.start_sta(ssid, password)` connects STA, and both can
  run simultaneously on ESP32 (`net.wifi_status()["mode"] == "sta+ap"`).
  `net.configure(...)` does it automatically at `mesh.run()` boot.
- `admin=True` enables the companion CLI extension (`RUN_CLI_COMMAND`); use
  the ACL/TLS options for untrusted networks.

Quick host-side smoke test (stdlib only):

```bash
python3 tools/companion_ping.py 192.168.1.50 --port 5000
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "stats"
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
`rpt.flood_advert_interval()`). Companions never auto-advertise; a client can
request an advert explicitly (`SEND_SELF_ADVERT`), or app code can call
`rpt.send_advert()` on demand. Let the client learn/add the repeater contact
from an advert, then send direct messages or requests.
Built-in status, telemetry and path-discovery requests are answered
automatically; custom remote commands can be handled in app code — see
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
split GC heap grows into PSRAM on demand. Flash size is auto-detected from the
chip (8 MB standard or 16 MB XIAO Plus). Connected ESP32-S3 boards (Heltec V3
and XIAO S3 WIO) use a 3 MB factory app partition: the connected image is
~1.9 MB, leaving ~1.1 MB growth headroom, while MicroPython exposes **all
remaining physical flash** to LittleFS (~4.9 MiB on 8 MB boards, ~12.9 MiB on
16 MB boards). The same firmware therefore does not artificially cap larger
flash/PSRAM variants.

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
tools/deploy.sh heltec_v3 --firmware ~/Downloads/mcmpy-heltec_v3-connected.bin \
  --port /dev/ttyUSB0

# RP2040 — hold BOOTSEL, then copy the UF2 via the deploy helper or drag-and-drop
tools/deploy.sh waveshare_rp2040_lora --firmware ~/Downloads/mcmpy-waveshare_rp2040_lora-kernel.uf2
```

That is the whole update: no `--main` means no files are overwritten; the
embedded board profile travels with the image; node config/state in `/config/`
and LittleFS files survive normal flashing (do not pass `--erase` /
erase_flash unless you want a factory reset). On ESP32 boards without native
USB-CDC (Heltec CP2102), esptool also auto-resets the board after flashing.

- App changes only (`/main.py`, helper files): rerun `tools/deploy.sh <board>
  --main main.py --no-flash` (or `mpremote cp`); no firmware flash needed.
- Kernel images (`waveshare_rp2040_lora`) freeze only the core SDK; advanced
  optional modules (`supervisor`, `bundle`, `distribution`, `companion` JSON
  debug session, `meshcore_companion`, `ble_companion`, `sim`) are included in
  `connected`/full builds or can be copied to LittleFS if needed.
