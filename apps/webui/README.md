# WebUI app

The WebUI app turns a connected mcmpy board into an offline MeshCore control
panel for a repeater, its radio settings, companions, messaging and live packet
activity. It runs a small HTTP server on port `8080` and is installed from
manager mode.

Shared WiFi mode and credentials are configured in manager mode under
**Device -> WiFi**. The WebUI uses those saved network settings, including
STA-only fallback AP and reconnect behavior, and does not duplicate WiFi
provisioning.

## Screenshots

### Overview

<p align="center">
  <img src="../../docs/images/webui/overview.png" alt="WebUI Overview dashboard and device status" width="760">
</p>

Shows the repeater identity and stats, effective radio settings and RF health,
companions and BLE state, traffic history, storage, free heap, WiFi status and
quick device actions including **Return to manager**.

### Repeater

<p align="center">
  <img src="../../docs/images/webui/repeater.png" alt="WebUI Repeater settings and advert controls" width="760">
</p>

Edit the repeater name, position, owner info, guest and read-only passwords,
advert intervals, path hash mode and admin password. Field changes apply
immediately. The repeater core owns periodic adverts; buttons here send
zero-hop or flood adverts and run neighbour discovery.

### Conversations

<p align="center">
  <img src="../../docs/images/webui/conversations.png" alt="WebUI Conversations view with channel and direct messages" width="760">
</p>

Chat over channels and direct contacts from the browser. The WebUI observes
messages without draining companion inboxes, so TCP and BLE companion clients
still receive them. Browser history is mirrored in local storage per device and
survives page reloads without storing messages on the device.

### Monitor

<p align="center">
  <img src="../../docs/images/webui/monitor.png" alt="WebUI packet monitor with live packet table" width="760">
</p>

Inspect the bounded RX/TX packet ring with payload type, route, hops, SNR,
RSSI, path and packet hash. Click a packet to see decoded payload and raw hex.
The page also summarizes recent adverts and device errors.

### Companions

<p align="center">
  <img src="../../docs/images/webui/companions.png" alt="WebUI Companions view with TCP and BLE endpoints" width="760">
</p>

Manage companion nodes sharing the one radio: add or remove companions, change
their TCP port or advert type, send adverts, update a BLE PIN and choose which
single companion is exposed over BLE. Topology changes save and apply on
reboot.

## Other sections

- **Radio**: device-wide frequency, bandwidth, spreading factor, coding rate,
  TX power, preamble and TX duty cycle, with RF health diagnostics.
- **Mesh**: per-node channels, regions, contacts with learned routes,
  zero-hop neighbours and repeater ACL clients.
- **Diagnostics**: flood path discovery and direct traces with per-hop SNR.
- **Terminal**: run the selected node CLI commands from the browser.
- **Network**: read-only WiFi status, NTP clock sync, topology backup
  export/import, optional WebUI HTTP Basic password and device power controls.

## Configuration and storage

Desired topology lives in `/config/apps/webui/state.json`, including the
repeater switch, companion list, BLE pick, WebUI password and setup flag. Node
configs and learned state live under `/config/apps/webui/<name>/` because the
app runs in its own config scope. Shared network settings live in the global
`/config/network/config.json` managed by manager mode.

The C kernel owns a fixed pool of node slots, so adding or removing companions,
changing a companion port or BLE selection, toggling the repeater and changing
the WebUI password or setup state apply as described in the page. Topology
changes show a reboot banner and require a reboot.

The app applies the shared WiFi mode and credentials through
`net.start_saved()`. STA modes join with hostname `mcmpy-webui`; STA-only keeps
the configured setup access point (`mcmpy-manager` / `mcmpy-setup` by default)
available while the home network is unavailable and turns it off after
joining. AP modes run the setup access point, so the UI stays reachable at
`http://192.168.4.1:8080/` when the AP is active.

## Install

From manager mode, open **Apps**, choose **Install app** and select
`mcmpy-app-webui-<version>.zip`. Activate it, reboot, then open
`http://<device-ip>:8080/`. Use the Device card's **Return to manager** action
to switch apps or manage files.

Package a local checkout with:

```bash
tools/package_app.py apps/webui
```

The app manifest declares the `wifi` feature. The app source uses the shared
`mcmpy` SDK and is compatible with MicroPython; see
[docs/user-guide.md](../../docs/user-guide.md) and
[docs/api.md](../../docs/api.md) for the manager and SDK guides.
