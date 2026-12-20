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
| `main_repeater.py` | repeater only (kernel or connected) |
| `main_companion.py` | TCP/BLE companion (connected image) |
| `main_repeater_companion.py` | repeater + companion sharing one radio |
| `main_repeater_remote_admin.py` | repeater with password-protected remote commands |

Set `WIFI_SSID` / `WIFI_PASSWORD` in connected templates, plus channels,
regions, ports and `COMPANION_ADMIN` as needed. Node identities are generated
and persisted automatically on first boot if `private_key()` is not called;
config and learned state live in `/config/<name>.json`.

`mesh.run()` runs the asyncio device loop headless. Use
`mesh.run_with_repl()` to keep the serial REPL interactive on ports with a
thread (`_thread`); otherwise Ctrl-C interrupts the loop for maintenance.

## 4. Connect a client to a companion

The companion node exposes the MeshCore binary companion protocol:

- **TCP**: `Companion(..., port=5000)` binds `0.0.0.0:5000` (connect Wi-Fi on
  ESP32 so it is reachable on the LAN).
- **BLE**: `Companion(..., ble=True)` exposes the NUS companion service (one
  BLE-enabled companion max per device; only one connection total per
  companion across TCP/BLE).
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

Advertise periodically (`rpt.send_advert()`), let the client learn/add the
repeater contact from its advert, then send direct messages or requests.
Built-in status, telemetry and path-discovery requests are answered
automatically; custom remote commands can be handled in app code — see
`templates/main_repeater_remote_admin.py` for a password-gated direct-message
command handler (`"<password> status"`, etc.).

Note: on real hardware, a companion's local transmission is not looped back
into other nodes on the same radio. A client connected to a co-located
companion reaches repeaters on other devices over RF; it does not reach the
co-located repeater node without a second radio/device or an explicit bridge.

## 6. Updating

- App changes (`/main.py`, helper files): copy with `mpremote` or rerun
  `tools/deploy.sh <board> --main main.py --no-flash`; no reflash needed.
- Firmware changes: reflash the image (device config/state in `/config/` and
  files on LittleFS survive normal flashing unless `--erase`/erase_flash is
  used).
- Kernel images (`waveshare_rp2040_lora`) freeze only the core SDK; advanced
  optional modules (`supervisor`, `bundle`, `distribution`, `companion` JSON
  debug session, `meshcore_companion`, `ble_companion`, `sim`) are included in
  `connected`/full builds or can be copied to LittleFS if needed.
