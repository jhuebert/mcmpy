# Companion Client app

The Companion Client app is a chat-first browser client for companions that
are already exposed on the same mcmpy device. It talks to a companion through
an in-process session rather than opening a TCP or BLE connection. The app owns
no node, stores no client state and has no dependency on the Companions app.

The UI listens on port `8700` and uses the shared WiFi settings from manager
mode. Open `http://<device-ip>:8700/` after enabling the app. The interface uses
the shared offline web UI foundation: system fonts, responsive navigation,
topbar profile menu for **Open launcher**, **Restart station**, **Return to
manager** and **Sign out**, sign-in flow, dialogs, toasts and the shared
`mcmpy_session` cookie.

## Choosing a companion

The picker lists live companion nodes that expose TCP, BLE or both. A companion
with both transports appears once. A headless companion with neither transport
is not listed, and a room server is never opened as a conversation.

A port is shown for TCP companions but is not the identity used by the bridge.
The SDK returns each endpoint's public key and opens the session by that key.
The bridge uses the companion's configured role and ACL: read-only and
no-secrets companions keep those restrictions.

The companion has one client slot across TCP, BLE and local sessions. Connecting
from this app disconnects an active phone or other client, and another browser
tab takes over from the first. A disconnected tab keeps the slot for a short
reconnect grace period, then releases it. Selecting another companion or closing
the tab releases the old bridge.

## What it covers

- **Chats**: direct messages with chat contacts and channel conversations,
  message delivery status, per-tab unread markers, muting, drafts and search
  within loaded messages.
- **Contacts**: list, details, manual add, advert import/export, sharing, path
  display, path reset and path discovery. Room server contacts stay visible with
  their type and have no room login or conversation action.
- **Channels**: view, add, edit and remove the 40 companion channel slots, then
  open a channel conversation.
- **Repeaters**: login, logout and a remote CLI console. There is no repeater
  settings, statistics or ACL dashboard.
- **Map**: browser-loaded OpenStreetMap tiles for this node and contacts with
  positions, plus coordinates and external map links. The mcmpy node makes no
  map or internet request.
- **Device and settings**: identity, advert and position, radio parameters,
  TX power, clock, BLE PIN, device parameters, auto-add, path hash mode, tuning,
  flood scopes, custom variables, battery, storage and statistics. The companion
  CLI, private key export/import, raw packet sending, reboot and factory reset
  live in the advanced section. Writes need a writable companion session.

Client state includes contacts shown in the UI, messages, drafts, unread marks,
mutes, search text, map selection, settings forms and CLI output. It lives only
in the tab and disappears on reload. The client deliberately has
no message history persistence, favorites, contact groups, message reactions,
inline replies, image messages or translation.

Ordinary client commands still change companion-owned state. Contacts, channels,
radio settings, names and keys changed through the client persist on the
companion because those are companion protocol operations, not app storage.

## Backend and state

`POST /api/bridge` creates a pending bridge for a listed public key. Opening
`GET /api/bridge/<token>/events` starts the in-process companion session and
streams raw outbound companion payloads as SSE events. `POST` to
`/api/bridge/<token>/send` relays inbound payloads, up to 16 frames of 176 bytes
each. The browser implements the companion protocol codec in `client.js`; the
backend never parses contacts, messages or settings.

The bridge buffer is bounded to 128 frames. Slow consumers close with a visible
error instead of silently losing frames. Bridge tokens, buffers and sessions
are RAM-only and disappear on restart. The app writes no config or node files.

The shared manager password and SSO cookie gate the app. Companion role and ACL
rules apply after sign-in. With no manager password set, the app runs in open
access. Transport protections such as TCP TLS and BLE pairing do not apply to
the in-process hop. The backend subclasses `mesh.web.WebApp`, which owns the
session, reboot, manager-mode and shared asset routes.

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-companion_client-1.0.0.zip`. Enable it, restart, then open
`http://<device-ip>:8700/`.

Package a local checkout with:

```bash
tools/package_app.py apps/companion_client
```