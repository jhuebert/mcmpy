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
has a shared growable TX queue (initial 4 slots, ceiling 16); frames arriving
while the radio is busy are queued and excess frames are counted in
`tx_dropped`. `mcmpy_radio_loop_init()` accepts a NULL kernel for radio-only
operation such as manager mode, and kernels can attach later with
`mcmpy_radio_loop_add_kernel()`.

## SX1262 configuration

`mcmpy_sx1262_config_t` covers frequency, bandwidth (SX1262 discrete values:
7.8, 10.4, 15.6, 20.8, 31.25, 41.7, 62.5, 125, 250 or 500 kHz), SF 5–12,
coding rate 5–8 (4/5–4/8), preamble, TX power (-9..22 dBm), sync word
(default `0x1424` private LoRa), CRC, IQ inversion, RX boosted gain, TCXO
voltage/start time, and DIO2 RF switch control. The driver applies the
datasheet PA optimal settings for 22/20/17/14 dBm and nominal settings
otherwise, plus the SX1262 LDRO rule when symbol time exceeds 16 ms. Init also
applies the upstream SX1262 AGC lockup fix: read-modify-write register `0x8B5`,
setting bit 0, so strong off-channel interference does not leave the receiver
deaf. When a TCXO is configured the driver runs `Calibrate(0x7F)` after
`SetDIO3AsTCXOCtrl`, matching upstream CustomSX1262.

`SetTx` uses a completion timeout of twice the packet airtime plus 100 ms, and
`GetIrqStatus` reads validate the awake mode status nibble and reject reserved
IRQ bits. A TX finishes only on an exact `TX_DONE`; mixed or garbage bits do
not complete it. The radio loop tracks the in-flight deadline, retries a frame
once if completion never arrives (chip timeout, invalid IRQ or deadline), then
counts it in `tx_dropped`. RX gain changes drop to standby before writing
`0x08AC` and resume the configured RX mode afterward; failed frequency/modem/
preamble/power/gain setters restore the cached configuration.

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

Board profiles in `boards/` describe the hardware definition and bring-up
defaults; runtime RF settings live in the device-global `RadioConfig`
(`radio.config()`), edited centrally in manager mode:

- SPI: SCK, MOSI, MISO, CS (optional `bus`/`baudrate`)
- control: BUSY, DIO1, RESET (optional)
- SX1262 RF switch: `rf_switch` (`"dio2"` or `"none"`) and/or RXEN/TXEN pins
  via the `antenna` callback
- radio hardware options: `tx_power_dbm` (-9..22), `tcxo_voltage`,
  `tcxo_start_us`, `sync_word`, `crc_on`, `invert_iq`, `rx_boosted_gain`
- defaults: `freq_mhz`, `bw_khz`, `sf`, `cr`, optional `preamble` (symbols;
  automatic by default: 32 for SF<=8, 16 for SF>8, matching MeshCore)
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
- `_mcmpy.radio_status()`, `radio_set_frequency()`, `radio_set_modem()`,
  `radio_set_preamble()`, `radio_set_tx_power()`,
  `radio_set_rx_duty_cycle(rx_us, sleep_us)`, `radio_sleep()`,
  `radio_standby()`, `radio_deinit()`. `radio_init()` also works with no
  attached kernels so manager mode can initialize and apply the radio live.
- On ports with `machine.SPI` (`MICROPY_PY_MACHINE_SPI` /
  `MICROPY_PY_MACHINE_SOFTSPI`), `_mcmpy` uses a **native C SPI fast path**:
  it calls the MicroPython SPI protocol `transfer()` directly with no Python
  calls or temporary bytearrays per transaction. The Python
  `write_readinto()`/`write()` bridge remains as a fallback for fake/custom SPI
  objects (used by the unix-port smoke test).
- CS/BUSY/RESET still use `Pin.value()` calls; a future port-specific HAL can
  replace those with direct GPIO register writes if needed.

Radio is a device-wide singleton service imported as `radio`; nodes never
create, own or persist radio settings. Tuning, regional duty limits, CAD/LBT
and RX power saving live in one fixed-schema `RadioConfig` at
`/config/radio/config.json`, returned by `radio.config()`:

```python
from mcmpy import radio

cfg = radio.config()
cfg.freq_khz.set(869618)
cfg.bw_hz.set(62500)
cfg.sf.set(8)
cfg.cr.set(5)
cfg.tx_power.set(22)
# preamble 0 = automatic by SF (SF<=8 -> 32 symbols, SF>8 -> 16 symbols)
cfg.preamble.set(0)
cfg.preamble.set(16)         # pinned override
cfg.tx_duty_cycle.set(10.0)  # global TX duty percent, 1..100
cfg.cad_enabled.set(True)    # global CAD/LBT before TX
cfg.rx_power_saving.set("balanced")  # off|conservative|balanced|max
```

Defaults are `869618` kHz, `62500` Hz, SF 8, CR 5, 22 dBm, `preamble=0`,
`tx_duty_cycle=50.0`, `cad_enabled=True` and `rx_power_saving="off"`. Field
changes validate, persist atomically, propagate to every node runtime, and
apply enforced radio fields immediately to hardware. Construction and reads
write nothing. Repeaters and companions have no radio, duty-cycle or CAD
fields in their node configs. Repeater CLI `set radio`/`set freq`/`set tx`/
`set dutycycle`/`set af`/`set cad` and companion
`SET_RADIO_PARAMS`/`SET_RADIO_TX_POWER` update the same global `RadioConfig`
and therefore affect every node on the device.

An explicit preamble is validated (1..65535 symbols) and applied live via
`mcmpy_sx1262_set_preamble()` (re-writes packet params and restarts the
configured RX mode). Tracking the SF when automatic matches upstream MeshCore;
the C kernel stores the resolved preamble and includes it in LoRa airtime
estimates used for forwarding delays and TX statistics. Changing preamble is a
network-wide compatibility decision: all nodes on the mesh must use the same
value. `radio.status()` reports the effective `preamble`, derives
`preamble_auto` from `config().preamble == 0`, and includes the derived
`tx_duty_cycle`, `airtime_factor` (`100 / duty - 1`), `cad_enabled` and RX
power saving periods.

`mesh.run()` lazily initializes the configured SX1262 radio from a single
board profile in `/boards/`, or from the profile embedded in the
firmware image (`_mcmpy_board`) when `/boards/` is absent
(`radio.init(profile=...)` remains available for explicit/multi-profile
setups). Manager mode initializes the radio at startup with no nodes or kernels
and applies `RadioConfig` live; saving a valid config persists it and reports
hardware apply status, and a failed apply remains saved for the next boot.
Underneath, `mcmpy.boards` validates board profiles, derives hardware bring-up
settings and builds the `machine.SPI`/`Pin` objects and antenna/FEM callback
(`find_profile`, `init_radio`, `radio_config`).

On the C side, each logical node owns a kernel handle while the radio loop
fans out each received frame to all attached kernels and services one shared,
growable TX queue (`mcmpy_radio_loop_add_kernel()` /
`mcmpy_radio_loop_remove_kernel()`); the kernel list is RAM-bounded rather than
a fixed slot count, and a companion kernel has forwarding disabled so only the
repeater relays.

`tests/mpy_radio_smoke.py` runs this glue on the MicroPython unix port with
fake SPI/Pin objects and a simulated SX1262: init sequence, RX -> kernel
forwarding -> TX, TX-done -> RX, local send, CRC error ignore, runtime modem/
frequency/power changes and deinit.

## RX power saving

`RadioConfig.rx_power_saving` selects one of four safe guarded presets:
`off` (continuous RX), `conservative`, `balanced` or `max`. `off` restores
continuous RX. The other presets are derived from the configured SF, bandwidth
and effective preamble (the configured preamble when non-zero, otherwise the
SF-derived 32/16-symbol preamble). `radio.rx_power_saving_periods(mode, sf,
bw_hz, preamble)` ports the guarded level ladder, sleep floor, 15.625 us tick
snapping and SX1262 timer guard from the MeshCore RXPowerSaving layer. Explicit
preambles below 16 symbols, or geometries that cannot fit a guarded preset,
are rejected by `radio.update_config()` and manager mode.

`RadioConfig.rx_boosted_gain` defaults to `True`. Turning it off calls
`mcmpy_sx1262_set_rx_boost(dev, 0)` which rewrites the SX1262 RX gain while
preserving the current RX/RXPS mode, saving roughly 0.5 mA with 1 to 2 dB less
RX sensitivity. A repeater that needs maximum range should keep boosted gain
on.

`mcmpy_sx1262_set_rx_duty_cycle(dev, rx_us, sleep_us)` issues SX1262
`SetRxDutyCycle` (opcode 0x94) in microsecond periods, applies the TCXO
sleep-transition subtraction and the SX1262 timer workaround, sets
`SetLoRaSymbNumTimeout` (96 symbols when the RX window leaves room, cleared on
continuous RX), and remembers the configured periods so frequency/modem
changes, `RX_DONE`/timeout handling and TX completion re-enter the duty cycle
via `mcmpy_sx1262_resume_rx()`. A failed arm falls back to continuous RX and
stops retrying after three consecutive failures until the config is applied
again; passing `(0, 0)` restores continuous RX. While RX duty cycling is armed
and the SX1262 BUSY line marks its sleep phase, the driver skips SPI IRQ
probes and reception checks so polling cannot wake the chip or break the cycle.
The radio loop skips noise-floor samples while RXPS is armed, then every 60 s
temporarily switches to continuous RX for a settle delay and up to 64 samples
before restoring the duty cycle. The
`_mcmpy.radio_set_rx_duty_cycle(rx_us, sleep_us)` hook remains the low-level
MicroPython binding for this primitive; manager mode and `RadioConfig` use the
guarded RXPS presets above. Device tickless light sleep waits in
the asyncio scheduler's idle poll through the native helper (waking on task
notifications such as BLE IRQs and timers) while the radio loop polls the
SX1262 IRQ on device ticks; deep sleep wake-on-radio remains future work.

Tested against simulated SPI in `tests/c/test_sx1262.c`,
`tests/c/test_radio_loop.c` and `tests/mpy_radio_smoke.py`, plus the Python
guard calculator tests. The guarded presets are designed to preserve preamble
capture geometry; bench measurements on XIAO S3 WIO showed lower idle current
with the `max` preset and non-boosted gain, while on-air reliability and
sensitivity remain empirical. Deep-sleep wake-on-radio remains future work.

## CAD/LBT (listen before talk)

Hardware channel activity detection runs before radio TX when the global
`RadioConfig.cad_enabled` setting is on (default on, OpenHop style;
manager's LoRa view, `set cad on|off` CLI and `radio.config().cad_enabled`
control it, `get cad` replies `> on; channel busy: N` with the detected-scan
count, also in `radio.status()["cad_busy_count"]`). Every node shares this
setting. The check is per queued frame in the non-blocking radio loop,
mirroring upstream Dispatcher `checkSend()`:

- A passive reception guard runs first for every TX: while preamble or
  header-valid IRQ flags show a frame arriving, TX defers untouched in
  RX (standby for CAD/TX would abort that frame). Stale latched flags
  expire on preamble/payload stage bounds (upstream
  `CustomSX1262::isReceiving`).
- With CAD enabled, the driver scans from standby: SX1262 uses
  `SetCadParams` (2 symbols, OpenHop SF detPeak table 22/22/24/25/26/30
  for SF7-12, detMin 10, exit to standby) then `SetCad`. Completion arrives
  as `CAD_DONE`/`CAD_DETECTED` IRQ bits through the normal poll.
- Busy verdicts defer TX 200 ms with the radio back in RX between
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

## Noise floor

The radio loop samples idle RX RSSI in batches of 64 accepted samples, skipping
readings at or above `noise_floor_dbm + 14` dB as interference, and publishes
the clamped average as `radio.status()["noise_floor_dbm"]`. Batches recalibrate
every 60 s over a 5 s window. Tested against simulated SPI in
`tests/c/test_radio_loop.c`; hardware timing remains empirical.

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
`micropython.bin` to write `dist/mcmpy-<board>.ota`. Images freeze the full SDK
plus micropython-lib `ssl`, `requests` and `mip`. `.github/workflows/release.yml` builds the ESP32-S3
matrix (Heltec V3/V4/V4.2/V4.3/V4-R8 + XIAO S3 WIO) on manual release
dispatch, bumps the version and attaches the board images to a GitHub release.

## Measured image footprints

Clean build with pinned MicroPython `v1.29.0` (ESP-IDF `v5.4.2`). All rows
include manager mode, the OTA runtime and the frozen boot hook:

| Board | Flash app used / slot free | Static RAM used / free |
|---|---|---|
| `heltec_v3` | 2,204,544 / 416,896 B of a 2.5 MiB OTA slot (full image 2,270,080 B) | DIRAM 144,231 / 197,529 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v4` | 2,210,288 / 1,984,016 B of a 4 MiB OTA slot (full image 2,275,824 B) | DIRAM 146,787 / 194,973 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v42` | 2,210,304 / 1,984,000 B of a 4 MiB OTA slot (full image 2,275,840 B) | DIRAM 146,787 / 194,973 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v43` | 2,210,304 / 1,984,000 B of a 4 MiB OTA slot (full image 2,275,840 B) | DIRAM 146,787 / 194,973 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v4_r8` | 2,213,696 / 1,980,608 B of a 4 MiB OTA slot (full image 2,279,232 B) | DIRAM 150,231 / 191,529 B of 341,760 B; IRAM 16,383 / 1 B |
| `xiao_s3_wio` | 2,168,304 / 453,136 B of a 2.5 MiB OTA slot (full image 2,233,840 B) | DIRAM 148,695 / 193,065 B of 341,760 B; IRAM 16,383 / 1 B |

On ESP32-S3, "full image" includes bootloader + partition table and the app
is `micropython.bin`; remaining physical flash is registered as LittleFS at
runtime (`~2.9 MiB` on 8 MB boards, `~7.9 MiB` on 16 MB Heltec V4 boards).

## Not yet wired

- No autostart by design: images ship no app packages, so a flashed device
  boots to manager mode and initializes the radio there so manager LoRa
  settings apply live. Enabled apps then create the personality (repeater,
  companion, both, custom apps) using the same global radio config.
- Board profile embedding: `tools/build_image.sh <board>` freezes the selected
  `boards/<id>.json` into the image as the `_mcmpy_board` module, so
  `mesh.run()` auto-initializes the radio without any files copied to
  `/boards/`. A single `/boards/*.json` file on the device still overrides the
  embedded profile (custom boards/rev changes), or pass a profile id/dict to
  `radio.init(...)`. User code is not baked into firmware; copy only the files
  your `main.py` imports.
- On-air validation on real ESP32-S3 boards (radio IRQ/TX/RX, TCP companion,
  BLE companion, WiFi STA/AP, TLS)
- Region enforcement in the kernel (duty-cycle budget is implemented)
- Deep-sleep wake-on-radio (guarded RXPS presets are implemented)
- Direct-register GPIO fast path (SPI is already native C on machine.SPI ports)
