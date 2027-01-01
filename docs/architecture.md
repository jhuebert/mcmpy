# Architecture

## Layers

```
┌──────────────────────────────────────────────────────────────────────┐
│ /apps/<id>/ standalone app packages (AppContext, several per boot)  │
│   decorators · async handlers · Config · commands · sensors · net    │
├──────────────────────────────────────────────────────────────────────┤
│ mcmpy  (frozen Python SDK)                                           │
│   device services · Repeater/Companion nodes · telemetry service ·    │
│   Packet/Contact/Channel handles · stages · events · timers · commands│
│   OTA engine                                                         │
├──────────────────────────────────────────────────────────────────────┤
│ _mcmpy C module  (MicroPython)   │  ctypes backend (CPython/tests)  │
├──────────────────────────────────────────────────────────────────────┤
│ C kernel  (portable, no Arduino, lazy bounded heap tables)           │
│   packet wire codec · SHA-256 dedup · flood/direct forwarding ·      │
│   airtime + delay scheduler · outbound queue · timers · event ring · │
│   contacts · channels/PSKs · KV store · stats                        │
├──────────────────────────────────────────────────────────────────────┤
│ Radio ops vtable + radio loop + HAL                                 │
│   SX1262 driver · simulated SPI                                     │
├──────────────────────────────────────────────────────────────────────┤
│ CompanionSession: binary protocol over TCP / BLE / in-memory         │
└──────────────────────────────────────────────────────────────────────┘
```

## Ownership rules

The C kernel is the single owner of everything implementers are likely to
need, so Python never mirrors protocol state:

| Owned by C kernel | Exposed to Python as |
|---|---|
| Node identity / public key | handles and packet metadata |
| Contacts table | `Contact` handles from `mesh.contacts()` / `contact_find()` |
| Channels and PSKs | `Channel` handles (name + 1-byte hash only) |
| Dedup ring, packet hash | counters in `stats()` |
| Outbound queue and forwarding delay | `tx` events and `send()` / `reply()` |
| Timers | `@mesh.every` / `@mesh.after`, timer events |
| KV store | node `Config` fields and explicit `register_config` commands |
| Event ring | `pop_event()` drained by the runtime |

Apps only hold handles or copies of packets. Iterating contacts yields fresh
handles on demand; PSKs are never returned to Python.

## RX path and stages

1. Radio (or simulator) delivers a frame to `mcmpy_kernel_rx_frame()`.
2. Kernel parses the MeshCore wire format and checks the 160-slot dedup ring.
   Duplicates never forward or reach node handlers; an RX event flagged
   `DUPLICATE` still reaches device/runtime listeners such as the companion RX
   log.
3. If an admission stage policy is installed on the node, the kernel calls a
   thin Python callback synchronously before local handling or forwarding. The
   SDK builds wire-only facts, evaluates the compiled policy, records a local
   decision and returns drop/pass. A drop emits `RX_DROPPED_GATE` and is not
   delivered to node listeners.
4. After message decryption facts are available, the relay stage policy runs
   before forwarding through a second Python callback. A relay drop skips
   forwarding only; local node handling still continues. Stage evaluation is
   synchronous and never auto-disables a policy. Slow or complex regex rules
   hold the receive path and are the rule author's responsibility. Exceptions
   during one rule are recorded and that rule does not produce a verdict.
5. Flood route: kernel appends this node's pubkey prefix to the path, computes
   LoRa airtime and the MeshCore-style SNR-based forwarding delay, and queues
   the frame with priority based on hop count.
6. Direct route: if the first path hash matches this node, kernel consumes it
   and queues immediate TX; otherwise the packet is delivered locally only.
7. The kernel emits an RX event (original frame + metadata) and, when a queued
   frame reaches its due time in `tick()`, calls the TX callback and emits a TX
   event. The SDK uses the final flagged RX event to commit two-phase adaptive
   observations only when the outcome is known.
8. Co-located nodes cannot hear the shared radio's own transmissions, so the
   radio loop also delivers each queued TX frame directly to the other
   attached kernels like over-air RX. Frames positively addressed to a
   co-located kernel (direct first-hop hash match, or zero-hop direct
   datagram destination match) skip LoRa TX entirely; flood frames still
   transmit and are copied locally. The Python device simulator mirrors
   this when `simulate_air` is enabled.

Outbound frames are marked in the dedup ring too, so an echo of our own packet
is never forwarded back into the mesh. A queued frame older than 60 s expires
before transmit and clears its dedup entry, and the TX duty budget carries
fractional refill across short loop ticks. Event descriptors and facts are
defined in Python; fixed structural checks (deduplication, hop and loop limits,
regions, airtime, duty cycle) remain in C. Event listeners observe only and
never decide admission or forwarding.

### Sync vs async

- **Stage evaluation (`def`)**: synchronous, no `await`, includes pattern
  matching, state probes and policy explanations. Slow work blocks the receive
  path and remains active; choosing affordable rules is the app author's
  responsibility. Exceptions are isolated and recorded.
- **Listeners (`def` or `async def`)**: event-driven observers receive an
  `EventContext`. Async handlers are scheduled as asyncio tasks; an `await` on
  MQTT/HTTP/sensor I/O does not block the C kernel's forwarding path. Protocol
  request claiming and context effects require synchronous completion.
- **Responders**: reply policies run on inbound messages; sending and
  cooldowns/deduplication are committed only after send acceptance and never
  block stage evaluation.
- **Sends**: `mesh.send()`, `mesh.send_raw()`, `mesh.reply()` enqueue into the C
  outbound queue and return immediately. TX completion is observable via `tx`
  events.
- **Timers**: registered in the C kernel scheduler; callbacks run in the event
  loop. Currently timer intervals are captured at registration; rescheduling on
  radio or config change requires re-registering the timer.
## Memory and flash budget

Measured from the current build:

- C kernel state: base struct is 464 B plus lazy heap tables for events
  (initial 4, ceiling 32), outbound (initial 2, ceiling 16), dedup (initial 16,
  ceiling 160), contacts (ceiling 100) and channels (ceiling 255), KV (initial
  4, ceiling 48) and timers (initial 4, ceiling 32). Initial capacities are
  independent of the ceilings, so raising a limit later does not grow static
  or per-node initial memory. `_mcmpy` creates per-node kernel handles
  dynamically and releases them when a node is disposed; a radio loop fans RX
  out to all attached kernels and shares a growable TX queue (initial 4,
  ceiling 16), and the Python node/device layer is dynamically allocated. Node
  count is bounded by available RAM, not a fixed slot count. Kernel and radio
  loop tables use the system heap outside the MicroPython GC heap; node and
  radio setup allocation failures retry once after `gc_collect()` before
  raising `MemoryError`, while hot-path pool growth keeps its drop/counter
  semantics. Flash-backed lazy contact storage remains tracked in
  `docs/roadmap.md`.
- Python-side node data (contact handles, channels, messages, queues, timers,
  rate limiters, observer/app buffers) is heap-allocated on demand; the inbox
  has no fixed count cap by default. Packets are immutable; device RX packets
  are shared across device-level consumers and messages carry per-node
  decrypted views over the raw frame.
- The node telemetry service keeps its provider registry (bounded to 32 heap
  entries), permission checks, LPP payload builder and payload budgets in the
  SDK, with no static RAM allocation and no persistence. Repeater subscription
  push tags, scoped routing and `min_deltas` previous-value snapshots are
  RAM-only. One internal sampler timer runs only while a subscription is
  active; missing/expired state is cleared and provider callbacks remain
  synchronous and permission-gated. Battery voltage comes from the shared
  `battery.voltage_mv()` service.
- Firmware image measurements with pinned MicroPython `v1.29.0` (ESP-IDF
  `v5.4.2`), all including manager mode, the OTA runtime and the frozen boot
  hook:
- `xiao_s3_wio`: app 2,204,496 B of a 2.5 MiB OTA slot (416,944 B free);
    DIRAM 148,695 B used / 193,065 B free of 341,760 B; IRAM 16,383 / 1 B.
  - `heltec_v42`: app 2,246,512 B of a 4 MiB OTA slot (1,947,792 B free);
    DIRAM 146,787 B used / 194,973 B free of 341,760 B; IRAM 16,383 / 1 B.
  See [docs/radio.md](radio.md#measured-image-footprints) for the full board
  table.
- Frozen modules execute from flash and use little heap; images store the
  manager and launcher UI HTML, CSS and JS plus the shared app stylesheet,
  navigation, topbar, auth and dialog helpers and icon sprite as gzip bytes in
  generated frozen asset modules. The launcher is a lightweight read-only HTTP
  service with no nodes, timers, SSE or polling. User apps live as
  Python/`.mpy` packages on LittleFS so they can be updated without reflashing.

## Apps runtime model

- Apps are standalone Python packages under `/apps/<id>/` loaded as
  `<id>.<entry>` with `setup(app)` receiving an explicit `AppContext`.
- Any number of apps can be enabled in `/config/manager/apps.json`; enabling
  or disabling applies on the next boot. The boot hook loads all enabled apps
  into one shared device loop, radio loop, MicroPython VM, heap and asyncio
  loop.
- `AppContext` scopes app configs and nodes under `/config/apps/<id>/` and
  owns device listeners, timers, hooks, providers, tasks and servers. Node
  disposal clears node listeners, commands, stage policies, responders,
  telemetry providers and timers. A setup or startup failure rolls back only
  that app and continues with the remaining apps; repeated failures quarantine
  the app until re-enabled, reinstalled or rolled back. Manifest `port` is an
  optional HTTP UI port (port `80` is reserved); the started app list feeds the
  built-in read-only launcher, which runs on port `80` alongside successful
  apps and never with manager mode. Manager mode remains the fallback when no
  runnable app remains and redirects the browser to the launcher after
  rebooting into apps.
- Shared platform services stay device-global: `radio`, `clock`, `battery`,
  `auth`, `power` and a single on-demand network startup
  (`net.ensure_started`) shared by concurrent callers. `power` owns
  `/config/power/config.json` (`wifi_auto_stop`, CPU frequency limits and
  tickless light sleep, idle tick and BLE timing, TX power and controller modem
  sleep), providing Plugged in, Battery, Minimum power, Fast response and Max
  performance presets with automatic Custom matching. Power wraps the ESP32 asyncio poller
  so idle waits use the native tickless helper, boosts the app loop to 10 ms
  for two seconds after HTTP/companion/BLE activity, short-circuits the idle
  tick for pending radio queue/in-flight work or a due kernel timer/outbound
  frame, and coordinates WiFi boot/idle sessions, USB/BLE/radio sleep gates.
  On ports with `machine.WDT` the app and manager loops arm a 30 s task
  watchdog and feed it each pass. Manager mode
  keeps WiFi up, applies tuning live, and sleeps its loop at a 200 ms idle
  cadence with a 10 ms burst for two seconds after HTTP requests.
  The built-in launcher uses the same on-demand network startup in app mode,
  and apps with manifest `network: "required"` hold a WiFi session while they
  run, including when `wifi_auto_stop` is enabled. Manager mode owns the
  global radio
  configuration (`/config/radio/config.json`: radio tuning, TX duty cycle,
  CAD/LBT, safe RX power saving presets and RX boosted gain) and initializes
  the SX1262 at startup so
  changes apply live, sleeping it until an app starts. Apps do not expose radio
  editors; diagnostics remain read-only in Stats. `auth` owns the manager-set salted password hash in
  `/config/manager/config.json` and issues stateless HMAC-signed session tokens;
  apps read it through the frozen SDK rather than reading manager files, and
  the shared host-scoped `mcmpy_session` cookie (or an
  `Authorization: Bearer <token>` session token for non-browser clients)
  provides SSO across app ports.
  One repeater and one BLE companion remain device-wide limits; a conflicting
  app fails its own startup. Node count is bounded by RAM, and disposing a node
  releases its kernel slot and memory.
- Apps cannot import or reach another app's files or nodes. One blocking
  callback or fatal memory exhaustion still affects the shared VM; this is
  packaging/state isolation, not process isolation.

Design rules for future work:

- Keep protocol state and hot paths in C; keep Python for policy/services.
- Timer and uptime arithmetic stays valid across the port's tick wraparound:
  kernel due times use signed differences, and Python uptime/status use
  `ticks_diff` based elapsed helpers rather than raw tick comparisons.
- Prefer caller-supplied time and bounded hot-path pools; variable per-node
  collections grow lazily on the heap toward fixed ceilings without per-frame
  allocation once sized, while shared immutable packet buffers stay in use.
- C-side subscription masks (`mcmpy_kernel_set_event_mask`) are driven by the
  runtime: only payload types with Python handlers (plus the built-in message
  layer types) generate RX events, and TX events are suppressed unless a TX
  hook/handler/listener exists. Forwarding is unchanged in C.
- Keep the core SDK frozen; user code lives on LittleFS for easy updates.
- One full SDK image per ESP32 board. WiFi/BLE/TLS are available and network
  stacks start on demand.

## Port and concurrency model

The current kernel is single-threaded: the host (device main loop or virtual mesh) supplies
time and calls `tick()`, and all events drain on the same thread. This keeps
the kernel deterministic and testable on the unix port and CPython.

Planned per-port models:

- **ESP32 (all variants)**: C kernel as a higher-priority FreeRTOS task with
  lock-free queues to the MicroPython task; keeps radio timing alive even while
  Python is busy or sitting at the REPL.
- **Bare-metal single-core ports**: cooperative budgets + watchdog + safe mode.

## Protocol compatibility

- Packet wire format, header layout, path hash encoding, packet hash (SHA-256
  over payload type plus payload, with the encoded path length for TRACE,
  truncated to 8 bytes), payload version 0 validation and airtime/delay math
  follow MeshCore's definitions so forwarding interoperates.
- The current kernel implements flood/direct forwarding, dedup, timers, core
  state, raw custom payloads, Ed25519 identity, X25519 ECDH, AES-128/HMAC
  encrypt-then-MAC, and the SDK message layer implements encrypted group text,
  direct messages with ACKs/path returns, signed adverts, channel data and
  request/response futures. Ed25519 verification and ECDH reject small-order
  peer keys, and fresh identity seed generation fails closed on a failed or
  stuck RNG instead of deriving a seed from the node name. Routed-direct transit packets are marked seen only
  when this node is the next hop and are never delivered as local payloads
  (`RX_FLAG_TRANSIT`); direct ACKs route over the contact's learned `out_path`
  or flood when unknown. Companion protocol is implemented; region maps are
  a roadmap item. ESP32 firmware OTA uses the standard A/B OTA partitions and
  ESP-IDF rollback.
- Compatibility is a tool, not a straitjacket: anything that does not fit a
  hackable MCU runtime may be changed.

## Snapshots

`mcmpy_kernel_save()` / `mcmpy_kernel_load()` serialize and validate identity
(including the Ed25519 seed/private key so restored nodes can still sign),
radio config, contacts (with out_path/location/advert metadata), channels
(including PSKs) and KV entries into a compact binary snapshot bounded by the
configured entries.
The internal runtime engine and `node.save()` expose persistence; node config
files are flat JSON key/value documents (unknown/deleted keys ignored on load,
new fields saved with defaults) and autosave dirty changes with atomic write +
`.bak` fallback. The device-global `RadioConfig` at
`/config/radio/config.json` is the authoritative persisted radio tuning,
global TX duty cycle, CAD enable and RX power saving preset; node startup
applies it over any radio fields
carried in a kernel snapshot. Manager mode
edits it through its LoRa view and applies it live without a kernel.
`/config/firmware/state.json` is a narrow sidecar for OTA current/previous slot
metadata and pending boot confirmation; firmware images and app files stay on
flash partitions rather than in config files.
Snapshots are validated completely before a kernel is modified; loading also
clears transient dedup/outbound/event state. The identity seed stays inside the
C kernel (never exposed as a Python bytes object except via explicit snapshot
export); hardware secure-element backing is deployment-specific and still
roadmap.

## Radio loop

The SX1262 driver (`src/mcmpy_sx1262.c`) sits behind a tiny HAL of
SPI/CS/BUSY/reset/clock/antenna callbacks and a generic `mcmpy_radio_ops_t`
vtable. `mcmpy_radio_loop` wires the kernel's TX callback to the radio TX
queue, feeds RX_DONE frames into `mcmpy_kernel_rx_frame()`, and returns to the
configured RX mode when idle. It also samples the idle noise floor. It supports
zero-kernel initialization so
manager mode can initialize and tune the radio live; kernels attach
dynamically when apps start. See [radio.md](radio.md).

## Companion service

`mcmpy.meshcore_companion` implements the MeshCore companion binary frame
protocol (0x3C inbound / 0x3E outbound, u16 LE length) over TCP
(`asyncio.start_server`), BLE (`mcmpy.ble_companion`) and in-memory byte
transports, matching MeshCore companion devices and OpenHop's
`CompanionFrameServer`. It exposes core state, contacts, channels, radio
params, stats, raw send, advert pushes, ACL/TLS options and the CLI extension.
BLE companion transport uses MicroPython `bluetooth`/`ubluetooth`. See
[companion.md](companion.md); hardware validation of BLE/TLS and a few
remaining protocol extensions are roadmap items.
