# Architecture

## Layers

```
┌──────────────────────────────────────────────────────────────────────┐
│ /apps/<id>/ installed apps (or legacy /main.py for development)      │
│   decorators · async handlers · Config · commands · sensors · net    │
├──────────────────────────────────────────────────────────────────────┤
│ mcmpy  (frozen Python SDK)                                           │
│   device services · Repeater/Companion nodes · Packet/Contact/       │
│   Channel handles · gates · timers · commands · config · OTA engine  │
├──────────────────────────────────────────────────────────────────────┤
│ _mcmpy C module  (MicroPython)   │  ctypes backend (CPython/tests)  │
├──────────────────────────────────────────────────────────────────────┤
│ C kernel  (portable, no Arduino, no hot-path malloc)                 │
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

## RX path and gates

1. Radio (or simulator) delivers a frame only to kernels on the listening
   preset (`mcmpy_kernel_rx_frame()`). Nodes on a different preset never see
   it; there is no automatic packet crossing between presets.
2. Kernel parses the MeshCore wire format and checks the 160-slot dedup ring.
   Duplicates never forward or reach node handlers; an RX event flagged
   `DUPLICATE` still reaches runtime listeners such as the companion RX log.
3. If a gate callback is registered, the kernel calls it synchronously with the
   raw frame and RX metadata. The SDK runs matching Python gate functions in
   order with a per-gate budget; over-budget or failing gates are disabled and
   logged. `DROP` stops forwarding; the RX event is flagged dropped and is not
   delivered to app handlers.
4. Flood route: kernel appends this node's pubkey prefix to the path, computes
   LoRa airtime and the MeshCore-style SNR-based forwarding delay, and queues
   the frame with priority based on hop count.
5. Direct route: if the first path hash matches this node, kernel consumes it
   and queues immediate TX; otherwise the packet is delivered locally only.
6. The kernel emits an RX event (original frame + metadata) and, when a queued
   frame reaches its due time in `tick()`, calls the TX callback and emits a TX
   event.
7. Co-located nodes cannot hear the shared radio's own transmissions, so the
   radio loop also delivers each queued TX frame directly to the other
   attached kernels on the sender's preset like over-air RX. Kernels on a
   different preset never receive the copy. Frames positively addressed to a
   co-located kernel on that preset (direct first-hop hash match, or zero-hop
   direct datagram destination match) skip LoRa TX entirely; flood frames
   still transmit and are copied locally. The Python device simulator mirrors
   this when `simulate_air` is enabled.

Outbound frames are marked in the dedup ring too, so an echo of our own packet
is never forwarded back into the mesh.

### Sync vs async

- **Gates (`def`)**: synchronous, no `await`, hard `budget_ms` (default 2 ms).
  Intended for cheap allow/drop/modify policy. Returning `mesh.DROP` stops
  forwarding. Exceptions are isolated; repeated overruns disable the gate.
- **Observers (`def` or `async def`)**: event-driven. `async def` handlers are
  scheduled as asyncio tasks; an `await` on MQTT/HTTP/sensor I/O does not block
  the C kernel's forwarding path.
- **Sends**: `mesh.send()`, `mesh.send_raw()`, `mesh.reply()` enqueue into the C
  outbound queue and return immediately. TX completion is observable via `tx`
  events.
- **Timers**: registered in the C kernel scheduler; callbacks run in the event
  loop. Currently timer intervals are captured at registration; rescheduling on
  config change is a small follow-up.

## Memory and flash budget

Measured from the current build:

- C kernel state: base struct plus lazily grown contacts (initial capacity 0);
  channels (8), KV (24), events (32), outbound (16), timers (32), policy
  rules (16) and dedup (160) still use static pools. `_mcmpy` creates
  per-node kernel handles dynamically (up to 8), a radio loop fans RX out to
  all attached kernels and shares the TX queue, and the Python node/device
  layer is dynamically allocated. Converting remaining C pools and flash-backed
  lazy contact storage is tracked in `docs/roadmap.md`.
- Python-side node data (contact handles, channels, messages, queues, timers,
  rate limiters, observer/app buffers) is heap-allocated on demand; the inbox
  has no fixed count cap by default. Packets are immutable; device RX packets
  are shared across device-level consumers and messages carry per-node
  decrypted views over the raw frame.
- Firmware image measurements with pinned MicroPython `v1.29.0` (ESP-IDF
  `v5.4.2`):
  - `xiao_s3_wio`: app 2,026,864 B of a 2.5 MiB OTA slot (594,576 B free);
    DIRAM 147,651 B used / 194,109 B free of 341,760 B; IRAM 16,383 / 1 B.
  - `heltec_v42`: app 2,069,008 B of a 4 MiB OTA slot (2,125,296 B free);
    DIRAM 145,727 B used / 196,033 B free of 341,760 B; IRAM 16,383 / 1 B.
  Both rows include manager mode, the OTA runtime, the frozen boot hook and
  the per-node radio scheduler. See
  [docs/radio.md](radio.md#measured-image-footprints) for the full table.
- Frozen modules execute from flash and use little heap; images store the
  manager UI HTML, CSS and JS as gzip bytes in the generated frozen asset
  module. User apps live as Python/`.mpy` files on LittleFS so they can be
  updated without reflashing.

Design rules for future work:

- Keep protocol state and hot paths in C; keep Python for policy/services.
- Prefer caller-supplied time and no hidden allocation in the RX/TX hot path;
  move variable per-node collections to lazy heap/flash-backed storage while
  keeping shared immutable packet buffers.
- C-side subscription masks (`mcmpy_kernel_set_event_mask`) are driven by the
  runtime: only payload types with Python handlers (plus the built-in message
  layer types) generate RX events, and TX events are suppressed unless a TX
  hook/handler/listener exists. Forwarding is unchanged in C.
- Keep the core SDK frozen; user code lives on LittleFS for easy updates.
- One full SDK image per ESP32 board. WiFi/BLE/TLS/WebREPL are available and
  network stacks start on demand.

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
  truncated to 8 bytes) and airtime/delay math follow MeshCore's definitions so
  forwarding interoperates.
- The current kernel implements flood/direct forwarding, dedup, timers, core
  state, raw custom payloads, Ed25519 identity, X25519 ECDH, AES-128/HMAC
  encrypt-then-MAC, and the SDK message layer implements encrypted group text,
  direct messages with ACKs/path returns, signed adverts, channel data and
  request/response futures. Companion protocol is implemented; region maps are
  a roadmap item. ESP32 firmware OTA uses the standard A/B OTA partitions and
  ESP-IDF rollback.
- Compatibility is a tool, not a straitjacket: anything that does not fit a
  hackable MCU runtime may be changed.

## Snapshots

`mcmpy_kernel_save()` / `mcmpy_kernel_load()` serialize and validate identity
(including the Ed25519 seed/private key so restored nodes can still sign),
radio config, contacts (with out_path/location/advert metadata), channels
(including PSKs) and KV entries into a compact binary snapshot (~6 KB max).
The internal runtime engine and `node.save()` expose persistence; node config
files are flat JSON key/value documents (unknown/deleted keys ignored on load,
new fields saved with defaults) and autosave dirty changes with atomic write +
`.bak` fallback. Each node's persisted radio fields (`freq_khz`, `bw_hz`, `sf`,
`cr`, `tx_power`, `preamble`) are authoritative and are applied over any radio
fields carried in a kernel snapshot at node startup. There is no device-global
radio config. `/config/firmware/state.json` is a narrow sidecar for OTA
current/previous slot metadata and pending boot confirmation; firmware images
and app files stay on flash partitions rather than in config files.
Snapshots are validated completely before a kernel is modified; loading also
clears transient dedup/outbound/event state. The identity seed stays inside the
C kernel (never exposed as a Python bytes object except via explicit snapshot
export); hardware secure-element backing is deployment-specific and still
roadmap.

## Radio loop

The SX1262 driver (`src/mcmpy_sx1262.c`) sits behind a tiny HAL of
SPI/CS/BUSY/reset/clock/antenna callbacks and a generic `mcmpy_radio_ops_t`
vtable. `mcmpy_radio_loop` derives up to two automatic presets from the
attached kernels' frequency, bandwidth and spreading factor. With one preset it
runs continuous RX (preserving a configured RX duty cycle) and feeds RX_DONE
frames only to matching kernels. With two presets it alternates equal visits
with safe-boundary retunes, captures per-frame tuning for TX, uses each
preset's maximum preamble on RX, and keeps a single preset's no-visit fast
path. See [radio.md](radio.md).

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
