# Apps

Each directory here is a standalone app package: an `app.json` manifest, an
`__init__.py` package marker and its files. An app never imports, calls or
depends on another installed app, and several apps can be enabled and run
together on one device. The starter apps can be installed as is from manager
mode, or copied and edited as a starting point for your own app.

```bash
cp -r apps/repeater my_app
# edit my_app/app.json (id, name, version, description, entry, files)
# and my_app/main.py
tools/package_app.py my_app
# upload the resulting zip in manager mode (Apps -> Install app)
```

App ids must be valid Python package identifiers: start with a lowercase
letter and contain only `a-z`, `0-9` and `_`. The manifest `entry` is an
extensionless Python module path such as `main` for `main.py`; do not include
`.py` or `.mpy`. The required `files` list is the complete packaging recipe
and must include `__init__.py`. For example, an app with a compressed
stylesheet and a plain favicon uses:

```json
{
  "files": [
    {"path": "__init__.py"},
    {"path": "main.py"},
    {"path": "index.html", "compress": true},
    {"path": "favicon.svg"}
  ]
}
```

Unlisted files are not packaged. Each item needs a unique relative `path` and
may set the optional boolean `compress` (default false) for a static file
served through `http.StaticFiles`; compressed files are stored as `.gz` and
served with `Content-Encoding: gzip`. The entry source and `__init__.py` must
be listed. `.mpy`, `.pyc`, `.pyo` and temporary inputs are rejected, and
`compress` cannot be used on Python files or a name already ending in `.gz`.
`app.json` is always included implicitly.

`tools/package_app.py` compiles listed `.py` files to `.mpy` by default and
leaves the manifest unchanged. Pass `--no-mpy` to package source `.py` files
instead. It checks imports and rejects imports outside the app package or the
frozen SDK and platform modules. Installed apps accept either source or
compiled packages. The packaging tool builds the pinned MicroPython
`mpy-cross` on demand, or uses the `MPY_CROSS` environment variable when set.
Static responses include content ETags and `Cache-Control: public, no-cache`,
so browsers revalidate unchanged assets with `If-None-Match` and receive
`304 Not Modified`.

| App | Use |
|---|---|
| [`webui/`](webui/README.md) | Full offline repeater/companion WebUI on port `8080` (uses shared WiFi) |
| [`bot/`](bot/README.md) | Named local channel bots with regex rules, reply substitutions and a web UI on port `8090` |
| `bbs/` | Persistent direct-message BBS bot |
| `room_server/` | MeshCore-compatible room server |
| `repeater/` | Starter MeshCore repeater |
| `companion_ble/` | Starter BLE companion |
| `companion_tcp/` | Starter TCP companion using shared WiFi settings |
| `repeater_companion/` | Starter repeater and companion sharing one radio |
| `repeater_remote_admin/` | Starter repeater with password-gated admin commands |

## App entry and context

The entry module defines `setup(app)`. The runtime imports the app as a Python
package (`<id>.<entry>`) and calls `setup(app)` with an explicit
`AppContext`. All app-owned state goes through that handle, so apps stay
independent and a failed app can be rolled back without touching another app:

```python
import mcmpy as mesh
from mcmpy import filtering as flt


def setup(app):
    cfg = app.config("settings", threshold=mesh.Float(-10.0))
    node = app.Companion("bot", port=None, ble=False)

    @node.listen(flt.Events.MESSAGE)
    def on_message(ctx):
        ...

    @app.every(30)
    def periodic():
        ...

    @app.boot
    async def start():
        ...
```

- `app.id`, `app.name`, `app.version`, `app.app_dir`
- `app.config_dir(name=None)` and `app.config(name, ...)`: private config files
  under `/config/apps/<id>/`
- `app.Repeater(...)` and `app.Companion(...)`: app-owned nodes whose configs
  and persistence live under `/config/apps/<id>/<name>/`
- `app.listen(...)`, `app.add_provider(...)`, `app.every(...)`,
  `app.after(...)`, `app.boot`, `app.shutdown`: device-wide registrations owned
  by the app
- `app.create_task(coro)`, `await app.start_server(host, port, handler)` and
  `app.track_server(server)`: async work owned by the app and cleaned up on
  rollback

Use package-qualified or relative imports for helper modules inside the app,
for example `from my_app import helper` or `from . import helper`. Another
installed app can also have a `main.py`, `helper.py` or `utils.py` without any
collision. Apps do not call `mesh.run()`; the runtime starts the one shared
device loop after all enabled apps are loaded.

## Configuration and shared services

App configs created through `app.config()` and node persistence are scoped to
your app id under `/config/apps/<id>/`, so they do not collide with other apps.
Use `app.config_dir()` for files in that directory, or `app.config_dir("name")`
for a named config directory. Keep app documentation in a top-level
`README.md`; since packaging uses only the manifest `files` list, it is never
included unless explicitly listed. Shared screenshots belong under
`docs/images/`.

Platform services are device-wide and shared safely. `radio`, `clock` and
`battery` are single device services. Shared WiFi credentials (`mode`,
`sta_ssid`, `sta_password`, `sta_hostname`, `ap_ssid`, `ap_password`) live in
`/config/network/config.json` and are configured in manager mode. Starter apps
do not duplicate WiFi provisioning. If an app needs the network, call
`await net.ensure_started(hostname=..., timeout_ms=...)`; the first caller
starts the saved network mode and supervisor, and concurrent callers receive
the same result or error. LoRa-only apps never call it, so WiFi stays off.

Device-wide hardware limits still apply across apps: one repeater, one
BLE-enabled companion and the kernel node slot pool. An app that tries to
create a conflicting node or bind a port already in use fails its own startup
and is skipped; other enabled apps keep running. Apps must not assume another
installed app exists.

## Boot behavior and failures

Manager mode enables a set of apps in `/config/manager/apps.json`. Enabled apps
are loaded together on the next boot into one shared MicroPython VM, heap,
event loop and radio loop. Enabling or disabling an app requires a reboot.
Manager mode is not an app and never runs alongside enabled apps.

If an app fails during setup or startup, the runtime removes its listeners,
timers, hooks, tasks, servers, nodes and partial registrations, records the
error, and continues with the other enabled apps. After repeated failed starts
(`MAX_BOOT_FAILURES`) the app is quarantined and skipped until it is
re-enabled, reinstalled or rolled back. Manager mode starts only when no
runnable app remains. When several apps run, startup configuration errors in
one app do not stop the others.

This is standalone packaging and scoped runtime state, not process isolation.
A fatal memory exhaustion or a blocking callback in any app still stalls the
shared device.

## Returning to manager mode

Manager mode is built into firmware and is not an installed app.
Apps with a browser UI or other user-facing control surface should include an
obvious **Return to manager** action that confirms and then calls
`mesh.reboot_to_manager()`. That sets `/config/manager/manager.flag` and resets
the board; the frozen boot hook starts manager mode on the next boot instead
of enabled apps. The `webui` starter does this from its sidebar, account menu
and Configure -> Power and manager section. The `bot` app does this from its
sidebar, account menu and Settings.

## Web UI service ports

| Service | Port |
|---|---|
| Manager mode | `80` |
| WebUI app | `8080` |
| Bots app | `8090` |

Companion TCP endpoints use the port configured per companion. Keep new web
apps in the `8090` range or document any future renumbering in the same change
so bookmarks and manager pages stay predictable.

Headless apps have no in-app surface. Document how users get back to manager:
holding the board recovery button during startup, setting the boot flag with
`mesh.reboot_to_manager()` from a script or REPL, or relying on the automatic
fallback when no enabled app can start. Normal restarts of healthy apps stay
with the enabled apps. Do not try to start manager mode in-process; it always
runs as the boot decision on the next reset.
