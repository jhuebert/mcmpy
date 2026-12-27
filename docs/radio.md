# Radio layer (SX1262)

The radio stack is four small C layers:

```
mcmpy_radio_hal_t   port callbacks: SPI transfer, CS, reset, BUSY, millis,
                    delay_ms, optional antenna TX/RX switch
        │
mcmpy_sx1262_t      SX1262 LoRa driver: init/config, RX/TX, IRQs, packet
        │
mcmpy_radio_ops_t   generic driver vtable used by the loop
        │
mcmpy_radio_loop_t  glue: kernel TX callback -> TX queue -> active radio;
                    RX_DONE -> mcmpy_kernel_rx_frame(); returns to RX
```

Main loop on a port:

```c
mcmpy_kernel_tick(kernel, now_ms);
mcmpy_radio_loop_poll(loop, now_ms);
```

`mcmpy_radio_loop_poll()` services IRQs, reads RX frames into every attached
kernel, starts queued transmissions, and re-enters continuous RX when idle. It
has a shared 4-frame TX queue; frames arriving while the radio is busy are
queued and excess frames are counted in `tx_dropped`.

## SX1262 configuration

`mcmpy_sx1262_config_t` covers frequency, bandwidth (7.8–500 kHz), SF 5–12,
coding rate 5–8 (4/5–4/8), preamble, TX power (-9..22 dBm), sync word
(default `0x1424` private LoRa), CRC, IQ inversion, RX boosted gain, TCXO
voltage/start time, and DIO2 RF switch control. The driver applies the
datasheet PA optimal settings for 22/20/17/14 dBm and nominal settings
otherwise, plus the SX1262 LDRO rule when symbol time exceeds 16 ms.

The HAL is deliberately testable without hardware: `tests/c/test_sx1262.c`
emulates the chip's SPI command set and verifies the init sequence,
register/config writes, frequency/modulation parameters, TX buffer writes, RX
reads with RSSI/SNR conversion, IRQ clearing/mapping, sleep/standby, duty
cycle and busy timeout. `tests/c/test_radio_loop.c` runs the SX1262 driver +
kernel together against simulated radio: RX -> dedup/forward -> delayed TX ->
TX_DONE -> RX.

> These tests validate driver logic against simulated SPI, not real RF
> hardware. The MicroPython glue and image build tooling exist; on-air
> validation on real ESP32-S3 boards is still required.

## Board wiring and hardware profiles

Board profiles in `boards/` describe the hardware definition. Per-node mesh
radio settings live in each node config and are edited through `node.radio`:

- SPI: SCK, MOSI, MISO, CS (optional `bus`/`baudrate`)
- control: BUSY, DIO1, RESET (optional)
- SX1262 RF switch: `rf_switch` (`"dio2"` or `"none"`) and/or RXEN/TXEN pins
  via the `antenna` callback
- radio hardware options: `tx_power_dbm` (-9..22), `tcxo_voltage`,
  `tcxo_start_us`, `sync_word`, `crc_on`, `invert_iq`, `rx_boosted_gain`
- defaults: `freq_mhz`, `bw_khz`, `sf`, `cr`, optional `preamble` for hardware
  bring-up; all boards share the same node defaults (`869618` kHz, `62500` Hz,
  SF 8, CR 5, 22 dBm, automatic preamble: 32 for SF<=8, 16 for SF>8)
- optional `fem` (front-end/LNA/PA) truth table and limits:

  ```json
  "fem": {
    "type": "e22p",
    "pins": {"rxen": 17, "txen": 18, "lna_gain": 19},
    "rx": {"rxen": 1, "txen": 0, "lna_gain": 1},
    "tx": {"rxen": 0, "txen": 1, "lna_gain": 0},
    "pa_max_dbm": 22,
    "settle_us": 100
  }
  ```

  `fem.pins` names can be arbitrary control lines; `rxen`/`txen` fall back to
  `radio.pins`. On every RX/TX switch the listed pins are driven to the truth
  table values and the optional settling delay is applied before radio
  activity. `fem.pa_max_dbm` caps the configured TX power. Heltec V4/V4.2
  (GC1109) and V4.3/V4-R8 (KCT8103L) use these GPIO truth tables; other
  register-level FEM sequences would need a board-specific HAL.

- optional `battery` ADC calibration:

  ```json
  "battery": {"adc_pin": 1, "multiplier": 2.0, "offset_mv": 0, "vref_mv": 3300}
  ```

  `radio.init()` configures `battery` to read
  `adc.read_u16() / 65535 * vref_mv * multiplier + offset_mv` (mV). Apps can
  still override with `battery.set_voltage_mv()` /
  `battery.set_voltage_provider()`. `set_voltage_mv`/provider take precedence
  over the board ADC if set.

Profiles are validated strictly (`mcmpy.boards.validate_profile`); standalone
boards can also override the embedded image profile by copying one
`/boards/<id>.json` file to the device.

## MicroPython glue

`_mcmpy` now bridges the radio HAL to ordinary MicroPython objects:

- `_mcmpy.radio_init(spi, cs, busy=None, reset=None, antenna=None, freq_hz=..., bw_hz=..., sf=..., cr=..., preamble=32, tx_power=..., tcxo_mv=..., dio2_rf_switch=..., ...)`
  stores the SPI/Pin objects as GC roots, runs the SX1262 init sequence and
  starts continuous RX. `_mcmpy.tick(now_ms)` services the radio loop, so
  `mesh.run()`/`mesh.step()` drive RX/TX automatically.
- `_mcmpy.radio_status()`, `radio_schedule()`, `radio_set_frequency()`,
  `radio_set_modem()`, `radio_set_preamble()`, `radio_set_tx_power()`,
  `radio_sleep()`, `radio_standby()`, `radio_deinit()`. `radio_schedule()`
  reports derived preset count, current listening preset, equal visit length,
  lossy timing, retune counts and overflow diagnostics.
- On ports with `machine.SPI` (`MICROPY_PY_MACHINE_SPI` /
  `MICROPY_PY_MACHINE_SOFTSPI`), `_mcmpy` uses a **native C SPI fast path**:
  it calls the MicroPython SPI protocol `transfer()` directly with no Python
  calls or temporary bytearrays per transaction. The Python
  `write_readinto()`/`write()` bridge remains as a fallback for fake/custom SPI
  objects (used by the unix-port smoke test).
- CS/BUSY/RESET still use `Pin.value()` calls; a future port-specific HAL can
  replace those with direct GPIO register writes if needed.

Node radio settings live on each node, not in a device-global config. Every
`Repeater` and `Companion` owns a `NodeRadio` handle and persists its fields in
the node config:

```python
rpt.radio.set(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)
rpt.radio.sf.set(9)
rpt.radio.preamble.set(0)  # automatic by SF
rpt.radio.status()         # effective fields with resolved preamble
```

Defaults are `869618` kHz, `62500` Hz, SF 8, CR 5, 22 dBm and `preamble=0`
on every board. Field changes validate, persist atomically, update only that
node's kernel settings, and let the radio loop react at a safe boundary.
Repeater CLI `set radio`/`set freq`/`set tx` and companion
`SET_RADIO_PARAMS` / `SET_RADIO_TX_POWER` update only the node that owns the
command or session.

The kernel stores the resolved preamble and uses it in LoRa airtime estimates
for forwarding delays and TX statistics. Within one network all nodes should
use the same preamble; when nodes share a preset with different preambles, the
SX1262 RX configuration uses the maximum effective preamble across that
preset, while each TX applies the sending node's own preamble. That mixed
preamble path is covered by simulated SPI tests and still needs on-air
validation.

### Automatic presets and time-sharing

The radio loop derives up to two presets from all attached kernels. Preset
identity is the exact effective `(freq_khz, bw_hz, sf)` triple. Coding rate,
TX power and preamble stay per node: coding rate is carried in the explicit
header, TX power is transmit-only, and preamble uses the preset maximum on RX.
All nodes sharing one triple produce one preset with continuous RX and no
time-sharing.

Two distinct triples activate time-sharing automatically. The loop gives both
presets equal visits calculated from symbol time, preamble capture time and a
5 ms retune guard, and marks timing `lossy` when the pair cannot satisfy both
capture and preamble-survival bounds. Visits never switch during TX, CAD or a
reception in progress. Each queued TX frame captures the sending kernel's full
tuning at queue time; TX retunes to that frame's preset, applies its coding
rate, preamble and TX power, and then returns to the scheduled RX visit. A
node update that would produce a third distinct preset is rejected before
saving. `radio.status()["schedule"]` exposes diagnostics only; there is no
primary/secondary configuration.

RX frames are delivered only to kernels matching the listening preset, and
co-located local loopback is copied only to kernels on the sender's preset.
Forwarding, adverts, ACKs, path returns and request tracking therefore stay on
the sender's preset. There is no automatic crossing between presets; an app
can bridge explicitly by receiving on one node and sending through another.

`mesh.run()` lazily initializes the configured SX1262 radio from a single
board profile in `/boards/`, or from the profile embedded in the
firmware image (`_mcmpy_board`) when `/boards/` is absent
(`radio.init(profile=...)` remains available for explicit/multi-profile
setups). Board profile defaults only bring up the hardware; the radio loop then
tunes to the live nodes' derived presets. Underneath, `mcmpy.boards` validates
board profiles, derives hardware bring-up settings and builds the
`machine.SPI`/`Pin` objects and antenna/FEM callback (`find_profile`,
`init_radio`, `radio_config`).

On the C side, each logical node owns a kernel handle while the radio loop
fans RX out only to kernels on the active preset and services one shared TX
queue with captured per-frame tuning (`mcmpy_radio_loop_add_kernel()`); a
companion kernel has forwarding disabled so only the repeater relays. The
SX1262 driver adds an atomic `retune` operation (standby, frequency, modem,
packet params, IRQ clear, RX left off) and a continuous-RX entry that bypasses
a saved RX duty cycle during two-preset sharing without discarding it.

`tests/mpy_radio_smoke.py` runs this glue on the MicroPython unix port with
fake SPI/Pin objects and a simulated SX1262: init sequence, RX -> kernel
forwarding -> TX, TX-done -> RX, local send, CRC error ignore, runtime modem/
frequency/power changes, automatic two-preset schedule diagnostics and deinit.
`tests/c/test_radio_loop.c` covers equal visits, per-preset RX, per-node TX
retuning, per-node TX power/preamble, maximum preset preamble, isolation and
returning to single-preset mode against simulated SPI.

## Low-power RX duty cycle

`mcmpy_sx1262_set_rx_duty_cycle(dev, rx_ms, sleep_ms)` issues SX1262
`SetRxDutyCycle` (opcode 0x94) with 15.625 µs tick units (clamped to 24 bits):
the radio receives for `rx_ms`, sleeps for `sleep_ms`, and repeats. Passing
`(0, 0)` restores continuous RX. The driver remembers the duty-cycle config so
frequency/modem changes, `RX_DONE`/timeout handling, and TX completion all
re-enter the duty cycle via `mcmpy_sx1262_resume_rx()` instead of continuous
RX.

From MicroPython: `radio.set_rx_duty_cycle(rx_ms, sleep_ms)` (or the internal
`_mcmpy.radio_set_rx_duty_cycle`). While two presets are time-shared the loop
uses continuous RX for visits and preserves the saved duty-cycle configuration
so it resumes automatically when only one preset remains. Tested against
simulated SPI in `tests/c/test_sx1262.c`, `tests/c/test_radio_loop.c` and
`tests/mpy_radio_smoke.py`; wake-on-radio / GPIO interrupt wake from deep
sleep remains future work.

## CAD/LBT (listen before talk)

Hardware channel activity detection runs before radio TX when the
originating node's `cad_enabled` preference is on (default on, OpenHop
style; `set cad on|off` CLI and the fixed node config field control it,
`get cad` replies `> on; channel busy: N` with the detected-scan count,
also in `radio.status()["cad_busy_count"]`). The check is per queued
frame in the non-blocking radio loop, mirroring upstream Dispatcher
`checkSend()`:

- A passive reception guard runs first for every TX: while preamble or
  header-valid IRQ flags show a frame arriving, TX defers untouched in
  RX (standby for CAD/TX would abort that frame). Stale latched flags
  expire on preamble/payload stage bounds (upstream
  `CustomSX1262::isReceiving`).
- With CAD enabled, the driver scans from standby: SX1262 uses
  `SetCadParams` (2 symbols, OpenHop SF detPeak table 22/22/24/25/26/30
  for SF7-12, detMin 10, exit to standby) then `SetCad`. Completion arrives
  as `CAD_DONE`/`CAD_DETECTED` IRQ bits through the normal poll.
- TX retunes to the queued frame's preset and tuning before CAD. Busy verdicts
  defer TX 200 ms and the RX scheduler restores the current visit between
  probes; after 4 s continuous busy the frame transmits anyway
  (upstream `getCADFailMaxDuration`). A scan with no completion within
  500 ms counts as clear, and CAD errors transmit anyway (OpenHop host
  behavior), so a CAD fault delays TX by at most one scan timeout per
  retry instead of wedging it. Locally suppressed loopback frames never
  touch the radio and skip CAD.

Tested against simulated SPI in `tests/c/test_sx1262.c` (scan sequences,
latched-flag handling) and `tests/c/test_radio_loop.c` (clear/busy deferral
and retry, 4 s force, scan timeout, reception guard), plus the MicroPython
radio smoke test. SX1262 CAD is bench-validated on XIAO S3 WIO hardware.

## Building images

Board profiles map to MicroPython board directories under
`boards/micropython/<port>/<board>/`:

| Profile | MCU | MicroPython board dir | Artifacts |
|---|---|---|---|
| `heltec_v3` | esp32s3 | `boards/micropython/esp32/heltec_v3` | `mcmpy-heltec_v3.bin`, `.ota` |
| `heltec_v4`, `heltec_v42`, `heltec_v43` | esp32s3 | `boards/micropython/esp32/heltec_v4` | `mcmpy-<board>.bin`, `.ota` |
| `heltec_v4_r8` | esp32s3 | `boards/micropython/esp32/heltec_v4_r8` | `mcmpy-heltec_v4_r8.bin`, `.ota` |
| `xiao_s3_wio` | esp32s3 | `boards/micropython/esp32/xiao_s3_wio` | `mcmpy-xiao_s3_wio.bin`, `.ota` |

Heltec V4/V4.2/V4.3 share the `heltec_v4` MicroPython board directory and
select their FEM wiring via the embedded profile (`heltec_v4.json` /
`heltec_v42.json` use GC1109; `heltec_v43.json` uses KCT8103L); `heltec_v4_r8`
has its own board definition for octal 8 MB PSRAM and also uses KCT8103L.
All Heltec V4 variants use 16 MB flash, native USB-CDC REPL and two 4 MB OTA
app slots (about 7.9 MiB LittleFS). `xiao_s3_wio` uses native USB-CDC, 8 MB
octal PSRAM and two 2.5 MB OTA app slots (about 2.9 MiB LittleFS; physical
flash size 8/16 MB is auto-detected at boot); its board config disables
WPA3-SAE so WPA2/WPA3 transition routers associate using WPA2. Heltec V3 uses
the same two 2.5 MB OTA slots and about 2.9 MiB LittleFS. Partition tables
include `otadata`, `ota_0` and `ota_1`; moving from the older single-slot
layout requires one USB flash with erase.

```bash
tools/build_image.sh --list
tools/build_image.sh unix
# ESP32 requires ESP-IDF installed and exported (idf.py in PATH; CI pins v5.4.2):
source $IDF_PATH/export.sh
tools/build_image.sh heltec_v42
```

The script is pinned to the exact MicroPython tag in `micropython.version`
(`v1.29.0`, managed by Renovate via `renovate.json` and enforced by
`tools/_micropython.sh`). It clones MicroPython into `build/micropython-src` if
needed, builds with `_mcmpy`, the frozen SDK, the embedded `_mcmpy_board`
profile and `micropython/manifest.py`, copies the USB image to
`dist/mcmpy-<board>.bin`, and runs `tools/package_ota.py` over
`micropython.bin` to write `dist/mcmpy-<board>.ota`. Images freeze the full SDK plus
`bundle-networking`, `umqtt.simple`, `umqtt.robust`, `ntptime` and
`webrepl`/`requests`. `.github/workflows/release.yml` builds the ESP32-S3
matrix (Heltec V3/V4/V4.2/V4.3/V4-R8 + XIAO S3 WIO) on manual release
dispatch, bumps the version and attaches the board images to a GitHub release.

## Measured image footprints

Clean build with pinned MicroPython `v1.29.0` (ESP-IDF `v5.4.2`). Both rows
include manager mode, the OTA runtime, the frozen boot hook and the per-node
radio scheduler:

| Board | Flash app used / slot free | Static RAM used / free |
|---|---|---|
| `xiao_s3_wio` | 2,026,864 / 594,576 B of a 2.5 MiB OTA slot (full image 2,092,400 B) | DIRAM 147,651 / 194,109 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v42` | 2,069,008 / 2,125,296 B of a 4 MiB OTA slot (full image 2,134,544 B) | DIRAM 145,727 / 196,033 B of 341,760 B; IRAM 16,383 / 1 B |

On ESP32-S3, "full image" includes bootloader + partition table and the app
is `micropython.bin`; remaining physical flash is registered as LittleFS at
runtime (`~2.9 MiB` on 8 MB boards, `~7.9 MiB` on 16 MB Heltec V4 boards).

## Not yet wired

- No autostart by design: images ship no `main.py`, so a flashed node boots
  to the REPL with the radio uninitialized. The user's `/main.py` chooses
  the personality (repeater, companion, both, custom apps).
- Board profile embedding: `tools/build_image.sh <board>` freezes the selected
  `boards/<id>.json` into the image as the `_mcmpy_board` module, so
  `mesh.run()` auto-initializes the radio without any files copied to
  `/boards/`. A single `/boards/*.json` file on the device still overrides the
  embedded profile (custom boards/rev changes), or pass a profile id/dict to
  `radio.init(...)`. User code is not baked into firmware; copy only the files
  your `main.py` imports.
- On-air validation on real ESP32-S3 boards (radio IRQ/TX/RX, automatic
  two-preset visit timing and retune latency, mixed-preamble reception, TCP
  companion, BLE companion, WiFi STA/AP, TLS)
- Region enforcement in the kernel (duty-cycle budget is implemented)
- Deep-sleep wake-on-radio (RX duty cycle is implemented)
- Direct-register GPIO fast path (SPI is already native C on machine.SPI ports)
