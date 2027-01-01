# Apps

Each directory here is a standalone premier app package: an `app.json`
manifest, an `__init__.py` package marker and its files. An app never imports,
calls or depends on another installed app, and several apps can be enabled and
run together on one device. Minimal starter packages live under
[`examples/`](../examples/) and can be installed as is or copied as a starting
point for your own app.

```bash
cp -r examples/repeater my_app
# edit my_app/app.json (id, name, version, description, entry, files, optional port)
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
  "port": 8123,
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
served through `http.StaticFiles`, which derives its whitelist from the listed
non-Python files; compressed files are stored as `.gz` and served with
`Content-Encoding: gzip`. The entry source and `__init__.py` must
be listed. `.mpy`, `.pyc`, `.pyo` and temporary inputs are rejected, and
`compress` cannot be used on Python files or a name already ending in `.gz`.
`app.json` is always included implicitly. The optional manifest field `port`
is an integer `1..65535` for a web UI; port `80` is reserved for manager mode
and the built-in launcher. Omit `port` for a headless app. The launcher lists
every successfully started app; apps with a port get an Open link, headless
apps show a No web UI badge. Built-in web apps pass `app.port` into their
server so the manifest and link stay aligned. The optional manifest field
`network` is `"optional"` by default or `"required"` for apps that need
internet/WiFi for their function (for example Observer's MQTT uplinks, AI
Chat's model endpoint and Weather's forecasts and alerts). Under device power
saving such an app holds a WiFi session while it runs instead of conflicting
with the setting.

`tools/package_app.py` compiles listed `.py` files to `.mpy` by default and
leaves the manifest unchanged. Pass `--no-mpy` to package source `.py` files
instead. It checks imports and rejects imports outside the app package or the
frozen SDK and platform modules. Installed apps accept either source or
compiled packages. The packaging tool builds the pinned MicroPython
`mpy-cross` on demand, or uses the `MPY_CROSS` environment variable when set.
Static responses include content ETags and `Cache-Control: public, no-cache`,
so browsers revalidate unchanged assets with `If-None-Match` and receive
`304 Not Modified`.

| App | Port | Use |
|---|---:|---|
| [`companions/`](companions/README.md) | `8100` | Companion manager for multiple companions, BLE selection, TCP ports and adverts |
| [`repeater/`](repeater/README.md) | `8000` | Repeater console for identity, forwarding, policies, filters and live traffic diagnostics |
| [`bot/`](bot/README.md) | `8200` | Named local channel bots with regex rules, reply substitutions, pacing and a web UI |
| [`bbs/`](bbs/README.md) | `8300` | Direct-message BBS with accounts, rooms, Mail, blocking, moderation and an operator web console |
| [`observer/`](observer/README.md) | `8400` | Receive-only MeshCore observer with six MQTT/WebSocket uplinks, a web UI and passive neighbour publication |
| [`stats/`](stats/README.md) | `8500` | Read-only device and kernel diagnostics dashboard for system, memory, flash, radio, network, traffic and resource usage |
| [`aichat/`](aichat/README.md) | `8600` | Headless channel AI companion backed by an OpenAI-compatible model with tool calling, bounded memory, relative wake-ups and a configuration UI |
| [`weather/`](weather/README.md) | `8700` | Open-Meteo channel forecasts, `wx` city/zip commands, schedules and optional NWS alerts |

Every app under `apps/` ships an offline web UI with system fonts, static
assets listed in its manifest and the shared responsive navigation, topbar,
auth flow, dialogs and profile menu for **Open launcher**, **Restart station**,
**Return to manager** and **Sign out**. The built-in read-only launcher is
served on port `80` alongside enabled apps and is not an installed app. The
SDK serves shared `/mcmpy-ui.css` tokens and components, `/mcmpy-ui.js` browser
helpers and
`/mcmpy-icons.svg` generic icons. Apps can use any part of the foundation; see
[docs/webui.md](../docs/webui.md). Starter
example app packages under `examples/`: `repeater`, `companion_ble`,
`companion_tcp` and `python_cli`. They are not published as release bundles.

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
  and persistence live under `/config/apps/<id>/<name>/` (`Companion` accepts
  `public_channel=False` to skip the default Public channel)
- `app.listen(...)`, `app.add_provider(...)`, `app.every(...)`,
  `app.after(...)`, `app.boot`, `app.shutdown`: device-wide registrations owned
  by the app
- `app.create_task(coro)`, `await app.start_server(host, port, handler)` and
  `app.track_server(server)`: async work owned by the app and cleaned up on
  failed startup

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

Platform services are device-wide and shared safely. `radio`, `clock`,
`battery`, `power` and `auth` are single device services. Shared WiFi credentials
(`mode`, `sta_ssid`, `sta_password`, `sta_hostname`, `ap_ssid`, `ap_password`,
`wifi_pm`, `wifi_tx_power`) live in `/config/network/config.json`; shared LoRa
settings (frequency, bandwidth, spreading factor, coding rate, TX power,
preamble, TX duty cycle, CAD/LBT, RX power saving and RX boosted gain) live in
`/config/radio/config.json`;
device power tuning (`wifi_auto_stop`, CPU, light sleep, idle tick and BLE
settings) lives in `/config/power/config.json`. All are configured in manager
mode. Apps do not duplicate WiFi, radio or power provisioning; they may read
`radio.status()` for diagnostics and `power.wifi_auto_stop()` to report WiFi
auto-stop state. If an app needs the network, call `await
net.ensure_started(hostname=..., timeout_ms=...)`; the first caller starts the
saved network mode and supervisor, and concurrent callers receive the same
result or error. With `wifi_auto_stop` on, that call starts the 120 second app boot
window from saved settings and returns without auto-starting unconfigured
default AP settings; HTTP/SSE and companion TCP activity keep WiFi on, then it
stops after 120 seconds idle. Apps with manifest `network: "required"` hold a
WiFi session while they run, including under power saving. Leave the saved
hostname alone unless overridden explicitly so apps do not overwrite each
other. LoRa-only apps never call it, so WiFi stays off.

Web apps share one manager-owned password and single sign-on session cookie:

- Manager mode sets and changes the password via `mesh.auth.set_password()`;
  the credential is stored as a salted SHA-256 hash in
  `/config/manager/config.json`. Public app code never reads that file directly.
- `mesh.auth.verify_password(password)` checks a sign-in;
  `mesh.auth.issue_session()`, `verify_session(token)` and
  `refresh_session(token)` manage stateless HMAC-signed tokens derived from the
  stored credential. Changing the password invalidates all existing sessions.
  Installed apps should subclass `mesh.web.WebApp` and use its shared
  authentication, lifecycle routes and snapshots rather than reimplementing
  login, reboot or manager-mode plumbing. `WebApp` also serves the SDK shared
  `/mcmpy-ui.css` and `/mcmpy-ui.js` assets.
- The shared `mcmpy_session` cookie is HttpOnly and scoped to host (not port),
  so one sign-in covers manager and every enabled web app on the same host.
  Non-browser clients can send `Authorization: Bearer <token>` instead.
  Signing out clears the cookie for all apps in that browser. Password expiry
  is 12 hours and slides on use when the app refreshes near half-life.
- With no manager password set, web apps run open access without a warning
  chip or banner.

App web ports are 100 apart, one block per app:

| Service | Port block |
|---|---:|
| Manager mode | `80` |
| Launcher (app mode) | `80` (manager and launcher are never active together) |
| Repeater app | `8000-8099` |
| Companions app | `8100-8199` (`8100` UI, companion TCP endpoints `8101-8199`) |
| Bot app | `8200-8299` |
| BBS app | `8300-8399` (`8300` operator console) |
| Observer app | `8400-8499` (`8400` UI) |
| Stats app | `8500-8599` (`8500` UI) |
| AI Chat app | `8600-8699` (`8600` UI) |
| Weather app | `8700-8799` (`8700` UI) |

Companion TCP endpoints in the Companions app default to the next free port in
`8101-8199`, and validation keeps endpoints inside that block. Standalone
examples still use port `5000` by convention.

Device-wide hardware limits still apply across apps: one repeater, one
BLE-enabled companion and the shared kernel node pools. An app that tries to
create a conflicting node or bind a port already in use fails its own startup
and is skipped; other enabled apps keep running. Apps must not assume another
installed app exists. Node count and per-node kernel tables grow on demand up
to their fixed ceilings or available RAM; the Companions app reports current
node-pool exhaustion per companion instead of taking down the app.

## Boot behavior and failures

Manager mode enables a set of apps in `/config/manager/apps.json`. Enabled apps
are loaded together on the next boot into one shared MicroPython VM, heap,
event loop and radio loop. Enabling or disabling an app requires a reboot.
Manager mode is not an app and never runs alongside enabled apps. When at
least one app starts successfully, the built-in read-only launcher also starts
on port `80`; failed apps are omitted from its running list and a launcher
startup failure is logged while the apps keep running. Manager mode remains
the fallback when no runnable app remains.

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
`mesh.reboot_to_manager()`. Browser apps that use the shared nav and topbar get this
from the profile menu and redirect to manager mode after the reboot. The
launcher and every built-in app also have **Open launcher** in the profile menu
where applicable, and manager reboots into apps open the launcher. That sets
`/config/manager/manager.flag` and resets the board; the frozen boot hook
starts manager mode on the next boot instead of enabled apps. The
`companions`, `repeater`, `bot`, `bbs`, `observer`, `stats`, `aichat` and
`weather` apps include this in their interface.

Apps without a browser UI have no in-app surface. Document how users get back
to manager:
holding the board recovery button during startup, setting the boot flag with
`mesh.reboot_to_manager()` from a script or REPL, or relying on the automatic
fallback when no enabled app can start. Normal restarts of healthy apps stay
with the enabled apps. Do not try to start manager mode in-process; it always
runs as the boot decision on the next reset.
