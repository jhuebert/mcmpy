# Companion services (next phase)

A repeater should also be able to act as a **companion endpoint** that phones,
desktop apps, `meshcore-cli`, `meshcore_py` or a dashboard can connect to over
TCP or BLE — similar to what OpenHop exposes over TCP, but on the same MCU that
runs the repeater. This is planned as the phase after the v0.1 core.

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

Two layers, both over the same session:

1. **MeshCore companion protocol compatibility (default).** Framing and
   command/event codes compatible with the official companion apps and
   `meshcore_py` / `meshcore-cli` so existing clients work unchanged over TCP
   and BLE. This is what makes a TCP companion immediately useful.
2. **Native control protocol (optional, debug/tools).** A small length-prefixed
   or JSON-lines protocol for custom tools that want direct access to config
   schema, app supervisor and diagnostics. Not required for v1 of the
   companion service.

MeshCore compatibility is not an all-or-nothing requirement: we implement the
subset that makes sense for a repeater-companion (device info, contacts,
channels, messaging, status, config/CLI) and leave out roles/features that do
not fit.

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

## Core API needs

Most primitives exist in v0.1; the next phase adds:

- identity getter / public key exposure and message-level crypto (group text,
  direct messages, signed adverts)
- message queue + ACK/request futures (not just raw frames)
- channel lookup by hash (already stored in C) and contact change events
- subscription masks so sessions only receive events they care about
- config schema export and command bridge (already present via `run_command`)
- persistent storage for contacts/channels/config across reboot

## Testing

- CPython: loopback TCP tests and in-memory `CompanionTransport` pipes against
  the virtual mesh; verify multiple sessions and backpressure.
- MicroPython unix port: real socket tests with the same session layer.
- Hardware: ESP32-S3 TCP companion against `meshcore-cli`/`meshcore_py`;
  BLE companion against a phone app once the radio/board image exists.
