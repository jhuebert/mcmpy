# mcmpy API guide

Everything in the SDK is available on MicroPython (compiled `_mcmpy` module) and
CPython (ctypes + virtual mesh). Apps import the frozen `mcmpy` package.

## Handles and constants

```python
import mcmpy as mesh

mesh.Channel("home")          # reference to a core-owned channel; resolves at start()
mesh.Packet                    # parsed wire packet
mesh.Contact                   # core-owned contact handle
mesh.PacketType.TXT            # 0x02 (also mesh.TXT)
mesh.Route.FLOOD               # 1 (also mesh.FLOOD)
mesh.Action.PASS / mesh.DROP   # gate results (also mesh.PASS / mesh.DROP)
```

Payload type aliases: `REQ`, `RESPONSE`, `TXT`, `ACK`, `ADVERT`, `GRP_TXT`,
`GRP_DATA`, `ANON_REQ`, `PATH`, `TRACE`, `MULTIPART`, `CONTROL`, `RAW_CUSTOM`.

Packet fields: `raw`, `route`, `payload_type`, `payload_version`, `transport`,
`path`, `path_hash_size`, `path_hash_count`, `payload`, `snr` (float dB),
`snr_q4`, `rssi`, `timestamp_ms`, `flags`, `detail`, `channel_hash` (first
payload byte for group packets), `forwarded`, `dropped`.

## Identity and crypto

Every `Runtime` owns an Ed25519 identity in the C kernel (a random 32-byte seed
unless `seed=` is passed; snapshots preserve it). `rt.pubkey` is the Ed25519
public key. Private-key operations stay in C:

- `rt.backend.can_sign()`, `rt.backend.sign(msg)` → 64-byte signature
- `rt.backend.verify(pubkey, msg, sig)` → bool (also works without a private key)
- `rt.backend.shared_secret(peer_pubkey)` → 32-byte X25519/Ed25519 ECDH secret
- `rt.backend.encrypt_then_mac(secret32, plaintext)` /
  `rt.backend.mac_then_decrypt(secret32, data)` — MeshCore AES-128 + 2-byte
  HMAC-SHA256 format
- `rt.backend.hmac_sha256(key, data)`, `rt.backend.ed25519_public(seed)`,
  `rt.backend.ed25519_sign(seed, msg)`, `rt.backend.ed25519_shared_secret(seed, peer_pub)`

`mesh.Runtime(name, seed=bytes(32), pubkey=bytes(32))`: passing `pubkey=` without
`seed=` creates a legacy verify-only identity (no signing key). Set a node
position in degrees with `mesh.set_position(lat, lon)` or in microdegrees with
`rt.latitude` / `rt.longitude`.

## Messaging API

The runtime attaches `rt.messaging` (also exposed through module helpers):

- `mesh.send_message(contact_or_pubkey, text, txt_type=0, attempt=0, timestamp=None, delay_ms=0, track_ack=True, force_flood=False)`
  — encrypted contact text (MeshCore `PAYLOAD_TYPE_TXT_MSG`). Uses the contact's
  learned direct path when available, otherwise floods. Returns `SendResult`
  (`success`, `is_flood`, `ack`, `timeout_ms`, `payload`). ACKs are tracked as
  awaitable futures (`await rt.messaging.wait_ack(ack, timeout_ms)`).
- `mesh.send_channel_message(channel, text, timestamp=None, sender_name=None, path=None, path_hash_size=1, delay_ms=0)`
  — encrypted group text (`GRP_TXT`), prefixed `"<sender>: "` like firmware.
- `mesh.send_channel_data(channel, data_type, data=b"", path=None, path_hash_size=1, delay_ms=0)`
  — encrypted group binary datagram (`GRP_DATA`, data_type != 0, ≤165 bytes).
- `mesh.send_advert(adv_type=1, name=None, lat=None, lon=None, feature1=0, feature2=0, flood=True, timestamp=None, delay_ms=0)`
  — signed self advert; `mesh.parse_advert(payload)` and
  `mesh.verify_advert(advert)` decode/verify adverts.
- `mesh.send_request(peer, request, timeout_ms=8000, delay_ms=0, force_flood=False, kind="binary")`
  and `await mesh.request(peer, request, ...)` — encrypted request/response
  exchange with a timestamp tag; `mesh.send_response(peer, tag, data)`.
  `rt.messaging.send_anon_request(pubkey_or_contact, data, ..., kind="binary")`
  sends an anonymous encrypted `ANON_REQ` to any pubkey (responses matched via
  pending shared secrets). Built-in responders answer owner-info/status/
  telemetry requests; subscribe to `@mesh.on("request")` for custom types.
- Control packets emit `control` events; trace packets emit `trace` events.
- `mesh.next_message()` / `mesh.pending_messages()` — decrypted inbound message
  queue (also drained by the companion protocol). `mesh.add_message_listener(fn)`
  receives `(kind, obj)` events (`message`, `advert`, `ack`, `path`, `request`,
  `response`).

Inbound decrypted messages are `mcmpy.messaging.Message` objects with `kind`
(`"contact"`, `"channel"`, `"channel_data"`), `text`, `timestamp`, `txt_type`,
`pubkey`, `contact_name`, `channel_idx`, `channel_name`, `data_type`, `data`,
`path_len`, `snr`, `rssi`, `raw`. Adverts are verified automatically; valid
named adverts add/update core contacts and are emitted as `advert` events.

### Application events

`@mesh.on(event)` supports `"rx"`, `"tx"`, `"boot"`, plus the message-layer
events `"message"`, `"advert"`, `"ack"`, `"path"`, `"request"`, `"response"`,
`"control"` and `"trace"`. `"message"` handlers can filter with `channel=`.
Runtime fields `path_hash_mode`, `autoadd_config`, `manual_add_contacts`,
`telemetry_modes`, `advert_loc_policy`, `multi_acks`, `ble_pin`,
`tuning_rx_ms`, `tuning_af_ms`, `flood_scope_key`, `default_scope_name`,
`default_scope_key` and `telemetry_lpp` store companion/telemetry config and
are reflected in SELF_INFO/DEVICE_INFO.

## Decorators

### `@mesh.gate("rx", types=None, channel=None, budget_ms=2)`

Synchronous forwarding gate. `types` accepts an int or iterable of payload
types; `channel` accepts a `Channel` handle or channel name. Return
`mesh.PASS`/`mesh.DROP` (or `True`/`False`). Gates run in registration order.
Over-budget or raising gates are disabled/logged and do not crash the kernel.

```python
@mesh.gate("rx", types={mesh.TXT, mesh.GRP_TXT}, channel=HOME, budget_ms=2)
def low_snr(pkt):
    return mesh.DROP if pkt.snr < -12 else mesh.PASS
```

### `@mesh.on("rx" | "tx" | "boot", types=None, channel=None)`

Observer. Sync handlers run inline in the event dispatch; `async def` handlers
become asyncio tasks. `boot` handlers run once at `start()`. Gate-dropped RX
events are not delivered to observers.

```python
@mesh.on("rx", types=mesh.TXT, channel=HOME)
async def on_text(pkt):
    await publish(pkt)
    mesh.reply(pkt, b"ack")
```

### `@mesh.every(seconds=N)` / `@mesh.after(seconds=N)`

Core-scheduled timers. `every` repeats; `after` fires once.

### `@mesh.command("name", admin=False)`

Register a CLI/shell command. The callback receives the argument string and
returns a string (or `None`). `admin=True` commands require `admin=True` on
`run_command()`.

## Runtime API

Module-level functions use the active runtime (on a device, the default
runtime created on first use). For multiple nodes or tests, create a `Runtime`
and activate it with `with rt:`:

```python
rt = mesh.Runtime(name="node1", lib_path="build/libmcmpy.so")
with rt:
    @mesh.on("rx", types=mesh.RAW_CUSTOM)
    def handler(pkt):
        ...
rt.start(0)
rt.step(1000)
```

Key methods:

- `send(payload, route=mesh.FLOOD, payload_type=mesh.RAW_CUSTOM, path=b"", path_hash_size=1, delay_ms=0)`
- `send_raw(frame, delay_ms=0, priority=0)`
- `reply(pkt, payload, payload_type=mesh.RAW_CUSTOM, delay_ms=0)` — flood reply or
  direct reply with the reversed path.
- `contacts()`, `contact_find(prefix)`, `add_contact(pubkey, name, type=0, flags=0, last_seen=None, out_path=None, out_path_len=None, latitude=None, longitude=None, last_advert=None)`, `set_contact_meta(pubkey, ...)`, `remove_contact(prefix)` — `Contact` handles now include `out_path`, `out_path_len` (0xFF unknown, else encoded path length), `latitude`/`longitude` (microdegrees) and `last_advert`.
- `channels()`, `channel(name)`, `add_channel(name, psk=None, hash=None)`, `remove_channel(name)`,
  `channel_at(idx)` → `(name, hash, psk)` or `None`, `set_channel_at(idx, name, psk)`
- `set_name(name)`, `set_radio_params(freq_khz, bw_hz, sf, cr)`, `set_tx_power(dbm)`,
  `set_rx_duty_cycle(rx_ms, sleep_ms)` (SX1262 low-power RX duty cycle; 0,0 = continuous)
- `kv_set(key, value)`, `kv_get(key)`, `kv_del(key)`, `kv_list()`
- `stats()` (dict of kernel counters), `reset_stats()`
- `hooks()`, `errors()`
- `run_command(line, admin=False)` / `cmd(...)` — built-ins: `help`, `apps`,
  `get`, `set`, `stats`, `contacts`, `channels`, `hooks`, `errors`, `identity`,
  `inbox`, `advert [zero]`, plus app commands.
- `start(now_ms=None)`, `step(now_ms=None)`, `run(step_ms=5)`,
  `await run_for(duration_ms, step_ms=5)` (virtual time for tests/simulator).
- `set_tx_hook(fn)` — `fn(frame_bytes, airtime_ms)` called on every TX.
- `add_event_listener(fn)` / `remove_event_listener(fn)` — `fn(kind, pkt)` for
  `"rx"`/`"tx"` events (used by the companion service).
- `snapshot()` / `restore(data)` — binary core state snapshot; `save(path)` /
  `load(path)` wrap it with an atomic file write and `.bak` fallback. Module-level aliases: `snapshot()`,
  `restore(data)`, `save_state(path)`, `load_state(path)`. `is_dirty()`,
  `mark_dirty()`, `clear_dirty()` track unsaved mutations; `refresh_storage(path)`
  updates `storage_used_kb`/`storage_total_kb` from `os.statvfs`.
- `current_runtime()` (module-level) — active `Runtime` for services/apps that
  need the object (e.g. `start_tcp_server(mesh.current_runtime(), ...)`).
- `now_seconds()` — Unix time with the runtime's session offset.

## Config

```python
CONFIG = mesh.Config(
    "mqtt",
    enabled=mesh.Bool(True),
    topic=mesh.Str("meshcore/home"),
    interval=mesh.Int(30, min=1, max=3600),
    min_snr=mesh.Float(-12.0),
)
```

Field types: `Str`, `Int`, `Bool`, `Float`. Creating a `Config` registers it with
the active runtime, loads persisted values from the core KV store
(`app.key`), and exposes `get <app>.<key>` / `set <app>.<key> <value>` commands.
Programmatic access: `CONFIG.topic`, `CONFIG.set("topic", "x")`,
`CONFIG.get("topic")`, `CONFIG.to_dict()`, `CONFIG.schema()`.

## Declarative C policy engine

Common RX filters run in the kernel before the Python gate callback, avoiding
Python calls for dropped traffic. Rules are fixed-size (up to 16) and checked
in registration order; any matching drop rule returns `RX_DROPPED_GATE` (no
forwarding, no Python gate, no app handler).

- `rt.drop_prefix(prefix, payload_type=None)` — drop payloads starting with
  prefix (≤8 bytes).
- `rt.drop_type(payload_type)` — drop a payload type.
- `rt.drop_channel(channel)` — drop GRP_TXT/GRP_DATA for a channel handle/name/
  hash.
- `rt.rate_limit(limit, window_ms=1000, payload_type=None, prefix=b"")` — fixed
  window rate limit; matching packets over `limit` per window are dropped.
- `rt.quiet_hours(start_min, end_min, payload_type=None)` — drop during a
  minutes-since-midnight window (wraps midnight; start==end disables).
- `rt.battery_gate(min_mv, payload_type=None)` — drop when known battery
  voltage (`rt.battery_mv`) is below threshold (0 = unknown, passes).
- `rt.add_policy(rule_type, ...)`, `rt.clear_policies()`, `rt.policy_count()`.

Constants: `mesh.POLICY_DROP_PREFIX`, `POLICY_DROP_TYPE`, `POLICY_DROP_CHANNEL`,
`POLICY_RATE_LIMIT`, `POLICY_QUIET_HOURS`, `POLICY_BATTERY_GATE`. Module-level
aliases: `mesh.drop_prefix`, `drop_type`, `drop_channel`, `rate_limit`,
`quiet_hours`, `battery_gate`, `add_policy`, `clear_policies`. The runtime
syncs `battery_mv` and `now_seconds() % 86400` into C on `step()` when policies
exist; `time_offset` shifts quiet hours for tests/device time sync.

## Telemetry helpers

`mcmpy.telemetry` encodes/decodes CayenneLPP sensor payloads:
`encode_voltage`, `encode_temperature`, `encode_humidity`,
`encode_percentage`, `encode_altitude`, `encode_analog`, `encode_digital`,
`encode_presence`, `encode_illuminance`, `encode_barometer`,
`encode_current`, `encode_gps`, `encode_accelerometer`, generic
`encode(channel, kind_or_name, value, ...)`, `decode(data)` → list of
`{"channel", "type", "name", "value"}`, and `merge(*chunks)`. Set
`rt.telemetry_lpp = bytes` to append sensors to the built-in telemetry request
response (which always includes battery voltage on channel 1).

## Persistence helpers

`mcmpy.storage`:
- `atomic_write(path, data)` / `read_file(path)` — temp-file swap with `.bak`
  fallback for LittleFS/FAT rename semantics.
- `save_snapshot(runtime, path)` / `load_snapshot(runtime, path)`.
- `statvfs_kb(path)` → `(used_kb, total_kb)` (zeros if unsupported).

`Supervisor(..., auto_save_seconds=30)` schedules a periodic save when the
runtime is dirty (0 disables); `supervisor save` forces a save.

## C-side event subscriptions

`Runtime` computes a C-side RX payload-type mask from registered `rx` handlers
plus the message-layer types, and enables TX events only when a TX hook/handler
or raw event listener exists. Unsubscribed packet types are still forwarded in
C but do not allocate event-ring slots or wake Python. `backend.set_event_mask(mask, tx_enabled)`
is also available directly.

## BLE companion transport

`mcmpy.ble_companion` provides:
- `BleByteTransport(ble=None, name="mcmpy")` — MeshCore/NUS GATT service
  (`6E400001-...`, RX write `...0002`, TX notify `...0003`) over MicroPython
  `ubluetooth`; chunks notifications to MTU-3 and reassembles writes.
- `BleCompanionService(runtime, transport, admin=False, on_session=None)` —
  runs `MeshCoreCompanionSession` over BLE, disconnects/re-advertises cleanly.
- `apps/companion_ble.py` (`ble.enabled`, `ble.name`, `ble.admin`).

## Simulator

`mcmpy.sim.VirtualMesh` gives every node a real kernel + runtime and a simple
virtual medium:

```python
from mcmpy.sim import VirtualMesh

sim = VirtualMesh()
a = sim.add_node("alice")
b = sim.add_node("bob")
sim.disconnect("alice", "carol")     # topology control
sim.set_link("bob", "carol", -8.0)   # SNR in dB
sim.inject("alice", frame, snr_db=-3)
sim.run_for(3000, step_ms=10)
await sim.run_for_async(3000, step_ms=10)  # lets async handlers run
sim.transmissions                     # [(time_ms, node, frame, airtime_ms)]
```

Each node's kernel stats are available via `rt.stats()`.

## Memory tips for app authors

- Subscribe with `types=` and `channel=` filters so handlers run only for
  relevant packets.
- Keep gates tiny and synchronous; use `async` observers for I/O.
- Avoid duplicating core tables in Python; use `contacts()`, `channels()` and
  handles on demand.
- Prefer `bytes`/`bytearray` over lists of ints in hot paths.


## Companion session APIs

**MeshCore binary protocol (TCP app default):** `mcmpy.meshcore_companion`
- `MeshCoreCompanionSession(runtime, transport, admin=False, max_queue=64, acl=None, idle_timeout=None)` — handles
  `0x3C`/`0x3E` framed MeshCore companion commands, responses and pushes.
- `SessionACL(admin=False, read_only=False, allow_secrets=True, allow_writes=True, allow_contacts_write=None, allow_channels_write=None, allow_radio_write=None, allow_send=None, allow_config=None, allow_cli=None)` — per-session access control.
- `StreamByteTransport(reader, writer)` / `MemoryByteTransport.pair()`.
- `await start_meshcore_tcp_server(runtime, host="0.0.0.0", port=5000, admin=False, on_session=None, idle_timeout=None, acl=None, ssl=None)` — returns `CompanionTcpServer` (`sockets`, `close()`, `wait_closed()`, `active_count()`, `sessions`, `rejected`). Only one companion connection runs at a time per runtime across all transports/listeners: `MeshCoreCompanionSession.run()` claims the slot via `Runtime.acquire_companion(session)` (released on disconnect; `Runtime.has_companion()` / `active_companion()` inspect it), further connections are refused/closed, and the BLE service stays dormant while the slot is taken.
- `create_tls_context(cert_path, key_path)` — server-side `ssl.SSLContext`.
See [companion.md](companion.md) for supported commands, ACLs, TLS and framing.

**Optional JSON debug protocol:** `mcmpy.companion`
- `CompanionSession`, `StreamTransport`, `MemoryTransport`, `start_tcp_server`.
Requests: `{"id": 1, "cmd": "...", "args": {...}}`; responses:
`{"id": 1, "ok": true, "result": ...}` / `{"id": 1, "ok": false, "error": "..."}`.
Commands: `hello`, `ping`, `stats`, `config.*`, `command`, contacts/channels,
`send`, `reply`, `subscribe`, admin `snapshot`/`restore` and `apps.*`.

## Signed app bundles

`mcmpy.bundle`:
- `create_bundle(app_dir, manifest, seed=None, backend=None, sign_fn=None)` →
  bytes (`.mcb` format `MCB1`; all-zero signature if unsigned).
- `parse_bundle(data)` → `{"manifest", "files", "signature", "body"}` with
  structural/path/digest validation.
- `verify_bundle(data, allowed_signers=None, allow_unsigned=False)` → manifest,
  files, signer, unsigned flag; raises `ValueError` on bad signature/digest.
- `install_bundle(runtime, apps_dir, data, allowed_signers=None, allow_unsigned=False, supervisor=None)`
  → stages, atomically swaps into `apps_dir/<name>`, keeps `.prev`, reloads.
- `rollback_app(apps_dir, name)` / `has_rollback(apps_dir, name)`.

`Supervisor(..., trusted_signers=[pubkey_hex_or_bytes], ...)` adds
`install_bundle(data, allowed_signers=None, allow_unsigned=False)`,
`rollback_app(name)`, `refresh_app(name)` and CLI `app install <path>` /
`app rollback <name>`. Stateless crypto helpers live in `mcmpy._backend`:
`ed25519_public(seed)`, `ed25519_sign(seed, msg)`, `ed25519_verify(pub, msg, sig)`.

## REPL integration

`mcmpy.repl`:
- `run_background(runtime=None, step_ms=5)` / `rt.run_background(step_ms)` —
  runs the runtime loop in a `_thread` background thread so the standard
  USB/UART REPL stays free; `rt.stop()` ends it. Raises `ImportError` on ports
  without `_thread`. Intended for sync apps/REPL use; avoid running a second
  asyncio loop in the main thread on MicroPython while the background runtime
  loop is active.
- `run_with_repl(runtime=None, step_ms=5)` — background thread if available,
  otherwise foreground run and drop to maintenance REPL on Ctrl-C (returns
  True/False).
- `start_webrepl(password=None, port=8266, cfg_path="webrepl_cfg.py")` —
  starts stock MicroPython WebREPL (ESP32 connected image), optionally writing
  `webrepl_cfg.py`. Off by default; grants full Python access over the network.
- `apps/webrepl.py` — opt-in WebREPL app (`webrepl.enabled` false,
  `webrepl.password`, `webrepl.port`).

## Mesh-native bundle distribution

`mcmpy.distribution` transfers signed `.mcb` bundles over RAW_CUSTOM mesh
packets with a stop-and-wait chunk protocol (START/CHUNK/ACK/DONE/ABORT,
26-byte header + up to 158-byte payload; default 128-byte chunks):

- `BundleReceiver(runtime, apps_dir, allowed_signers, supervisor=None, ...)` —
  registers a RAW_CUSTOM RX handler, reassembles bounded transfers, verifies
  digest + Ed25519 signer + paths via `install_bundle`, reloads through the
  supervisor and caches recent results for lost-DONE retries.
- `await distribute_bundle(runtime, bundle_bytes, chunk_size=128,
  timeout_ms=5000, retries=3)` — sends START/chunks over the mesh and returns
  `{"success", "status", "name", "version", "error", "chunks", "retransmits"}`.
- `pack_frame(...)` / `parse_frame(data)` for custom tooling/tests.
- `Runtime.remove_handler(fn, event=None)` removes observer handlers at runtime.

## Image build tooling

`tools/build_image.sh <profile|unix> [--image kernel|connected] [--output PATH]`
builds MicroPython images for board profiles (`--list` shows mappings);
artifacts land in `dist/`. `tools/make_bundle.py make|verify` creates/verifies
signed app bundles.

## Radio C API

See [radio.md](radio.md) for the SX1262 HAL/driver/radio-loop API; it is not
exposed to the MicroPython module yet (board-port glue is next).


## Supervisor API

`mcmpy.supervisor` provides `Supervisor(runtime, apps_dir="/apps", state_path=None,
safe_mode=False, safe_mode_threshold=3, settle_seconds=10, auto_commands=True)`
with `load_all()`, `discover()`, `reload_app(name)`, `enable_app(name)`,
`disable_app(name)`, `unload_app(name)`, `mark_healthy()`, `clear_safe_mode()`
and `status()`. See [apps.md](apps.md) for the manifest format, safe mode and
commands.


## Radio + board profiles

`mcmpy.boards`:
- `validate_profile(profile)` / `load_profile(path)` / `find_profile(id, boards_dir="boards")`
- `radio_config(profile)` — derives `_mcmpy.radio_init` keyword arguments
- `init_radio(profile, machine=None, radio=None)` — builds `machine.SPI`/`Pin`
  objects and initializes the SX1262 driver; returns the created objects and
  config. Optional `rxen`/`txen` pins become an `antenna(tx)` callback.

`_mcmpy` radio functions (after `radio_init`):
`radio_status()`, `radio_set_frequency(hz)`, `radio_set_modem(bw_hz, sf, cr)`,
`radio_set_tx_power(dbm)`, `radio_set_rx_duty_cycle(rx_ms, sleep_ms)`,
`radio_sleep(warm_start=True)`, `radio_standby()`, `radio_deinit()`.
`_mcmpy.tick(now_ms)` polls the radio loop automatically.
