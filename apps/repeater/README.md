# Repeater app

The Repeater app turns an ESP32 mcmpy board into a focused relay filter
console. Enabling the app always owns the device's single `Repeater` node,
because relay filtering needs that node's forwarding stage. The offline web UI
listens on port `8000` and uses the shared WiFi settings from manager mode.

Standard repeater configuration belongs to MeshCore clients: position,
forwarding, advert schedule, regions, neighbours and ACL. This app owns the
basic station setup that is useful on first run (name, public key, admin
password and manual adverts) plus relay rules, automatic protections, filter
channel keys and the local packet outcome log.

## Screenshots

### Repeater

<p align="center">
  <img src="../../docs/images/repeater/repeater.png" alt="Repeater page with name, public key, admin password and manual adverts" width="760">
</p>

### Filters

<p align="center">
  <img src="../../docs/images/repeater/filters.png" alt="Repeater Filters with ordered rules, automatic protections and channel keys" width="760">
</p>

### Packets

<p align="center">
  <img src="../../docs/images/repeater/packets.png" alt="Repeater Packets table with outcomes and matched rules" width="760">
</p>

## What it covers

- **Repeater**: node name, read-only public key with copy, admin password
  change (write-only) and manual zero-hop or flood advert buttons. Each field
  or action saves immediately.
- **Filters**: manual rules checked top to bottom, first match wins, with drop
  and allow actions, an apply switch and monitor-only mode. The rule editor
  covers payload types, route, hop, length, SNR and RSSI ranges, path hash
  chains with position and hop width, source hashes, filter channels and
  channel hash, regions, sender and text regexes, probability and throttle.
  Rule cards show per-rule match counts and support reordering, editing,
  duplicating and deletion. Changes apply immediately as one validated
  revision.
- **Automatic protections**: advert limiter (one advert per origin per window
  in hours) and dead-pair backoff, each with its own switch and counters.
- **Channels for content rules**: keyed channels stored inside the filter
  document. They decrypt relay traffic for sender and text rules without
  adding channels to the repeater node. Hashtag names derive their key.
- **Packets**: a slim bounded RAM log of received frames with type, route,
  hops, SNR, decoded channel/sender/text when filter keys decrypt it, relay
  outcome and matched rule or service. Outcomes cover Forwarded, Blocked,
  Local, Duplicate and Transit. The log resets on restart.

The app has no node selector, traffic inspector, advanced console, network
tabs, setup wizard or station settings editor.

## State

Filter rules, protections, channel keys and the app's revision live in
`/config/apps/repeater/filters.json`. The repeater node config stays under the
repeater app scope. Filters apply while the app is active, with or without a
browser connected. Match counters and the packet log are RAM-only. There is no
legacy state file or migration from older filter documents.

## Access, WiFi and ports

Manager mode owns the shared web password. Apps read it through `mesh.auth`
read-only and use the shared `mcmpy_session` SSO cookie (or an
`Authorization: Bearer <token>` header for non-browser clients). With no
password set, the app runs in open access. WiFi credentials and mode come from
`/config/network/config.json` and are configured in manager mode.

| Service | Port |
|---|---:|
| Repeater app UI | `8000` |

## API

The app exposes a small single-repeater API:

- `GET /api/state`: station summary, name, public key, admin default flag,
  errors and packet count
- `POST /api/repeater`: partial name or admin password update
- `POST /api/advert`: send a zero-hop or flood advert
- `GET /api/packets[?after=N]`: incremental packet outcome log
- `GET /api/filters`: document, revision, channels, regions and counters
- `PUT /api/filters`: replace the document with an expected `revision`
- `POST /api/filters/reset`: reset rules, protections, channels and counters
- `POST /api/filters/stats/reset`: reset match counters
- `POST /api/filters/channels` and `DELETE /api/filters/channels`: manage
  filter-owned channel keys

Shared session, reboot and manager routes come from `WebApp`.

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-repeater-1.0.0.zip`. Enable it, restart, then open
`http://<device-ip>:8000/`. Use **Return to manager** from the profile menu.

Package a local checkout with:

```bash
tools/package_app.py apps/repeater
```
