# Roadmap

## v0.1 — vertical slice (done)

- Portable C kernel: MeshCore wire packet parse/write, SHA-256 packet hash,
  160-slot dedup, flood/direct forwarding, path append/consume, LoRa airtime and
  SNR-based forwarding delay, outbound queue, core timers, event ring, contacts,
  channels/PSKs, KV store, stats.
- `_mcmpy` MicroPython C module + ctypes backend for CPython.
- Frozen `mcmpy` SDK: `@on`, `@gate`, `@every`, `@after`, `@command`, `Channel`,
  `Contact`, `Packet`, `Config` (Str/Int/Bool/Float) with auto CLI, sync/async
  dispatch, gate budgets, error isolation.
- Deterministic `VirtualMesh` simulator on CPython.
- MicroPython unix-port build script + smoke test; C and Python test suites.
- Example apps: filter, bot, scheduler, MQTT/Home Assistant bridge skeleton.
- Board profile schema + example profiles (Heltec V3, Waveshare RP2040-LoRa);
  profile embedding, FEM/LNA truth table, preamble and battery ADC calibration
  added later.

Explicitly **not** in v0.1: SX1262 hardware driver, crypto/signing, adverts,
group-text encryption, companion transports, OTA, low-power modes, Radio2.

## v0.2 — real radio + persistence + companion TCP (done except hardware validation)

Done:

- Radio HAL + SX1262 driver + kernel radio loop (tested against a simulated
  SPI SX1262; see `docs/radio.md`).
- MicroPython radio glue (`_mcmpy.radio_init/...`) and board profile loader /
  `init_radio()` helper, tested with fake SPI/Pin objects on the unix port.
- State snapshots: C save/load, SDK `snapshot()/restore()/save()/load()`.
- Companion session layer + **TCP transport** + in-memory test transport:
  MeshCore companion binary frame protocol (`sdk/mcmpy/meshcore_companion.py`,
  `apps/companion_tcp.py`) with contacts, channels, device info, radio params,
  stats, raw send, CLI extension and advert pushes; optional JSON debug session.
- App supervisor: `/apps` discovery, manifest/capability/channel validation,
  unload/reload/enable/disable, safe mode + boot counter persistence, companion
  `apps.*` commands (`sdk/mcmpy/supervisor.py`, `docs/apps.md`).

Remaining:

- First hardware images (ESP32-S3 `connected` / RP2040 `kernel`), on-air
  validation and a native C SPI HAL per port for high-rate operation —
  **mostly done**: `tools/build_image.sh` + board definitions under
  `boards/micropython/`; RP2040 kernel `.uf2` builds locally with native C
  `machine.SPI` protocol fast path; ESP32-S3 Heltec V3 board definition/build
  script ready (needs ESP-IDF locally). On-air validation still pending.
- Flash persistence glue (LittleFS auto-save, secure key storage) — **done**
  (atomic snapshot writes + `.bak` fallback, dirty tracking, supervisor
  periodic auto-save, kernel-held identity seed). Hardware secure-element
  backing remains deployment-specific.
- Protocol crypto and message-level APIs (group text, direct messages, signed
  adverts) plus ACK/request futures — **done** (C Ed25519/X25519/AES-128/HMAC,
  kernel-held identity seed, `mcmpy.messaging`, app events, companion commands
  SEND_TXT_MSG/SEND_CHANNEL_TXT_MSG/SEND_CHANNEL_DATA/SEND_SELF_ADVERT/
  SYNC_NEXT_MESSAGE/SEND_BINARY_REQ and message pushes).
- Remaining companion protocol commands (login/anonymous request, status/
  telemetry/path-discovery, control data, auto-add/path-mode config, tuning
  params, advert path, device PIN, flood scope) — **done**; trace push with
  per-hop SNRs, contact export/import/share, reboot/reset, signing commands
  and USB serial remain.
- C-side subscription masks so unsubscribed packets do not wake Python — **done**
  (`mcmpy_kernel_set_event_mask`, driven by `Runtime` handler/listener state).
- Standard MicroPython REPL integration: USB REPL always; stock WebREPL on
  connected image (off by default); app runtime in a background thread where
  `_thread` is available, otherwise maintenance-mode REPL — **done**
  (`mcmpy.repl.run_background/run_with_repl/start_webrepl`, `apps/webrepl.py`,
  opt-in WebREPL app; tested on CPython and MicroPython unix).
- Companion TLS, per-session ACLs (read-only, secret masking, fine-grained
  write flags), single-companion-connection enforcement (one TCP *or* BLE
  connection total per node; extra listeners/connections refused, BLE stays
  dormant while TCP owns the slot), idle timeout and bounded outbound queues —
  **done** (hardware TLS validation on MCU ports remains).
- Fundamental simple node API — **done and redesigned**: abstract `BaseNode`
  with `Repeater`/`Companion`, fixed-schema `RepeaterConfig`/`CompanionConfig`,
  typed field-handle `Config` (`get/set/schema`, autosave default on,
  standalone persistence), device-global `radio`/`clock`/`battery` services,
  generic `util` helpers, device-level `@mesh.boot/@mesh.every/@mesh.on("rx"/
  "tx"/"advert")`, node-local message/gate/command roles, multi-node shared
  radio fan-out via multi-kernel `_mcmpy`, and immutable read-only Packet/
  normalized Message APIs. Observer behavior is user app code (no firmware
  observer module). Supervisor/app packages remain the advanced path.
  Kernel region-map filtering by transport code and conversion of remaining
  static C per-kernel pools / full flash-backed lazy contact storage remain
  future memory work.

## v0.3 — BLE companion, low power, more targets

- BLE companion transport via `ubluetooth` (MeshCore companion service / NUS)
  on ESP32 and nRF52840 — **implemented and tested with fake BLE**; hardware
  validation + pairing/PIN still needed.
- Low-power RX duty cycle / wake-on-radio where the port supports it — SX1262
  SetRxDutyCycle support is **done** (driver + loop re-arm + SDK API, tested
  against simulated SPI); deep-sleep GPIO wake-on-radio remains.
- C policy engine for common declarative filters (regex/prefix, rate limits,
  quiet hours, battery gate) configured through the SDK; Python gates remain
  for custom logic — **done** (prefix/channel/type drops, fixed-window rate
  limits, quiet hours, battery gate in `mcmpy_kernel.c`; SDK helpers and
  constants; tested in C, CPython and MicroPython).
- ESP32-C6/C3 `connected` images; nRF52840 evaluation; SX1276 legacy driver.
- OTA for base firmware and signed app bundles (A/B, rollback) — signed app
  bundles with Ed25519 verification, atomic install and rollback are **done**
  (`mcmpy.bundle`, supervisor commands, `tools/make_bundle.py`); base firmware
  A/B flashing remains.
- MQTT/HA example promoted to a tested app; sensor/telemetry helpers — **done**
  (`apps/mqtt_bridge.py` publishes packets/messages/verified adverts + HA
  discovery, tested; `mcmpy.telemetry` CayenneLPP encode/decode and
  `rt.telemetry_lpp` integration).

### SDK memory / networking follow-ups

- Convert remaining static C kernel pools (channels, event ring, dedup,
  outbound) into lazily allocated heap tables, and back contacts /
  learned paths with small hot-cache flash record stores so unused companions
  consume no table RAM.
- Shared ref-counted RX packet buffers across C kernels and node-local views
  (currently Python Packets are immutable and device-level RX Packet is
  shared; node events still decode raw bytes per node).
- Optional async network/MQTT/NTP helper layer for connected images (`mcmpy.net`,
  `mcmpy.mqtt`) — **done**; connected image manifest freezes `bundle-networking`
  (`umqtt.simple`/`umqtt.robust`, `ntptime`, `webrepl`, `requests`) — **done**;
  on-hardware WiFi/TLS validation remains.
- Base firmware A/B OTA; USB serial companion transport; trace push with
  per-hop SNRs; contact export/import/share; region-map transport-code filter.

## v0.4 — ecosystem

- Mesh-native app distribution from a management node; fleet management —
  signed bundle distribution over RAW_CUSTOM with chunked stop-and-wait
  transfer, receiver verification/install/rollback and retry caching is
  **done** (`mcmpy.distribution`, tested over VirtualMesh); fleet-wide status
  aggregation remains.
- Browser/wasm simulator and shared virtual-mesh scenarios.
- Multi-companion base station, TLS, per-session ACLs.
- Optional second *physical* radio support behind an independent radio handle
  (not time-sliced retuning).

## Deliberately out of v1

- **Radio2 / time-sliced retuning.** It complicates every radio operation and
  app-visible timing. Revisit only if it can be completely hidden from apps.
- **REPL over LoRa.** Use a line-oriented remote shell if remote commands are
  wanted; code/app upload belongs in bundle transfer.
- **Full MeshCore parity for its own sake.** Keep wire forwarding compatible;
  change or omit anything that does not make sense for a scriptable MCU runtime.
- **Sandboxing untrusted apps.** Owner-installed apps are trusted; remote
  installs must be signed and rollback-safe.
