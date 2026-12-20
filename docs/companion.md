# Companion services

A device can expose a **Companion** node that phones, desktop apps or a
dashboard connect to over TCP and/or BLE — similar to what OpenHop exposes over
TCP, on the same MCU (optionally alongside a repeater sharing the radio).

With the simple node API, `mesh.Companion(cfg, port=5000, ble=True)` configures
the endpoints and the SDK starts/stops the TCP and BLE servers automatically
when the node starts/stops — no boot handler, app, or manual server setup is
needed. `Companion(cfg)` defaults to `port=None, ble=False` (headless).
`net.configure(...)` can bring up WiFi STA, AP, or both at `mesh.run()` boot.
Companion nodes never auto-advertise.

**Implemented now:** the **MeshCore companion binary protocol** over TCP and
in-memory byte transports (`sdk/mcmpy/meshcore_companion.py`), using the same
framing and command/response codes as MeshCore companion firmware and OpenHop's
`CompanionFrameServer`:

- inbound (app → radio): `0x3C` (`<`) + u16 LE length + payload
- outbound (radio → app): `0x3E` (`>`) + u16 LE length + payload
- max frame size 172, max payload 169

**Implemented now:** MeshCore companion binary protocol over TCP, in-memory
byte transports and BLE (`mcmpy.ble_companion`); message crypto, adverts,
channel data, message queue/pushes and signed self adverts; optional TLS,
per-session ACLs (read-only, secret masking, fine-grained write flags),
single-connection enforcement, idle timeout and bounded output queues.
**Still planned:** optional USB serial, trace push framing with per-hop SNRs,
contact export/import/share, and hardware validation of BLE/TLS/pairing on
MCU ports.

## MeshCore companion binary protocol

There is no legacy app/Supervisor layer; use the `Companion` node API above.
The protocol matches the frame format and payload layouts documented in
MeshCore's `companion_protocol.md` and implemented by OpenHop.

### Supported commands

| CMD | Name | Behavior |
|---|---|---|
| 1 | APP_START | returns SELF_INFO (adv type, tx power, pubkey, lat/lon, radio params, name) |
| 2 | SEND_TXT_MSG | encrypts and sends contact text; returns SENT with flood flag, expected ACK and timeout |
| 3 | SEND_CHANNEL_TXT_MSG | encrypts and sends group text (`"<name>: <text>"`), OK |
| 4 | GET_CONTACTS | CONTACTS_START + CONTACT frames + END_OF_CONTACTS (optional `since` filter) |
| 5 / 6 | GET/SET_DEVICE_TIME | CURR_TIME / OK (session offset) |
| 7 | SEND_SELF_ADVERT | signed self advert (flood if arg 1, else zero-hop), OK |
| 8 | SET_ADVERT_NAME | updates node name, OK |
| 9 | ADD_UPDATE_CONTACT | adds/updates core contact including path/lat-lon/timestamps, OK |
| 10 | SYNC_NEXT_MESSAGE | returns next queued CONTACT_MSG_RECV[_V3], CHANNEL_MSG_RECV[_V3] or CHANNEL_DATA_RECV, else NO_MORE_MESSAGES |
| 11 | SET_RADIO_PARAMS | validates and updates kernel + radio driver, OK |
| 12 | SET_RADIO_TX_POWER | validates and updates radio power, OK |
| 13 | RESET_PATH | clears a contact's learned out_path, OK/NOT_FOUND |
| 14 | SET_ADVERT_LATLON | stores microdegree lat/lon, OK |
| 15 | REMOVE_CONTACT | removes by full pubkey, OK/NOT_FOUND |
| 20 | GET_BATT_AND_STORAGE | BATT_AND_STORAGE frame (runtime battery/storage attrs) |
| 22 | DEVICE_QUERY | DEVICE_INFO (fw code 11, max contacts/channels, model, version, path mode); records app protocol version for V3 message frames |
| 25 | SEND_RAW_DATA | sends raw custom payload with an encoded direct path, OK |
| 26 | SEND_LOGIN | encrypted anonymous login request; result pushes LOGIN_SUCCESS/LOGIN_FAIL |
| 27 | SEND_STATUS_REQ | encrypted status request to a contact; response pushes STATUS_RESPONSE |
| 36 | SEND_TRACE_PATH | sends a TRACE packet, returns SENT with tag/timeout |
| 37 | SET_DEVICE_PIN | stores 32-bit BLE PIN (reflected in DEVICE_INFO), OK |
| 38 | SET_OTHER_PARAMS | stores manual_add/telemetry modes/advert loc policy/multi-acks (reflected in SELF_INFO and persisted in the node config), OK |
| 39 | SEND_TELEMETRY_REQ | encrypted telemetry request; response pushes TELEMETRY_RESPONSE (CayenneLPP voltage) |
| 28 / 29 | HAS_CONNECTION / LOGOUT | OK |
| 30 | GET_CONTACT_BY_KEY | CONTACT frame or NOT_FOUND |
| 31 / 32 | GET/SET_CHANNEL | CHANNEL_INFO frames with 32-byte name + 16-byte secret; empty name clears slot |
| 40 / 41 | GET/SET_CUSTOM_VAR | core KV entries under `custom.*` |
| 42 / 43 | GET_ADVERT_PATH / GET_TUNING_PARAMS | returns advert path/timestamp or tuning params |
| 21 | SET_TUNING_PARAMS | stores rx/airtime tuning ms values, OK |
| 50 | SEND_BINARY_REQ | encrypted REQ to a contact, returns SENT with tag/timeout; response arrives as PUSH_CODE_BINARY_RESPONSE |
| 52 | SEND_PATH_DISCOVERY_REQ | flood telemetry request forcing flood; response pushes PATH_DISCOVERY_RESPONSE |
| 55 | SEND_CONTROL_DATA | flood CONTROL packet (first byte must have 0x80 set), OK |
| 56 | GET_STATS | core/radio/packet stats frames |
| 54 | SET_FLOOD_SCOPE | stores/clears the 16-byte flood scope key, OK |
| 57 | SEND_ANON_REQ | anonymous encrypted request to any pubkey (no contact needed); response pushes BINARY_RESPONSE |
| 58 / 59 | SET/GET_AUTOADD_CONFIG | stores/returns auto-add bitmask (RESP_CODE_AUTOADD_CONFIG) |
| 61 | SET_PATH_HASH_MODE | stores path hash mode 0..2 (subtype must be 0), reflected in DEVICE_INFO |
| 62 | SEND_CHANNEL_DATA | encrypted GRP_DATA datagram (flood or direct path), OK |
| 63 / 64 | SET/GET_DEFAULT_FLOOD_SCOPE | stores name (31 bytes) + 16-byte key or returns it (empty frame when unset) |
| 65 | SEND_RAW_PACKET | `meshcore_py` extension: priority + raw frame → `send_raw` |
| 66 | RUN_CLI_COMMAND | `meshcore_py` extension: runs `runtime.run_command` (admin only), returns CLI_REPLY (truncated to 168 bytes) |

Unsupported commands (e.g. flood-scope tuning, advert-path export) return
`RESP_CODE_ERR` with `ERR_CODE_UNSUPPORTED_CMD`. Built-in request responders
answer owner-info (`0x07`), status (`0x01`, MeshCore RepeaterStats layout) and
telemetry (`0x03`, minimal CayenneLPP voltage) requests; apps can subscribe to
`request` events to answer custom request types.

### Pushes

- RX advert packets push `PUSH_CODE_ADVERT` (0x80) + 32-byte pubkey; valid
  signed named adverts also push `PUSH_CODE_NEW_ADVERT` (0x8A) with the full
  contact frame and update the contact table.
- New decrypted messages queue and push `PUSH_CODE_MSG_WAITING` (0x83).
- Matched message ACKs push `PUSH_CODE_SEND_CONFIRMED` (0x82) + ack + reserved.
- Learned contact paths push `PUSH_CODE_PATH_UPDATED` (0x81) + pubkey.
- Matched binary responses push `PUSH_CODE_BINARY_RESPONSE` (0x8C) + tag + data.
- Status/telemetry/path-discovery requests push `PUSH_CODE_STATUS_RESPONSE`
  (0x87), `PUSH_CODE_TELEMETRY_RESPONSE` (0x8B) and
  `PUSH_CODE_PATH_DISCOVERY_RESPONSE` (0x8D); login results push
  `PUSH_CODE_LOGIN_SUCCESS`/`LOGIN_FAIL` (0x85/0x86).
- Incoming CONTROL packets push `PUSH_CODE_CONTROL_DATA` (0x8E) + snr/rssi/
  path_len + payload. TRACE packets emit a `trace` app event (push framing
  with per-hop SNRs still pending).

### Notes

- `GET_CHANNEL` returns channel secrets, matching MeshCore/OpenHop behavior.
  Companion endpoints are disabled by default (`port=None, ble=False`); set
  `admin=True` only on trusted networks or configure `tls_cert`/`tls_key` and
  the ACL/read-only/allow-secrets options for untrusted networks.
- Direct-message ACKs follow MeshCore: matched ACKs push
  `PUSH_CODE_SEND_CONFIRMED`. With `node.multi_acks(True)` (SELF_INFO
  `multi_acks` / `CMD_SET_OTHER_PARAMS`), direct-path DM ACKs send a multipart
  ACK followed 300 ms later by the final ACK; multipart ACKs are accepted on
  receive.
- `CMD_RUN_CLI_COMMAND` is disabled unless `companion.admin` is true. It
  dispatches `runtime.run_command` with the session role; `examples/python_cli.py`
  registers an admin-only `py` eval/exec command (see docs/examples.md §17).
  `Companion(..., adv_type=ADV_TYPE_ROOM)` reports and advertises the room type.

## TCP transport

- Runs in the asyncio event loop of the `connected` image
  (`asyncio.start_server` on ESP32-S3 / RP2350-W / ESP32-C6).
- Each `Companion` node has one optional TCP port (binds `0.0.0.0`;
  `port=None` disables TCP) and an optional BLE service (`ble=True`). A bot or
  sensor with `port=None, ble=False` is headless.
- Read loop feeds `MeshCoreCompanionSession`; writes are queued (bounded) and
  drained so a slow client cannot stall the event loop or the C kernel.
- Only **one companion connection exists at a time per companion node** across
  its transports: one TCP client *or* one BLE central, never both. The runtime
  owns the slot (`acquire_companion` / `release_companion` / `has_companion`);
  `MeshCoreCompanionSession.run()` claims it on connect and releases it on
  disconnect, and the BLE service stays dormant while another transport holds
  it. Additional connection attempts are closed immediately.
- Multiple `Companion` nodes on one device may each expose their own port/BLE
  identity (at most one BLE-enabled companion per device) and share the radio.
- Session roles: companion sessions carry a role (`admin` for admin sessions,
  `client` otherwise); `@node.command(..., role=...)` checks it. `SessionACL`
  additionally controls read-only/secret masking/fine-grained writes.
- `start_meshcore_tcp_server(..., idle_timeout=None, acl=None, ssl=None, role=None)`
  returns a `CompanionTcpServer` with `sessions`, `active_count()` and
  `rejected` counters; idle clients are disconnected after `idle_timeout`
  seconds of no bytes.
- `SessionACL(admin, read_only, allow_secrets, allow_writes, ...)` controls
  per-session access: read-only denies all mutations/sends/CLI, secret masking
  returns zeroed 16-byte placeholders from `GET_CHANNEL`, and fine-grained
  flags gate contacts/channels/radio/send/config/CLI.
- TLS: `Companion(..., tls_cert="cert.pem", tls_key="key.pem")` creates the
  context automatically (or pass an `ssl.SSLContext` from
  `create_tls_context(cert, key)` to the lower-level server); works on CPython
  and ports whose `asyncio.start_server` supports `ssl`.
- Works on MicroPython and CPython (unix port) for tests and Linux gateways.
- Security: default off; `companion.admin` gates `RUN_CLI_COMMAND`; never
  expose a raw REPL over TCP. Without TLS + `allow_secrets=false` the endpoint
  returns channel secrets as the MeshCore protocol requires, so treat it as
  trusted-LAN only until TLS is enabled.

## BLE transport

`sdk/mcmpy/ble_companion.py` exposes the MeshCore companion / Nordic UART GATT
service over MicroPython `bluetooth`/`ubluetooth`, or the nRF52840 port's
legacy `ubluepy` API (T1000-E):

- Service `6E400001-B5A3-F393-E0A9-E50E24DCCA9E`; RX write
  `6E400002-B5A3-F393-E0A9-E50E24DCCA9E`; TX notify
  `6E400003-B5A3-F393-E0A9-E50E24DCCA9E`.
- `BleByteTransport` reassembles client writes across arbitrary MTU chunks,
  splits notifications into `MTU-3` (default 20-byte) payloads, caps the RX
  buffer, and disconnects runaway clients.
- `BleCompanionService` runs `MeshCoreCompanionSession` per connection and
  re-advertises after disconnects.
- On nRF52840 the `_UbluepyBle` adapter maps `Peripheral`/`Service`/
  `Characteristic` onto the same transport, advertises the 128-bit service
  UUID (with an 8-byte name limit to fit the 31-byte advertising packet) and
  filters CCCD writes using the characteristic handles.
- Tested on CPython and the MicroPython unix port with fake `bluetooth` and
  fake `ubluepy` objects (service registration, chunking, re-advertising,
  disconnect, CCCD filtering). Real ESP32 / nRF52840 BLE bring-up and
  pairing/PIN are hardware-validation work; BLE RAM is significant, so treat
  it as a `connected`-image feature.

## Next steps

- Hardware validation of BLE pairing/PIN and TLS on MCU ports
  (MicroPython `ssl`/mbedtls server support varies).
- Optional USB serial companion transport, trace push with per-hop SNRs,
  contact export/import/share.
- Token-based auth if needed beyond TLS.

## Testing

- CPython: protocol unit tests, in-memory byte transport framing tests, BLE
  transport tests with fake `bluetooth` and `ubluepy` modules
  (`tests/test_ble_companion.py`) and real TCP loopback tests
  (`tests/test_meshcore_companion.py`).
- MicroPython unix port: `tests/mpy_meshcore_companion_smoke.py` and
  `tests/mpy_ble_smoke.py` exercise the same protocol over memory, TCP and
  fake-BLE transports.
- Hardware: ESP32-S3/T1000-E TCP/BLE companion against
  `meshcore-cli`/`meshcore_py`/MeshCore app once radio bring-up is validated.
