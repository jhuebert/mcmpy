# Radio layer (SX1262 + LR1110)

The radio stack is four small C layers:

```
mcmpy_radio_hal_t   port callbacks: SPI transfer, CS, reset, BUSY, millis,
                    delay_ms, optional antenna TX/RX switch
        │
mcmpy_sx1262_t      SX1262 LoRa driver: init/config, RX/TX, IRQs, packet
mcmpy_lr1110_t      LR1110 driver (Semtech LR11xx Clear BSD driver behind HAL)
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
and `tests/c/test_lr1110.c` emulate each chip's SPI command set and verify the
init sequence, register/config writes, frequency/modulation parameters, TX
buffer writes, RX reads with RSSI/SNR conversion, IRQ clearing/mapping,
sleep/standby, duty cycle and busy timeout. `tests/c/test_radio_loop.c` runs
the SX1262 driver + kernel together against simulated radio: RX ->
dedup/forward -> delayed TX -> TX_DONE -> RX.

> These tests validate driver logic against simulated SPI, not real RF
> hardware. The MicroPython glue and image build tooling exist; on-air
> validation on real ESP32-S3/nRF52840/RP2040 boards is still required.

## LR1110 configuration (T1000-E)

`mcmpy_lr1110_config_t` covers frequency, LoRa bandwidth/SF/CR/LDRO, preamble,
TX power (-17..22 dBm with LP/HP PA selection), sync word (private `0x12`
default), CRC/IQ inversion, RX boosted gain, TCXO voltage/start time, and the
internal DIO RF-switch truth table (`enable`, `standby`, `rx`, `tx`, `tx_hp`,
`gnss`). `_mcmpy.radio_init(chip="lr1110", ...)` selects this driver and passes
the truth-table values. T1000-E uses SPI SCK 11 / MOSI 41 / MISO 40 / CS 12,
RESET 42, BUSY 7, DIO1 33, TCXO 1.6 V, and the table `enable=15, standby=0,
rx=9, tx=11, tx_hp=10, gnss=4`. The driver uses the Clear BSD Semtech LR11xx
driver under `src/lr11xx/` (radio/system/regmem), including the sync-word
command for firmware >= 0x0303, retried reads, RX duty cycle and sleep/wakeup.

## Board wiring and hardware profiles

Board profiles in `boards/` describe the hardware definition; runtime RF
settings live in the device-global `RadioConfig` (`radio.config()`):

- SPI: SCK, MOSI, MISO, CS (optional `bus`/`baudrate`)
- control: BUSY, DIO1, RESET (optional)
- radio chip: `radio.chip` (`"sx1262"` or `"lr1110"`)
- SX1262 RF switch: `rf_switch` (`"dio2"` or `"none"`) and/or RXEN/TXEN pins
  via the `antenna` callback; LR1110 internal DIO switch uses
  `radio.rf_switch_table`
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

- `_mcmpy.radio_init(spi, cs, busy=None, reset=None, antenna=None, chip="sx1262", freq_hz=..., bw_hz=..., sf=..., cr=..., preamble=32, tx_power=..., tcxo_mv=..., ...)`
  stores the SPI/Pin objects as GC roots, runs the selected driver's init
  sequence and starts continuous RX. For LR1110 it also accepts
  `rf_switch_enable/standby/rx/tx/tx_hp/gnss`; for SX1262 it accepts
  `dio2_rf_switch`. `_mcmpy.tick(now_ms)` services the radio loop, so
  `mesh.run()`/`mesh.step()` drive RX/TX automatically.
- `_mcmpy.radio_status()`, `radio_set_frequency()`, `radio_set_modem()`,
  `radio_set_preamble()`, `radio_set_tx_power()`, `radio_sleep()`,
  `radio_standby()`, `radio_deinit()`.
- On ports with `machine.SPI` (`MICROPY_PY_MACHINE_SPI` /
  `MICROPY_PY_MACHINE_SOFTSPI`), `_mcmpy` uses a **native C SPI fast path**:
  it calls the MicroPython SPI protocol `transfer()` directly with no Python
  calls or temporary bytearrays per transaction. The Python
  `write_readinto()`/`write()` bridge remains as a fallback for fake/custom SPI
  objects (used by the unix-port smoke test).
- CS/BUSY/RESET still use `Pin.value()` calls; a future port-specific HAL can
  replace those with direct GPIO register writes if needed.

Radio is a device-wide singleton service imported as `radio`; nodes never
create, own or persist it. Tuning lives in one fixed-schema `RadioConfig`
at `/config/radio/config.json`, returned by `radio.config()`:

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
cfg.preamble.set(16)  # pinned override
```

Defaults are `869618` kHz, `62500` Hz, SF 8, CR 5, 22 dBm and `preamble=0`.
Field changes validate, persist atomically, and apply immediately to hardware
and every node runtime. Construction and reads write nothing. Repeaters and
companions have no radio fields in their node configs; repeater CLI
`set radio`/`set freq`/`set tx` and companion `SET_RADIO_PARAMS` /
`SET_RADIO_TX_POWER` update the same `RadioConfig`.

An explicit preamble is validated (1..65535 symbols) and applied live via
`mcmpy_sx1262_set_preamble()` (re-writes packet params and restarts the
configured RX mode). Tracking the SF when automatic matches upstream MeshCore;
the C kernel stores the resolved preamble and includes it in LoRa airtime
estimates used for forwarding delays and TX statistics. Changing preamble is a
network-wide compatibility decision: all nodes on the mesh must use the same
value. `radio.status()` reports the effective `preamble` and derives
`preamble_auto` from `config().preamble == 0`.

`mesh.run()` lazily initializes the configured radio (SX1262 or LR1110) from
a single board profile in `/boards/`, or from the profile embedded in the
firmware image (`_mcmpy_board`) when `/boards/` is absent
(`radio.init(profile=...)` remains available for explicit/multi-profile
setups). The active `RadioConfig` is applied immediately to hardware and to all
existing node runtimes. Underneath, `mcmpy.boards` validates board profiles,
derives hardware bring-up settings and builds the `machine.SPI`/`Pin` objects
and antenna/FEM callback (`find_profile`, `init_radio`, `radio_config`).

On the C side, each logical node owns a kernel handle while the radio loop
fans out each received frame to all kernels and services one shared TX queue
(`mcmpy_radio_loop_add_kernel()`); a companion kernel has forwarding disabled
so only the repeater relays.

`tests/mpy_radio_smoke.py` runs this glue on the MicroPython unix port with
fake SPI/Pin objects and a simulated SX1262: init sequence, RX -> kernel
forwarding -> TX, TX-done -> RX, local send, CRC error ignore, runtime modem/
frequency/power changes and deinit.

## Low-power RX duty cycle

`mcmpy_sx1262_set_rx_duty_cycle(dev, rx_ms, sleep_ms)` issues SX1262
`SetRxDutyCycle` (opcode 0x94) with 15.625 µs tick units (clamped to 24 bits):
the radio receives for `rx_ms`, sleeps for `sleep_ms`, and repeats. Passing
`(0, 0)` restores continuous RX. The driver remembers the duty-cycle config so
frequency/modem changes, `RX_DONE`/timeout handling, and TX completion all
re-enter the duty cycle via `mcmpy_sx1262_resume_rx()` instead of continuous
RX.

From MicroPython: `radio.set_rx_duty_cycle(rx_ms, sleep_ms)` (or the internal
`_mcmpy.radio_set_rx_duty_cycle`). Tested against simulated SPI in
`tests/c/test_sx1262.c`, `tests/c/test_lr1110.c`, `tests/c/test_radio_loop.c`
and `tests/mpy_radio_smoke.py`; wake-on-radio / GPIO interrupt wake from deep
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
  `CustomSX1262::isReceiving` / `CustomLR1110::isReceiving`).
- With CAD enabled, the driver scans from standby: SX1262 uses
  `SetCadParams` (2 symbols, OpenHop SF detPeak table 22/22/24/25/26/30
  for SF7-12, detMin 10, exit to standby) then `SetCad`; LR1110 uses
  `lr11xx_radio_set_cad_params` (2 symbols, RadioLib LR11xx SF detPeak
  table, detMin 10, standby-RC exit) then `set_cad`. Completion arrives
  as `CAD_DONE`/`CAD_DETECTED` IRQ bits through the normal poll.
- Busy verdicts defer TX 200 ms with the radio back in RX between
  probes; after 4 s continuous busy the frame transmits anyway
  (upstream `getCADFailMaxDuration`). A scan with no completion within
  500 ms counts as clear, and CAD errors transmit anyway (OpenHop host
  behavior), so a CAD fault delays TX by at most one scan timeout per
  retry instead of wedging it. Locally suppressed loopback frames never
  touch the radio and skip CAD.

Tested against simulated SPI in `tests/c/test_sx1262.c`,
`tests/c/test_lr1110.c` (scan sequences, latched-flag handling) and
`tests/c/test_radio_loop.c` (clear/busy deferral and retry, 4 s force,
scan timeout, reception guard), plus the MicroPython radio smoke test.
SX1262 CAD is bench-validated on XIAO S3 WIO hardware; LR1110 CAD is
simulated-SPI tested only (T1000-E hardware validation pending).

## Building images

Board profiles map to MicroPython board directories under
`boards/micropython/<port>/<board>/`:

| Profile | MCU | Image | MicroPython board dir | Artifact |
|---|---|---|---|---|
| `waveshare_rp2040_lora` | rp2040 | kernel | `boards/micropython/rp2/waveshare_rp2040_lora` | `.uf2` |
| `heltec_v3` | esp32s3 | connected | `boards/micropython/esp32/heltec_v3` | `.bin` |
| `heltec_v4`, `heltec_v42`, `heltec_v43` | esp32s3 | connected | `boards/micropython/esp32/heltec_v4` | `.bin` |
| `heltec_v4_r8` | esp32s3 | connected | `boards/micropython/esp32/heltec_v4_r8` | `.bin` |
| `xiao_s3_wio` | esp32s3 | connected | `boards/micropython/esp32/xiao_s3_wio` | `.bin` |
| `t1000e` | nrf52840 | connected | `boards/micropython/nrf/t1000e` | `.uf2` |

Heltec V4/V4.2/V4.3 share the `heltec_v4` MicroPython board directory and
select their FEM wiring via the embedded profile (`heltec_v4.json` /
`heltec_v42.json` use GC1109; `heltec_v43.json` uses KCT8103L); `heltec_v4_r8`
has its own board definition for octal 8 MB PSRAM and also uses KCT8103L.
All Heltec V4 variants use 16 MB flash, native USB-CDC REPL and a 4 MB factory
app partition. `xiao_s3_wio` uses native USB-CDC, 8 MB octal PSRAM and a 3 MB
factory app partition (physical flash size 8/16 MB is auto-detected at boot);
its board config disables WPA3-SAE so WPA2/WPA3 transition routers associate
using WPA2.
`t1000e` uses the nRF52840 with LR1110, S140 7.3.0 SoftDevice, 128 KiB
LittleFS and the factory UF2 bootloader layout (`0xF4000-0x100000`).

```bash
tools/build_image.sh --list
tools/build_image.sh unix
MICROPYTHON_DIR=/path/to/micropython tools/build_image.sh waveshare_rp2040_lora
# ESP32 requires ESP-IDF installed and exported (idf.py in PATH; CI pins v5.4.2):
source $IDF_PATH/export.sh
tools/build_image.sh heltec_v42 --image connected
# nRF52840 requires Arm GCC; S140 7.3.0 is downloaded if missing:
tools/build_image.sh t1000e --image connected
```

The script is pinned to the exact MicroPython tag in `micropython.version`
(`v1.29.0`, managed by Renovate via `renovate.json` and enforced by
`tools/_micropython.sh`). It clones MicroPython into `build/micropython-src` if
needed, builds with `_mcmpy`, the frozen SDK, the embedded `_mcmpy_board`
profile and `micropython/manifest.py`, and copies the artifact to `dist/`.
Kernel images freeze the core SDK without companion transports; connected ESP32
images freeze the full SDK plus `bundle-networking`, `umqtt.simple`,
`umqtt.robust`, `ntptime` and `webrepl`/`requests`; connected nRF52840 images
are BLE-only (`MCMPY_NETWORK_MODULES=0`, no socket/network modules).
`.github/workflows/release.yml` builds RP2040, T1000-E and the ESP32-S3
matrix (Heltec V3/V4/V4.2/V4.3/V4-R8 + XIAO S3 WIO) on manual release
dispatch, bumps the version and attaches the board images to a GitHub release.

## Measured connected-image footprints

Clean build with pinned MicroPython `v1.29.0` (ESP-IDF `v5.4.2`, Arm GCC
14.2.1 for nRF52840). The `xiao_s3_wio` and `t1000e` rows include manager mode
and the frozen boot hook; the Heltec row predates manager mode and needs an
ESP-IDF rebuild to refresh its figures:

| Board | Flash app used / free | Static RAM used / free |
|---|---|---|
| `xiao_s3_wio` | 2,090,608 / 1,055,120 B of 3 MiB (full image 2,156,144 B) | DIRAM 147,459 / 194,301 B of 341,760 B; IRAM 16,383 / 1 B |
| `heltec_v42` | 1,948,032 / 2,246,272 B of 4 MiB (full image 2,013,568 B) | DIRAM 145,367 / 196,393 B of 341,760 B; IRAM 16,383 / 1 B |
| `t1000e` | 578,064 / 130,544 B of 708,608 B (0xAD000 app slot; UF2 1,156,608 B) | data+bss 6,444 B used of 204,800 B app RAM (198,356 B free; 8 KiB stack + 190,164 B GC heap) |

On ESP32-S3, "full image" includes bootloader + partition table and the app
is `micropython.bin`; remaining physical flash is registered as LittleFS at
runtime (`~4.9 MiB` on 8 MB XIAO, `~11.5 MiB` on 16 MB Heltec). On T1000-E,
the layout is SoftDevice/MBR `0x0-0x27000`, app `0x27000-0xD4000`, LittleFS
`0xD4000-0xF4000` (128 KiB), UF2 bootloader `0xF4000-0x100000`.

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
- On-air validation on real ESP32-S3/nRF52840/RP2040 boards (radio IRQ/TX/RX,
  TCP companion, BLE companion, WiFi STA/AP, TLS)
- Region enforcement in the kernel (duty-cycle budget is implemented)
- Deep-sleep wake-on-radio (RX duty cycle is implemented)
- Direct-register GPIO fast path (SPI is already native C on machine.SPI ports)
