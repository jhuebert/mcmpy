# Companion services

A repeater can also act as a **companion endpoint** that phones, desktop apps
or a dashboard can connect to over TCP or BLE — similar to what OpenHop exposes
over TCP, but on the same MCU that runs the repeater.

**Implemented now:** transport-agnostic `CompanionSession`, TCP transport
(`asyncio.start_server`), in-memory test transport, native JSON-lines protocol,
admin role, event subscriptions, send/reply, config/commands, contacts/
channels and snapshots. The example app is `apps/companion_tcp.py`.
**Still planned:** MeshCore companion binary protocol front-end (so stock
MeshCore apps/`meshcore_py`/`meshcore-cli` work), BLE transport, TLS/auth,
multi-session resource limits and per-session ACLs.

## What "companion identity" means

The repeater keeps its node identity for forwarding and adverts. A companion
session is a logical endpoint that exposes core-owned state to a client:

- contacts, channels (hashes only, never PSKs), node status, received messages
- send/reply, ACK/request tracking, raw frame TX/RX
- config schema and CLI commands
- optional per-session ACL / role (companion vs admin)

Multiple sessions can be active at once (multi-companion base station), each
with its own subscriptions, queues and rate limits. Companion endpoints do not
own protocol state; they are views/controllers over the C kernel, so there is
still one source of truth for contacts, channels, dedup and forwarding.

## Transport-agnostic session layer

```
TCP (asyncio.start_server) ─┐
BLE (ubluetooth / NUS)     ─┼─► CompanionSession ─► core APIs + event queue
USB serial (optional)      ─┤        │
in-memory pipe (tests/sim) ─┘        └─► CompanionTransport (read/write)
```

- `CompanionSession` is a transport-independent state machine (framing,
  command dispatch, subscriptions, output queue, backpressure, timeouts).
- `CompanionTransport` is a tiny interface: `read()`, `write()`, `close()`,
  plus an optional `connected` callback. TCP, BLE, USB and in-memory test
  transports implement it.
- On device, the service is a frozen optional module or app started on demand
  from the `connected` image. Starting WiFi/TCP consumes heap, so the
  supervisor can stop the service when idle. The `kernel` image has no network
  stacks and simply does not offer TCP/BLE transports.

### Wire protocol

Two front-ends share the same session/transport layer:

1. **Native JSON-lines protocol (implemented).** One JSON request/response per
   line, with optional event pushes. Easy to use from scripts, tests, web
   tools and the simulator; see the command list below.
2. **MeshCore companion binary protocol (next).** Framing and command/event
   codes compatible with official companion apps and `meshcore_py` /
   `meshcore-cli` so existing clients work unchanged over TCP and BLE. We
   implement the subset that makes sense for a repeater-companion (device
   info, contacts, channels, messaging, status, config/CLI) and leave out
   roles/features that do not fit.

### Native JSON-lines protocol

Request: `{"id": 1, "cmd": "hello"}` (optional `"args": {...}`)
Response: `{"id": 1, "ok": true, "result": ...}` or `{"id": 1, "ok": false, "error": "..."}`
Event: `{"event": "packet", "kind": "rx"|"tx", "data": {...}}`

| Command | Args | Result |
|---|---|---|
| `hello` | — | name, pubkey hex, version, api_version, admin, commands |
| `ping` | — | `{"pong": true}` |
| `stats` | — | kernel counters |
| `config.schema` | — | apps/fields/defaults/current values |
| `config.get` / `config.set` | app, key[, value] | value |
| `command` | line | CLI output (admin flag honored) |
| `contacts.list/add/remove` | — / pubkey,name,type,flags / prefix | contacts / index / bool |
| `channels.list/add/remove` | — / name[,psk][,hash] / name | channels (name,hash) / channel / bool |
| `send` | payload hex[, route, type, path, path_hash_size, delay_ms] | rc |
| `reply` | packet hex, payload hex[, type, delay_ms] | rc |
| `subscribe` | events: `["rx","tx"]` or `["packet"]` | subscriptions |
| `snapshot` / `restore` | — / data hex | admin only |
| `apps.list` | — | supervisor status and app records |
| `apps.reload` / `apps.enable` / `apps.disable` | name | admin only |

The TCP listener is disabled by default in `apps/companion_tcp.py`; set
`companion.enabled`, `companion.host`, `companion.port` and `companion.admin`
through config/CLI. A non-admin session cannot run admin commands or read/
restore snapshots (which contain PSKs).

## TCP transport

- Runs in the asyncio event loop of the `connected` image
  (`asyncio.start_server` on ESP32-S3 / RP2350-W / ESP32-C6).
- Listens on a configurable port, disabled by default; optional bind address,
  idle timeout, per-IP connection limit, optional TLS (flash/RAM permitting).
- Read loop feeds `CompanionSession`; writes are queued and drained with
  backpressure so a slow client cannot stall the event loop or the C kernel.
- Works on MicroPython and CPython (unix port) for tests and Linux gateways.
- Security: default off; enable via config/physical action; optional shared
  token or challenge-response using the node identity; admin commands require
  an explicit admin role; never expose a raw REPL over TCP.

## BLE transport

- ESP32 and nRF52840 targets use MicroPython's `ubluetooth` to expose a BLE
  peripheral with the MeshCore companion service (or Nordic UART Service as a
  fallback), reusing the same `CompanionSession`.
- Pairing/bonding or an app-level PIN; BLE is ideal for phones and
  battery-powered field access. BLE and LoRa share no radio hardware on
  ESP32/SX1262 boards, so the kernel keeps forwarding.
- BLE stack RAM is significant on nRF52840; treat BLE as a `connected`-image
  feature and test it there.

## Core API needs / next steps

Already present: identity/pubkey, contacts, channels, send/reply, event
listeners, config schema, command bridge, snapshots.

Still needed for full companion parity:

- message-level crypto (group text, direct messages, signed adverts) and
  ACK/request futures
- MeshCore binary protocol framing + command/event codes
- channel lookup by hash and contact change events
- C-side subscription masks so sessions only receive events they care about
- flash persistence for snapshots (LittleFS auto-save)
- BLE transport via `ubluetooth` (MeshCore companion service / NUS)

## Testing

- CPython: loopback TCP tests and in-memory `CompanionTransport` pipes against
  the virtual mesh; verify multiple sessions and backpressure.
- MicroPython unix port: real socket tests with the same session layer.
- Hardware: ESP32-S3 TCP companion against `meshcore-cli`/`meshcore_py`;
  BLE companion against a phone app once the radio/board image exists.
