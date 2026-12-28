# WebUI app

The WebUI app turns an ESP32 mcmpy board into an offline MeshCore station
console for a repeater, its radio settings, companions, messaging, traffic and
configuration. It runs a small HTTP server on port `8080` and is installed from
manager mode. Fresh state starts with the repeater disabled and no companions:
first-run setup offers enabling the repeater (restart, then identity setup) or
adding a companion. Repeaters never expose messaging, channels or contacts.

Version `2.0.0` is a ground-up redesign as a calm field instrument. It is
phone-first for daily operation and complete on desktop, with a light-first
canvas and a dedicated night palette. Instrument Sans and IBM Plex Mono are
bundled locally under `fonts/` (SIL Open Font License); every asset is served
from the device and the page makes no external or CDN requests.

Shared WiFi mode and credentials are configured in manager mode under
**Device -> WiFi**. The WebUI uses those saved network settings, including
STA-only fallback AP and reconnect behavior, and does not duplicate WiFi
provisioning. Its **WiFi status** section is read-only.

## Screenshots

### Home

<p align="center">
  <img src="../../docs/images/webui/home.png" alt="WebUI Home dashboard with radio activity, device radio summary, nodes and companion inboxes" width="760">
</p>

The Home destination shows station attention items (pending restart, first-run
setup, unsynced clock, open access, recorded errors, pending nodes), RX/TX
history, device radio settings and RF health, nodes on the shared radio with
stats and companion inbox counts, storage and browser mirror counts, plus quick
actions for advert, neighbour discovery, clock sync, advanced console and
setup. Messages links and companion inbox rows appear only for companions.

### Network

<p align="center">
  <img src="../../docs/images/webui/network.png" alt="WebUI Network contacts split view with contact route and actions" width="760">
</p>

Network carries per-node mesh collections under one app-level node scope bar:
Contacts with a mobile-friendly list and detail split view (public key, route
chain, hash width, last seen and actions) and Channels for companions,
Neighbours and Regions for both kinds, Repeater ACL clients, and Routes and
traces with direct traces and companion path discovery.

### Messages

<p align="center">
  <img src="../../docs/images/webui/messages.png" alt="WebUI Messages conversation list and channel chat with metadata" width="760">
</p>

Chat over companion channels and direct DMs to companion chat contacts
(contact type client) from the browser. Repeater, room server, sensor and
unknown contacts are excluded from direct conversations. Repeaters show a
companion-only notice with a switch action instead of conversations.
The WebUI observes messages without draining companion inboxes, so TCP and BLE
companion clients still receive them. Conversation list with favorites, mute,
search and unread badges; searchable message pane; drafts per conversation;
byte-aware composer; click a sender name to insert a mention; hop, path, SNR
and ACK metadata; browser notifications; mark read and clear browser history.
Browser date and time displays follow the user's locale and timezone while
device and wire timestamps remain UTC. History is mirrored in browser
`localStorage` per station so it survives page reloads and device reboots
without storing messages or packets on the device.

### Traffic

<p align="center">
  <img src="../../docs/images/webui/traffic.png" alt="WebUI Traffic view with RF context, live packet stream and packet inspector" width="760">
</p>

Traffic combines the live packet stream (RX/TX, type, route, hops, SNR/RSSI,
path, hash), type and route filters, stream pause, and a packet inspector with
payload and raw hex. The metric band, RF context pulse chart, recent adverts
and recorded device/node errors complete the diagnostics view.

### Configure

<p align="center">
  <img src="../../docs/images/webui/configure.png" alt="WebUI Configure repeater identity and forwarding settings" width="760">
</p>

Configure groups station setup into focused sections:

- **Radio**: device-wide frequency, bandwidth, spreading factor, coding rate,
  TX power, preamble (0 = automatic) and TX duty cycle (default 50%, matching
  upstream MeshCore), with RF health diagnostics. Saved values apply to the
  hardware immediately.
- **Repeater**: identity and position with browser geolocation fill, advert
  location policy, zero-hop and flood advert intervals in hours, path hash
  mode, forwarding and login switches, multi-ACK, passwords, plus zero-hop or
  flood advert now and neighbour discovery.
- **Companions**: configured chat companion cards with role, endpoint, BLE
  state, pending inbox and pending-restart badges; manual add/edit/remove,
  per-companion flood advert, live BLE PIN, and the single companion BLE picker.
  An empty list is the default state. Companions are always chat nodes with
  fixed default idle timeout and heartbeat; timing and advert type are not
  user options.
- **Advanced console**: the selected node CLI (`node.run_command`) with quick
  commands, output tracked per node and node scope in the app-level bar.
- **WiFi status**: read-only shared network view with a **Return to manager**
  path for provisioning.
- **Security**: the shared WebUI password, session behaviour and open-access
  state.
- **Backup**: redacted or with-secrets topology export and import.
- **Power and manager**: station restart with pending-change summary, return
  to manager, and boot/hardware details.

Radio and repeater forms stage edits with a sticky change bar showing the
unsaved count, **Discard** and **Apply changes**. Structural changes
(companion add/edit/remove of endpoint or role, BLE selection, repeater enable
state, backup import) set a global **Restart needed** state with a restart
summary listing what will change. Leaving a dirty form asks before discarding
edits.

A command palette (`Ctrl+K` or `Cmd+K`) jumps between pages, sections, node
scopes and actions.

## Access and sign-in

One shared WebUI password protects the console. When a password is set, the
browser shows a formatted sign-in screen and stores a temporary session token
in `sessionStorage`; the token is sent on every API and SSE request as
`X-Mcmpy-Session`. Sessions slide forward on use and expire after 12 hours of
inactivity, when the station restarts, when you sign out, when the password
changes, or when a backup is imported. Up to 12 sessions are kept; five failed
sign-in attempts lock sign-in for 30 seconds. Static assets stay public so the
sign-in page can load.

With no password set, the console opens directly and identifies open access
with a warning on Home and in Configure -> Security. Setting a password returns
a fresh token for the current browser and signs out other sessions. Clearing
the password restores open access. First-run setup can set the WebUI password
and returns the active session token.

HTTP Basic Auth from version `1.0.0` is removed. API and SSE requests require
`X-Mcmpy-Session` when a password is set.

## Configuration and storage

Desired topology lives in `/config/apps/webui/state.json`, including the
repeater switch, companion list, BLE pick, WebUI password and setup flag. Fresh
state disables the repeater and starts with an empty companion list; existing
saved state and companion entries are preserved. Node configs and learned state
live under `/config/apps/webui/<name>/` because the app runs in its own config
scope. Shared network settings live in the global `/config/network/config.json`
managed by manager mode.

The C kernel owns a fixed pool of node slots, so adding or removing companions,
changing a companion port or BLE selection, toggling the repeater and changing
topology apply on restart. The page shows the global restart state and summary
after such a change, and polls the device back online after a restart. Removing
a companion clears `ble_id` if it pointed at it and keeps its saved
`/config/apps/webui/<name>/` identity on flash. WiFi passwords are never
returned by the API.

The app applies the shared WiFi mode and credentials through
`net.ensure_started()`. STA modes join with hostname `mcmpy-webui`; STA-only keeps
the configured setup access point (`mcmpy-manager` / `mcmpy-setup` by default)
available while the home network is unavailable and turns it off after
joining. AP modes run the setup access point, so the UI stays reachable at
`http://192.168.4.1:8080/` when the AP is active.

## Breaking changes in 2.0.0

This release is a deliberate breaking change for the frontend and API. Device
data is preserved: repeater and companion identities, keys, contacts,
channels, node configs and the configured WebUI password are left intact.

- The ten tab layout is replaced by five destinations: Home, Network, Messages,
  Traffic and Configure. Every previous capability remains, including the
  advanced node console and all diagnostics.
- Browser-local mirror keys move from the version 1 layout to `mcmpy-webui:v2:*`
  and the prior token/theme keys are replaced by the sign-in session storage.
  Old browser-local mirror data is intentionally not migrated; it may be
  cleared. Device state is not affected.
- HTTP Basic Auth is removed. API and SSE routes require a session token in
  `X-Mcmpy-Session` when the shared password is set. New `/api/session` GET,
  POST and DELETE routes handle sign-in status, login and sign-out.
- `POST /api/security` and `POST /api/setup` now return the active `token` when
  they set a password and invalidate previous sessions. Backup import
  invalidates sessions. `device.reboot_required` reports pending structural
  changes.

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-webui-2.0.0.zip`. Activate it, restart, then open
`http://<device-ip>:8080/`. Use **Return to manager** from the sidebar, account
menu or Configure -> Power and manager to switch apps or manage files.

Package a local checkout with:

```bash
tools/package_app.py apps/webui
```

This compiles `main.py` to `main.mpy` for the installable zip; pass `--no-mpy`
to keep the source file. The manifest `files` list is explicit and marks
`index.html`, `style.css` and `app.js` with `"compress": true`, so the
installed app stores and serves those as `.gz` files with
`Content-Encoding: gzip`; fonts and the favicon stay plain. Static responses
carry content ETags and `Cache-Control: public, no-cache`, so unchanged assets
are revalidated with `304 Not Modified`. The app source uses the shared
`mcmpy` SDK and runs on MicroPython; see [docs/user-guide.md](../../docs/user-guide.md) and
[docs/api.md](../../docs/api.md) for the manager and SDK guides.


## Filters

Configure > Filters edits per-node policy documents stored in the app config
directory under `filters/<node_id>.json`. Each document contains an optional
relay policy, ordered responder policies and adaptive service settings
(`advert_limiter`, `spam`, `dead_pair`). Policies apply while the WebUI app is
active even when no browser is connected, and validate/compile before replacing
the active revision. The panel shows recent local decision records. Matching
and MicroPython `re` validation stay on the node; the browser only edits JSON.
