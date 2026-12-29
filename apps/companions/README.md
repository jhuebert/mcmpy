# Companions app

The Companions app manages multiple MeshCore companion nodes on one ESP32
mcmpy board, with messaging, BLE selection, TCP endpoint ports, contacts,
channels, routes, radio settings and a local offline web UI. It is a standalone
app and can run alongside the Repeater and Bot apps.

The UI listens on port `8100` and uses the shared WiFi settings from manager
mode. Companion TCP endpoints use the app's port block `8101-8199`; a new
companion defaults to the next free port in that range. Headless companions
use port `0`.

## Screenshots

### Home

<p align="center">
  <img src="../../docs/images/companions/home.png" alt="Companions Home with configured companions, radio summary and inboxes" width="760">
</p>

### Network

<p align="center">
  <img src="../../docs/images/companions/network.png" alt="Companions Network contacts and routes view" width="760">
</p>

### Messages

<p align="center">
  <img src="../../docs/images/companions/messages.png" alt="Companions Messages channel chat" width="760">
</p>

### Configure

<p align="center">
  <img src="../../docs/images/companions/configure.png" alt="Companions Configure companion cards and BLE selection" width="760">
</p>

## What it covers

- **Home**: attention items, companion cards with endpoint, BLE, inbox and
  live state, inbox summary, device radio summary, storage and quick actions.
- **Network**: per-companion contacts, channels (hashtag and private PSK),
  neighbours, regions, routes and path discovery/direct traces.
- **Messages**: channel and direct chats to chat/client contacts with favorites,
  mute, search, drafts, byte-aware composer, click-to-mention, hop/path/SNR
  and ACK metadata, browser notifications, mark read and browser-local history
  mirror. The app observes messages without draining companion inboxes, so
  TCP/BLE clients still receive them.
- **Configure**: companion cards with add/edit/remove, endpoint port, role,
  read-only and secrets flags, pending restart and node-limit state, manual
  advert, BLE PIN; the single BLE companion picker; radio settings; owner
  console per companion; read-only WiFi status; manager-managed access and
  sign-in status; backup/restore; and restart/return to manager.

The app is focused on companion duties. It has no Traffic packet view and no
filter/policy editor. Those live in the Repeater app.

## Companion cap and ports

The app does not enforce the old 5 or 6 companion limit. TCP ports stay inside
`8101-8199` and new companions default to the next free port. The current
firmware kernel has a fixed shared node pool; if companion node creation fails
at startup, that companion is marked unavailable with the recorded error while
the rest of the app and other enabled apps keep running. A later kernel
follow-up will make node capacity dynamic and lazy for larger deployments.

## State and persistence

Companion topology, BLE selection and setup flag live in
`/config/apps/companions/state.json`. Companion node configs and learned
identities/contacts/channels live under `/config/apps/companions/<name>/`.
Endpoint, role, BLE and topology edits require a restart; names, BLE PIN and
companion contents apply live. Radio settings are device-wide in
`/config/radio/config.json` and are shared with the Repeater app; both apps
can edit them. Fresh state starts with an empty companion list and add
onboarding. Existing WebUI data under `/config/apps/webui/` is not migrated.

## Access, WiFi and ports

Manager mode owns the shared web password. Apps read it through `mesh.auth`
read-only and use the shared `mcmpy_session` SSO cookie. With no password set,
the app runs in open access and shows a warning. Signing out clears the shared
cookie for all apps on this host. WiFi credentials and mode come from
`/config/network/config.json` and are configured in manager mode; the app does
not duplicate provisioning or override the saved hostname.

| Service | Port |
|---|---:|
| Companions app UI | `8100` |
| Companion TCP endpoints | `8101-8199` |

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-companions-1.0.0.zip`. Enable it, restart, then open
`http://<device-ip>:8100/`. Use **Return to manager** from the sidebar, account
menu or Configure -> Power and manager.

Package a local checkout with:

```bash
tools/package_app.py apps/companions
```
