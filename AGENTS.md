# Agent Guide: jhuebert/mcmpy

## Project & ownership

This is my personal repo (`jhuebert/mcmpy`, `origin` on GitHub, branch `main`).
It is not a fork of `meshcore-dev/MeshCore`: it is an independent MicroPython
runtime for MeshCore, split into a portable C kernel and a frozen Python SDK.
The C kernel owns protocol state and hot paths; the SDK exposes device services
(`radio`, `clock`, `battery`), typed persistent `Config` documents, and logical
nodes (`Repeater`, `Companion`) sharing one radio. The supported target is
ESP32-S3 with an SX1262 radio. Firmware images are built by
`tools/build_image.sh` and attached to GitHub releases by
`.github/workflows/release.yml`. Firmware images freeze a boot hook
(`sdk/boot.py`) to launch the active apps with the built-in launcher, or
manager mode as the fallback.

There is no fork/PR workflow: commit directly on `main` when asked. `build/`,
`dist/`, `__pycache__/` and `*.mpy` are generated and gitignored.

## Agent conduct

These rules apply to every change, including documentation-only changes.

- **Ask before codifying a pattern.** When a way of working recurs (a
  convention applied more than once, a preference stated twice, a pattern from a
  finished change), propose wording plus a one-line rationale and ask before
  adding it here. Never follow an unwritten rule silently, and never edit this
  file on your own initiative.
- **Commit only when asked.** Commit when Jason asks or clearly wants one. Never
  bundle unrelated cleanup with an implementation commit.
- **Ask before publishing.** Do not push, tag, create a release, or trigger
  `Release` (`release.yml`) or other workflow dispatch without Jason's
  explicit request.
- **No em dashes anywhere.** In this guide, new or touched docs, code comments,
  commit messages, CLI help and replies, and any other user-facing text. Use a
  short sentence, a colon or a comma instead. Replace one on any line you touch.
  Existing docs still contain them; repo-wide cleanup is a separate change,
  never drive-by churn.
- **Minimum viable change.** The smallest diff that fully fixes the problem: no
  drive-by refactors, no renames, no reformatting of untouched lines, no
  dependency upgrades folded into unrelated work. Re-read the final diff and
  confirm every touched line is required and nothing else changed.
- **DRY.** Shared logic gets one authoritative home, and nothing re-implements
  it. Precedents: device services are single instances in `sdk/mcmpy/` (`radio`,
  `clock`, `battery`), storage writes go through `storage.py`, backend access
  goes through `_backend.py`, board validation through `boards.py`, and protocol
  handling through its owning module (`messaging.py`, `meshcore_companion.py`,
  `_server.py`). If you find yourself copying a block from a sibling function,
  factor it instead.
- **Deslop as you go.** Code you touch ends up cleaner than you found it where
  slop is in reach: duplicated logic factored, unbounded buffers bounded, dead
  state removed, twin branches merged. Remove unused stubs and dead code before
  calling the change done. Do not deslop code you are not otherwise touching;
  that is churn, not cleanliness.
- **Simplicity and maintainability.** The simplest correct code; obvious beats
  clever; write what the project's maintainers would have written. Comments
  explain why (invariants, wire quirks, memory constraints), not what. Choose
  solutions that stay workable so later features are easy to add.
- **Prefer MicroPython and existing mcmpy facilities.** Use the platform's
  regex, collections, time, hashing, asyncio, networking and storage APIs where
  they meet the requirement, and keep their actual semantics visible. Write
  custom code only where the platform or mcmpy has no suitable facility. Do not
  add a compatibility layer that hides a platform limitation by making it
  resemble another runtime.
- **Minimize flash and RAM.** MCU images are tight on both. Keep protocol state
  and hot paths in C, use bounded static pools where they already exist, avoid
  large stack frames and per-frame heap churn, share implementations instead of
  duplicating them in C and Python, and keep the frozen SDK small. Limits live
  in `include/mcmpy.h`; measured footprints live in `docs/architecture.md`
  and `docs/radio.md`. Does not mean "optimize everything": keep it small,
  not clever.
- **Stay MicroPython-compatible.** SDK, apps and examples must import and
  run under MicroPython as well as CPython tests. Keep optional stdlib imports
  guarded (`json`/`ujson`, `asyncio`, `bluetooth`/`ubluetooth`,
  `network`, `socket`) and avoid CPython-only APIs. Verify with both
  `make test-py` and `make test-mpy`.
- **Guide durability.** This guide holds durable rules and pointers, not
  volatile state: no test counts, current coverage figures, version or date
  stamps, churn statistics, footprint numbers, growing suite or board
  inventories, or planned work. Point to the file that owns the current value
  (`docs/roadmap.md`, `README.md`, `docs/architecture.md`,
  `include/mcmpy.h`, `tools/build_image.sh --list`). Keep a numeric constant
  only when it encodes a frozen contract, and name its authoritative source.
- **Honesty about validation.** Do not claim hardware or on-air validation
  unless it was actually run on hardware. State what was simulated/bench-tested
  and what remains empirical. Hardware validation status lives in
  `docs/roadmap.md`.

## Start here: docs & code map

Everything needed to begin work is here or in the files named below; an agent
should not need to explore beyond them before making a change.

### User and design docs (authoritative for behavior; keep in sync with code)

- `README.md`: platform overview, manager and app summary, user quickstart,
  teaser screenshots, board support, updates, developer quickstart, public API
  pointers, architecture summary and documentation map.
- `docs/architecture.md`: layers, kernel ownership table, RX path and stages,
  sync vs async, memory/flash budget rules, port/concurrency model, protocol
  compatibility, snapshots, radio loop, companion service and measured
  footprint summary.
- `docs/api.md`: public SDK guide. Device services (`radio`, `clock`,
  `battery`, `net`, `mqtt`, `util`), typed `Config` and field handles, fixed
  `RepeaterConfig`/`CompanionConfig`, node lifecycle and methods, typed event
  listeners (`@mesh.listen`, `@node.listen`), stage policies
  (`node.set_policy`), responders, `@node.command`, `Packet`/`Message`/`Advert`
  helpers, filtering toolkit and WebUI policies, persistence and memory model, apps and
  manager mode, and the companion protocol entry points. First stop for public
  API questions.
- `docs/radio.md`: radio stack layers, SX1262 configuration, board wiring and
  profile schema (FEM truth tables, PA cap, battery ADC), MicroPython glue,
  simulated SPI test coverage, measured image footprint table, and the caveat
  that tests validate driver logic, not RF.
- `docs/companion.md`: MeshCore companion binary protocol (`0x3C` in, `0x3E`
  out), supported commands and pushes, transports (TCP, BLE, in-memory),
  ACL/TLS/idle-timeout options, and remaining planned extensions.
- `docs/examples.md`: focused app recipes (chat bot, battery relay policy, mesh
  clock sync, forwarding filters, config/CLI commands, MQTT observer, Home Assistant,
  web server, telemetry, multi-node sharing, GPIO, MQTT bridge, GPS/NTP).
- `docs/user-guide.md`: end-user guide for flashing, manager mode over HTTP,
  shared WiFi setup, app install/switch/backup/update, Files, firmware
  updates, recovery and security.
- `docs/quickstart.md`: developer quickstart for building images, flashing
  from a dev machine, app packaging, host tests, companion clients and
  firmware updates; links to the user guide for normal device use.
- `apps/README.md`: installable app layout, starter apps and the recommended
  return-to-manager affordance for apps. `apps/webui/README.md` documents the
  WebUI app with screenshots.
- `docs/roadmap.md`: current status, remaining hardware validation and
  follow-ups, deliberately excluded features. Authoritative for volatile state;
  do not duplicate it in this guide.
- `boards/README.md`: ESP32 target families, board profile schema and status.
- `micropython/README.md`: how `USER_C_MODULES`, `FROZEN_MANIFEST` and
  `MCMPY_SDK_DIR` integrate the C module and frozen SDK.

### Reference implementations (external)

These public repos are readable reference material for MeshCore protocol
behavior. They are not dependencies of mcmpy, and the mcmpy docs/code remain
authoritative for mcmpy behavior. Do not edit them as part of an mcmpy task.

- [meshcore-dev/MeshCore](https://github.com/meshcore-dev/MeshCore): upstream
  C++ implementation. Reference for wire format and protocol docs
  (`docs/packet_format.md`, `docs/payloads.md`, `docs/companion_protocol.md`,
  `docs/companion_cli.md`, `docs/number_allocations.md`,
  `docs/radio_presets.md`) and firmware behavior (`examples/simple_repeater/`,
  `examples/companion_radio/`). First stop when matching on-air framing,
  payload layouts or companion behavior. My fork is
  [jhuebert/MeshCore](https://github.com/jhuebert/MeshCore).
- [openhop-dev/openhop_repeater](https://github.com/openhop-dev/openhop_repeater):
  Python MeshCore repeater daemon built on `openhop_core`. Reference for
  repeater server behavior, login/ACL/room/discovery and request handling
  (`repeater/handler_helpers/`), policy/storage/MQTT integrations and
  deployment shapes.
- [openhop-dev/openhop_core](https://github.com/openhop-dev/openhop_core):
  Python reimplementation of MeshCore core. Reference for packet
  parsing/building, crypto, identity, transport keys, companion protocol and
  node/dispatcher behavior (`src/`). Useful when checking cross-node protocol
  details in Python.

### C kernel (`include/`, `src/`)

- `include/mcmpy.h` and `src/mcmpy_kernel.c`: portable C kernel. Owns identity
  key handling, contacts, channels/PSKs, KV store, timers, dedup ring, policy
  engine, outbound queue, event ring, RX/TX stats, and binary snapshots. Time is
  caller-supplied (`now_ms`); no hidden clock and no per-frame allocation once
  pools are sized. Pool limits in `include/mcmpy.h` are ceilings for lazy heap
  tables; initial capacities are independent constants.
- `src/mcmpy_packet.c`: MeshCore packet parse/write, path hash append/consume,
  packet hash (SHA-256 truncated to 8 bytes), airtime estimate, exposed through
  `mcmpy_packet_*` helpers.
- `src/mcmpy_crypto.c` + `include/mcmpy_crypto.h`: AES-128 block ops, HMAC-SHA256,
  encrypt-then-MAC / MAC-then-decrypt, Ed25519 keypair/sign/verify, X25519
  shared secret.
- `src/mcmpy_sha256.c` + `src/mcmpy_sha256.h`: portable SHA-256.
- `src/mcmpy_sx1262.c`: SX1262 driver behind `mcmpy_radio_hal_t` and
  `mcmpy_radio_ops_t`.
- `src/mcmpy_radio_loop.c` + `include/mcmpy_radio_loop.h`: connects kernel TX
  callbacks to the shared radio TX queue, fans RX frames out to every attached
  kernel, services IRQs, and returns to RX when idle.
- `src/ed25519/`: vendored orlp/ed25519. Treat it as third-party code.

### MicroPython binding and image build

- `micropython/mcmpy/mcmpy_module.c`: the `_mcmpy` C module. Holds GC roots,
  native SPI fast path, SX1262 radio init glue, dynamically grown per-node
  kernel slots with generation handles and release, gate/TX callbacks, and RX
  fan-out to all kernels. Keep hardware/protocol logic in the kernel/drivers,
  not here.
- `micropython/mcmpy/micropython.mk` and `micropython/mcmpy/micropython.cmake`:
  C source lists for make-based and CMake-based ports. `Makefile` has its own
  source lists. All three must stay in sync.
- `micropython/micropython.cmake`: top-level CMake entry point used through
  `USER_C_MODULES`; includes the mcmpy cmake file.
- `micropython/manifest.py`: freezes `sdk/` and boot modules. Uses
  `MCMPY_SDK_DIR` (required), `MCMPY_BOARD_PROFILE_MODULE`, `MCMPY_PORT` and
  `MCMPY_BUILD_ROOT`. It freezes the full SDK plus the boot hook
  (`sdk/boot.py`), networking modules, ESP32 port boot/filesystem modules, and
  generates and freezes `mcmpy/_manager_assets.py` from `manager/` and
  `mcmpy/_launcher_assets.py` from `launcher/` under `MCMPY_BUILD_ROOT` (never
  committed).
- `micropython.version`: pinned MicroPython tag used by every image and unix
  build. `renovate.json` tracks the release; `tools/_micropython.sh` clones or
  validates the exact tag and rejects a mismatched `MICROPYTHON_DIR`.

### SDK (`sdk/mcmpy/`, frozen into firmware)

Public surface:

- `__init__.py`: public exports (`Config`, field types, `Repeater`,
  `Companion`, device decorators, constants, `run*`, `reboot_to_manager`),
  re-exported services.
- `_constants.py`: MeshCore wire constants and `VERSION`/`API_VERSION`.
- `node.py`: `BaseNode`, `Repeater`, `Companion`: identity, position, channels,
  regions, contacts, messaging helpers, config binding, listener/command
  registration, stage policy/responder helpers. The Repeater's advert schedule
  lives here.
- `events.py`: `Subscription`, `CommandSubscription`, `StageHandle`,
  `EventContext`, `CommandContext`, `DecisionRecord`, `FactProvider` and effect
  helpers. `_device.py` owns `Device`, device lifecycle/timers, typed device
  listeners (`@mesh.listen`), device loop/step, shared-radio RX fan-out, event
  dispatch and app healthy-boot marking.
- `_config.py`: typed `Config`, field types (`Str`, `Int`, `Float`, `Bool`,
  `Bytes`), bound handles (`get`/`set`/`schema`), validation, autosave, atomic
  load/save, app-scoped config roots, fixed
  `RepeaterConfig`/`CompanionConfig`/`NetworkConfig`/`ManagerConfig` schemas.
- `_model.py`: immutable `Packet`, `Advert`, `Contact`, `Channel`, packet
  parse/build and path formatting helpers.
- `messaging.py`: `Message`, `SendResult`, ACK/request futures, `Messenger`
  inbox, adverts, encrypted group/direct messaging, ACK/multi-ack handling,
  request/response, AEAD wire handling, and event emission.
- `filtering.py`, `_filter_state.py`: event/stage descriptors, composable
  conditions and facts, stage policies with mandatory guards and adaptive
  checks, responders' reply policies/templates with captures, per-node policy
  documents and file store, advert limiter, dead-pair tracking, spam scoring,
  bounded RAM-only matching state, rotating Bloom sets, rate gates,
  correlation and content fingerprints.
- `radio.py`, `clock.py`, `battery.py`: device-global services.
- `boards.py`: strict board profile validation and `init_radio()` helper that
  builds `machine.SPI`/`Pin` objects and calls `_mcmpy.radio_init`. Reads the
  embedded `_mcmpy_board` profile or a single `/boards/*.json` override.
- `storage.py`: atomic file writes with `.tmp` and `.bak` fallback.
- `net.py`, `mqtt.py`: async WiFi STA/AP/STA+AP, SNTP, hostname, shared
  `NetworkConfig` access (`net.config()`/`net.saved_config()`), and minimal MQTT
  3.1.1 client. Guard imports so CPython and unix ports still import the SDK.
- `telemetry.py`: CayenneLPP encode/decode.
- `util.py`: generic helpers (`RateLimiter`, `Hysteresis`, `Queue`, `median`,
  `jitter_ms`).
- `repl.py`: background REPL and optional WebREPL helpers.

Transports and protocol:

- `meshcore_companion.py`: companion frame protocol, `SessionACL`,
  `MeshCoreCompanionSession` command/push handling and event wiring,
  `StreamByteTransport`, `MemoryByteTransport`, TCP server.
- `ble_companion.py`: BLE NUS companion transport using `bluetooth`/
  `ubluetooth`; chunking and reassembly.
- `_server.py`: `RepeaterServer` MeshCore repeater/room behavior: anonymous
  login/discovery, status/telemetry/owner/ACL/neighbours requests, remote CLI
  command handling, and control traffic.

Internal engine, manager and launcher (not public SDK):

- `_runtime.py`: per-node `Runtime` engine: backend calls, stage policy
  callbacks and diagnostics, listener/timer/command registration, event and
  responder dispatch, client/server hooks, config registration, local
  `run_command`. Used by tests and the virtual mesh.
- `_backend.py`: `CtypesBackend` (CPython `libmcmpy.so` through ctypes, with
  duplicated C struct layouts, argtypes and return types) and
  `MicroPythonBackend` (thin proxy over `_mcmpy`), plus `make_backend`.
- `_apps.py`: app manifest validation, staging/install/uninstall,
  active app pointer, boot decision and boot-failure tracking, and app
  launcher.
- `_manager.py`: manager-mode service API (files, apps, backup/restore, shared
  WiFi, password/security), core-page asset loading, HTTP server and runner.
- `_launcher.py`: built-in read-only launcher on the manager port while apps
  run, sharing the device auth/session gate and listing started apps.
- `_core_assets.py`: shared frozen or on-disk static asset loader/server for
  the core manager and launcher pages.

### Tests, boards, tooling, apps, examples

- `tests/c/test_kernel.c`: kernel behavior including packet/SHA/crypto,
  forwarding, structural checks, dedup, timers, contacts/channels/KV, snapshots
  and stats.
- `tests/c/test_sx1262.c`, `tests/c/test_radio_loop.c`:
  driver command/config sequences and the kernel-integrated radio loop against
  simulated SPI.
- `tests/test_*.py`: CPython behavior suites over ctypes `libmcmpy.so` and the
  deterministic `tests/virtual_mesh.py` (messaging, companion protocol and ACL,
  simple API, config/storage, boards, policy, telemetry, net/MQTT, REPL,
  examples/apps/tools, manager mode, compatibility).
- `tests/mpy_*.py`: MicroPython unix-port smoke tests for the frozen SDK plus
  `_mcmpy` module (runtime, simple API, messaging, BLE, radio, policy, REPL,
  companion, examples, WebUI, manager, launcher).
- `boards/*.json`: board profiles for ESP32-S3 boards (Heltec V3/V4/V4.2/V4.3/
  V4-R8, XIAO S3 WIO). `boards/micropython/...` holds the matching
  MicroPython port board definitions, partitions and pins. `_mcmpy_board.py` is
  generated by build scripts, never hand-edited.
- `Makefile`: C compile flags (`-std=c99 -Wall -Wextra -Werror -O2`), library
  and test binaries, test targets (`test-c`, `test-py`, `test-mpy`, `test`).
- `tools/build_image.sh`: ESP32 image builder (`--list`, `--mpy-dir`,
  `--output`, `--build-dir`, and the `unix` target). Clones or validates pinned
  MicroPython, embeds `_mcmpy_board`, writes `dist/mcmpy-<board>.bin`.
- `tools/build_mpy_unix.sh`: builds `build/micropython` unix port with `_mcmpy`
  and the frozen SDK. `tools/_micropython.sh`: pinned checkout/submodule helper.
  `tools/_port_build.mk`: wrapper Makefile for port builds.
- `tools/package_app.py`: packages an app directory into a manager-installable
  zip (skips top-level app `README.md`). `tools/build_app_bundles.py`: builds
  release app zips. `tools/build_manager_page.py`: generates the build-only
  frozen `_manager_assets.py` from `manager/` and `_launcher_assets.py` from
  `launcher/`.
  `tools/build_docs_screenshots.py`: regenerates documentation screenshots
  from the deterministic fixtures in `tests/fixtures/screenshots/` using local
  fixture HTTP servers and headless Chrome/Chromium; generated PNGs live in
  `docs/images/`.
- `tools/deploy.sh`: build/find image, flash via esptool, copy
  `main.py` and extra files with `mpremote` (`--main`, `--firmware`, `--file`,
  `--build`, `--erase`, `--no-flash`, `--dry-run`).
- `tools/companion_ping.py`: stdlib host-side TCP companion smoke test and CLI.
- `apps/`: installable apps, each a directory with `app.json` plus its entry
  and assets; starter apps use the same format. `apps/README.md` documents the
  layout and return-to-manager guidance. `examples/`: runnable
  `python_cli.py`.
- `manager/index.html`, `manager/style.css`, `manager/app.js`: canonical
  manager UI source files, served separately over HTTP. Never embed the UI in a
  committed Python module.
- `launcher/index.html`, `launcher/style.css`, `launcher/app.js`: canonical
  launcher UI source files, frozen like manager assets and served on port 80
  while enabled apps run.
- `.github/workflows/ci.yml`: C tests, Python SDK/simulator tests, and
  MicroPython unix-port smoke tests. `.github/workflows/release.yml`: manual
  release workflow that runs tests, builds ESP32 board images and app bundles,
  bumps the version and publishes board images plus app bundles on a GitHub
  release.

## Current state & next milestone

Status, remaining hardware validation, follow-ups and deliberate exclusions live
in `docs/roadmap.md`. Measured image footprints live in `docs/architecture.md`
and `docs/radio.md`. Do not duplicate volatile state here.

## Compatibility

Active development: mcmpy's own backwards compatibility is not a contract.

- **No migration obligation.** Do not add migration code, compatibility shims,
  deprecated aliases, legacy fallbacks, old-format readers, or compatibility
  branches for mcmpy's own config JSON, node state, C snapshots, SDK API,
  command/CLI replies, or board profile formats. Change shapes directly and
  update docs, apps, examples and tests in the same change. An old
  persisted file failing to load or losing obsolete keys is acceptable.
- **Current Config tolerance is design, not compatibility.** Flat JSON `Config`
  loading ignores unknown keys and defaults missing fields; the next save writes
  the current schema. Keep that behavior and its tests. Fixed node configs still
  reject extra fields at construction. No version bump or migration step is
  needed to add or remove fields. `RepeaterConfig`/`CompanionConfig` carry a
  `version` field in their closed schema, but it is not a migration framework.
- **Persistence is for configuration and core node state, not ephemeral
  state.** Packets, message inbox, pending ACKs/requests, dedup/seen caches,
  companion session/outbox state, stats/errors/timers, and caches are RAM-only
  and never written to flash. Core node persistence covers identity seed/pubkey,
  name, contacts and learned metadata, channels/PSKs, KV/regions, admin
  verifier and config fields. Sidecar files `adverts.json` (contact advert
  blobs), `acl.json` (repeater ACL state), and `ble_secrets.json` (BLE bond
  secrets) inside the node config directory, plus manager boot bookkeeping
  (`/config/manager/boot.json`, `/config/manager/manager.flag`) and firmware
  OTA slot metadata (`/config/firmware/state.json`), are narrow, documented
  exceptions; do not widen them. Do not persist something just for
  convenience.
- **MeshCore interop is not backwards compatibility.** On-air packet wire
  format, header layout, path hash encoding, packet hash (SHA-256 truncated to
  8 bytes), LoRa airtime and SNR-based forwarding delay math, adverts, and
  companion protocol framing/codes/behavior must match current MeshCore and
  OpenHop behavior so real clients and nodes interoperate. When expected wire
  or companion behavior is unclear, check the MeshCore protocol docs and the
  openHop reference implementations linked under *Reference implementations
  (external)*. Full MeshCore feature parity is explicitly not a goal
  (`docs/roadmap.md`); forwarding and companion interop are.
- **Upstream protocol names and values.** Protocol values defined by upstream
  MeshCore use upstream names and numeric values, with no local aliases or
  renumbering. Do not invent named protocol constants where upstream leaves
  values free-form; SDK-owned closed vocabularies may still define their own
  constants.
- **Do not resurrect removed surfaces.** Supervisor, app bundle/distribution,
  legacy public `Node`/`Bot`/`Runtime`, `mcmpy.sim`, JSON-lines companion
  session, non-ESP32 targets, LR1110, kernel-only images, the BLE manager and
  app feature requirements were deliberately removed. Do not bring them back as
  compatibility paths.

## Behavioral invariants and domain rules

### Architecture and hot path

- The C kernel is the single owner of protocol state: identity/private key,
  contacts, channels/PSKs, KV, dedup ring, packet hash, outbound queue/delays,
  timers, event ring and stats. Python holds handles, views and copies; never
  mirror protocol state in the SDK.
- Keep the fast path in C: parse, dedup, structural forwarding checks,
  airtime/delay scheduling and queueing happen without Python. Admission and
  relay stage evaluation runs synchronously in Python and stays active until
  replaced or removed; slow regex work holds up the receive path and is the
  rule author's responsibility. Rule exceptions are isolated and recorded.
  Async handlers run as asyncio tasks and must not block the device loop. Sends
  enqueue and return; TX completion is observed through `tx` events.
- No hidden allocation in C hot paths and no hidden clock in the kernel: callers
  pass `now_ms`, and the host/device loop drives `tick()`. Keep the kernel
  portable C (no Arduino or port headers).
- Device vs node split: `radio`, `clock`, `battery` are device-global
  singletons; `@mesh.*` decorators are device-wide; `@node.*` decorators are
  node-local. One `Repeater` max per device; multiple `Companion` nodes allowed;
  one BLE-enabled companion max; one TCP port per companion; one connection slot
  per companion across transports. A bot/sensor is a headless `Companion`
  (`port=None, ble=False`); there is no `Bot` node type.
- RX behavior: every parsed frame fans out to all nodes. C-side dedup drops
  duplicates per kernel; device raw listeners still see duplicate frames.
  `Stages.RELAY` decides forwarding only and a relay drop still allows local
  handling; `Stages.ADMIT` drops both relay and local handling before decryption.
  Adaptive checks probe read-only and commit observations only after the final
  kernel outcome is known. `Packet` objects are immutable/read-only and share
  raw frame buffers across device consumers; `Message` decrypts per node.
- Repeater core owns its advert schedule: default zero-hop advert every 120 s,
  flood advert every 47 hours, no advert on boot. `advert_interval()` and
  `flood_advert_interval()` (0 disables) persist in core KV. Manual
  `send_advert()` calls and app `@mesh.every`/`@mesh.after` timers remain
  supported. Companions never auto-advertise. Default advert types: Repeater 2,
  Companion chat 1 (room override via `adv_type`).
- Companion nodes start/stop their TCP/BLE servers automatically with the node;
  no boot handler or manual server setup is needed. `Companion` role defaults to
  `admin` when `admin=True`, else `client`; ACL/permissions, `read_only`,
  `allow_secrets`, `idle_timeout_s`, TLS cert/key and per-session ACL options
  gate companion commands. Default Repeater admin password is `"password"`;
  deployments should set their own.
- Command roles are named strings (`role="admin"`, `roles=("admin",
  "operator")`); `admin=True` is an alias for `role="admin"`. Local
  `node.run_command` defaults to `owner` (allows all); companion sessions carry
  `admin` or `client`. Handlers receive the argument string and return a reply
  string/bytes/None.

### Web UI foundation

- The browser foundation in `webui/`, served by `web.WebApp`, manager mode and
  the launcher, is optional for third-party apps: they may use all, some or
  none of its CSS, JS and icons. Built-in apps, manager mode and the launcher
  are the reference consumers.
- Manager mode and the launcher are special core surfaces. They must use the
  same shared browser code as installed apps, especially `mcmpy-ui.css`,
  `mcmpy-ui.js`, the shared nav, topbar, auth flow, dialog handling and restart
  flows, rather than keeping parallel implementations. Manager-specific layout
  and screens remain in `manager/`; launcher-specific layout remains in
  `launcher/`.
- Navigation uses the shared `McmpyUI.nav` helper and its single responsive
  element for the full sidebar, tablet icon rail and mobile bottom navigation.
  Apps supply items, optional brand, icons, badges and footer content; custom
  sidebar footers such as manager storage, heap and version are footer slots
  and stay hidden on compact and mobile layouts. Do not reintroduce a separate
  mobile nav item list.
- Auth uses the shared `McmpyUI.authFlow` lifecycle for startup, optional
  preflight, session checks, login, sign-out, 401/session expiry, shared boot
  and error states and dialog cleanup. Built-in apps and manager provide
  `onEnter` and `onLeave` hooks for app data and timers; they do not keep
  private login, logout, boot retry or unauthorized handlers. Manager first-run
  setup and unreachable states use the same auth screen and flow.
- Dialogs use the shared native `<dialog>` markup, CSS and `McmpyUI.dialog` or
  `McmpyUI.confirm` helpers. Manager and apps do not keep private
  modal/backdrop CSS, modal host elements, confirm helpers or dialog plumbing.
  Dynamic dialogs close when auth leaves the app.
- The shared topbar contains only the app mark and name on the left and the
  theme cycle button plus profile menu on the right. Keep connection status,
  open-access notices, restart, return-to-manager, sign-out and other
  contextual controls out of the topbar and in page content or the profile
  menu.
- The profile menu is the single home for Open launcher (apps only), Restart
  station, Return to manager (apps and launcher) and Sign out when auth is
  enabled. Returning to manager confirms, calls manager mode and redirects to
  the manager UI after the reboot window. Manager reboots into enabled apps open
  the launcher automatically.
- Restart-required changes use the shared notice below the topbar and the
  shared restart confirmation and overlay flow, synchronised with the profile
  restart indicator. Unsaved app drafts use the shared save bar, dirty-state
  guard, `beforeunload` guard and leave confirmation instead of `window.confirm`.
  Shared page formatting also covers toolbars, status rows, banners, badges,
  empty states, panels, data lists, meters and formatters in `McmpyUI.format`.
- Theme selection is one compact cycle button (`system` -> `light` -> `dark`),
  never a persistent three-button segmented control.
- Use icon plus text for top-level, primary, form submit, infrequent or
  ambiguous actions. Use icon-only buttons with `aria-label` and `title` for
  repeated card and row actions and common toolbar utilities. Bordered card
  actions use `.mc-btn.mc-btn-sm.mc-btn-icon`; dense row utilities use
  `.mc-icon-btn`.
- Keep the shared token palette at WCAG AA contrast for core text, status,
  button and solid-fill pairs in both themes. `tests/test_web.py` enforces the
  core pairs.
- `docs/webui.md` owns the web UI component, helper and convention reference.
  Keep manager and app chrome aligned with it and remove dead markup, CSS and
  JS when a shared component or flow changes.

### Config and persistence

- Node construction loads persisted state from the fixed config but never
  writes flash by itself. Autosave persists dirty mutations; explicit `save()`
  is for immediate durability or standalone configs without a loop. Writes go
  through `storage.atomic_write` (`.tmp` rename with `.bak` fallback). `Config`
  construction itself writes nothing.
- `Config` files are flat JSON key/value documents with no wrapper or header.
  Fields are typed handles (`cfg.field.get()/set()/schema()`); there is no
  generic dict API. Programmatic `.set()` requires typed native values and
  validates min/max/length constraints; CLI/companion parsing uses the schema.
  `Bytes` values serialize as hex strings.
- `RepeaterConfig`/`CompanionConfig` have closed core schemas; extra keyword
  arguments raise `TypeError`. Core node implementations own writes to those
  fields; user code uses node methods. User settings always live in separate
  `Config` objects. Standalone configs are not visible to node/companion `get`/
  `set` commands unless explicitly registered on the node runtime.
- Radio configuration is device-global: `/config/radio/config.json` owns tuning,
  TX duty cycle, CAD/LBT and the guarded RX power saving presets (`off`,
  `conservative`, `balanced`, `max`). Manager mode's LoRa view is the only
  editor; apps expose no radio editors, routes or snapshot fields. Manager mode
  initializes the SX1262 at startup without kernels so `POST /api/radio` applies
  live, persisting valid config even when hardware apply fails; CLI/companion
  radio commands update the global config and propagate to every node. Node
  configs keep only per-node rx/tx/direct delay, path hash and flood settings,
  and SX1262 duty timing stays in microseconds with the MeshCore RXPS timer
  guard.

### Apps and manager mode

- Firmware boots through frozen `sdk/boot.py` into `_apps.boot_entry()`.
  Manager mode runs instead of an installed app when no app is active, the
  boot flag is set (`mesh.reboot_to_manager()`), the recovery button gesture is
  seen, the active app manifest is invalid, or the active app fails or hits
  repeated boot failures. Otherwise `_apps.run_apps()` starts the successfully
  started apps plus the built-in read-only launcher on port 80. Launcher
  failure logs and leaves apps running. Legacy `/main.py` stays for CLI
  development when no app is active.
- Apps live under `/apps/<id>/` with `app.json` (`id`, `name`, `version`,
  `api_version`, `entry`, `files`, optional `port`) and one active pointer in
  `/apps/active`. Optional manifest `port` is `1..65535`, excluding `80`
  (reserved for manager and launcher), and exposed as `app.port`; omit it for
  headless apps, which the launcher lists without a link. Staging trees are
  `/apps/.staging/<id>`. App configs are scoped under
  `/config/apps/<id>/`.
  Device-wide radio, network and manager configs stay at
  `/config/radio/config.json`, `/config/network/config.json` and
  `/config/manager/config.json` and are shared through their owning services
  (`radio.config()`, `net.config()`). Manager mode is not an installed app.
- Manager mode owns its HTTP transport while active. ESP32 boards serve the
  manager UI from the regular files in `manager/` and the launcher UI from
  `launcher/` (frozen generated copies in firmware). Manager mode is exclusive;
  the launcher runs on the same port 80 only alongside enabled apps and is not
  an installable app or listed by manager. Both use the shared web password and
  session cookie. Manager mode clears boot failure records when it starts.
  Shared WiFi provisioning belongs to manager mode through
  `/config/network/config.json`; starter apps consume
  `net.saved_config()`/`net.config()` and do not duplicate credential setup UI.
- Firmware OTA runs in manager mode only, streams `.ota` packages into the
  inactive ESP32 OTA slot, verifies size and SHA-256 before `set_boot()`, and
  confirms a pending image from the frozen boot hook before app or manager code
  runs. Automatic rollback uses ESP-IDF; manual rollback switches slots through
  the same pending/confirm flow. Manager mode never writes the bootloader,
  partition table or LittleFS.
- Apps with a browser UI, terminal/CLI or other user-facing control surface
  should provide an easy `Return to manager` action that calls
  `mesh.reboot_to_manager()` and confirms the reboot. Web apps with a topbar
  use the shared profile menu for this. Headless apps rely on
  the manager boot flag, recovery button gesture or repeated boot-failure
  fallback and document that path. Do not start manager mode in-process from
  an app: it always runs as the boot decision on the next reset. Ordinary
  restarts of a healthy app stay in the active app; only failed boots trip the
  automatic fallback.

### Radio, boards and images

- Drivers implement the shared `mcmpy_radio_hal_t` / `mcmpy_radio_ops_t`
  interfaces and stay behind the vtable; do not leak port-specific APIs into
  kernel or driver code. SX1262 is the only radio driver. Tests use simulated
  SPI to validate command sequences, register values and IRQ handling, not RF
  behavior.
- `mcmpy_radio_loop_poll()` services IRQs, feeds RX to every attached kernel,
  starts queued TX, counts queue drops and returns to RX when idle. Kernels
  attach and detach dynamically with `mcmpy_radio_loop_add_kernel()` and
  `mcmpy_radio_loop_remove_kernel()`; capacity is RAM-bounded.
- Board profiles are strict JSON validated by `mcmpy.boards.validate_profile`
  (required fields, MCU/radio schema, FEM truth table and PA cap, battery ADC
  calibration). The selected `boards/<id>.json` profile is embedded in each
  image as generated `_mcmpy_board`; a single `/boards/*.json` on the device can
  override it. A new board needs a profile in `boards/`, matching
  `boards/micropython/esp32/<board>/` definition, tests in
  `tests/test_boards.py`, and doc/app updates where relevant.
- ESP32 only: one full SDK image shape with the boot hook, manager mode,
  manager and launcher UI assets and networking modules; board-specific data
  lives in profiles, not build flavors. Keep the manifest and build scripts
  aligned when adding SDK modules or ESP32 port boot modules.
- MicroPython is pinned exactly by `micropython.version`; do not bump it in
  unrelated work (Renovate owns version updates).

### Cross-layer parity and build lists

- A new kernel capability needs matching updates where applicable:
  `include/mcmpy.h` and `src/*.c`, `micropython/mcmpy/mcmpy_module.c`
  (MicroPython functions, buffer handling, GC roots), `sdk/mcmpy/_backend.py`
  (both `CtypesBackend` argtypes/struct layouts and `MicroPythonBackend`), and
  `docs/api.md` if it changes the public surface. C struct layouts and ctypes
  structure definitions must stay byte-compatible; stale ctypes layout code
  fails silently at runtime.
- Adding or removing C source files requires updating all build lists:
  `Makefile` (shared library and affected test binaries),
  `micropython/mcmpy/micropython.mk`, and
  `micropython/mcmpy/micropython.cmake`. Adding or removing SDK modules requires
  checking `micropython/manifest.py` and test coverage, including MicroPython
  unix smoke tests. Manager and launcher UI assets live as regular files in
  `manager/` and `launcher/`; `tools/build_manager_page.py` generates the
  frozen `_manager_assets.py` and `_launcher_assets.py` at build time.
- SDK code must run on both MicroPython and CPython. `_backend.py` selects
  `MicroPythonBackend` when `_mcmpy` is importable, otherwise `CtypesBackend`
  loading `libmcmpy.so` via `MCMPY_LIB` or `build/libmcmpy.so`. Keep optional
  imports and `ujson` fallbacks working on CPython and unix.
- The public SDK is what `mcmpy/__init__.py` exports and `docs/api.md`
  documents. `_runtime`, `_backend`, `_model` and `_server` internals exist for
  the SDK, tests and virtual mesh; do not promote internal details to public API
  accidentally. Update `docs/api.md` and tests when the SDK surface changes.
- Protocol ownership: `meshcore_companion.py` owns companion framing, commands,
  replies and pushes; `messaging.py` owns crypto/wire payload handling and
  message routing; `_server.py` owns repeater/room server behavior. Put new
  behavior in its owning module rather than duplicating it in nodes or config.
- Style: match surrounding code. C is C99, warning-clean under
  `-std=c99 -Wall -Wextra -Werror`, 4-space indentation, `mcmpy_` / `MCMPY_`
  prefixes for functions and constants, `/* ... */` comments. Python uses
  4-space indentation, double-quoted docstrings, `%` formatting, snake_case
  functions and UpperCamelCase classes; no formatter or linter is configured, so
  do not reformat unrelated lines. Apps and examples run at top level with no
  `if __name__ == "__main__"` guard. Shell tools use bash with `set -euo
  pipefail` and quoted paths.
- Third-party code: `src/ed25519/` (orlp/ed25519) is vendored. Treat it as
  upstream: no cosmetic edits or refactors; a minimal bug fix with a clear
  reason is the only reason to touch it, and ask first when in doubt.
  MicroPython itself is an external pinned checkout, never vendored into this
  repo.

## Verification

- Fast loop: `make test-c test-py`. Full gate: `make test`, which also runs
  `test-mpy` and builds the MicroPython unix port (cloning the pinned source
  into `build/` on first run). CI runs the same three stages in
  `.github/workflows/ci.yml`.
- Every behavior change ships tests covering its new or changed code paths in
  the same commit. Every bug fix gets a regression test. Pure refactors keep the
  suites green unchanged: the suites are the safety net that proves no behavior
  slipped.
- Test at the same entry points a user or the firmware uses: C kernel API and
  drivers in `tests/c/`, public SDK and protocol paths through the ctypes
  backend and `tests/virtual_mesh.py`, and unix MicroPython smoke coverage in
  `tests/mpy_*` when SDK/frozen integration changes. Remember `make test-py`
  exercises CPython, not MicroPython compatibility by itself.
- When touching C kernel/port glue, `micropython/` build files, or `boards/`
  files, build the affected board image(s) with `tools/build_image.sh <board>`.
  The target set comes from `tools/build_image.sh --list`; do not duplicate it
  here. Host tests cannot catch port compile errors or ESP32 build integration.
  If image composition changes, update the measured footprints in
  `docs/architecture.md` and `docs/radio.md`.
- Docs sync in the same change: SDK/API behavior -> `docs/api.md`; radio/board
  changes -> `docs/radio.md` and `boards/README.md`; companion protocol ->
  `docs/companion.md`; apps/examples/user guide/quickstart -> `docs/examples.md`,
  `docs/quickstart.md`, `docs/user-guide.md`, `apps/README.md`,
  `apps/webui/README.md` and the matching tests; scope/status/validation ->
  `docs/roadmap.md`; measured footprints -> `docs/architecture.md` and
  `docs/radio.md`. When behavior changes, update the matching guide and tests
  together.
- No hardware or on-air validation claims unless actually run. Simulated SPI,
  virtual mesh and unix MicroPython runs are not hardware validation; hardware
  validation status lives in `docs/roadmap.md`. State which images were built
  and which checks were run for firmware changes.
- Memory discipline: keep stack frames small in code called from the radio task
  or MicroPython GC, prefer bounded buffers and existing helpers, and avoid
  growing kernel structs or fixed pools without checking image impact. No malloc
  on C hot paths. Re-read the final diff and confirm every touched line is
  required and nothing else changed.

## Change and git discipline

- Personal repo on `main`: commit directly when asked; no fork/PR required.
  Never commit generated artifacts (`build/`, `dist/`, `__pycache__/`, `*.mpy`).
- Commit messages match existing history: a concise imperative summary of one
  concern, no conventional-commit prefix. Example style: "Fix companion factory
  reset so erased config is not re-saved on reboot", "Add direct-message send helpers,
  multi-ack config, DM BBS, and drop legacy config format". For fixes, describe
  what was broken and what changed; keep the commit focused.
- Firmware releases use `.github/workflows/release.yml` (manual dispatch from
  main) to run tests, build all board images, bump the version files, tag and
  publish the board images to the GitHub release. Never tag, release, push or
  dispatch a workflow without explicit approval.
- Keep this guide durable: if you add a rule, propose the wording and a
  one-line rationale first; do not record volatile state, counts or dates.
