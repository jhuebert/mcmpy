# mcmpy API guide

Available on MicroPython (compiled `_mcmpy` module) and CPython (ctypes +
virtual mesh). See [docs/examples.md](examples.md) for complete focused apps.

```python
import mcmpy as mesh
from mcmpy import battery, clock, http, radio, util
```

## Simple node API (the fundamental path)

A device has one global radio and zero or more logical nodes. One `Repeater`
maximum; multiple `Companion`s allowed (including headless bots/sensors with
`port=None, ble=False`). RX frames fan out to all nodes; each node decrypts,
filters, handles and (for a repeater) forwards independently.

### Device services

- **`radio`**: global singleton, never created by user code:
  - `radio.config()` -> fixed-schema `RadioConfig` stored at
    `/config/radio/config.json` with fields `freq_khz` (default 869618),
    `bw_hz` (62500), `sf` (8), `cr` (5), `tx_power` (22), and `preamble`
    (0 = automatic by SF: 32 symbols for SF<=8, 16 for SF>8; 1..65535 pins
    an explicit length). Field changes validate, apply immediately to hardware
    and every node, and autosave. Construction and reads do not write flash.
    Radio settings are device-wide and owned only here; repeaters and
    companions do not keep separate radio fields or `sys.*` KV keys.
  - `radio.status()` -> dict with `board`, `initialized`, and effective values
    (`preamble` is resolved, `preamble_auto` is derived from
    `config().preamble == 0`)
  - `radio.board` -> board profile id string
  - `radio.init(profile=None, boards_dir="/boards", machine=None, radio=None)`
    advanced explicit hardware init; normal `mesh.run()` initializes from the
    single `/boards/*.json` profile, or the board profile embedded in the
    firmware image (`_mcmpy_board`) when no `/boards/` profile is present.
    Supported profiles include Heltec V3/V4/V4.2/V4.3/V4-R8 and Seeed XIAO
    S3 WIO; see [radio.md](radio.md).
  - `radio.set_rx_duty_cycle(rx_ms, sleep_ms)`, `radio.deinit()`.
  - Companion `SET_RADIO_PARAMS`/`SET_RADIO_TX_POWER` and repeater CLI
    `set radio`/`set freq`/`set tx` update the same `RadioConfig` immediately.
- **`clock`** — shared device clock:
  - `clock.now_ms()`, `clock.now_seconds()`, `clock.set_unix(epoch)`,
    `clock.adjust(seconds)`, `clock.uptime_seconds()`
  - `clock.iso()`, `clock.hms()`, `clock.dmy()` UTC formatters
  - `mesh.build_epoch()` / `mesh.BUILD_EPOCH` firmware build timestamp.
- **`battery`** — `battery.voltage_mv()` (None if unsupported);
  `set_voltage_mv()` / `set_voltage_provider(fn)` for integration/simulation;
  `battery.configure(pin, multiplier=2.0, offset_mv=0, vref_mv=3300,
  machine=None)` for an ADC divider; board profiles can declare
  `battery: {adc_pin, multiplier, offset_mv, vref_mv}` and `radio.init()`
  configures it automatically.
- **`net`**: optional WiFi/NTP helpers for ESP32 devices:
  - Modes: `ap` (AP only), `sta` (STA only with fallback AP while
    disconnected), or `sta_ap` (AP and STA together, default).
    `net.normalize_mode(value)` validates these names. In `sta` mode the setup
    AP stays available while the home network is unavailable and turns off
    after STA connects; if the link drops or the device moves, the fallback AP
    returns while the supervisor retries the saved network.
  - STA: `await net.start_sta(ssid, password=None, hostname=None,
    timeout_ms=15000)` (alias `connect_wifi(...)`), `net.stop_sta()`
  - AP: `net.start_ap(ssid, password=None, channel=None)` (open when password
    omitted), `net.stop_ap()`
  - Declarative: `net.configure(..., mode="sta")` applies the mode and starts
    the reconnect/fallback supervisor automatically with `mesh.run()` (no boot
    handler needed; empty/None SSIDs disable that interface). Each mode can
    also be driven manually with `start_ap` + `start_sta` (ESP32 STA+AP
    coexistence). `await net.apply_configured()` applies it immediately and
    starts supervision; `net.stop_wifi()` cancels supervision and stops both
    interfaces. `net.wifi_status()` returns `{'mode': 'off'|'sta'|'ap'|'sta+ap',
    'sta': ..., 'ap': ..., 'configured_mode': ..., 'fallback': bool}`.
    `net.scan_wifi()` returns nearby networks as `{ssid, bssid, channel, rssi,
    authmode}` dicts sorted by signal (best effort; restores STA activation
    state after scanning; raises RuntimeError where the port has no STA scan
    support).
  - Shared device config: `net.config()` returns the global fixed-schema
    `NetworkConfig` stored at `/config/network/config.json` (`mode`,
    `sta_ssid`, `sta_password`, `sta_hostname`, `ap_ssid`, `ap_password`);
    manager mode and apps share it. `net.saved_config()` returns the keyword
    dict for `net.configure(**net.saved_config())`. `await
    net.start_saved(hostname=None, timeout_ms=15000, sync_ntp=True)` starts the
    saved mode immediately, including STA-only fallback AP and background
    reconnect supervision. `await net.connect_saved(hostname=None,
    timeout_ms=15000, sync_ntp=True)` connects the saved STA settings only
    (using the saved hostname unless overridden) and returns the IP or `""`
    when no STA SSID is configured. `net.start_saved_ap(channel=None)` starts
    the saved setup AP, falling back to `net.DEFAULT_AP_SSID` /
    `net.DEFAULT_AP_PASSWORD`.
  - `await net.sync_time(host=..., port=123)` (SNTP -> shared clock);
    `net.hostname(name)`. Raises RuntimeError for WiFi on ports without
    `network`. NTP sync starts automatically in the background when STA
    connects (and re-syncs hourly with retry backoff while offline), so
    companion/repeater clocks track UTC; opt out with
    `net.configure(..., ntp=False)` or `start_sta(..., sync_ntp=False)`.
- **`mqtt`** — optional async MQTT 3.1.1 client (`mqtt.Client(url,
  client_id=..., username=..., password=..., keepalive=60, ssl=None)`):
  `await connect()`, `await subscribe(topic)`, `await next_message(timeout_ms)`
  -> `Message(topic, payload)`, `publish(topic, payload, retain=False)` (QoS 0
  queue; `await client.publish_async(...)` or `await client.drain()`),
  `await disconnect()`. Avoids blocking the radio/companion loop.
- **`http`**: small HTTP server and request helpers for app web UIs and APIs:
  - `await http.start_server(dispatch, host="0.0.0.0", port=80,
    max_body=131072, stream=None, auth_realm=None, on_close=None, ssl=None)`
    and `await http.handle_client(dispatch, reader, writer, ...)` accept
    `dispatch(method, path, body, headers)` returning
    `(status, content_type, body)`. They parse requests, handle `HEAD` and
    body limits, write responses with chunked drains and close connections.
    Optional `stream(method, path, headers, writer)` can return True after
    writing a long-lived response (SSE); `on_close()` runs after the socket
    closes. `await http.write_response(writer, status, ctype, payload=b"",
    head=False, auth_realm=None)` writes a response directly.
  - Request/response helpers: `http.split_path(path)` ->
    `(path_only, query_dict)`, `http.parse_json_body(body)` -> dict,
    `http.json_response(status, doc)` -> response tuple.
  - Strict JSON validation: `http.want_str(data, key, default=None,
    max_len=None, allow_empty=True, required=False)`, `http.want_int(...,
    default=None, min=None, max=None, required=False)`, `http.want_float(...)`
    and `http.want_bool(...)`. Native JSON types are required; numeric strings
    and booleans-as-ints are rejected with `ValueError`.
  - Auth: `http.check_auth(headers, password, header="x-mcmpy-password")`
    accepts HTTP Basic credentials or the named password header. Empty
    passwords return False; callers decide whether auth is optional.
  - Static files: `http.StaticFiles(root, files, cache=False)` takes a
    whitelist mapping request paths to a filename or `(filename, content_type)`
    pair; `.response(method, path, headers=None)` returns a four-item response
    tuple for matching `GET`/`HEAD` requests or `None`. It prefers a sibling
    `<filename>.gz` file with `Content-Encoding: gzip`, streams file-backed
    bodies with `http.FileBody`, and includes a content ETag and
    `Cache-Control: public, no-cache`; matching `If-None-Match` requests
    return `304 Not Modified`. `http.content_type(filename)` maps common
    extensions. Dispatch responses may add a fourth headers dictionary;
    `http.write_response(..., headers=None)` emits it and omits body headers
    for `204`/`304` responses.
  - SSE: `http.sse_event(event)` formats one event; `await http.stream_events(
    writer, events_after, since=0, limit=64, interval_ms=500, ping_polls=30)`
    writes the SSE response and polls `events_after(since, limit)` with
    keepalive comments until the stream closes.
- **`util`** — generic non-MeshCore helpers:
  - `util.RateLimiter(seconds, max_keys=None)` -> `.allow(key=None)`, `.reset()`
  - `util.Hysteresis(low, high, samples=3)` -> `.update(value) -> changed`,
    `.active`, `.reset()`
  - `util.Queue(limit=8)` -> `.push/.append` (drops oldest), `.pop()`,
    `.peek()`, `.empty()`, `len()`
  - `util.median(values)` (upper-middle for even counts), `util.average(values)`
    (always returns a float; None for empty), `util.jitter_ms(lo, hi)`.
    Python/MicroPython built-ins `min(values)` and `max(values)` cover the
    extrema.

### Config

`Config` is a generic, schema-backed persistent JSON document. There is no
generic key/value `get`/`set`: fields are defined once and accessed through
typed handles.

```python
cfg = mesh.Config(
    "filter",
    min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold"),
    interval=mesh.Int(60, min=1, max=3600),
    label=mesh.Str("home", max_len=16),
    enabled=mesh.Bool(True),
    token=mesh.Bytes(b"...", max_len=32, secret=True),
)

cfg.min_snr.schema()    # {name, type/kind, default, min, max, ..., help, secret}
cfg.schema()            # dict of all field schemas
cfg.autosave()          # True by default; .autosave(False) for manual save
cfg.save()              # immediate persistence (explicit/manual mode)
```

Every field starts at its declared default when no persisted value is loaded;
construction writes nothing.

Each config directory holds its main document as `config.json`. Config files
are plain flat JSON key/value objects mapping field names to values, with no
wrapper or metadata header:

```json
{"min_snr": -5.0, "interval": 60, "label": "home", "enabled": true, "token": "2e2e2e"}
```

- Field types: `mesh.Str`, `mesh.Int`, `mesh.Float`, `mesh.Bool`,
  `mesh.Bytes` with min/max/length/secret constraints. Programmatic `.set()`
  requires native typed values; CLI/companion parsing uses the schema.
  `Bytes` values are stored as hex strings.
- Schema evolution: unknown/deleted persisted keys are ignored on load and
  missing fields take their defaults. The next save writes the current schema,
  so deleted keys disappear and newly added fields (including defaults) are
  saved. Fixed node configs still carry a `version` field like any other key.
- Autosave defaults on: field changes write atomically; explicit `.save()` is
  only needed for immediate durability or standalone configs without a loop.
- `cfg.config_name`, `cfg.path` (always `<root>/<name>/`, default
  `/config/<name>/` outside an app; when started by the app launcher the root
  is `/config/apps/<app-id>/`, so standalones land in
  `/config/apps/<app-id>/<name>/`); duplicate config field names/methods
  rejected. Device-global configs (`RadioConfig`, `net.config()`, manager
  settings) stay directly under `/config/`. `mesh.app_config_dir(name=None)`
  returns the active app's scoped config root with trailing `/` (or the
  matching config directory when `name` is given); outside an app it returns
  the global config root with trailing `/`.
- `cfg` standalone does not require any node. A node's CLI/companion `get`/
  `set` config commands only see configs explicitly registered on the low-level
  runtime (for example `rpt.runtime.register_config(SETTINGS)`); device-level
  `Config` objects are not implicitly attached to any node.

**Fixed configs**:
- `Repeater` and `Companion` create a fixed-schema config internally from the
  config name passed to the constructor and expose it through `node.config()`.
  The closed schema covers `version`, `name`, `private_key`, `public_key`,
  `latitude`, `longitude`, `multi_acks`, companion/repeater settings such as
  `repeat`, `path_hash_mode`, `autoadd_config`, `autoadd_max_hops`,
  `manual_add_contacts`, `telemetry_modes`, `advert_loc_policy`, `ble_pin`,
  tuning/flood settings, `guest_password`, `read_only_password`,
  `allow_read_only`, `owner_info`, `default_scope_*`, and `state`. Fresh
  configs take schema defaults directly (for example Repeater `repeat=True`,
  `advert_loc_policy=2`, `direct_tx_delay_factor=0.3`; a fresh node's display
  name defaults to the config name). Core node implementations own writes to
  those fields; user code uses node methods. User-specific settings always use
  separate generic `Config` objects. Passing a config object to a node
  constructor raises `TypeError`; pass the config name string instead.
- `RadioConfig` is the device-global fixed schema returned by `radio.config()`
  and stored at `/config/radio/config.json`; see the radio service above.
  Radio tuning is not stored in node configs.

### Nodes

All nodes extend abstract **`BaseNode`** (not instantiated directly):

```python
rpt = mesh.Repeater("rpt_config")       # one Repeater per device

c1 = mesh.Companion("c_config", port=5000, ble=False,
                    admin=True, read_only=False, allow_secrets=True,
                    idle_timeout_s=28800, heartbeat_s=15, tls_cert="", tls_key="",
                    role=None, adv_type=None)  # TCP binds 0.0.0.0 only; no host arg
bot = mesh.Companion("bot_config")      # headless defaults
cfg = bot.config()                      # fixed-schema config object
```

- `Repeater("name")` and `Companion("name")` take the config name string;
  configs live under `/config/<name>/` for legacy `/main.py` boots, or
  `/config/apps/<app-id>/<name>/` when launched as an app. Construction does
  not write flash by itself.
- `Companion` defaults to **`admin=True, port=None, ble=False`**, so
  `Companion("bot")` is an admin-capable headless bot/sensor with no network
  endpoint. Pass `admin=False` for client-only sessions. Set `port=5000` for TCP
  and/or `ble=True` for BLE; both servers start/stop automatically with the
  node (no `@mesh.boot` handler or manual server calls) and share the same
  session ACL/role options. At most one TCP port per companion; at most one
  BLE-enabled companion per device; one companion connection slot exists per
  companion across transports. `adv_type` defaults to Chat
  (`ADV_TYPE_CHAT`); pass `adv_type=mesh.ADV_TYPE_ROOM` for a room-server
  companion (SELF_INFO and the built-in `advert` CLI command use it).
  Companions never auto-advertise.
- Construction loads persisted node state from the config (`state` snapshot,
  position, identity, regions, contacts, channels); missing fields take their
  defaults. Autosave persists mutations; `node.start()` flushes
  dirty/generated state.

Common methods on `BaseNode`:

- `config()` returns the node's fixed-schema config object.
- Identity: `name()` getter / `name("hilltop")` setter; `private_key(key)`
  setter only (32-byte seed or 64-byte MeshCore Ed25519 private key);
  `pubkey` read-only bytes property; `position()` getter returning
  `(lat, lon)` degrees / `position(lat, lon)` setter;
  `set_position_microdegrees(lat, lon)`; `admin_password(pw)` setter only
  (stores a salted verifier; `None` clears); `guest_password(pw)`,
  `read_only_password(pw)`, `owner_info(text)`, `allow_read_only(bool)`
  getters/setters for repeater/server access control.
- Regions: `add_region(name, psk=None)` (canonicalises `#`; derived key
  `sha256(name)[:16]`, sets default flood scope, registers region channel and
  region metadata for `pkt.region`), `remove_region(name)`, `regions` list of
  `(name, key)`.
- Channels: `add_channel("#test")` derives key from hashtag name;
  `add_channel("home", psk=bytes)` private channel; optional `hash=`;
  `remove_channel(name)`, `channel(name)` returns `Channel(name, hash)` handle
  or None, `channels()` list. PSKs stay in C kernel (not exposed on handles);
  channel name or handle is the shorthand used in decorators/filters. The
  1-byte hash is the raw `pkt.channel_hash`; decryption tries matching keys.
- Contacts: `add_contact(name, pubkey, type=1, flags=0, **meta)` where
  `pubkey` is 32 bytes (the old `(pubkey, name)` order is gone);
  `remove_contact(ref)` accepts Contact/name/pubkey prefix; `contact(ref)`,
  `contact_find(prefix)`, `contacts()`. `Contact` handles carry
  `out_path`/`out_path_len` (encoded hash width and hop count) for the
  learned direct route.
- Neighbours and repeater ACL: `neighbors()` returns zero-hop repeater
  neighbours heard by the node as `{pubkey, name, snr, heard_timestamp,
  advert_timestamp}` dicts; `remove_neighbor(ref)` forgets one by
  Contact/name/hex prefix. On a `Repeater`, `acl_clients()` returns
  persisted ACL clients as `{pubkey, permissions, shared_login,
  last_activity, last_timestamp, out_path_len}` dicts,
  `remove_acl_client(ref)` removes and persists one, and
  `discover_neighbors()` sends a node-discovery request.
- Companion inbox: `pending_messages()`, `next_message()` (consumes),
  `clear_inbox()`, and `inbox_limit()` get/set the companion inbox cap
  (`None` = heap-limited, the default). Observing a node through
  `on("message")` never drains the inbox; a finite cap is recommended for
  long-running observer apps (oldest channel message drops first).
- Messaging: `send_channel_message`, `send_message(..., txt_type=...,
  signed_prefix=None)`, `send_dm(contact, text, **kwargs)` (alias for a
  contact DM to a specific Contact/name/pubkey), `send_channel_data`,
  `send_advert`, `send_request`, `await request`, `send_response`,
  `send_trace(path, hash_size=1)` (direct TRACE through concatenated hop
  hash tokens; the return path arrives as a `trace` event),
  `send_path_discovery(peer)` / `await path_discovery(peer)` (flood probe;
  the awaited form returns peer, tag, data, return `in_path` with its
  encoded length, and the contact's learned forward `out_path`),
  `send_login(peer, password, sync_since=None)` (defaults to the contact's
  stored room sync timestamp), `reply`, `send_raw`, `send`.
  `send_message`/`send_dm` return a `SendResult` with the expected `ack` and
  track DM ACKs; matched ACKs emit `ack` events and companion
  `PUSH_CODE_SEND_CONFIRMED`. `signed_prefix` overrides the 4-byte author
  prefix on `TXT_TYPE_SIGNED_PLAIN` (room-server post pushes). `send_login`
  sends MeshCore's room (`timestamp, sync_since, password`) or
  repeater/sensor (`timestamp, password`) ANON_REQ and matches the reply by
  peer key. Exported wire constants: `ADV_TYPE_CHAT/REPEATER/ROOM/SENSOR`,
  `TXT_TYPE_PLAIN/CLI_DATA/SIGNED_PLAIN/CLI_COMMAND`,
  `REQ_TYPE_GET_STATUS/KEEP_ALIVE/GET_TELEMETRY_DATA/GET_OWNER_INFO`,
  `RESP_SERVER_LOGIN_OK`.
- Companion/repeater settings: `node.multi_acks(bool)`,
  `node.repeat(bool)`, `node.path_hash_mode(0..2)`, and
  `node.advert_loc_policy(0..2)` get/set persisted core fields. `repeat`
  toggles companion forwarding; `path_hash_mode` selects the flood path hash
  size (1/2/3 bytes); `advert_loc_policy` controls whether adverts include
  position. With `multi_acks` enabled, a direct-routed DM ACK sends a MeshCore
  multipart ACK (`PAYLOAD_TYPE_MULTIPART` with `(1<<4)|PAYLOAD_TYPE_ACK` and
  the ACK bytes) first and the normal final ACK 300 ms later; flood DMs keep a
  single path-return ACK.
- Diagnostics: `stats()` (per-node C kernel counters), `reset_stats()`,
  `errors()`, `now_ms()`, `now_seconds()`, `uptime_seconds()`, `sign(data)` ->
  Ed25519 signature, `telemetry_lpp` property (CayenneLPP bytes appended to
  built-in telemetry responses).
- Lifecycle: `start(now_ms=None)` starts the node runtime (normally
  `mesh.run()` starts all nodes); `stop()` syncs config and stops runtime.
  `node.runtime` is the low-level `Runtime` escape hatch; `node.save()` forces
  config snapshot/save.

### Device-level lifecycle, timers and mesh events

These are device-wide, not tied to a repeater:

```python
@mesh.boot
@mesh.shutdown
@mesh.every(seconds=30)
@mesh.after(seconds=2.5)
@mesh.on("rx")          # every parsed RX frame (pre-node-gates/dedup)
@mesh.on("tx")          # every transmitted frame (Packet.origin = source node)
@mesh.on("advert")      # verified & unverified adverts (Advert object)
```

`@mesh.on("rx"|"tx"|"advert")` handlers see the shared immutable device
`Packet`/`Advert`; `@mesh.on("rx")` is also the pre-filter/pre-dedup capture
point for observer-style apps. Sync or async handlers are supported; exceptions
are recorded in `device.errors()` without stopping the device.

`mesh.run()` / `mesh.run_with_repl()` / `mesh.start()` / `mesh.stop()` /
`mesh.step()` operate the device when nodes exist; `mesh.run_for(ms)` is used
by tests/simulators. `mesh.reset()` resets the device manager (tests).

### Node-level behaviour

- **`@node.on(event, fn=None, types=None, channel=None, kind=None, contact=None, verified=None)`**
  Node-local events: `message`, `advert`, `request`, `response`, `ack`, `path`,
  `control`, `trace`, `boot`, `shutdown`.
  `channel` accepts name/`Channel` handle; `kind` filters `Message.kind`
  (`"channel"`, `"channel_data"`, `"contact"`); `contact` filters direct
  contact messages; `verified` filters advert validity.
  `request` events are dicts with `peer`, `contact`, `tag`, `data`, `snr`,
  `rssi`, `raw`, `is_flood`, and `anon` for ANON_REQ. Built-in owner-info/
  status/telemetry replies are sent automatically unless a `request` handler
  returns `True` (the handler then owns the response, e.g. room-server login).
- **`@node.gate(event="forward", fn=None, types=None, channel=None)`**
  - `"forward"` decides relaying only. The handler receives a node-local
    read-only `Packet` view with decrypted `channel`, `sender`, `text` when
    this node has the keys and the traffic is decryptable group traffic
    (`pkt.channel_hash`, `hops`, `path_text()` helpers etc always available).
    Return `mesh.PASS` (continue), `mesh.DROP` (skip relay; local handlers
    still run), or `mesh.FORWARD` (relay and skip remaining forward gates).
  - `"rx"` drops both forwarding and local processing (classic gate).
  - Gates stay active until the app removes them or the node stops; slow
    handlers are the app author's responsibility. Exceptions are logged.
    Local forwarding rules are plain Python, no filter framework object.
- **`@node.dm`** / **`@node.dm(contact=...)`** — decorator for direct messages
  (shortcut for `on("message", kind="contact", ...)`). `contact` filters by
  `Contact` handle, contact name, or pubkey prefix. DMs only decrypt when the
  sender is in this node's contact table (contacts are auto-added from signed
  named adverts, or add them with `node.add_contact`). The handler receives a
  normal `Message`; `msg.reply(...)` sends a DM back, and `msg.pubkey` /
  `msg.contact_name` identify the sender. Programmatic sends use
  `node.send_dm(contact_or_name_or_pubkey, text)`.
- **`@node.command(name, fn=None, role=None, roles=None, admin=False)`**
  Registers a command invoked through the companion CLI extension or
  `node.run_command(line)`; handler receives argument string and returns
  string/bytes/None. Roles are named strings (`role="admin"`,
  `roles=("admin","operator")`); local `node.run_command` defaults to `owner`
  (allows all), companion sessions carry a role (`admin` for admin sessions,
  `client` otherwise). `admin=True` is accepted as legacy alias for
  `role="admin"`.
- `node.remove_handler(fn)`, `node.remove_command(name)` unregister.
- No general node-level timer decorators: use device `@mesh.every` /
  `@mesh.after` and close over the node(s) you need. The Repeater core owns
  its advert schedule internally:
  - `rpt.advert_interval(seconds=_UNSET)` gets/sets the zero-hop/local advert
    interval (default 0 s, off; 0 disables).
  - `rpt.flood_advert_interval(seconds=_UNSET)` gets/sets the flood advert
    interval (default 47 hours; 0 disables).
  - No advert is sent on boot; intervals persist in the repeater state.
  - Manual `node.send_advert()` calls and custom app timers registered with
    `@mesh.every` / `@mesh.after` are still allowed, including when core
    intervals are set to 0.
  - Companions never auto-advertise (neither boot nor periodic); clients can
    request an advert explicitly or app code can call `node.send_advert()`.

### Packet, Message and Advert helpers

- **`Packet`** is **immutable read-only** (attribute assignment raises). Fields:
  `raw`, `route`, `payload_type`, `payload_version`, `transport`, `path`,
  `path_hash_size`, `path_hash_count`, `payload`, `snr`, `snr_q4`, `rssi`,
  `timestamp_ms`, `flags`, `detail`, `origin` (TX). Node-local view adds
  `channel`, `sender`, `text`, `region`.
- Packet helpers: `payload_len`, `hops`, `is_flood`, `is_direct`, `is_group`,
  `route_char` (`"D"`/`"F"`), `payload_type_name`, `channel_hash`,
  `src_hash` (req/response/txt/path source hash byte), `packet_hash`, `score`,
  `forwarded`, `dropped`, `path_tokens()`, `path_text(max_chars=None, upper=True, sep=" ")`.
  `mesh.format_path(raw, hash_size=1, max_chars=None, upper=True, sep=" ")`
  formats raw grouped path bytes with the same options.
  Fork filter inputs map to: `type` -> `payload_type`/`payload_type_name`;
  `route` -> `route`/`is_flood`/`is_direct`; `hops` -> `hops`; `len` ->
  `payload_len`; `snr`/`rssi`; `src` -> `src_hash`; `path`/`hsize` ->
  `path`/`path_hash_size`/`path_tokens`; `chan` -> node view `channel`;
  `chanhash` -> `channel_hash`; `region` -> node view `region`; `sender`/`text`
  -> node view `sender`/`text`. `prob`, `throttle`, `action` are user logic
  (`random`, `util.RateLimiter`, return `PASS`/`DROP`/`FORWARD`).
- **`Advert`** is a dict subclass supporting attribute access (`adv.verified`,
  `adv.pubkey`, `adv.timestamp`, `adv.name`, `adv.lat`, `adv.lon`, `adv.snr`,
  `adv.rssi`, ...).
- **`Message`** fields: `kind`, `text` (body only; the `"sender: "` wire prefix
  is split off), `sender`, `raw_text` (original decoded text), `channel`/
  `channel_name`, `contact`/`pubkey`/`contact_name`, `data`/`data_type` for
  channel data (for signed contact text, `data` is the 4-byte author prefix),
  `timestamp`, `snr`, `rssi`, `hops`, `path`,
  `path_hash_size`, `path_text(...)`, `is_flood`, `txt_type`, `raw`.
  `msg.reply(text, sender_name=None, delay_ms=0, timestamp=None)` replies on
  the same channel/contact (channel replies preserve flood semantics and sender
  name).

### Filtering toolkit

`mcmpy.filtering` provides reusable, RAM-bounded rule evaluation and state
helpers. It is independent of WebUI or any particular node. Regex matching uses
MicroPython `re`, so patterns have the platform's actual Unicode and syntax
semantics. Rules are plain Python objects using enumerated constant groups
(`Operator`, `ActionKind`, `Field`, `Mode`, `Verdict`, `PartKind`).

- **Facts and conditions**: `Facts.from_packet(pkt)` exposes wire fields plus
  decrypted `channel`, `sender` and `text` when the packet view carries them.
  Missing or undecrypted fields are unknown, not absent. `ValueMatch(field,
  operator, value, capture=None)` supports `IS`, `IN`, `INTERVAL`, `REGEX` and
  `CONTAINS`. Compose conditions with `All`, `Any` and `Not` (three-valued:
  `not unknown` stays unknown). A regex match with a `capture` label keeps the
  `re` match object for that rule's result.
- **Rules and actions**: `Rule(id, when, then, enabled=True)` pairs a condition
  with `Action(kind, reason="", reply=None)`. Kinds are `DROP`, `FORWARD`,
  `ALLOW` (pass and mark an adaptive-filter exemption) and `REPLY`.
  `ReplyTemplate` contains `TemplatePart` items: literal text, a message
  `Field`, a regex capture label plus group number, or a `NodeField` state
  lookup. `render(facts, captures, state_values)` returns `None` when a required
  value is unavailable and bounds the result by `MAX_REPLY_LEN`.
- **Policies and plans**: `FilterPolicy(enabled=True, default=..., mode=...,
  rules=[...])` is an ordered first-match document. `Mode.SHADOW` returns the
  intended verdict with `Decision.enforce == False`. `FilterPlan(sources)`
  composes multiple policies in order, for example mandatory built-ins before
  user rules and fallback built-ins after them. `plan.evaluate(facts)` returns
  a `Decision` with rule, source, verdict, captures, replies, exemption and
  rule errors. Evaluation has no side effects on radio or adaptive state.
  Per-rule counters and timings are in `plan.stats`.
- **Policy files**: `FilterFile(path, kind, FilterPolicy).load()/save(policy)`
  stores one JSON document with a small `kind`/`format`/`document` envelope.
  Structure is native nested JSON, validated by the model classes. Saves use
  `storage.atomic_write`; loads fall back to `.bak`, never write defaults, and
  raise for an existing invalid file. Counters, captures, Bloom sets, tables
  and scorer state never persist.
- **Matching state**: `BoundedTable` (TTL and custom eviction), `BloomFilter`,
  `RotatingBloom`, `RateGate` (token bucket with `probe`/`commit`/`allow`),
  `Correlator` (pending request/reply items with expiry), `Scorer` (weighted
  capped signals with warm-up) and stable `fingerprint` /
  `text_fingerprint` / `sender_text_fingerprint` / `token_fingerprint` helpers.

```python
from mcmpy import filtering as flt

store = flt.FilterFile(
    mesh.app_config_dir("filters") + "rules.json",
    "filters.rules",
    flt.FilterPolicy,
)
policy = store.load()
plan = flt.FilterPlan([("user", policy)])


@rpt.gate("forward")
def relay_filter(pkt):
    decision = plan.evaluate(flt.Facts.from_packet(pkt))
    return mesh.DROP if decision.is_drop() else mesh.PASS
```

### Apps and manager mode

Firmware images run apps from `/apps/<id>/` (one active app at a time,
selected by `/apps/active`) through a frozen boot hook; legacy `/main.py`
still boots normally when no app is active. An app directory has `app.json`
and its entry file. Manifest fields are `id`, `name`, `version`, `description`
(optional), `api_version`, `entry` and `files`. Unknown fields are rejected. `entry` is a
required extensionless path such as `main`; mcmpy resolves it to `main.py` or
`main.mpy`, preferring source when both exist. `files` is a required non-empty
list of `{"path": "..."}` objects with an optional boolean `compress` flag
(default false). Paths are relative regular files, unique, and must include
`<entry>.py`; generated files such as `.mpy`, `.pyc`, `.pyo` and temporary
files are rejected, as is `compress: true` on Python files or an existing
`.gz` path. `app.json` itself is always included implicitly. `api_version` is
the minimum SDK API level the app requires; manager validation rejects
manifests newer than the platform `mesh.API_VERSION` but accepts older
values, so a version 1 app is allowed on a platform at API version 2. That is
a one-sided gate, not a compatibility guarantee: during active development
mcmpy's own backwards compatibility is not a contract. Configs created while an
app runs are scoped under `/config/apps/<id>/`; radio, network and manager
configs remain device-global. `mesh.reboot_to_manager()` sets the boot flag and
resets into manager mode, which handles files, app install/activate/rollback/
uninstall and shared WiFi settings over device-served HTTP. Manager mode
requires a setup password stored in `/config/manager/config.json`.
Shared WiFi mode and credentials are provisioned in manager mode; apps read
them through `net.config()`/`net.saved_config()` and starter apps do not
duplicate WiFi setup UI.
`tools/package_app.py` builds installable zips from the manifest `files` list
only, with no directory scan or implicit exclusions. It compiles listed `.py`
files to `.mpy` by default and leaves the manifest unchanged; pass `--no-mpy`
to package source files instead. A `compress: true` file is gzipped into
`<path>.gz` and the original is omitted; `http.StaticFiles` resolves the
logical name to the compressed file and serves it with `Content-Encoding:
gzip`, a content ETag and conditional requests. Both source and compiled
entries run on supported MicroPython firmware. Installed manifests from before
the `files` field are invalid and require reinstalling the app. See
`docs/user-guide.md` for the user flow and `apps/webui/README.md` for the
WebUI app.

Apps with a browser UI, terminal/CLI or other user-facing control surface
should provide a clear **Return to manager** action that confirms and calls
`mesh.reboot_to_manager()`; the WebUI does this from its Device card. That call
only sets the boot flag and resets: manager mode is not an app and never starts
in-process. Headless apps should document the recovery button gesture during
boot or the boot flag path. Ordinary restarts of a healthy app stay in the
active app; the automatic manager fallback applies to missing or invalid active
apps and repeated failed boots. See `apps/README.md` for app authoring
guidance.

### Persistence & memory model

- Node config directories hold an atomic flat JSON key/value document at
  `<config-dir>/config.json` (`.tmp` → rename with `.bak` fallback via
  `mcmpy.storage`). Under an app, `<config-dir>` is
  `/config/apps/<app-id>/<name>/`. Radio tuning lives in its own fixed
  `RadioConfig` at `/config/radio/config.json`; node configs no longer carry
  radio `sys.*` KV entries. Device-global network settings live at
  `/config/network/config.json` and manager settings at
  `/config/manager/config.json`. Autosave is default; snapshot state includes identity
  seed/pubkey, name, contacts + learned paths/meta, channels/PSKs,
  KV/regions/admin verifier. Own position is stored in config fields and
  re-applied on load. Contact advert blobs for companion export/share are
  stored in `<config-dir>/adverts.json` (pubkey hex → raw advert hex) so
  shared/exported contacts survive reboot; Repeater ACL state uses
  `<config-dir>/acl.json`. Public storage helpers: `storage.exists(path)`,
  `storage.load_json(path, default=None)` (falls back to `.bak`),
  `storage.save_json(path, doc)` (atomic write with trailing newline),
  `storage.atomic_write(path, data)` and `storage.read_file(path)`.
- Ephemeral/RAM-only, never written to flash: RX/TX packets, message inbox
  (no fixed count cap by default; set one with `node.inbox_limit(N)` or
  `Messenger(max_inbox=N)`),
  pending ACK/request futures, dedup/seen caches, companion session/outbox
  state, stats/errors/timers/rate-limit state.
- Packet buffers are shared at device level; `Packet` objects are immutable.
  Messages decrypt per node (different identities/keys) and reference the
  same raw frame bytes.
- Static compile-time C limits still exist in the C kernel (channels/events/queues still use
  fixed pools; contacts grow on the heap); per-node kernels themselves are
  allocated dynamically when nodes are created by `_mcmpy` (up to 8 per
  device). Converting remaining C pools to lazy heap tables is tracked on the
  roadmap.
- Firmware images freeze the selected board profile as `_mcmpy_board`; a single
  `/boards/*.json` file overrides it. ESP32 images freeze the full SDK plus
  `umqtt.simple`, `umqtt.robust`, `ntptime`, `webrepl` and `requests`, the
  boot hook and manager mode, and the manager UI HTML, CSS and JS as gzip byte
  constants. The legacy `supervisor`, signed `bundle`/`distribution`, legacy
  `companion` app helpers and `sim` modules have been removed.

## Internal runtime engine

The low-level `mcmpy._runtime.Runtime` engine wraps one C kernel handle and
backs `node.runtime` and the CPython ctypes/virtual-mesh tests; it is not part
of the public SDK exported by `mcmpy.__init__`. The supported public surface
is the device/node API above. The CPython virtual-mesh test helper lives in
`tests/virtual_mesh.py`. There is no Supervisor or signed app-bundle
distribution layer, and no legacy JSON-lines companion session; apps and
manager mode are plain filesystem/app-scoped-config features described above.

### Companion protocol

Binary MeshCore/OpenHop framing over TCP (`Companion(port=...)`), BLE
(`ble=True`), or in-memory transports lives in
`mcmpy.meshcore_companion` / `mcmpy.ble_companion`. One connection slot per
companion node; `SessionACL` controls admin/read-only/secrets/writes; optional
TLS uses `tls_cert=` + `tls_key=`. Commands/events/config map to the node APIs
above; roles are passed to CLI command dispatch. BLE uses `bluetooth`/
`ubluetooth` where available.
