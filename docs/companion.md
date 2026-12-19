# Companion services

A repeater can also act as a **companion endpoint** that phones, desktop apps
or a dashboard can connect to over TCP or BLE — similar to what OpenHop exposes
over TCP, but on the same MCU that runs the repeater.

**Implemented now:** the **MeshCore companion binary protocol** over TCP and
in-memory byte transports (`sdk/mcmpy/meshcore_companion.py`), using the same
framing and command/response codes as MeshCore companion firmware and OpenHop's
`CompanionFrameServer`:

- inbound (app → radio): `0x3C` (`<`) + u16 LE length + payload
- outbound (radio → app): `0x3E` (`>`) + u16 LE length + payload
- max frame size 172, max payload 169

An optional native JSON-lines session (`sdk/mcmpy/companion.py`) remains for
debugging/tools and tests; the TCP app uses the MeshCore protocol by default.

**Still planned:** message crypto commands (direct/group text, channel data,
signed adverts), BLE transport, optional USB serial, TLS/auth, multi-session
resource limits/ACLs and full companion command coverage.

## MeshCore companion binary protocol

The example app is `apps/companion_tcp.py` (`companion.enabled` defaults to
false; `companion.admin` gates the CLI extension). It matches the frame
format and payload layouts documented in MeshCore's `companion_protocol.md`
and implemented by OpenHop.

### Supported commands

| CMD | Name | Behavior |
|---|---|---|
| 1 | APP_START | returns SELF_INFO (adv type, tx power, pubkey, lat/lon, radio params, name) |
| 4 | GET_CONTACTS | CONTACTS_START + CONTACT frames + END_OF_CONTACTS (optional `since` filter) |
| 5 / 6 | GET/SET_DEVICE_TIME | CURR_TIME / OK (session offset) |
| 8 | SET_ADVERT_NAME | updates node name, OK |
| 9 | ADD_UPDATE_CONTACT | adds/updates core contact, OK |
| 10 | SYNC_NEXT_MESSAGE | NO_MORE_MESSAGES until message queue exists |
| 11 | SET_RADIO_PARAMS | validates and updates kernel + radio driver, OK |
| 12 | SET_RADIO_TX_POWER | validates and updates radio power, OK |
| 14 | SET_ADVERT_LATLON | stores microdegree lat/lon, OK |
| 15 | REMOVE_CONTACT | removes by full pubkey, OK/NOT_FOUND |
| 20 | GET_BATT_AND_STORAGE | BATT_AND_STORAGE frame (runtime battery/storage attrs) |
| 22 | DEVICE_QUERY | DEVICE_INFO (fw code 11, max contacts/channels, model, version, path mode) |
| 28 / 29 | HAS_CONNECTION / LOGOUT | OK |
| 30 | GET_CONTACT_BY_KEY | CONTACT frame or NOT_FOUND |
| 31 / 32 | GET/SET_CHANNEL | CHANNEL_INFO frames with 32-byte name + 16-byte secret; empty name clears slot |
| 40 / 41 | GET/SET_CUSTOM_VAR | core KV entries under `custom.*` |
| 56 | GET_STATS | core/radio/packet stats frames |
| 65 | SEND_RAW_PACKET | `meshcore_py` extension: priority + raw frame → `send_raw` |
| 66 | RUN_CLI_COMMAND | `meshcore_py` extension: runs `runtime.run_command` (admin only), returns CLI_REPLY (truncated to 168 bytes) |

Unsupported commands (including encrypted messaging: SEND_TXT_MSG,
SEND_CHANNEL_TXT_MSG, SEND_CHANNEL_DATA, SEND_SELF_ADVERT, etc.) return
`RESP_CODE_ERR` with `ERR_CODE_UNSUPPORTED_CMD`.

### Pushes

- RX advert packets (`PAYLOAD_TYPE_ADVERT`) push `PUSH_CODE_ADVERT` (0x80) +
  32-byte pubkey.
- `PUSH_CODE_MSG_WAITING`, ACK, trace, telemetry and path pushes arrive with
  the message/crypto layer.

### Notes

- `GET_CHANNEL` returns channel secrets, matching MeshCore/OpenHop behavior.
  The TCP endpoint is off by default and has no authentication/TLS yet; treat
  it as trusted-LAN/development until TLS/auth lands.
- `CMD_RUN_CLI_COMMAND` is disabled unless `companion.admin` is true.

## Optional native JSON-lines protocol (debug/tools)

`sdk/mcmpy/companion.py` implements a simple request/response session used by
tests and custom tools. It is **not** the protocol spoken by the TCP app.
Request: `{"id": 1, "cmd": "hello"}`; response:
`{"id": 1, "ok": true, "result": ...}`; events:
`{"event": "packet", "kind": "rx"|"tx", "data": {...}}`.

Commands: `hello`, `ping`, `stats`, `config.schema/get/set`, `command`,
`contacts.list/add/remove`, `channels.list/add/remove`, `send`, `reply`,
`subscribe`, admin `snapshot`/`restore`, `apps.list` and admin `apps.*`.
## TCP transport

- Runs in the asyncio event loop of the `connected` image
  (`asyncio.start_server` on ESP32-S3 / RP2350-W / ESP32-C6).
- Listens on a configurable port, disabled by default; optional bind address
  and idle timeout are next. TLS/auth and per-IP limits are roadmap.
- Read loop feeds `MeshCoreCompanionSession`; writes are queued and drained so
  a slow client cannot stall the event loop or the C kernel.
- Works on MicroPython and CPython (unix port) for tests and Linux gateways.
- Security: default off; `companion.admin` gates `RUN_CLI_COMMAND`; never
  expose a raw REPL over TCP. `GET_CHANNEL` returns secrets as the MeshCore
  protocol requires, so treat the endpoint as trusted-LAN until TLS/auth lands.

## BLE transport (planned)

- ESP32 and nRF52840 targets use MicroPython's `ubluetooth` to expose the
  MeshCore companion service UUIDs (or Nordic UART Service as a fallback),
  reusing `MeshCoreCompanionSession` over a byte transport.
- Pairing/bonding or an app-level PIN; BLE stack RAM is significant on
  nRF52840, so treat BLE as a `connected`-image feature and test it there.

## Next steps

- Message crypto commands (direct/group text, channel data, signed adverts)
  and the message queue / ACK / push frames that depend on them.
- BLE byte transport via `ubluetooth`, optional USB serial.
- TLS/auth, per-session ACLs, connection limits and slow-client backpressure.
- C-side subscription masks so sessions only receive events they care about.
- Flash persistence for snapshots (LittleFS auto-save).

## Testing

- CPython: protocol unit tests, in-memory byte transport framing tests and
  real TCP loopback tests (`tests/test_meshcore_companion.py`).
- MicroPython unix port: `tests/mpy_meshcore_companion_smoke.py` exercises the
  same protocol over memory and TCP transports.
- Hardware: ESP32-S3 TCP companion against `meshcore-cli`/`meshcore_py` once
  the radio/board image exists.
