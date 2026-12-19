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

`mcmpy_radio_loop_poll()` services IRQs, reads RX frames into the kernel,
starts queued transmissions, and re-enters continuous RX when idle. It has a
4-frame TX queue; frames arriving from the kernel while the radio is busy are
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
> RF hardware. The first hardware board port (ESP32-S3 + SX1262, then RP2040)
> still needs the MicroPython `machine.SPI`/GPIO HAL glue and on-air testing.

## Board wiring

Board profiles in `boards/` describe the pins the HAL glue needs:

- SPI: SCK, MOSI, MISO, CS
- control: BUSY, DIO1, RESET (optional)
- RF switch: DIO2 as switch and/or RXEN/TXEN pins via the `antenna` callback
- TCXO voltage/start time
- defaults: frequency, bandwidth, SF, CR

## MicroPython glue

`_mcmpy` now bridges the SX1262 HAL to ordinary MicroPython objects:

- `_mcmpy.radio_init(spi, cs, busy=None, reset=None, antenna=None, freq_hz=..., bw_hz=..., sf=..., cr=..., tx_power=..., tcxo_mv=..., ...)`
  stores the SPI/Pin objects as GC roots, runs the SX1262 init sequence and
  starts continuous RX. `_mcmpy.tick(now_ms)` also services the radio loop, so
  `Runtime.step()`/`mesh.run()` drive RX/TX automatically.
- `_mcmpy.radio_status()`, `radio_set_frequency()`, `radio_set_modem()`,
  `radio_set_tx_power()`, `radio_sleep()`, `radio_standby()`, `radio_deinit()`.
- The HAL calls `spi.write_readinto()`/`spi.write()`, `cs.value()`,
  `busy.value()`, `reset.value()`, optional `antenna(tx)` and
  `mp_hal_ticks_ms()/mp_hal_delay_ms()`. This Python SPI bridge is intended for
  bring-up and low-rate repeaters; a native C SPI HAL per port is the
  performance follow-up.

`mcmpy.boards` validates board profiles, derives radio settings and builds the
`machine.SPI`/`Pin` objects:

```python
import mcmpy as mesh
from mcmpy.boards import find_profile, init_radio

profile = find_profile("heltec_v3", "/boards")
radio = init_radio(profile)   # machine.SPI + Pin + _mcmpy.radio_init
mesh.add_channel("home", psk=b"...")
mesh.run()
```

`tests/mpy_radio_smoke.py` runs this glue on the MicroPython unix port with
fake SPI/Pin objects and a simulated SX1262: init sequence, RX -> kernel
forwarding -> TX, TX-done -> RX, local send, CRC error ignore, runtime modem/
frequency/power changes and deinit.

## Not yet wired

- On-air validation on real ESP32-S3/RP2040 boards and image build scripts
- flash/LittleFS auto-save for snapshots (SDK helpers + supervisor state path
  exist; supervisor auto-save on changes is next)
- CAD/LBT and region/duty-cycle enforcement in the kernel
- native C SPI HAL per port for high-rate repeaters
