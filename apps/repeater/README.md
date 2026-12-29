# Repeater app

The Repeater app turns an ESP32 mcmpy board into a focused repeater station
console. Enabling the app always creates and runs the device's single
`Repeater` node. The offline web UI listens on port `8000` and uses the shared
WiFi settings from manager mode. It is a standalone app and can run alongside
the Companions and Bot apps.

## Screenshots

### Home

<p align="center">
  <img src="../../docs/images/repeater/home.png" alt="Repeater Home with radio activity, forwarding stats and quick actions" width="760">
</p>

### Traffic

<p align="center">
  <img src="../../docs/images/repeater/traffic.png" alt="Repeater Traffic view with live packet stream and packet inspector" width="760">
</p>

### Configure

<p align="center">
  <img src="../../docs/images/repeater/configure.png" alt="Repeater identity and forwarding configuration" width="760">
</p>

### Filters

<p align="center">
  <img src="../../docs/images/repeater/filters.png" alt="Per-node filtering policies and recent decisions" width="760">
</p>

## What it covers

- **Home**: attention items, RX/TX history, device radio summary, forwarding
  counters, storage and quick actions.
- **Network**: repeater contacts, neighbours, regions, ACL clients, routes and
  direct traces.
- **Traffic**: live `DEVICE_RX`/`DEVICE_TX` packet ring with type and route
  filters, packet inspector, advert history, RF context pulse chart and
  recorded errors. The packet ring is bounded RAM only.
- **Configure**: identity and position with browser geolocation fill, advert
  location policy, zero-hop and flood advert intervals, path hash mode,
  forwarding and login switches, multi-ACK and access passwords; the per-node
  JSON policy editor with relay rules, responder policies, adaptive services
  (`advert_limiter`, `spam`, `dead_pair`), validation before apply and recent
  decision records; device-wide radio settings (frequency, bandwidth, SF, CR,
  TX power, preamble 0 = automatic, TX duty cycle); owner console; read-only
  WiFi status; manager-managed access and sign-in status; backup/restore; and
  restart/return to manager.

The repeater never exposes messaging, channels or channels-based chat. Contact
entries, regions, neighbours, ACL and traces are available on the repeater
scope.

## State, radio and policies

Desired app state lives in `/config/apps/repeater/state.json` and the repeater
node config lives under `/config/apps/repeater/repeater/`. Radio settings are
device-wide in `/config/radio/config.json` and are shared with the Companions
app; both apps can edit them, and changes apply immediately. Filter documents
are stored under `/config/apps/repeater/filters/<node_id>.json` and apply while
the app is active even when no browser is connected.

Fresh state creates the repeater node immediately. First-run setup offers
naming it and setting its identity. Existing WebUI data under
`/config/apps/webui/` is not migrated.

## Access, WiFi and ports

Manager mode owns the shared web password. Apps read it through `mesh.auth`
read-only and use the shared `mcmpy_session` SSO cookie. With no password set,
the app runs in open access and shows a warning. Signing out clears the shared
cookie for all apps on this host. WiFi credentials and mode come from
`/config/network/config.json` and are configured in manager mode; the app does
not duplicate provisioning or override the saved hostname.

| Service | Port |
|---|---:|
| Repeater app UI | `8000` |

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-repeater-1.0.0.zip`. Enable it, restart, then open
`http://<device-ip>:8000/`. Use **Return to manager** from the sidebar, account
menu or Configure -> Power and manager.

Package a local checkout with:

```bash
tools/package_app.py apps/repeater
```

This compiles `main.py` to `main.mpy` and stores `index.html`, `style.css` and
`app.js` as precompressed static assets; fonts and the favicon stay plain.
