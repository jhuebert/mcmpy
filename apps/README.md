# Apps

Each directory here is an installable app: an `app.json` manifest plus its
files. The starter apps can be installed as is from manager mode, or copied
and edited as a starting point for your own app. The manager **Developer**
view can also create a starter app from a form and configure app logging under
`/logs/<id>/`.

```bash
cp -r apps/repeater my-app
# edit my-app/app.json (id, name, version, description, entry, files)
# and my-app/main.py
tools/package_app.py my-app
# upload the resulting zip in manager mode (Apps -> Install app)
```

The manifest `entry` is an extensionless path such as `main` for `main.py`;
do not include `.py` or `.mpy`. The required `files` list is the complete
packaging recipe. For example, an app with a compressed stylesheet and a plain
favicon uses:

```json
{
  "files": [
    {"path": "main.py"},
    {"path": "index.html", "compress": true},
    {"path": "favicon.svg"}
  ]
}
```

Unlisted files are not packaged. Each item needs a unique relative `path` and
may set the optional boolean `compress` (default false) for a static file
served through `http.StaticFiles`; compressed files are stored as `.gz` and
served with `Content-Encoding: gzip`. The entry source must be listed. `.mpy`,
`.pyc`, `.pyo` and temporary inputs are rejected, and `compress` cannot be
used on Python files or a name already ending in `.gz`. `app.json` is always
included implicitly.

`tools/package_app.py` compiles listed `.py` files to `.mpy` by default and
leaves the manifest unchanged. Pass `--no-mpy` to package source `.py` files
instead. Installed apps accept either source or compiled entries. The
packaging tool builds the pinned MicroPython `mpy-cross` on demand, or uses the
`MPY_CROSS` environment variable when set. Static responses include content
ETags and `Cache-Control: public, no-cache`, so browsers revalidate unchanged
assets with `If-None-Match` and receive `304 Not Modified`.

| App | Use |
|---|---|
| [`webui/`](webui/README.md) | Full offline repeater/companion WebUI (uses shared WiFi) |
| `bbs/` | Persistent direct-message BBS bot |
| `room_server/` | MeshCore-compatible room server |
| `repeater/` | Starter MeshCore repeater |
| `companion_ble/` | Starter BLE companion |
| `companion_tcp/` | Starter TCP companion using shared WiFi settings |
| `repeater_companion/` | Starter repeater and companion sharing one radio |
| `repeater_remote_admin/` | Starter repeater with password-gated admin commands |

App configs created by your code are scoped to your app id under
`/config/apps/<id>/`, so they do not collide with other apps. Use
`mesh.app_config_dir()` for files in that directory, or
`mesh.app_config_dir("name")` for a named config directory. Keep app
documentation in a top-level `README.md`; since packaging uses only the
manifest `files` list, it is never included unless explicitly listed. Shared
screenshots belong under `docs/images/`.

Shared WiFi credentials (`mode`, `sta_ssid`, `sta_password`, `sta_hostname`,
`ap_ssid`, `ap_password`) live in the device-global
`/config/network/config.json` and are configured in manager mode. Starter apps
do not duplicate WiFi provisioning. If an app needs the network, consume the
shared settings with `net.configure(**net.saved_config())` or
`await net.start_saved()`, or read `net.config()`; an app that needs special
behavior may still call `net.start_sta()`/`net.start_ap()` directly.

## App logging

Enable **App logging** in the manager Developer view and choose a minimum level
to write `mcmpy.log` output and runtime errors to `/logs/<id>/current.log` and
`/logs/<id>/previous.log`. Each segment is 16 KB, 32 KB total per app. Logging
is off by default, and log writes never raise into app code. Logs are kept
across app updates, excluded from app backups, and removed when the app is
uninstalled. Inspect and clear them in manager mode **Files**.

## Returning to manager mode

Manager mode is built into firmware and is not an installed app.
Apps with a browser UI or other user-facing control surface should include an
obvious **Return to manager** action that confirms and then calls
`mesh.reboot_to_manager()`. That sets `/config/manager/manager.flag` and resets
the board; the frozen boot hook starts manager mode on the next boot instead
of the active app. The `webui` starter does this from its sidebar, account
menu and Configure -> Power and manager section.

Headless apps have no in-app surface. Document how users get back to manager:
holding the board recovery button during startup, setting the boot flag with
`mesh.reboot_to_manager()` from a script or REPL, or relying on the automatic
fallback after an app exception or repeated failed boots. Normal restarts of a
healthy app stay in the active app. Do not try to start manager mode
in-process; it always runs as the boot decision on the next reset.
