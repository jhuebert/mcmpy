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
- `contacts()`, `contact_find(prefix)`, `add_contact(pubkey, name, type=0, flags=0, last_seen=None)`, `remove_contact(prefix)`
- `channels()`, `channel(name)`, `add_channel(name, psk=None, hash=None)`, `remove_channel(name)`,
  `channel_at(idx)` → `(name, hash, psk)` or `None`, `set_channel_at(idx, name, psk)`
- `set_name(name)`, `set_radio_params(freq_khz, bw_hz, sf, cr)`, `set_tx_power(dbm)`
- `kv_set(key, value)`, `kv_get(key)`, `kv_del(key)`, `kv_list()`
- `stats()` (dict of kernel counters), `reset_stats()`
- `hooks()`, `errors()`
- `run_command(line, admin=False)` / `cmd(...)` — built-ins: `help`, `apps`,
  `get`, `set`, `stats`, `contacts`, `channels`, `hooks`, `errors`, plus app
  commands.
- `start(now_ms=None)`, `step(now_ms=None)`, `run(step_ms=5)`,
  `await run_for(duration_ms, step_ms=5)` (virtual time for tests/simulator).
- `set_tx_hook(fn)` — `fn(frame_bytes, airtime_ms)` called on every TX.
- `add_event_listener(fn)` / `remove_event_listener(fn)` — `fn(kind, pkt)` for
  `"rx"`/`"tx"` events (used by the companion service).
- `snapshot()` / `restore(data)` — binary core state snapshot; `save(path)` /
  `load(path)` wrap it with a file. Module-level aliases: `snapshot()`,
  `restore(data)`, `save_state(path)`, `load_state(path)`.
- `current_runtime()` (module-level) — active `Runtime` for services/apps that
  need the object (e.g. `start_tcp_server(mesh.current_runtime(), ...)`).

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
- `MeshCoreCompanionSession(runtime, transport, admin=False)` — handles
  `0x3C`/`0x3E` framed MeshCore companion commands, responses and pushes.
- `StreamByteTransport(reader, writer)` / `MemoryByteTransport.pair()`.
- `await start_meshcore_tcp_server(runtime, host="0.0.0.0", port=5000, admin=False, on_session=None)`.
See [companion.md](companion.md) for supported commands and framing.

**Optional JSON debug protocol:** `mcmpy.companion`
- `CompanionSession`, `StreamTransport`, `MemoryTransport`, `start_tcp_server`.
Requests: `{"id": 1, "cmd": "...", "args": {...}}`; responses:
`{"id": 1, "ok": true, "result": ...}` / `{"id": 1, "ok": false, "error": "..."}`.
Commands: `hello`, `ping`, `stats`, `config.*`, `command`, contacts/channels,
`send`, `reply`, `subscribe`, admin `snapshot`/`restore` and `apps.*`.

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
`radio_set_tx_power(dbm)`, `radio_sleep(warm_start=True)`, `radio_standby()`,
`radio_deinit()`. `_mcmpy.tick(now_ms)` polls the radio loop automatically.
