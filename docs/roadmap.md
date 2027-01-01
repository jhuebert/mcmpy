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
    `radio.config()` for shared tuning, TX duty cycle, CAD/LBT and RX power
    saving. Manager mode owns the WiFi and LoRa views and applies radio changes
    live; apps expose no radio editors.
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
  CAD/LBT on, RX power saving off and boosted RX gain on, persisted in the
  device-global `RadioConfig`.
  Safe RXPS presets (`off`, `conservative`, `balanced`, `max`) use the guarded
  MeshCore level calculator to derive microsecond RX awake/sleep periods from
  SF, bandwidth and preamble. Manager mode initializes the SX1262 without
  kernels, applies settings live and sleeps it until an app starts.
- ESP32 networking: Wi-Fi STA/AP/STA+AP modes with shared manager config,
  STA-only fallback AP and reconnect supervision, WiFi modem-sleep/TX-power
  tuning, and NTP helpers (`mcmpy.net`), async MQTT client (`mcmpy.mqtt`),
  frozen micropython-lib networking bundle.
- Device-global power tuning (`mcmpy.power`, `/config/power/config.json`):
  `wifi_auto_stop` WiFi-stop switch, CPU frequency and tickless light-sleep
  controls, idle tick, BLE advertising/connection timing and controller modem
  sleep, manager Power view with Plugged in/Battery/Minimum power/Fast
  response/Max performance presets and automatic Custom matching, `mcmpy
  power` CLI, tickless asyncio scheduler wait with activity boosts, WiFi
  boot/session window with 120 second idle stop and network-required app holds,
  USB console hold-off, and event-driven BLE reads/session writer. WiFi
  modem-sleep/TX-power settings default to `min_modem` and board default; admin
  WiFi CLI, BLE power tuning and `mcmpy manager boot` are available. Mismatched
  stock firmware CLI commands (`powersaving`, `poweroff`, placeholder
  `stats-*`, `log`, `tempradio`) are omitted.
- Hardware profiles and MicroPython board definitions for `heltec_v3`,
  `heltec_v4`, `heltec_v42`, `heltec_v43`, `heltec_v4_r8` and `xiao_s3_wio`.
- Apps are standalone owner-installed Python packages under `/apps/<id>/`
  with an `app.json` manifest, `__init__.py`, an entry module defining
  `setup(app)` and an explicit `AppContext`. Any number can be enabled in
  `/config/manager/apps.json` and run together on one shared device loop,
  radio, VM and heap; configs and nodes scope under `/config/apps/<id>/`.
  Failed app startup rolls back only that app and repeated failures quarantine
  it; manager mode starts when no runnable app remains. App manifests carry an
  optional HTTP UI port (port 80 reserved); the built-in read-only launcher
  runs on port 80 alongside started apps and links to their web UIs, while
  manager mode remains exclusive and opens the launcher after rebooting into
  apps. Manager mode serves the UI over HTTP with selectable AP-only, STA-only
  with fallback AP, or AP+STA modes, app enable/disable/install/backup and
  shared WiFi and LoRa settings.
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
  validation, cookie helpers, manifest-driven static files, SSE, gzip
  precompressed static responses and ETag validation), `mcmpy.web` (shared
  session gate, cookie/Bearer auth, SSE and app server helpers),
  `mcmpy.system` (board/memory/storage/WiFi snapshots and reset/boot helpers)
  and `mcmpy.nodeadmin` (shared node-admin snapshot helpers), the device-global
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
  `stats` port `8500` with read-only aggregate device and kernel diagnostics,
  `aichat` port `8600` with an OpenAI-compatible channel AI companion,
  `companion_client` port `8700` with an in-process client bridge for exposed
  local companions),
  focused starter example app packages in
  `examples/` (`repeater`, `companion_ble`, `companion_tcp`, `python_cli`),
  explicit manifest `files` lists with optional gzip static assets,
  `tools/package_app.py` (compiles app zips to `.mpy` by default with a source
  option) and `tools/build_app_bundles.py`. Manager mode owns the shared web
  password; manager, the built-in launcher and all web apps use one
  `mcmpy_session` SSO cookie (or a Bearer token for non-browser clients) across
  ports. Every app under `apps/` ships an offline web UI with system fonts, the
  shared nav, topbar, auth flow, dialogs and profile menu, **Open launcher**
  and **Return to manager**; the launcher uses the same shared components and
  serves a read-only running-app springboard on port 80. The old monolithic
  WebUI, room server and starter app directories in `apps/` were removed; BBS
  room protocol work remains a follow-up.
- Hardware CAD/LBT before TX (default on, OpenHop style): global
  `RadioConfig.cad_enabled` propagated to the radio loop, with SX1262 scans,
  passive reception guard, 200 ms busy retry and 4 s force-TX (upstream
  Dispatcher), plus companion cross-transport eviction, 15 s CURR_TIME TCP
  heartbeat and 8 h idle timeout defaults. SX1262 init applies the upstream AGC
  lockup fix (`0x8B5` bit 0). SX1262 clear-scan TX validated on XIAO S3 WIO
  hardware; busy-channel deferral validated against simulated SPI (no second
  transmitter on the bench).

Remaining validation and follow-ups:

- Real-hardware validation: XIAO S3 WIO covered manager HTTP/UI/API, OTA
  upload, live radio/power tuning, SX1262 CAD clear-scan TX, BLE
  numeric-comparison pairing, connected BLE profiles, Observer MQTT status and
  neighbor publishing to a local broker, and bench current measurements for
  the power presets. Still pending: Wi-Fi STA/AP and TLS on ESP32, SX1262 on
  Heltec V4 family boards, BLE on other boards, on-air interoperability with
  MeshCore nodes/apps, guarded RXPS presets on hardware, and the per-board
  recovery button gesture.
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
  validation of BLE pairing/PIN on non-XIAO boards (numeric comparison pairing
  succeeded on XIAO S3 WIO).
- Observer app hardware validation: local-broker MQTT status/neighbor
  publishing is validated on XIAO S3 WIO; real RX capture and passive
  neighbour tracking while sharing the radio, concurrent MQTT/WebSocket TLS
  sessions with up to six brokers, heap limits per board, clock/network
  recovery and unverified TLS behaviour on ESP32 remain pending.
- Stats app hardware validation: live heap, flash, radio loop queue, kernel
  resource and observed traffic readings while sharing the radio with other
  apps, plus manual refresh and Return to manager on ESP32.
- AI Chat app hardware validation: real OpenRouter and local llama-server
  requests with TLS over ESP32 WiFi, concurrent model requests while sharing
  the radio loop, heap use during JSON prompt/response handling, on-air pacing
  and multi-app WiFi holds remain empirical. Host and MicroPython unix tests
  use a fake local endpoint and simulated channel sends.
- Companion Client validation: CPython and MicroPython unix tests cover the
  in-process attachment, ACL enforcement, bridge relay, shared web foundation
  and static assets; browser interaction checks use host fixtures. Hardware
  browser, phone layout, real radio messaging through the bridge and ESP32 heap
  impact remain empirical.
- Bench current measurements were taken on XIAO S3 WIO with a jittery meter
  in STA mode (`wifi_pm=max_modem`, RXPS `max`, `rx_boosted_gain=false`, TX
  22 dBm, MQTT brokers disabled and no HTTP traffic during readings). Average
  idle readings with min-max spikes: Observer (WiFi held up plus radio RX) 18
  mA Plugged in, 8 mA Battery, 8 mA Minimum power, 33 mA Fast, 39 mA Max
  performance; Companions (BLE companion plus radio) 29 mA Plugged in, 8 mA
  Battery (WiFi stopped), 6 mA Minimum power (WiFi stopped), 36 mA Fast, 48 mA
  Max performance; Repeater (radio) 14 mA Plugged in (WiFi up), 4 mA Battery
  (WiFi stopped), 4 mA Minimum power (WiFi stopped), 33 mA Fast (WiFi up), 44
  mA Max performance (WiFi up). On Repeater + Max performance, `wifi_pm=none`
  raised idle draw to about 95-96 mA versus about 44 mA for `min_modem` or
  `max_modem`; explicit 20 dBm TX power made no measurable idle difference in
  STA mode, and API latency medians stayed near 120-133 ms across sleep
  levels; scanned router RSSI was about -58 dBm. NetworkConfig now defaults
  `wifi_pm` to `min_modem` and TX power to board default. Full min-max ranges
  and conditions are in the user guide. Other board measurements, manager-mode
  sweeps, active MQTT traffic, on-air WiFi boot/idle behavior, RXPS presets,
  USB hold-off and the XIAO solar repeater power workflow remain empirical.
  Deep-sleep wake-on-radio remains future work; guarded RXPS presets are
  simulated-SPI tested, with on-air validation pending.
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
