# Architecture

## Layers

```
┌──────────────────────────────────────────────────────────────────────┐
│ apps/  (MicroPython files on LittleFS, or .mpy bundles)              │
│   decorators · async handlers · Config · commands · sensors · net    │
├──────────────────────────────────────────────────────────────────────┤
│ mcmpy  (frozen Python SDK + supervisor)                              │
│   Runtime · Packet/Contact/Channel handles · gates · timers · CLI    │
├──────────────────────────────────────────────────────────────────────┤
│ _mcmpy C module  (MicroPython)   │  ctypes backend (CPython/sim)     │
├──────────────────────────────────────────────────────────────────────┤
│ C kernel  (~20 KB static state, no Arduino, no hot-path malloc)      │
│   packet wire codec · SHA-256 dedup · flood/direct forwarding ·      │
│   airtime + delay scheduler · outbound queue · timers · event ring · │
│   contacts · channels/PSKs · KV store · stats                        │
├──────────────────────────────────────────────────────────────────────┤
│ Radio HAL + SX1262 driver + radio loop (simulated SPI in tests)      │
├──────────────────────────────────────────────────────────────────────┤
│ CompanionSession: TCP / in-memory transports, JSON-lines protocol    │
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
| Config key/value store | `Config` fields, auto-generated CLI commands |
| Event ring | `pop_event()` drained by the runtime |

Apps only hold handles or copies of packets. Iterating contacts yields fresh
handles on demand; PSKs are never returned to Python.

## RX path and gates

1. Radio (or simulator) delivers a frame to `mcmpy_kernel_rx_frame()`.
2. Kernel parses the MeshCore wire format and checks the 160-slot dedup ring.
   Duplicates are dropped silently in C (stats only).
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
  rules (16) and dedup (160) still use static pools. `_mcmpy` now creates
  per-node kernel handles dynamically (up to 8), a
  radio loop fans RX out to all attached kernels and shares the TX queue, and
  the Python node/device layer is dynamically allocated. Converting the
  remaining C pools (event ring, outbound queue, dedup, channels) and flash-backed lazy contact storage is
  tracked in `docs/roadmap.md`.
- Python-side node data (contacts handles, channels, messages, queues, timers,
  rate limiters, observer/app buffers) is heap-allocated on demand; the inbox
  has no fixed count cap by default. Packets are immutable; device RX packets
  are shared across device-level consumers and messages carry per-node
  decrypted views over the raw frame.
- MicroPython unix standard-port binary with `_mcmpy`, frozen `mcmpy` SDK and
  asyncio: ~1.06 MB text + ~102 KB data (unix port includes POSIX/FFI/SSL and
  crypto code that MCU ports do not all include; ESP32/RP2 numbers will differ).
- Frozen modules execute from flash and use little heap; user apps live as
  `.mpy` on LittleFS so they can be updated without reflashing.

Design rules for future work:

- Keep protocol state and hot paths in C; keep Python for policy/services.
- Prefer caller-supplied time and no hidden allocation in the RX/TX hot path;
  move variable per-node collections to lazy heap/flash-backed storage while
  keeping shared immutable packet buffers.
- C-side subscription masks (`mcmpy_kernel_set_event_mask`) are driven by the
  runtime: only payload types with Python handlers (plus the built-in message
  layer types) generate RX events, and TX events are suppressed unless a TX
  hook/handler/listener exists. Forwarding is unchanged in C.
- Keep the core SDK + supervisor frozen; allow filesystem overlay for dev.
- Two image flavors per MCU family: `kernel` (no network stacks) and
  `connected` (WiFi/BLE/TLS/WebREPL compiled in, started on demand).

## Port and concurrency model

The current kernel is single-threaded: the host (device main loop or virtual mesh) supplies
time and calls `tick()`, and all events drain on the same thread. This keeps
the kernel deterministic and testable on the unix port and CPython.

Planned per-port models:

- **ESP32 (all variants)**: C kernel as a higher-priority FreeRTOS task with
  lock-free queues to the MicroPython task; keeps radio timing alive even while
  Python is busy or sitting at the REPL.
- **RP2040/RP2350**: C kernel on the second core (or timer IRQ on single-core
  builds) with the same queue protocol.
- **Bare-metal single-core ports**: cooperative budgets + watchdog + safe mode.

## Protocol compatibility

- Packet wire format, header layout, path hash encoding, packet hash (SHA-256
  truncated to 8 bytes) and airtime/delay math follow MeshCore's definitions so
  forwarding interoperates.
- The current kernel implements flood/direct forwarding, dedup, timers, core
  state, raw custom payloads, Ed25519 identity, X25519 ECDH, AES-128/HMAC
  encrypt-then-MAC, and the SDK message layer implements encrypted group text,
  direct messages with ACKs/path returns, signed adverts, channel data and
  request/response futures. Companion protocol is implemented; region maps and
  OTA are roadmap items.
- Compatibility is a tool, not a straitjacket: anything that does not fit a
  hackable MCU runtime may be changed.

## Snapshots

`mcmpy_kernel_save()` / `mcmpy_kernel_load()` serialize and validate identity
(including the Ed25519 seed/private key so restored nodes can still sign),
radio config, contacts (with out_path/location/advert metadata), channels
(including PSKs) and KV entries into a compact binary snapshot (~6 KB max).
`Runtime.snapshot()/restore()` and `save(path)/load(path)` expose it to apps.
Snapshots are validated completely before a kernel is modified; loading also
clears transient dedup/outbound/event state. `mcmpy.storage` adds atomic
write + `.bak` fallback and `Supervisor` auto-saves dirty state periodically.
The identity seed stays inside the C kernel (never exposed as a Python bytes
object except via explicit snapshot export); hardware secure-element backing
is deployment-specific and still roadmap.

## Radio loop

The SX1262 driver (`src/mcmpy_sx1262.c`) sits behind a tiny HAL of SPI/CS/
BUSY/reset/clock/antenna callbacks. `mcmpy_radio_loop` wires the kernel's TX
callback to the driver's TX queue and feeds RX_DONE frames into
`mcmpy_kernel_rx_frame()`, returning to continuous RX when idle. See
[radio.md](radio.md).

## Companion service

`mcmpy.meshcore_companion` implements the MeshCore companion binary frame
protocol (0x3C inbound / 0x3E outbound, u16 LE length) over TCP
(`asyncio.start_server`) and in-memory byte transports, matching MeshCore
companion devices and OpenHop's `CompanionFrameServer`. It exposes core state,
contacts, channels, radio params, stats, raw send, advert pushes and the CLI
extension. An optional JSON-lines debug session lives in `mcmpy.companion`.
See [companion.md](companion.md); encrypted messaging, BLE transport and
TLS/auth are the next additions.
