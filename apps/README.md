# Apps

Each directory here is an installable app: an `app.json` manifest plus its
files. The starter apps can be installed as is from manager mode, or copied
and edited as a starting point for your own app.

```bash
cp -r apps/repeater my-app
# edit my-app/app.json (id, name, version, description, features) and main.py
tools/package_app.py my-app
# upload the resulting zip in manager mode (Apps -> Install app)
```

The manifest `entry` is an extensionless path such as `main` for `main.py`;
do not include `.py` or `.mpy`. `tools/package_app.py` compiles app `.py`
files to `.mpy` by default and leaves the manifest unchanged. Pass `--no-mpy`
to package source `.py` files instead. Installed apps accept either source or
compiled entries. The packaging tool builds the pinned MicroPython `mpy-cross`
on demand, or uses the `MPY_CROSS` environment variable when set.

| App | Features | Use |
|---|---|---|
| [`webui/`](webui/README.md) | `wifi` | Full offline repeater/companion WebUI (uses shared WiFi) |
| `bbs/` | none | Persistent direct-message BBS bot |
| `room_server/` | none | MeshCore-compatible room server |
| `repeater/` | none | Starter MeshCore repeater |
| `companion_ble/` | `ble` | Starter BLE companion |
| `companion_tcp/` | `wifi` | Starter TCP companion using shared WiFi settings |
| `repeater_companion/` | `ble` | Starter repeater and companion sharing one radio |
| `repeater_remote_admin/` | none | Starter repeater with password-gated admin commands |

App configs created by your code are scoped to your app id under
`/config/apps/<id>/`, so they do not collide with other apps. Use
`mesh.app_config_dir()` for files in that directory, or
`mesh.app_config_dir("name")` for a named config directory. Keep app
documentation in a top-level `README.md`; `tools/package_app.py` excludes it
from installable zips. Shared screenshots belong under `docs/images/`.

Shared WiFi credentials (`mode`, `sta_ssid`, `sta_password`, `sta_hostname`,
`ap_ssid`, `ap_password`) live in the device-global
`/config/network/config.json` and are configured in manager mode. Starter apps
do not duplicate WiFi provisioning. If an app needs the network, consume the
shared settings with `net.configure(**net.saved_config())` or
`await net.start_saved()`, or read `net.config()`; an app that needs special
behavior may still call `net.start_sta()`/`net.start_ap()` directly.

## Returning to manager mode

Manager mode is built into connected firmware and is not an installed app.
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
