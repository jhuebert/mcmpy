# Board profiles

A board profile is a small JSON document describing the MCU family, radio
wiring, peripherals and image flavor. The goal is **one firmware per MCU
family** plus profiles, not a compile-time variant per board.

## Image flavors

| Flavor | Contents | Use |
|---|---|---|
| `kernel` | C kernel + MicroPython + frozen core `mcmpy` SDK (advanced optional modules omitted) | Smallest RAM/flash; no WiFi/BLE/TLS. Best for RP2040/RP2350 and battery/solar nodes. |
| `connected` | Full SDK + WiFi/BLE/TLS/WebREPL and frozen micropython-lib networking (`umqtt.*`, `ntptime`, `requests`) | ESP32-S3/C3/C6 and other boards that can spare the RAM/flash. Network stacks start on demand. |

Each built image freezes the selected board profile as `_mcmpy_board`; a
single `/boards/<id>.json` on the device can override it (custom boards).

## Supported target families

1. **ESP32-S3** — primary target: dual-core, FreeRTOS kernel task, WiFi/BLE, PSRAM option (Heltec V3, Seeed XIAO S3 + Wio-SX1262).
2. **RP2350 / RP2040** — second core for the kernel or Python; WiFi on W variants.
3. **ESP32-C6 / ESP32-C3** — low-cost single-core WiFi/BLE targets.
4. **Later:** nRF52840 (BLE, tight RAM), STM32 with SX1262.

Radios: SX1262/SX1268 first, then SX1276 for legacy boards. LR11xx/LR2021 and
STM32WL can be added behind the radio HAL later.

## Profile schema

```json
{
  "id": "unique_name",
  "name": "Human readable name",
  "mcu": "esp32s3 | esp32c6 | esp32c3 | rp2040 | rp2350 | ...",
  "image": "kernel | connected",
  "flash_mb": 8,
  "ram_kb": 512,
  "psram": false,
  "psram_mb": 0,
  "radio": {
    "chip": "sx1262",
    "spi": {"sck": 9, "mosi": 10, "miso": 11, "cs": 8},
    "pins": {"reset": null, "busy": 13, "dio1": 14, "rxen": null, "txen": null},
    "rf_switch": "dio2",
    "tcxo_voltage": 1.8,
    "tcxo_start_us": 5000,
    "sync_word": 5156,
    "crc_on": true,
    "invert_iq": false,
    "rx_boosted_gain": true,
    "tx_power_dbm": 22
  },
  "fem": {
    "type": "optional front-end name",
    "pins": {"rxen": null, "txen": null, "lna_gain": null},
    "rx": {"rxen": 1, "txen": 0, "lna_gain": 1},
    "tx": {"rxen": 0, "txen": 1, "lna_gain": 0},
    "pa_max_dbm": 22,
    "settle_us": 100
  },
  "battery": {"adc_pin": null, "multiplier": 2.0, "offset_mv": 0, "vref_mv": 3300},
  "peripherals": {
    "i2c0": {"sda": 17, "scl": 18},
    "button": 0,
    "led": 35
  },
  "defaults": {"freq_mhz": 869.525, "bw_khz": 62.5, "sf": 8, "cr": 5}
}
```

`flash_mb` is the board's flash capacity, `ram_kb` is internal SRAM/RAM and
`psram_mb` is external PSRAM (0 when absent). Manager mode shows these specs
and the live free heap on the Device page.

Pin numbers in the example profiles are taken from the MeshCore variant
definitions in this workspace (`variants/heltec_v3`, `variants/xiao_s3_wio`,
`variants/waveshare_rp2040_lora`) and should be verified against the board
schematic before flashing.

`xiao_s3_wio` mirrors the upstream Seeed XIAO ESP32S3 MicroPython board
settings (native USB-CDC REPL, QIO 80 MHz flash, 8 MB octal PSRAM) and the
Wio-SX1262 pinout (SPI 7/9/8 + CS41, RESET42, BUSY40, DIO1 39, RXEN 38, DIO2
TX switch, 1.8 V TCXO). MicroPython auto-detects the physical flash size and
uses all remaining flash for LittleFS; PSRAM is available to the split GC heap.
Connected ESP32-S3 boards (Heltec V3 and XIAO S3 WIO) carry a `partitions.csv`
with a 3 MB factory app partition (~1.1 MB growth headroom over the ~1.9 MB
connected image); everything after the app partition becomes LittleFS.

## Status

The SX1262 driver, kernel radio loop, `_mcmpy` MicroPython radio glue,
`mcmpy.boards` profile loader/`init_radio()` helper (including FEM/LNA truth
table, settling delay and battery ADC calibration), embedded profile freezing
and hardware image build scripts are implemented and tested with simulated
SPI/Pin objects (`docs/radio.md`). Remaining port work: on-air validation on
real boards and a native C SPI HAL for high-rate use.
