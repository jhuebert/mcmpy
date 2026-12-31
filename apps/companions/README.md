# Companions app

The Companions app manages multiple MeshCore companion nodes on one ESP32
mcmpy board: create, edit and remove companions, choose TCP ports and the BLE
slot, set BLE PINs, send adverts and back up the app state plus companion
configs. Day-to-day companion use such as messaging, contacts, channels, path
discovery and traces belongs in a MeshCore client connected over TCP or BLE.

The UI listens on port `8100` and uses the shared WiFi settings from manager
mode. Companion TCP endpoints use the app's port block `8101-8199`; a new
companion defaults to the next free port in that range. Headless companions
use port `0`.

## Screenshots

### Companions

<p align="center">
  <img src="../../docs/images/companions/companions.png" alt="Companions manager with configured companions, endpoints and BLE selection" width="760">
</p>

### Backup

<p align="center">
  <img src="../../docs/images/companions/backup.png" alt="Companions manager backup and restore page" width="760">
</p>

## What it covers

- **Companions**: companion cards with live/pending/unavailable badges, TCP
  port or headless mode, BLE slot, role, read-only and secrets flags, public
  key copy, edit, remove, zero-hop and flood adverts, BLE PIN, add companion
  and the single BLE companion picker.
- **Backup**: download or import a complete JSON backup of the Companions app:
  manager state plus every companion config directory, including identities,
  keys, contacts, channels, settings, adverts, ACL and BLE secrets. Backups
  contain secrets, so treat them like passwords. Import replaces the app
  config tree and applies after a restart.

The app has no messaging, contacts, channels, regions, neighbours, routes,
traces, path discovery, console, clock sync, access or power screens. Those
stay in the SDK, companion protocol, Repeater app and client apps. The shared
web password is managed in manager mode; the account menu keeps appearance,
return to manager and sign out.

## Companion cap and ports

The app does not enforce the old 5 or 6 companion limit. TCP ports stay inside
`8101-8199` and new companions default to the next free port. Kernel and
radio-loop node capacity grows dynamically within available RAM; if companion
node creation fails at startup, that companion is marked unavailable with the
recorded error while the rest of the app and other enabled apps keep running.

## State and persistence

Companion topology, BLE selection and the next companion id live in
`/config/apps/companions/state.json`. Companion node configs live under
`/config/apps/companions/<name>/` and hold identities, contacts, channels and
node settings. The app backup includes both the manager state and all files
under this app config directory, excluding temporary files. Importing a backup
stops live nodes immediately, replaces the app config tree and requires a
restart to load the restored companions.

Removing a companion stops its TCP or BLE endpoint immediately and erases its
saved node config directory, including identity, contacts and channels. This
cannot be undone and the delete confirmation says so. Shared radio settings
live in `/config/radio/config.json` and are managed in manager mode. Fresh
state starts with an empty companion list. Existing WebUI data under
`/config/apps/webui/` is not migrated.

## Access, WiFi and ports

Manager mode owns the shared web password. Apps read it through `mesh.auth`
read-only and use the shared `mcmpy_session` SSO cookie (or an
`Authorization: Bearer <token>` header for non-browser clients). With no
password set, the app runs in open access and shows a warning. Signing out
clears the shared cookie for all apps on this host. WiFi credentials and mode
come from `/config/network/config.json` and are configured in manager mode;
the app does not duplicate provisioning or override the saved hostname.

| Service | Port |
|---|---:|
| Companions app UI | `8100` |
| Companion TCP endpoints | `8101-8199` |

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-companions-1.0.0.zip`. Enable it, restart, then open
`http://<device-ip>:8100/`. Use **Return to manager** from the sidebar or
account menu.

Package a local checkout with:

```bash
tools/package_app.py apps/companions
```