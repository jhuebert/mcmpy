# Companion services

A device can expose a **Companion** node that phones, desktop apps or a
dashboard connect to over TCP and/or BLE — similar to what OpenHop exposes over
TCP, on the same MCU (optionally alongside a repeater sharing the radio).

With the simple node API, `mesh.Companion("gateway", port=5000, ble=True)`
configures the endpoints and the SDK starts/stops the TCP and BLE servers
automatically when the node starts/stops — no boot handler, app, or manual
server setup is needed. `Companion("bot")` defaults to `port=None, ble=False`
(headless).
`net.configure(...)` can bring up WiFi STA, AP, or both at `mesh.run()` boot,
with selectable `ap`, `sta` (fallback AP while disconnected), or `sta_ap`
modes and background reconnect supervision.
Companion nodes never auto-advertise.

**Implemented now:** the **MeshCore companion binary protocol** over TCP and
in-memory byte transports (`sdk/mcmpy/meshcore_companion.py`), using the same
framing and command/response codes as MeshCore companion firmware and OpenHop's
`CompanionFrameServer`:

- inbound (app → radio): `0x3C` (`<`) + u16 LE length + payload
- outbound (radio → app): `0x3E` (`>`) + u16 LE length + payload
- max frame size 176, max payload 176

**Implemented now:** MeshCore companion binary protocol over TCP, in-memory
byte transports and BLE (`mcmpy.ble_companion`); message crypto, adverts,
channel data, message queue/pushes and signed self adverts; contact
export/import/share, trace pushes with per-hop SNRs, node discovery control
traffic, private-key export/import, signing, radio/config persistence,
optional TLS, per-session ACLs (read-only, secret masking, fine-grained write
flags), single-connection enforcement, idle timeout and bounded output queues.
**Still planned:** optional USB serial and hardware validation of BLE/TLS/
pairing on MCU ports.

## MeshCore companion binary protocol

There is no legacy app/Supervisor layer; use the `Companion` node API above.
The protocol matches the frame format and payload layouts documented in
MeshCore's `companion_protocol.md` and implemented by OpenHop. Outbound
payloads over 176 bytes are dropped rather than truncated, and advertised
names, contact names and custom-var replies are bounded by UTF-8 byte length
without splitting a codepoint.

### Supported commands

| CMD | Name | Behavior |
|---|---|---|
| 1 | APP_START | returns SELF_INFO (adv type, tx power, pubkey, lat/lon, multi-acks/loc-policy/telemetry/manual-add, radio params, name) |
| 2 | SEND_TXT_MSG | sends PLAIN/CLI_DATA/CLI_COMMAND contact text; returns SENT with flood flag, expected ACK and timeout |
| 3 | SEND_CHANNEL_TXT_MSG | sends group text (`"<name>: <text>"`), OK |
| 4 | GET_CONTACTS | CONTACTS_START + CONTACT frames + END_OF_CONTACTS (optional `since` filter) |
| 5 / 6 | GET/SET_DEVICE_TIME | CURR_TIME / OK (monotonic; backwards rejected) |
| 7 | SEND_SELF_ADVERT | signed self advert (flood if arg 1, else zero-hop), OK |
| 8 | SET_ADVERT_NAME | updates and persists the node name, refreshes the live BLE name and advertising, OK |
| 9 | ADD_UPDATE_CONTACT | adds/updates core contact including path/lat-lon/timestamps, OK |
| 10 | SYNC_NEXT_MESSAGE | returns next queued CONTACT_MSG_RECV[_V3], CHANNEL_MSG_RECV[_V3] or CHANNEL_DATA_RECV, else NO_MORE_MESSAGES |
| 11 | SET_RADIO_PARAMS | validates frequency/bandwidth/SF/CR, optional repeat flag + allowed repeat frequency, updates the global device `RadioConfig` for every node immediately and persists it, OK |
| 12 | SET_RADIO_TX_POWER | validates and updates global device `RadioConfig` TX power for every node immediately and persists it, OK |
| 13 | RESET_PATH | clears a contact's learned out_path, OK/NOT_FOUND |
| 14 | SET_ADVERT_LATLON | stores microdegree lat/lon, OK |
| 15 | REMOVE_CONTACT | removes by full pubkey, OK/NOT_FOUND |
| 16 | SHARE_CONTACT | zero-hop share of the stored advert blob, OK/NOT_FOUND/TABLE_FULL |
| 17 | EXPORT_CONTACT | raw advert frame (self when no pubkey), RESP_CODE_EXPORT_CONTACT |
| 18 | IMPORT_CONTACT | verifies/imports a raw advert frame, OK/ILLEGAL_ARG |
| 19 | REBOOT | persists and reboots (requires `reboot` argument) |
| 20 | GET_BATT_AND_STORAGE | BATT_AND_STORAGE frame (battery/storage) |
| 21 / 43 | SET/GET_TUNING_PARAMS | stores the node's rx delay tuning and updates the global TX duty/airtime setting (affects all nodes), returns current values |
| 22 | DEVICE_QUERY | DEVICE_INFO (fw code 14, max contacts/channels, active BLE PIN or 0 for a non-BLE companion, model/version, repeat, path hash mode; model is `mcmpy` plus the embedded board name when available; advertises 100 contacts and the MeshCore 40 channel slots); records app protocol version for V3 message frames |
| 23 / 24 | EXPORT/IMPORT_PRIVATE_KEY | 64-byte Ed25519 private key export/import with MeshCore key validation |
| 25 | SEND_RAW_DATA | sends raw custom payload with an encoded direct path, OK |
| 26 | SEND_LOGIN | anonymous login (room contacts use stored sync_since); pushes LOGIN_SUCCESS/LOGIN_FAIL |
| 27 | SEND_STATUS_REQ | encrypted status request to a contact; response pushes STATUS_RESPONSE |
| 28 / 29 | HAS_CONNECTION / LOGOUT | active room connection check/logout (32-byte pubkey) |
| 30 | GET_CONTACT_BY_KEY | CONTACT frame or NOT_FOUND |
| 31 / 32 | GET/SET_CHANNEL | CHANNEL_INFO frames with 32-byte name + 16-byte secret for channel indices 0..39 (no-arg GET_CHANNEL returns all 40 slots); empty name clears slot |
| 33 / 34 / 35 | SIGN_START / SIGN_DATA / SIGN_FINISH | incremental Ed25519 signing (up to 8192 bytes) |
| 36 | SEND_TRACE_PATH | sends a TRACE packet, returns SENT with tag/timeout |
| 37 | SET_DEVICE_PIN | stores the 32-bit BLE PIN (0 or 6 digits, reflected in DEVICE_INFO) on the BLE-enabled companion, OK; a running BLE service adopts the new PIN for the next pairing without a reboot; non-BLE companions reject the update |
| 38 | SET_OTHER_PARAMS | stores manual_add/telemetry modes/advert loc policy/multi-acks (reflected in SELF_INFO and persisted), OK |
| 39 | SEND_TELEMETRY_REQ | self telemetry (3 reserved bytes) or encrypted remote telemetry request; pushes TELEMETRY_RESPONSE |
| 40 / 41 | GET/SET_CUSTOM_VAR | core KV entries under `custom.*`, plus built-in `gps`/`gps_interval` phone-GPS variables (defaults 0); `wifi.*` variables are not exposed here because WiFi is device-wide configuration |
| 42 | GET_ADVERT_PATH | returns the RAM advert-path cache entry (receive timestamp + encoded path), NOT_FOUND if unseen |
| 50 | SEND_BINARY_REQ | encrypted REQ to a contact, returns SENT with tag/timeout; response arrives as PUSH_CODE_BINARY_RESPONSE |
| 51 | FACTORY_RESET | erases node config/ACL and reboots (requires `reset` argument) |
| 52 | SEND_PATH_DISCOVERY_REQ | flood telemetry request forcing flood; response pushes PATH_DISCOVERY_RESPONSE. Requires the target to permit BASE telemetry (`telemetry_modes` defaults to deny) |
| 54 | SET_FLOOD_SCOPE | stores/clears the 16-byte flood scope key or forces unscoped, OK |
| 55 | SEND_CONTROL_DATA | zero-hop CONTROL packet (first byte must have 0x80 set), OK |
| 56 | GET_STATS | core/radio/packet stats frames |
| 57 | SEND_ANON_REQ | anonymous encrypted request to any pubkey (unknown peers use zero-hop direct); response pushes BINARY_RESPONSE |
| 58 / 59 | SET/GET_AUTOADD_CONFIG | stores/returns auto-add bitmask + max hops (RESP_CODE_AUTOADD_CONFIG) |
| 60 | GET_ALLOWED_REPEAT_FREQ | returns allowed client-repeat frequency ranges |
| 61 | SET_PATH_HASH_MODE | stores path hash mode 0..2 (subtype must be 0), reflected in DEVICE_INFO |
| 62 | SEND_CHANNEL_DATA | encrypted GRP_DATA datagram (flood or direct path), OK |
| 63 / 64 | SET/GET_DEFAULT_FLOOD_SCOPE | stores name (31 bytes) + 16-byte key or returns it (empty frame when unset) |
| 65 | SEND_RAW_PACKET | priority + raw frame → `send_raw` |
| 66 | RUN_CLI_COMMAND | runs the node CLI command dispatcher (`node.run_command`, admin sessions) including compatible firmware-style commands (`get/set radio`, `tx`, `af`, `dutycycle`, `rxdelay`, `name`, `ver`, `board`, `clock`, `reboot`, `get/set wifi.*`, `mcmpy power`, `mcmpy manager boot`, ...), returns CLI_REPLY (truncated to 168 bytes). Mismatched firmware commands such as `powersaving`, `poweroff`, placeholder `stats-*`, `log` and `tempradio` are not exposed |

Unknown commands return `RESP_CODE_ERR` with `ERR_CODE_UNSUPPORTED_CMD`;
command argument/length validation follows MeshCore firmware error codes.
Built-in request responders answer owner-info (`0x07`), status (`0x01`,
RepeaterStats layout, or ServerStats for room-type companions) and telemetry
(`0x03`, CayenneLPP battery voltage plus registered node telemetry providers)
requests; apps can subscribe to `request` events and claim a request to answer
custom request types. Plain companions ignore anonymous discovery requests
(types 1..3), which are served by repeater nodes. Telemetry replies are gated
like firmware: per-category
`telemetry_modes` (deny, honour sender contact flags `0x02/0x04/0x08`, or allow
all) intersected with the request's inverse permission mask, and no reply is
sent without base permission. Self telemetry (`SEND_TELEMETRY_REQ` without a
recipient) grants all categories after session ACL checks and pushes built-in
battery voltage plus registered providers in `PUSH_CODE_TELEMETRY_RESPONSE`.
Providers are registered with the node telemetry service (`@node.telemetry`,
`@node.raw_telemetry`), which enforces explicit permissions, channel allocation
and LPP payload size limits. Repeater nodes also own telemetry `SUBSCRIBE` /
`UNSUBSCRIBE` requests and push `RESPONSE` packets with the subscriber's push
tag, timestamp and LPP payload; accepted subscriptions sample every 60 seconds
using validated `min_deltas` snapshots held in RAM.
Peer CLI texts (`CLI_DATA`/`CLI_COMMAND`) run commands on plain companion
nodes only when the sender contact has the remote-CLI flag (`0x10`).

### Pushes

- Valid signed named adverts push `PUSH_CODE_NEW_ADVERT` (0x8A) with the full
  contact frame for new contacts, or `PUSH_CODE_ADVERT` (0x80) + 32-byte pubkey
  for known contacts; stale/replayed adverts are ignored.
- Every received RF frame, including repeated copies filtered by dedup, pushes
  `PUSH_CODE_LOG_RX_DATA` (0x88) + snr/rssi + raw frame; direct RAW_CUSTOM
  frames push `PUSH_CODE_RAW_DATA` (0x84).
- New decrypted messages queue and push `PUSH_CODE_MSG_WAITING` (0x83).
- Matched message ACKs push `PUSH_CODE_SEND_CONFIRMED` (0x82) + ack + trip time.
- Learned contact paths push `PUSH_CODE_PATH_UPDATED` (0x81) + pubkey.
- Matched binary responses push `PUSH_CODE_BINARY_RESPONSE` (0x8C) + tag + data.
- Status/telemetry/path-discovery requests push `PUSH_CODE_STATUS_RESPONSE`
  (0x87), `PUSH_CODE_TELEMETRY_RESPONSE` (0x8B) and
  `PUSH_CODE_PATH_DISCOVERY_RESPONSE` (0x8D); login results push
  `PUSH_CODE_LOGIN_SUCCESS`/`LOGIN_FAIL` (0x85/0x86).
- Zero-hop direct CONTROL packets push `PUSH_CODE_CONTROL_DATA` (0x8E) +
  snr/rssi/path_len + payload. TRACE packets push `PUSH_CODE_TRACE_DATA` (0x89)
  with the per-hop hashes and SNRs and final SNR.

### Notes

- `GET_CHANNEL` returns channel secrets, matching MeshCore/OpenHop behavior.
  Companion endpoints expose the MeshCore 40-slot channel range (0..39, matching
  upstream `MAX_GROUP_CHANNELS=40`); the kernel can still hold up to 255 channels
  through the SDK. DEVICE_INFO encodes the 100-contact kernel ceiling as the
  half-count byte 50, which clients read as 100. A no-argument `GET_CHANNEL`
  returns all 40 slot frames at once. Companion endpoints are disabled by
  default (`port=None, ble=False`).
  Radio tuning, TX duty cycle, CAD and RX power saving live in the
  device-global persisted `RadioConfig` (`/config/radio/config.json`), shared
  by every node and edited centrally in manager mode. Companion radio/tuning
  commands affect all nodes on the device. `admin` defaults to true; pass
  `admin=False` or configure
  `tls_cert`/`tls_key` and the ACL/read-only/allow-secrets options for
  untrusted networks.
- Repeater forwarding enforces the upstream limits in the C kernel: a
  duty-cycle airtime budget (1-hour window, duty = 1/(1+airtime factor),
  held packets emit once budget refills) uses the global TX duty cycle, while
  flood hop limits (`flood.max`, `flood.max.unscoped`, `flood.max.advert`) and
  flood loop detection (`loop.detect` off/minimal/moderate/strict) remain
  node config. These are set via the repeater CLI (`set af`, `set dutycycle`,
  `set flood.max*`, `set loop.detect`) and `CMD_SET_TUNING_PARAMS`; global
  duty/CAD changes apply to every node.
- Direct-message ACKs follow MeshCore: matched ACKs push
  `PUSH_CODE_SEND_CONFIRMED`. ACKs use the contact's learned `out_path` and
  flood when it is unknown. With `node.multi_acks(True)` (SELF_INFO
  `multi_acks` / `CMD_SET_OTHER_PARAMS`), direct-path DM ACKs send a multipart
  ACK followed 300 ms later by the final ACK; multipart ACKs are accepted on
  receive. Estimated send timeouts are computed from packet airtime and hop
  count (`500 + 24 * airtime` for floods and the per-hop direct formula),
  rather than fixed millisecond constants.
- `CMD_RUN_CLI_COMMAND` is disabled unless `companion.admin` is true. It
  dispatches `node.run_command` with the session role; `examples/python_cli/main.py`
  registers an admin-only `py` eval/exec command (see docs/examples.md §17).
  `Companion(..., adv_type=ADV_TYPE_ROOM)` reports and advertises the room type.
  As an exception matching the binary private-key commands, direct-client
  `get prv.key`/`set prv.key` CLI is available to non-admin sessions when
  `allow_secrets` (and `allow_config` for set) permits; it is never available
  through remote LoRa peer CLI. `mcmpy power`,
  `mcmpy manager boot` and `get/set wifi.*` are admin-only and are not part of
  the custom-variables list. `mcmpy power` prints live tuning fields including
  `wifi_auto_stop` and `watchdog_active`; the stock `powersaving` command is intentionally not
  exposed because it does not match mcmpy's WiFi-only auto-stop setting.
  WiFi keys edit the persisted `NetworkConfig`: `set wifi.mode`,
  `set wifi.ssid`, `set wifi.pwd`, `set wifi.hostname`, `set wifi.ap.ssid`,
  `set wifi.ap.pwd`, runtime session `set wifi.enabled on|off`,
  `get wifi.status`/`wifi.ip`/`wifi.mode`, and `wifi.clear` clears saved
  station credentials. `get wifi.pwd` and `get wifi.ap.pwd` return `***`
  unless secret access is permitted.
- Contact advert blobs used by `SHARE_CONTACT` / `EXPORT_CONTACT` are persisted
  in the node config directory as `adverts.json` alongside `config.json` so
  they survive reboot; `GET_ADVERT_PATH` matches MeshCore's RAM-only
  advert-path cache.

## TCP transport

- Runs in the asyncio event loop of the ESP32 image
  (`asyncio.start_server` on ESP32-S3).
- Each `Companion` node has one optional TCP port (binds `0.0.0.0`;
  `port=None` disables TCP) and an optional BLE service (`ble=True`). A bot or
  sensor with `port=None, ble=False` is headless.
- Read loop feeds `MeshCoreCompanionSession`; writes are queued (bounded) and
  drained after every frame so a slow client cannot stall the event loop or
  the C kernel. Accepted sockets get `TCP_NODELAY` and `SO_KEEPALIVE` where
  the port supports them. Closing the server also closes the active client
  connection, and a failed write closes the transport so the session ends
  instead of hanging on the next read.
- Only **one companion connection exists at a time per companion node** across
  its transports: one TCP client *or* one BLE central, never both. The runtime
  owns the slot (`acquire_companion` / `release_companion` / `has_companion`);
  `MeshCoreCompanionSession.run()` claims it on connect and releases it on
  disconnect. The newest client wins (OpenHop-style eviction across
  transports): a new TCP connection or a connecting BLE central evicts the
  active session whatever transport holds the slot, so a reconnecting client
  can reclaim it from a stale session; the BLE service keeps advertising
  while another transport holds the slot so its central can connect and
  evict. A connection that still cannot claim the slot is closed immediately
  and counted as rejected.
- Multiple `Companion` nodes on one device may each expose their own port/BLE
  identity (at most one BLE-enabled companion per device) and share the radio.
- Session roles: companion sessions carry a role (`admin` for admin sessions,
  `client` otherwise); `@node.command(..., role=...)` checks it. `SessionACL`
  additionally controls read-only/secret masking/fine-grained writes.
- `start_meshcore_tcp_server(..., idle_timeout=None, acl=None, ssl=None, role=None, heartbeat_interval_s=15)`
  returns a `CompanionTcpServer` with `sessions`, `active_count()` and
  `rejected` counters; idle clients are disconnected after `idle_timeout`
  seconds of no bytes. TCP sessions also send an unsolicited
  `RESP_CODE_CURR_TIME` heartbeat frame after `heartbeat_interval_s`
  idle seconds (OpenHop; 0/None disables). `Companion(...)` defaults are
  `idle_timeout_s=28800` (8 h, OpenHop) and `heartbeat_s=15`; pass 0 to
  disable either.
- `SessionACL(admin, read_only, allow_secrets, allow_writes, ...)` controls
  per-session access: read-only denies all mutations/sends/CLI, secret masking
  returns zeroed 16-byte placeholders from `GET_CHANNEL`, and fine-grained
  flags gate contacts/channels/radio/send/config/CLI.
- TLS: `Companion(..., tls_cert="cert.pem", tls_key="key.pem")` creates the
  context automatically (or pass an `ssl.SSLContext` from
  `create_tls_context(cert, key)` to the lower-level server); works on CPython
  and ports whose `asyncio.start_server` supports `ssl`.
- Works on MicroPython and CPython (unix port) for tests and Linux gateways.
- Security: `companion.admin` is true by default; pass `admin=False` to gate
  `RUN_CLI_COMMAND`, or use TLS/read-only ACLs on untrusted networks. Never
  expose a raw REPL over TCP. Without TLS + `allow_secrets=false` the endpoint
  returns channel secrets as the MeshCore protocol requires, so treat it as
  trusted-LAN only until TLS is enabled.

## Local in-process client

`mesh.local_companions()` lists live `Companion` nodes that expose TCP, BLE or
both. Headless companions are excluded. Each entry carries the public key,
live name, port, BLE flag and derived `MeshCore-<name>` BLE name, and effective
role/ACL flags. Renaming a companion updates the listed name and BLE name
immediately.

`await mesh.open_local_companion(pubkey)` attaches to one of those companions
without opening a socket. It evicts the active session if necessary, creates
`SessionACL(admin=node.admin, read_only=node.read_only,
allow_secrets=node.allow_secrets)` and runs
`MeshCoreCompanionSession` over `MemoryByteTransport.pair()`. The returned
client sends payloads with `send(payload)`, reads payloads with
`await read_frame()` and releases the slot with `close()`. Frames are the same
one-byte command or response/push payloads used by the other transports, so
the stream framing stays inside the SDK.

The single-slot rule is shared across TCP, BLE and local attachments. A new
session takes the slot from the previous client. Local sessions do not apply
TCP TLS or BLE pairing, do not hold WiFi and use the endpoint's configured
idle timeout without the TCP CURR_TIME heartbeat. The Companion Client app uses
this interface and relays payloads unchanged to its browser client.

## BLE transport

`sdk/mcmpy/ble_companion.py` exposes the MeshCore companion / Nordic UART GATT
service over MicroPython `bluetooth`/`ubluetooth`:

- Service `6E400001-B5A3-F393-E0A9-E50E24DCCA9E`; RX write
  `6E400002-B5A3-F393-E0A9-E50E24DCCA9E`; TX notify
  `6E400003-B5A3-F393-E0A9-E50E24DCCA9E`.
- Like upstream MeshCore BLE interfaces, each client write is one raw
  payload frame and each notification carries one raw payload response,
  with no `0x3C`/`0x3E` stream header (that framing is only for TCP/serial
  stream transports; the BLE transport translates between the two). The
  preferred ATT MTU is 179 (176-byte payload plus 3-byte ATT header), one
  frame per notification, with 60 ms minimum notification spacing. A payload
  larger than the negotiated `MTU-3` is chunked across notifications as a
  fallback. The negotiated MTU is tracked from MTU exchange events, and the
  RX characteristic GATT buffer is sized to the maximum payload so writes
  received at a large MTU are not truncated. Oversize writes are dropped and
  the RX buffer is capped.
- `BleCompanionService` runs `MeshCoreCompanionSession` per connection and
  re-advertises after disconnects. BLE reads and the session writer wait on
  BLE IRQ/event wakeups rather than polling, so an idle connected link does
  not wake the CPU on a timer. Power tuning (`ble_adv_ms`, `ble_tx_dbm`,
  `ble_conn_ms`, `ble_lat`, `ble_sync_ms`, `ble_quiet_s` and `ble_sleep`)
  lives in `PowerConfig` and is edited in manager mode. Connected parameter
  updates are requested only after an encrypted, bonded link, using an
  iOS-safe interval window and 4..6 second supervision timeout; the fast sync
  profile returns to the idle profile after the quiet timeout.
- BLE advertising mirrors MeshCore firmware: the 31-byte advertising packet
  carries the 128-bit service UUID only; the complete GAP name is sent in the
  scan response. The GAP name is always `MeshCore-<node name>` derived live
  from the companion node name, and node renames through the SDK or
  SET_ADVERT_NAME update the name and refresh idle advertising. Pairing uses
  LE Secure Connections with MITM and bonding in display-only mode with a
  fixed passkey configured before the stack activates; the client is prompted
  for the configured BLE PIN (default 123456 when `ble_pin` is 0) instead of
  numeric comparison. Only the BLE-enabled companion exposes or updates its
  PIN; non-BLE companions report 0 and reject updates. Starting the transport
  installs the IRQ handler, activates the BLE radio automatically, and
  advertises. RX/TX characteristics require an encrypted, authenticated link.
  Bond secrets (including our IRK) persist to `ble_secrets.json` in the node
  config directory through `storage.atomic_write`, and are loaded before the
  radio activates so pairing survives reboot without re-entering the PIN;
  factory reset erases the file. Advertising does not claim the single
  companion connection slot; the service takes it only once a BLE client
  connects, so TCP stays usable while BLE is idle.
- Tested on CPython and the MicroPython unix port with fake `bluetooth`
  objects (service registration, scan response, chunking, re-advertising,
  disconnect, event-driven idle waits and CCCD filtering). Fixed-passkey
  display-only pairing is covered by host tests and still needs hardware
  validation; MTU 179, connected idle BLE profiles and repeater plus BLE
  companion power were validated on XIAO S3 WIO, and other boards still need
  hardware validation. BLE RAM is significant.

## Next steps

- Hardware validation of TLS on MCU ports (MicroPython `ssl`/mbedtls server
  support varies) and BLE fixed-passkey display-only pairing.
- Optional USB serial companion transport.
- Token-based auth if needed beyond TLS.

## Testing

- CPython: protocol unit tests, in-memory byte transport framing tests, BLE
  transport tests with fake `bluetooth` modules
  (`tests/test_ble_companion.py`) and real TCP loopback tests
  (`tests/test_meshcore_companion.py`).
- MicroPython unix port: `tests/mpy_meshcore_companion_smoke.py` and
  `tests/mpy_ble_smoke.py` exercise the same protocol over memory, TCP and
  fake-BLE transports.
- Hardware: ESP32-S3 TCP/BLE companion against
  `meshcore-cli`/`meshcore_py`/MeshCore app once radio bring-up is validated.
