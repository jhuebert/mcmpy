# Radio layer (SX1262)

The radio stack is three small C layers:

```
mcmpy_radio_hal_t   port callbacks: SPI transfer, CS, reset, BUSY, millis,
                    delay_ms, optional antenna TX/RX switch
        │
mcmpy_sx1262_t      SX1262 LoRa driver: init/config, RX/TX, IRQs, packet
                    read, sleep/standby, error/status
        │
mcmpy_radio_loop_t  glue: kernel TX callback -> TX queue -> SX1262; SX1262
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
emulates the SX1262 SPI command set and verifies the init sequence, register
writes, frequency/modulation parameters, TX buffer writes, RX reads with
RSSI/SNR conversion, IRQ clearing, sleep/standby and busy timeout.
`tests/c/test_radio_loop.c` runs the driver + kernel together against the
simulated radio: RX -> dedup/forward -> delayed TX -> TX_DONE -> RX.

> These tests validate the driver logic against a simulated SX1262, not real
> RF hardware. The MicroPython glue and image build tooling exist; on-air
> validation on real ESP32-S3/RP2040 boards is still required.

## Board wiring and hardware profiles

Board profiles in `boards/` describe the hardware definition; user RF settings
belong in `radio.settings(...)`:

- SPI: SCK, MOSI, MISO, CS (optional `bus`/`baudrate`)
- control: BUSY, DIO1, RESET (optional)
- RF switch: `rf_switch` (`"dio2"` or `"none"`) and/or RXEN/TXEN pins via the
  `antenna` callback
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
  activity. `fem.pa_max_dbm` caps the configured TX power. Boards with
  register-level FEM/LNA sequences need a board-specific HAL as well.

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

`_mcmpy` now bridges the SX1262 HAL to ordinary MicroPython objects:

- `_mcmpy.radio_init(spi, cs, busy=None, reset=None, antenna=None, freq_hz=..., bw_hz=..., sf=..., cr=..., preamble=32, tx_power=..., tcxo_mv=..., ...)`
  stores the SPI/Pin objects as GC roots, runs the SX1262 init sequence and
  starts continuous RX. `_mcmpy.tick(now_ms)` also services the radio loop, so
  `Runtime.step()`/`mesh.run()` drive RX/TX automatically.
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
create or own it. Configure it outside node code:

```python
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)
# preamble is automatic by default: SF<=8 -> 32 symbols, SF>8 -> 16 symbols
# (MeshCore's preambleLengthForSF rule). Override explicitly if needed:
radio.settings(preamble=16)       # pinned override
radio.settings(preamble="auto")   # return to SF-based automatic preamble
```

Preamble is validated (1..65535 symbols) and applied live via
`mcmpy_sx1262_set_preamble()` (re-writes packet params and restarts the
configured RX mode). Tracking the SF when automatic matches upstream MeshCore;
the C kernel stores the preamble and includes it in LoRa airtime estimates
used for forwarding delays and TX statistics. Changing preamble is a
network-wide compatibility decision: all nodes on the mesh must use the same
value. `radio.status()["preamble_auto"]` reports whether it is automatic.

`mesh.run()` lazily initializes the SX1262 from a single board profile in
`/boards/`, or from the profile embedded in the firmware image
(`_mcmpy_board`) when `/boards/` is absent (`radio.init(profile=...)` remains
available for explicit/multi-profile setups). Settings apply immediately to
hardware and to all existing node runtimes. Underneath, `mcmpy.boards`
validates board profiles, derives radio settings and builds the
`machine.SPI`/`Pin` objects and antenna/FEM callback (`find_profile`,
`init_radio`, `radio_config`).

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

From MicroPython: `_mcmpy.radio_set_rx_duty_cycle(rx_ms, sleep_ms)` or
`mesh.set_rx_duty_cycle(rx_ms, sleep_ms)` / `rt.set_rx_duty_cycle(...)`.
Tested against the simulated SX1262 in `tests/c/test_sx1262.c`,
`tests/c/test_radio_loop.c` and `tests/mpy_radio_smoke.py`; wake-on-radio /
GPIO interrupt wake from deep sleep remains future work.

## Building images

Board profiles map to MicroPython board directories under
`boards/micropython/<port>/<board>/`:

| Profile | MCU | Image | MicroPython board dir | Artifact |
|---|---|---|---|---|
| `waveshare_rp2040_lora` | rp2040 | kernel | `boards/micropython/rp2/waveshare_rp2040_lora` | `.uf2` |
| `heltec_v3` | esp32s3 | connected | `boards/micropython/esp32/heltec_v3` | `.bin` |
| `xiao_s3_wio` | esp32s3 | connected | `boards/micropython/esp32/xiao_s3_wio` | `.bin` |

```bash
tools/build_image.sh --list
tools/build_image.sh unix
MICROPYTHON_DIR=/path/to/micropython tools/build_image.sh waveshare_rp2040_lora
# ESP32 requires ESP-IDF installed and exported (idf.py in PATH):
source $IDF_PATH/export.sh
tools/build_image.sh heltec_v3 --image connected
```

The script clones MicroPython into `build/micropython-src` if needed, builds
with `_mcmpy`, the frozen SDK, the embedded `_mcmpy_board` profile and
`micropython/manifest.py`, and copies the artifact to `dist/`. Kernel images
freeze only the core SDK modules; connected images freeze the full SDK plus
`bundle-networking`, `umqtt.simple`, `umqtt.robust` and `ntptime` from
micropython-lib. `.github/workflows/firmware.yml` builds both images on `v*`
tags/actions and attaches them to GitHub releases. The RP2040 kernel image
builds locally with 1376 KB LittleFS; the ESP32-S3 board definition uses 8 MB
flash, UART REPL and BLE but needs ESP-IDF to produce the image. The
`xiao_s3_wio` image (Seeed XIAO ESP32-S3 + Wio-SX1262) uses native USB-CDC
REPL, 8 MB flash with MicroPython auto-detecting the physical size (8 MB or
16 MB XIAO Plus; the VFS/LittleFS partition grows to all remaining flash), and
enables the 8 MB octal PSRAM (`sdkconfig.spiram_oct` + split GC heap auto-grow,
so Python allocations can expand into PSRAM as needed). Connected ESP32-S3
boards (Heltec V3 and XIAO S3 WIO) use a custom `partitions.csv` with a 3 MB
factory app partition (plenty of growth headroom over the ~1.9 MB image);
MicroPython auto-extends LittleFS across all remaining physical flash.

## Not yet wired

- No autostart by design: images ship no `main.py`, so a flashed node boots
  to the REPL with the radio uninitialized. The user's `/main.py` chooses
  the personality (repeater, companion, both, custom apps).
- Board profile embedding: `tools/build_image.sh <board>` freezes the selected
  `boards/<id>.json` into the image as the `_mcmpy_board` module, so
  `mesh.run()` auto-initializes the radio without any files copied to
  `/boards/`. A single `/boards/*.json` file on the device still overrides the
  embedded profile (custom boards/rev changes), or pass a profile id/dict to
  `radio.init(...)`. Apps are not baked into firmware; copy only the files your
  `main.py` imports.
- On-air validation on real ESP32-S3/RP2040 boards (radio IRQ/TX/RX, TCP
  companion, BLE companion)
- CAD/LBT and region/duty-cycle enforcement in the kernel
- Low-power RX duty cycle / wake-on-radio
- Direct-register GPIO fast path (SPI is already native C on machine.SPI ports)
