# Roadmap

## Current state (ESP32-S3)

Done:

- Portable C kernel: MeshCore wire packet parse/write, SHA-256 packet hash,
  160-slot dedup, flood/direct forwarding, path append/consume, LoRa airtime and
  SNR-based forwarding delay, outbound queue, core timers, event ring, contacts,
  channels/PSKs, KV store and stats.
- Generic radio ops vtable + radio loop with an SX1262 driver, tested against
  simulated SPI (`tests/c/test_sx1262.c`, `tests/c/test_radio_loop.c`).
- `_mcmpy` MicroPython C module + ctypes backend for CPython; per-node kernel
  handles are dynamically allocated, released on node disposal, and share one
  global radio through the radio loop. Kernel pools and radio-loop queues grow
  lazily on the heap within their ceilings, so node count is RAM-bound.
- Public SDK around abstract `BaseNode` with `Repeater` and `Companion`:
  - one global radio shared by all nodes, RX fan-out; one repeater max,
    multiple companions allowed; headless companions (`port=None, ble=False`)
    act as bots/sensors.
  - typed standalone `Config` plus fixed node config schemas returned by
    `node.config()`, and device-global `RadioConfig` returned by
    `radio.config()` for shared tuning, TX duty cycle, CAD/LBT, interference
    threshold, AGC reset interval and RX power saving. Manager mode owns the
    WiFi and LoRa views and applies radio changes live; apps expose no radio
    editors.
  - device lifecycle `@mesh.boot`, `@mesh.shutdown`, `@mesh.every`,
    `@mesh.after`; typed device/node listeners via `@mesh.listen` and
    `@node.listen` with condition matching, contexts, captures, fact providers
    and protocol request claiming.
  - node stages `Stages.ADMIT` and `Stages.RELAY` with mandatory guards,
    first-match operator policies, two-phase adaptive checks, responder
    policies, decision diagnostics and command contexts.
  - node-local message/advert/request/response/ack/path/control/trace/decision
    events, typed telemetry, companion CLI commands.
  - repeater core owns default advert schedule (zero-hop off, flood 47 h, no
    boot advert); manual `send_advert()` calls and custom `@mesh.every` /
    `@mesh.after` advert timers remain supported; companions never
    auto-advertise.
- Companion binary protocol over TCP, BLE and in-memory transports: encrypted
  messaging, signed self adverts, channel data, message queue/pushes, TLS,
  per-session ACLs, single-connection enforcement, idle timeout and bounded
  outbound queues. BLE transport uses MicroPython `bluetooth`/`ubluetooth`.
- Persistence: C kernel identity/channel/contact/KV snapshot, atomic JSON node
  config autosave with `.bak` fallback, embedded `_mcmpy_board` profile.
- Radio defaults match MeshCore: CR 5, preamble 0 (automatic: 32 symbols for
  SF<=8, 16 for SF>8; explicit override supported), 50% global TX duty cycle,
  CAD/LBT on, interference threshold 0, AGC reset interval 0 and RX power
  saving off, persisted in the device-global `RadioConfig`. Safe RXPS presets (`off`, `conservative`, `balanced`, `max`)
  use the guarded MeshCore level calculator to derive microsecond RX awake/
  sleep periods from SF, bandwidth and preamble. Manager mode initializes the
  SX1262 without kernels and applies settings live.
- ESP32 networking: Wi-Fi STA/AP/STA+AP modes with shared manager config,
  STA-only fallback AP and reconnect supervision, and NTP helpers (`mcmpy.net`),
  async MQTT client (`mcmpy.mqtt`), frozen micropython-lib networking bundle.
- Device-global power saving (`mcmpy.power`, `/config/power/config.json`):
  `powersaving` CLI and manager Power view, 80 MHz CPU cap, WiFi boot/session
  window with 120 second idle stop, DIO1-woken light sleep, USB console hold-off
  and `network: "required"` app conflicts; admin WiFi CLI and `mcmpy manager boot`.
- Hardware profiles and MicroPython board definitions for `heltec_v3`,
  `heltec_v4`, `heltec_v42`, `heltec_v43`, `heltec_v4_r8` and `xiao_s3_wio`.
- Apps are standalone owner-installed Python packages under `/apps/<id>/`
  with an `app.json` manifest, `__init__.py`, an entry module defining
  `setup(app)` and an explicit `AppContext`. Any number can be enabled in
  `/config/manager/apps.json` and run together on one shared device loop,
  radio, VM and heap; configs and nodes scope under `/config/apps/<id>/`.
  Failed app startup rolls back only that app and repeated failures quarantine
  it; manager mode starts when no runnable app remains. Manager mode serves
  the UI over HTTP with selectable AP-only, STA-only with fallback AP, or
  AP+STA modes, app enable/disable/install/backup and shared WiFi and LoRa
  settings.
  There is no legacy `/main.py` boot path. The manager is not a BLE transport
  and apps carry no feature requirements. Legacy public
  `Node`/`Bot`/`Runtime`, `mcmpy.sim` and JSON-lines companion sessions remain
  removed. The public SDK is device/node-only; the internal engine lives in
  `mcmpy._runtime` for tests.
- MicroPython pinned to `v1.29.0` in `micropython.version`; `renovate.json`
  tracks MicroPython GitHub releases and `tools/_micropython.sh` enforces the
  exact tag during image builds.
- Build/deploy tooling: `tools/build_image.sh` (pinned MicroPython, embedded
  board profile, ESP32 image and unix target), `tools/package_ota.py` (header
  plus `micropython.bin` `.ota` package), `tools/deploy.sh` (ESP32 serial
  flashing plus `mpremote`), CI for C/Python/MicroPython smoke tests and a
  release workflow for the ESP32-S3 board matrix.
- ESP32 A/B firmware OTA: `otadata` plus two app slots per board, `.ota`
  package with exact board id, version, size and SHA-256, manager streaming
  upload and rollback endpoints with UI, boot-hook confirmation before app or
  manager code, automatic ESP-IDF rollback, manual slot rollback and narrow
  `/config/firmware/state.json` metadata. Host tests and MicroPython unix
  smoke coverage use a fake partition backend. Hardware validation on XIAO S3
  WIO (ESP32-S3, 8 MB flash) covered the one-time erase migration, manager
  HTTP/UI upload and SHA-256 verification, alternating writes to both slots,
  boot-hook confirmation, automatic rollback of an unconfirmed image, manual
  rollback, and abort/reset mid-upload.
- Measured image footprints (pinned MicroPython v1.29.0, ESP-IDF v5.4.2)
  recorded in `docs/radio.md` and summarized in `docs/architecture.md` for
  `xiao_s3_wio` and `heltec_v42`.
- Shared SDK helpers: `mcmpy.http` (HTTP server/dispatch, strict JSON field
  validation, cookie/session header helpers, static files, SSE, gzip
  precompressed static responses and ETag validation), the device-global
  `mcmpy.auth` shared password and stateless signed SSO cookie service
  (manager-owned salted SHA-256 credential, read-only app verification and
  sliding sessions), saved WiFi helpers
  `net.start_saved()`/`net.ensure_started()`/`net.connect_saved()`/
  `net.start_saved_ap()`, JSON helpers `storage.exists()`/`load_json()`/
  `save_json()`, public `mesh.format_path` and the app-scoped
  `AppContext.config_dir()`; manager mode and the premier web apps use them.
- SDK filtering toolkit (`mcmpy.filtering`): tri-state composable conditions
  using MicroPython `re` captures, event/stage descriptors, stage policies with
  mandatory guards and adaptive checks, responder policies/templates,
  per-node policy documents, multiple policy JSON files with envelopes,
  advert limiter, dead-pair tracker, spam filter and bounded RAM-only table,
  Bloom, rate-gate, correlation and scoring helpers. The Repeater app owns
  per-node filter documents and a Configure > Filters editor/API.
- Flat JSON key/value config files, MeshCore room login/signed-post sync
  primitives, premier installable apps in `apps/` (`repeater` port `8000`,
  `companions` port `8100` with TCP endpoints `8101-8199`, `bot` port `8200`,
  `bbs` port `8300`, `observer` port `8400` with six MQTT/WebSocket uplinks,
  `stats` port `8500` with read-only aggregate device and kernel diagnostics),
  focused starter example app packages in
  `examples/` (`repeater`, `companion_ble`, `companion_tcp`, `python_cli`),
  explicit manifest `files` lists with optional gzip static assets,
  `tools/package_app.py` (compiles app zips to `.mpy` by default with a source
  option) and `tools/build_app_bundles.py`. Manager mode owns the shared web
  password; manager and all web apps use one `mcmpy_session` SSO cookie across
  ports. Every app under `apps/` ships an offline web UI with local fonts and
  **Return to manager**. The old monolithic WebUI, room server and starter app
  directories in `apps/` were removed; BBS room protocol work remains a
  follow-up.
- Hardware CAD/LBT before TX (default on, OpenHop style): global
  `RadioConfig.cad_enabled`, `int_thresh` RSSI interference deferral and
  `agc_reset_interval` periodic AGC reset propagated to the radio loop, with
  SX1262 scans, passive reception guard, 200 ms busy retry and 4 s force-TX
  (upstream Dispatcher), plus
  companion cross-transport eviction, 15 s CURR_TIME TCP heartbeat and 8 h idle
  timeout defaults. SX1262 clear-scan TX validated on XIAO S3 WIO hardware;
  busy-channel deferral, interference threshold and AGC reset validated against
  simulated SPI (no second transmitter on the bench).

Remaining validation and follow-ups:

- Real-hardware validation: Wi-Fi STA/AP and TLS on ESP32, SX1262 on Heltec V4
  family/XIAO, BLE companion over `bluetooth`/`ubluetooth`
  (connection/advertising/notifications/MTU), and on-air interoperability with
  MeshCore nodes/apps. Manager mode host tests cover file/app/firmware/radio
  APIs and boot decisions; hardware still needs manager HTTP serving on ESP32,
  live manager SX1262 initialization/apply, guarded RXPS presets, interference
  threshold/AGC reset enforcement and the per-board recovery button gesture
  validated.
- App catalog in the manager UI (one-click install from release bundles) and
  optional device-wide backup; manual app bundles are implemented.
- Verify all firmware build matrix targets in CI (Heltec V3/V4/V4.2/V4.3/V4-R8
  and XIAO S3 WIO) and publish release artifacts.
- Add flash-backed lazy contact storage so large contact lists and unused
  companions consume less RAM. The Companions app allows more than 8 configured
  nodes, and kernel/radio node capacity is dynamic and RAM-bounded.
- BBS follow-up: room protocol behavior (room advert, login/permissions/sync,
  signed pushes) and any remaining `room_server` features.
- Companion extensions still open: optional USB serial transport and hardware
  validation of BLE pairing/PIN.
- Observer app hardware validation: real RX capture and passive neighbour
  tracking while sharing the radio, concurrent MQTT/WebSocket TLS sessions
  with up to six brokers, heap limits per board, clock/network recovery and
  unverified TLS behaviour on ESP32.
- Stats app hardware validation: live heap, flash, radio loop queue, kernel
  resource and observed traffic readings while sharing the radio with other
  apps, plus manual refresh and Return to manager on ESP32.
- Hardware current measurements and on-air validation of power saving (CPU cap,
  WiFi boot/idle window and app HTTP servers bound while WiFi is off, DIO1
  light sleep, USB hold-off), RXPS presets and the XIAO solar repeater power
  workflow remain empirical. Deep-sleep wake-on-radio and automatic tickless
  idle remain future work; guarded RXPS presets are simulated-SPI tested, with
  on-air validation pending.
- Hardware validation of ESP32 A/B OTA on Heltec boards and true power-loss
  safety during partition writes, boot selection, and state updates.
- Browser/wasm simulator and broader virtual-mesh scenarios.

## Deliberately out of v1

- **Non-ESP32 ports and other radios.** nRF52840, RP2040/RP2350, LR1110,
  kernel-only image flavors and BLE manager access were removed to keep one
  ESP32-S3 + SX1262 stack. On-air MeshCore wire format stays compatible.
- **Radio2 / time-sliced retuning.** It complicates every radio operation and
  app-visible timing. Revisit only if it can be completely hidden from apps.
- **REPL over LoRa.** Use a line-oriented remote shell if remote commands are
  wanted; app upload belongs to manager mode or development tooling.
- **Full MeshCore parity for its own sake.** Keep wire forwarding compatible;
  change or omit anything that does not make sense for a scriptable MCU
  runtime.
- **Sandboxing untrusted apps.** Owner-installed code on LittleFS is trusted.
