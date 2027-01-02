# Observer

Receive-only MeshCore packet observer with up to six independent MQTT uplinks
and a local web UI on port 8400.

The app owns a dedicated headless Companion identity. It does not expose
companion TCP or BLE transports, advertise, forward, repeat or send neighbour
discovery requests. It uses the shared headless preset: contact auto-add is
disabled, built-in RF request/control replies are ignored, and 2-byte path
hashes are the default. Packet and status documents report `"role": "companion"`
and `"repeat": false`.

## Setup

1. Install and enable Observer in manager mode.
2. Configure shared WiFi in manager mode. The observer uses that network and
   the same web password as manager and the other apps.
3. Open `http://<device-ip>:8400/` and sign in with the shared password
   (non-browser clients can use `Authorization: Bearer <token>`).
4. Set the observer name, origin, default region and broker slots. Configure
   LoRa radio settings in manager mode.
5. Add at least one broker. No broker is enabled on a fresh install.

The UI shows whether the clock, region and brokers are ready. Shared WiFi and
LoRa settings are never duplicated or edited here. Use **Return to manager**
in the profile menu to change networks, radio settings or switch apps.

## Broker slots

There are six custom broker slots. Each can be configured, enabled, disabled
or reset independently. Supported URLs are `mqtt://`, `mqtts://`, `ws://` and
`wss://`; WebSocket URLs may include a path such as `/mqtt`.

Authentication modes:

- **None** for a broker that accepts anonymous publishers.
- **Username and password** for ordinary MQTT credentials.
- **Observer JWT** for MeshCore analyzer brokers. The app signs the token with
  the observer identity, refreshes it before expiry and uses the MeshCore v1
  username format `v1_<PUBLIC_KEY>`. Audience is required; owner and email are
  optional claims.

Passwords and generated tokens are never returned by the API or displayed by
the UI. A saved password can be replaced but not read back.

The topic template defaults to `meshcore/{iata}/{device}/{type}`. It must
include `{type}`; `{iata}` and `{device}` expand to the effective region and
upper-case public key. A slot may override the default region.

TLS certificate and hostname verification is on by default. Turning it off is
an explicit per-broker choice, marked **Unverified TLS** in the UI, and does not
affect other brokers. Plain `mqtt://` and `ws://` URLs are also marked
unencrypted. Prefer `mqtts://` or `wss://`.

**Save and check** opens a temporary connection using the saved settings and
disconnects without publishing packets.

## Published documents

All timestamps are UTC with an explicit `+00:00` offset.

- `packets`: MeshCore observer PACKET JSON. RX frames include SNR, RSSI and
  score; TX frames omit RF reception fields. Direct-route paths are lower-case
  token arrays. Duplicate received frames are published, because an observer
  records what the radio heard.
- `status`: online status with identity, model, firmware and client version,
  role, repeat flag and available statistics. The client version identifies
  mcmpy rather than claiming to be MeshCore firmware.
- `neighbors`: a passive snapshot of zero-hop repeaters heard through adverts.
  It includes identity, optional name, SNR and age in the established
  `neighbors` array shape. It deliberately omits scope, query and response
  fields because no active exchange took place.

Packets are captured before node filtering at radio arrival time. The newest
`PACKET_RING` (64) frames share one RAM ring across all brokers. Each broker
has an independent cursor, so a slow or offline broker skips old frames and
counts them without delaying capture or another broker. Packets and activity
are never written to flash. Configuration, identity and broker credentials are
persisted under the app's private config directory.

Status and neighbour intervals are configurable. Broker workers wake when a
packet is captured and otherwise sleep until the next status, neighbour or
keepalive deadline, so idle uplinks do not poll. A broker reconnects with
capped exponential backoff, sends a keepalive ping, refreshes expired JWTs and
waits for a valid UTC clock before connecting. Six enabled secure brokers may
exceed available heap on smaller boards. The app does not silently disable a
slot: connection or memory failures remain visible on that broker while others
continue. Observer declares `"network": "required"` because its MQTT uplinks
need WiFi; while it runs it holds WiFi up, including when device power saving
is enabled.

## Limits

WiFi and LoRa radio provisioning, firmware updates and the shared web
password are manager features. SNMP, fault alerts, active neighbour scope
queries, raw packet publication and onboard displays are not part of this app.

Simulated brokers and the unix MicroPython runtime validate protocol, worker
and UI behaviour. Real radio capture, concurrent TLS/WebSocket heap use and
network recovery require validation on the target board.
