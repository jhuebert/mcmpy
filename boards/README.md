# Board profiles

A board profile is a small JSON document describing the MCU family, radio
wiring, peripherals and image flavor. The goal is **one firmware per MCU
family** plus profiles, not a compile-time variant per board.

## Image flavors

| Flavor | Contents | Use |
|---|---|---|
| `kernel` | C kernel + MicroPython + frozen `mcmpy` SDK/supervisor | Smallest RAM/flash; no WiFi/BLE/TLS. Best for RP2040/RP2350 and battery/solar nodes. |
| `connected` | `kernel` + WiFi/BLE/TLS/WebREPL support | ESP32-S3/C3/C6 and other boards that can spare the RAM/flash. Network stacks start on demand. |

## Supported target families

1. **ESP32-S3** — primary target: dual-core, FreeRTOS kernel task, WiFi/BLE, PSRAM option.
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
  "psram": false,
  "radio": {
    "chip": "sx1262",
    "spi": {"sck": 9, "mosi": 10, "miso": 11, "cs": 8},
    "pins": {"reset": null, "busy": 13, "dio1": 14, "rxen": null, "txen": null},
    "rf_switch": "dio2",
    "tcxo_voltage": 1.8,
    "rx_boosted_gain": true,
    "tx_power_dbm": 22
  },
  "peripherals": {
    "i2c0": {"sda": 17, "scl": 18},
    "button": 0,
    "led": 35
  },
  "defaults": {"freq_mhz": 869.525, "bw_khz": 62.5, "sf": 8, "cr": 5}
}
```

Pin numbers in the example profiles are taken from the MeshCore variant
definitions in this workspace (`variants/heltec_v3`, `variants/waveshare_rp2040_lora`)
and should be verified against the board schematic before flashing.

## Status

The SX1262 driver, kernel radio loop, `_mcmpy` MicroPython radio glue and
`mcmpy.boards` profile loader/`init_radio()` helper are implemented and tested
with fake SPI/Pin objects (`docs/radio.md`). Remaining port work: hardware image
build scripts, on-air validation and a native C SPI HAL for high-rate use.
