# Stats

Read-only device and kernel diagnostics dashboard on port `8500`.

The app owns no MeshCore node, writes no config and exposes no mutating
controls. It runs beside other enabled apps and shows aggregate diagnostics
across the active kernels on the device.

## Setup

1. Install and enable Stats in manager mode.
2. Configure shared WiFi in manager mode. Stats uses that network and the
   same web password as manager and the other apps.
3. Open `http://<device-ip>:8500/` and sign in with the shared password
   (non-browser clients can use `Authorization: Bearer <token>`).
4. Use **Refresh** to reload the snapshot. The dashboard has no automatic
   polling timer.

The app uses the shared workspace and auth flow with no section navigation.
Use **Return to manager** in the profile menu to change networks, switch apps or
manage firmware and files. Manager mode remains standalone and owns device
settings.

## What it shows

- **System**: board and MCU, CPU frequency, firmware and API version, build
  date, reset cause, uptime, clock and battery voltage.
- **Memory**: MicroPython heap used, free and total, plus board PSRAM.
- **Flash and storage**: LittleFS usage and flash chip capacity.
- **Radio and link**: shared radio settings, global TX duty cycle, CAD/LBT
  state, RX power saving preset and derived awake/asleep timing, noise floor,
  CAD busy count, radio loop RX frames and dropped TX, TX queue usage and
  allocated capacity, attached kernels, last RX SNR/RSSI and TX in flight
  state.
- **Network**: shared WiFi mode, station and access point state, IP addresses,
  station SSID, RSSI and fallback state.
- **Kernel resources**: aggregate memory, table usage, allocated capacity and
  hard ceilings across active kernels for contacts, channels, KV, timers,
  events, outbound queue and dedup ring.
- **Kernel counters**: summed RX, TX and runtime counters across active
  kernels. Packet counters fan out to every node, so the sum can exceed
  observed device traffic.
- **Observed device traffic**: app-local RX/TX frame and byte totals and
  average rates observed through `DEVICE_RX` and `DEVICE_TX` since the app
  started. Counters are RAM-only and restart with the app or device.
- **Device errors**: device error ring usage, recent device-level errors and
  aggregate node error counts.

## Limits

- Diagnostics are aggregate only. There are no per-node cards, names, public
  keys or per-node error messages.
- The app has no reset actions. Kernel and traffic counters are read-only.
- Node count is RAM-bounded by the device kernel and radio loop; no fixed node
  slot count is shown.
- Shared WiFi and LoRa settings, firmware updates and the web password belong
  to manager mode.
- Simulated device services and the unix MicroPython runtime validate the API,
  aggregation and UI behaviour. Live hardware diagnostics and radio loop values
  require validation on the target board.