# Roadmap

## v0.3 — SDK redesign, multi-board support (done except hardware validation)

Done:

- Portable C kernel: MeshCore wire packet parse/write, SHA-256 packet hash,
  160-slot dedup, flood/direct forwarding, path append/consume, LoRa airtime and
  SNR-based forwarding delay, outbound queue, core timers, event ring, contacts,
  channels/PSKs, KV store and stats.
- Generic radio ops vtable + radio loop with SX1262 and LR1110 drivers (LR1110
  uses the Semtech LR11xx radio/system/regmem driver behind the same HAL),
  tested against simulated SPI (`tests/c/test_sx1262.c`,
  `tests/c/test_lr1110.c`, `tests/c/test_radio_loop.c`).
- `_mcmpy` MicroPython C module + ctypes backend for CPython; per-node kernel
  handles share one global radio through the radio loop.
- Public SDK around abstract `BaseNode` with `Repeater` and `Companion`:
  - one global radio shared by all nodes, RX fan-out; one repeater max,
    multiple companions allowed; headless companions (`port=None, ble=False`)
    act as bots/sensors.
  - typed standalone `Config` plus fixed node config schemas returned by
    `node.config()`, and device-global `RadioConfig` returned by
    `radio.config()`.
  - device decorators `@mesh.boot`, `@mesh.shutdown`, `@mesh.every`,
    `@mesh.after`, `@mesh.on("rx"|"tx"|"advert")`; node handlers/gates/commands
    with named roles (`role=`, `roles=`, `admin=True` alias).
  - node-local message/advert/request/response/ack/path/control/trace events,
    forwarding/rx gates with budget, typed telemetry, companion CLI commands.
  - repeater core owns default advert schedule (zero-hop off, flood 47 h, no
    boot advert); manual `send_advert()` calls and custom `@mesh.every` /
    `@mesh.after` advert timers remain supported; companions never
    auto-advertise.
- Companion binary protocol over TCP, BLE and in-memory transports: encrypted
  messaging, signed self adverts, channel data, message queue/pushes, TLS,
  per-session ACLs, single-connection enforcement, idle timeout and bounded
  outbound queues. BLE transport uses `bluetooth`/`ubluetooth` and falls back
  to nRF52840 `ubluepy` on T1000-E.
- Persistence: C kernel identity/channel/contact/KV snapshot, atomic JSON node
  config autosave with `.bak` fallback, embedded `_mcmpy_board` profile.
- Radio defaults match MeshCore: CR 5 and a single preamble setting (0 =
  automatic: 32 symbols for SF<=8, 16 for SF>8; explicit override supported),
  persisted in the device-global `RadioConfig`; RX duty cycle.
- Connected networking: Wi-Fi STA/AP/STA+AP modes with shared manager config,
  STA-only fallback AP and reconnect supervision, and NTP helpers (`mcmpy.net`),
  async MQTT client (`mcmpy.mqtt`), frozen micropython-lib networking bundle on
  ESP32 connected images; nRF52840/T1000-E connected images are BLE-only.
- Hardware profiles and MicroPython board definitions for `waveshare_rp2040_lora`,
  `heltec_v3`, `heltec_v4`, `heltec_v42`, `heltec_v43`, `heltec_v4_r8`,
  `xiao_s3_wio`, and `t1000e` (nRF52840 + LR1110, S140 7.3.0, UF2 bootloader).
- Legacy Supervisor/signed app-bundle surfaces removed; apps are now plain
  owner-installed directories under `/apps/<id>/` with an `app.json` manifest,
  active pointer and app-scoped configs under `/config/apps/<id>/`. Connected
  images boot into built-in manager mode (files, app install/switch/backup and
  shared WiFi settings) when no app is active or recovery is needed: device
  HTTP UI on WiFi boards (selectable AP-only, STA-only with fallback AP, or
  AP+STA modes), local single-file HTML
  over a separate BLE GATT service for BLE-only boards. Legacy public
  `Node`/`Bot`/`Runtime`, `mcmpy.sim` and JSON-lines companion sessions remain
  removed. The public SDK is device/node-only; the internal engine lives in
  `mcmpy._runtime` for tests.
- MicroPython pinned to `v1.29.0` in `micropython.version`; `renovate.json`
  tracks MicroPython GitHub releases and `tools/_micropython.sh` enforces the
  exact tag during image builds.
- Build/deploy tooling: `tools/build_image.sh` (pinned MicroPython, embedded
  board profile, ESP32/nRF/RP2 paths), `tools/deploy.sh` (ESP32 serial, RP2 UF2
  drive, T1000-E UF2 drive + `mpremote`), CI for C/Python/MicroPython smoke
  tests and release firmware workflow for RP2, nRF52840 and ESP32-S3 boards.
- Measured connected-image footprints (pinned MicroPython v1.29.0, ESP-IDF
  v5.4.2) recorded in `docs/radio.md` and summarized in
  `docs/architecture.md` for `xiao_s3_wio`, `heltec_v42` and `t1000e`.
- Shared SDK helpers: `mcmpy.http` (HTTP server/dispatch, strict JSON
  field validation, auth, static files, SSE, gzip precompressed static
  responses and ETag validation), saved WiFi helpers
  `net.start_saved()`/`net.connect_saved()`/`net.start_saved_ap()`, JSON
  helpers `storage.exists()`/`load_json()`/`save_json()`, public
  `mesh.app_config_dir()` and `mesh.format_path`; manager mode and the WebUI
  app use them.
- Flat JSON key/value config files, MeshCore room login/signed-post sync
  primitives, installable apps in `apps/` (`webui`, `room_server`, `bbs` and
  starter apps usable as starting points), explicit manifest `files` lists
  with optional gzip static assets, `tools/package_app.py` (compiles app zips
  to `.mpy` by default with a source option), `tools/build_app_bundles.py`,
  and `examples/python_cli.py` (admin-only MicroPython eval/exec over CLI).
- Hardware CAD/LBT before TX (default on, OpenHop style): per-node
  `cad_enabled` in kernel and radio loop with SX1262 and LR1110 driver
  scans, passive reception guard, 200 ms busy retry and 4 s force-TX
  (upstream Dispatcher), plus companion cross-transport eviction,
  15 s CURR_TIME TCP heartbeat and 8 h idle timeout defaults. SX1262
  clear-scan TX validated on XIAO S3 WIO hardware; busy-channel
  deferral validated against simulated SPI (no second transmitter on
  the bench); LR1110 CAD simulated-SPI only, T1000-E pending.

Remaining validation and follow-ups:

- Real-hardware validation: LR1110 radio on T1000-E, BLE companion over
  `ubluepy` (connection/advertising/notifications/MTU), Wi-Fi STA/AP and TLS on
  ESP32, SX1262 on Heltec V4 family/XIAO, and on-air interoperability with
  MeshCore nodes/apps. Manager mode host tests cover file/app APIs, boot
  decisions and fake-BLE framing; hardware still needs Web Bluetooth from a
  local HTML file, BLE manager pairing/transfer on T1000-E, manager mode HTTP
  serving on ESP32, and the per-board recovery button gesture validated.
- App catalog in the manager UI (one-click install from release bundles) and
  optional device-wide backup; manual app bundles are implemented.
- Verify all firmware build matrix targets in CI (Heltec V4/V4.2/V4.3/V4-R8,
  XIAO S3 WIO, T1000-E, RP2040) and publish release artifacts.
- Complete the nRF/T1000-E deployment story if a device lacks factory
  SoftDevice/MBR (document/restore S140 layout) and confirm UF2 drive behavior
  across bootloader revisions.
- Convert remaining static C kernel pools (channels, event ring, dedup,
  outbound) to lazily allocated tables; add flash-backed lazy contact storage
  so unused companions consume less RAM.
- Companion extensions still open: optional USB serial transport and hardware
  validation of BLE pairing/PIN.
- Low-power deep-sleep wake-on-radio (RX duty cycle is done).
- Base-firmware A/B OTA/rollback (previously app bundles are no longer part of
  the public API).
- Browser/wasm simulator and broader virtual-mesh scenarios; RP2040 build
  footprint report alongside the ESP32/nRF measurements.

## Deliberately out of v1

- **Radio2 / time-sliced retuning.** It complicates every radio operation and
  app-visible timing. Revisit only if it can be completely hidden from apps.
- **REPL over LoRa.** Use a line-oriented remote shell if remote commands are
  wanted; app upload belongs to manager mode or development tooling.
- **Full MeshCore parity for its own sake.** Keep wire forwarding compatible;
  change or omit anything that does not make sense for a scriptable MCU
  runtime.
- **Sandboxing untrusted apps.** Owner-installed code on LittleFS is trusted.
