# Apps and the supervisor

Apps are ordinary MicroPython files on the filesystem (typically under
`/apps`). The supervisor discovers, validates, loads, unloads and reloads them
without touching firmware.

## App layout

```text
/apps/
  bot/
    app.json
    main.py
  mqtt_bridge/
    app.json
    main.py
    helpers.py
```

`app.json`:

```json
{
  "name": "bot",
  "version": "0.1.0",
  "api_version": 1,
  "entry": "main.py",
  "enabled": true,
  "capabilities": ["radio", "config", "commands"],
  "channels": ["home"],
  "description": "example bot"
}
```

- `name` is required (defaults to the directory name); `version` defaults to
  `"0.0.0"`.
- `api_version` defaults to the current `API_VERSION`; versions newer than the
  kernel API are rejected.
- `entry` must be a simple `.py` filename in the app directory.
- `capabilities` are checked against `Runtime.capabilities` (default:
  `radio`, `config`, `commands`, `timers`; connected images/ports can add
  `wifi`, `ble`, `tcp`, `gpio`, ...).
- `channels` are checked against core channels at load time.
- Apps are executed as modules (`__name__ = "mcmpy_app_<name>"`), not as
  `__main__`; they register decorators/config at import and return. Sibling
  modules in the app directory are importable via `sys.path`.

## Using the supervisor

```python
import mcmpy as mesh
from mcmpy.supervisor import Supervisor

rt = mesh.Runtime(name="my-repeater", capabilities={"radio", "config", "commands", "timers", "tcp"})
rt.add_channel("home", psk=b"replace-me")

sup = Supervisor(
    rt,
    apps_dir="/apps",
    state_path="/config/state.bin",  # snapshot persistence (optional)
    safe_mode_threshold=3,          # boots without a healthy settle -> safe mode
    settle_seconds=10,
)
sup.load_all()
mesh.run()  # or rt.start(0); rt.step(...) in tests/simulator
```

### Safe mode

The supervisor increments `sys.boot_count` in core KV on every boot and saves
the snapshot to `state_path` when configured. A one-shot settle timer calls
`mark_healthy()`, which resets the counter after the node has stayed up for
`settle_seconds`. If the node boots `safe_mode_threshold` times without a
healthy settle, apps are skipped (`status = "blocked"`) and the base repeater
starts alone. Use `supervisor reset` to clear safe mode and the counter.

### Commands

| Command | Description |
|---|---|
| `supervisor` / `supervisor status` | safe mode, boot count, app statuses |
| `supervisor reset` | clear safe mode and boot counter |
| `supervisor healthy` | reset boot counter manually |
| `supervisor save` | force an immediate state snapshot save |
| `app list` | list apps and statuses |
| `app info <name>` | manifest + status as JSON |
| `app disable <name>` | persist disabled flag and unload |
| `app enable <name>` | clear flag and load now (or on reboot in safe mode) |
| `app reload <name>` | unload and load from disk |

`app disable`/`enable` persist flags in core KV (`app.<name>.disabled`).
Unloading removes the app's handlers, gates, timers, commands and config from
the runtime; persisted KV values remain. Reloading replaces registrations
instead of duplicating them.

### Persistence and auto-save

`state_path` snapshots are written atomically (`.tmp` → rename, `.bak`
fallback) and loaded with `.bak` fallback. When `auto_save_seconds > 0`
(default 30) the supervisor schedules a periodic core timer that saves only
when the runtime is dirty (KV/config/channel/contact/identity/radio changes).
`supervisor save` forces a save; `supervisor` status shows `dirty=...`.

### Companion commands

When a supervisor is attached (`runtime.supervisor`), the native companion
protocol also exposes `apps.list` and admin-only `apps.reload`, `apps.enable`
and `apps.disable`.

## Loading order and identity

If `state_path` exists, `Supervisor.load_all()` restores the runtime snapshot
(identity, radio config, contacts, channels, KV) before reading boot counters.
Add default channels/identity before or after load as appropriate; a snapshot
overwrites current core state.

## Signed app bundles and rollback

`mcmpy.bundle` packages an app directory into a signed `.mcb` file (magic
`MCB1`): JSON manifest + SHA-256/size file table + concatenated payload +
64-byte Ed25519 signature over everything preceding it. Installs verify the
signer against `Supervisor(trusted_signers=[...])`, validate paths (no
traversal/hidden/absolute files), check every digest/size, stage the files,
and atomically swap them into `/apps/<name>`, keeping the previous version in
`/apps/.<name>.prev`.

```python
sup = Supervisor(rt, apps_dir="/apps", trusted_signers=[signer_pubkey])
sup.install_bundle(bundle_bytes)   # verify + stage + load/reload
sup.rollback_app("bot")            # restore .bot.prev and reload
```

CLI commands: `app install <bundle-path>` and `app rollback <name>`.
Host-side tool: `tools/make_bundle.py make APP_DIR --seed HEX --out app.mcb`
and `tools/make_bundle.py verify app.mcb --signer HEX`. Unsigned bundles are
rejected unless `allow_unsigned=True` is passed explicitly. Base firmware OTA
(A/B partition flashing) is separate roadmap work; app bundles are fully
supported by the supervisor.

## Trust model

Owner-installed apps are trusted code with full device access; manifest
capabilities/channels are validation and coordination hints, not a sandbox.
Remote installs should use signed bundles (`mcmpy.bundle`) and rollback;
signature verification protects bundle integrity/authenticity, not runtime
sandboxing of trusted app code.
