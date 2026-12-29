# Bridge

Local REST, SSE, webhook and pairing service on port `8600`.

The Bridge app turns the device into a small local API server around one
headless MeshCore `Companion`. It is the device half of the
[mcmpy Home Assistant integration](https://github.com/mcmpy/homeassistant) and
can also feed scripts, webhook receivers and other external services without
MQTT.

The app owns its own Companion identity, persisted channel keys and contacts.
It never advertises automatically, exposes no TCP or BLE companion transport
and has no remote command interface. WiFi and the shared web password belong
to manager mode; the Bridge web UI on port `8600` uses the shared password and
`mcmpy_session` single sign-on cookie.

## Setup

1. Install and enable Bridge in manager mode.
2. Configure shared WiFi in manager mode. Bridge uses that network and the
   same web password as manager and the other apps.
3. Open `http://<device-ip>:8600/` and sign in with the shared web password.
4. Under **Channels** add the channels this bridge should know. Hashtag
   channels derive their key from the name; private channels need a 16 or 32
   byte hex key.
5. Under **Settings** choose which channel messages are exposed and whether
   direct messages are exposed. Both are off by default.
6. Under **Access and tokens** create a pairing code for Home Assistant or a
   scoped API token for another service.
7. In Home Assistant, install the mcmpy integration and enter the device
   address (`http://<device-ip>:8600`) and pairing code. Other services use the
   token with `Authorization: Bearer <token>`.

Use **Return to manager** to change networks, switch apps or manage firmware
and files. Shared radio settings can be changed in Bridge's Settings section.

## Address and exposure model

The API base path is `/api/v1`. Pairing and `/api/v1/openapi.json` are the
only unauthenticated endpoints. Every other endpoint requires a paired bearer
token.

Messages are only recorded and delivered to API consumers and webhooks when
their channel is in the exposure list, or when direct messages are enabled.
Other channels, direct messages and all other apps are unaffected. Removing an
exposed channel removes it from the exposure list and token and webhook
configuration never resets it to all channels.

Tokens have scopes:

| Scope | Allows |
| --- | --- |
| `read` | status, preferences, channels, contacts and event reads and SSE |
| `send` | sending channel messages and direct messages |
| `manage` | changing preferences, channels and contacts through the API |

The Bridge web UI manages pairing codes, manual tokens, webhook destinations,
settings and radio. It uses the shared manager password and SSO cookie, not
the bearer token scope rules.

## REST API

The full machine-readable definition is served at `/api/v1/openapi.json` and
lives in `openapi.py` inside the app package.

| Method | Path | Scope | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/pair` | none | Exchange a pairing code for a token |
| `GET` | `/api/v1/status` | `read` | Device, node, API, capabilities and token status |
| `GET` | `/api/v1/preferences` | `read` | Channel allowlist and DM exposure |
| `PUT` | `/api/v1/preferences` | `manage` | Set channel allowlist and DM exposure |
| `GET` | `/api/v1/channels` | `read` | List configured channels |
| `POST` | `/api/v1/channels` | `manage` | Add a channel |
| `DELETE` | `/api/v1/channels/{name}` | `manage` | Remove a channel by percent-encoded name |
| `GET` | `/api/v1/contacts` | `read` | List contacts |
| `POST` | `/api/v1/contacts` | `manage` | Add a contact with a 64 hex public key |
| `DELETE` | `/api/v1/contacts/{pubkey}` | `manage` | Remove a contact by public key |
| `POST` | `/api/v1/messages` | `send` | Send a channel message or direct message |
| `GET` | `/api/v1/events?since=N` | `read` | Read buffered events after a cursor |
| `GET` | `/api/v1/events/stream?since=N` | `read` | Server-Sent Events stream |
| `GET` | `/api/v1/openapi.json` | none | OpenAPI 3.1 document |

### Pairing

The Bridge UI creates a short-lived 8-character pairing code, valid for five
minutes and usable once. Configure the client name and scopes. Pairing attempts
are rate limited and codes are held in RAM only, so a reboot invalidates them.

`POST /api/v1/pair` with `{"code": "ABCD1234"}` returns:

```json
{
  "ok": true,
  "token_id": "t1",
  "token": "mcb_...",
  "name": "Home Assistant",
  "scopes": ["read", "send", "manage"]
}
```

The token is shown once. Only its SHA-256 hash is stored in the app state.
Tokens are listed in the web UI with scopes, creation time and last use, and
can be revoked immediately.

### Messages

`POST /api/v1/messages` accepts either:

```json
{"kind": "channel", "channel": "#local", "text": "hello"}
```

or:

```json
{"kind": "dm", "contact": "64-CHAR-PUBLIC-KEY-HEX", "text": "hello"}
```

Optional `sender_name` overrides the channel sender prefix. Optional
`idempotency_key` returns the previous result with `"duplicate": true` instead
of sending again. Text is checked against the MeshCore 160-byte wire budget,
including the channel sender prefix. Unknown channels and contacts return
HTTP 404; invalid text or scopes return 400 or 403.

### Events

Events are kept in a bounded RAM ring of 256. Each event has a monotonic `seq`,
a `type`, a UTC `time` and a `data` object. The current event stream generation
is random per boot, so clients detect a device reboot and reset their cursor.

Event types:

- `message`: exposed inbound channel or direct message with message ID, sender,
  text, pubkey, contact name, channel, hops, path, SNR, RSSI, route and
  timestamps.
- `message_sent`: accepted or rejected outbound send with message ID, target,
  text, sender and token ID.
- `advert`: verified advert metadata with pubkey, name, type, location,
  features and sender timestamp.
- `contact`: contact added or removed.
- `channel`: channel added or removed.

`GET /api/v1/events?since=N&limit=64` returns `generation`, `events`, `next`,
`gap` and `dropped`. If the client cursor is older than the retained ring,
`gap` is true and the oldest retained events are returned. `GET
/api/v1/events/stream?since=N` serves the same events over SSE with keepalive
comments. Events are RAM-only and never written to flash.

## Webhooks

The web UI manages up to eight webhook destinations. Each destination has a
name, URL, event filter, signing secret, TLS verification switch and enabled
state. Matching events are copied into a bounded RAM queue and delivered by a
worker as JSON POSTs. Failed deliveries retry up to four attempts with
backoff. Delivery counters, last error and a bounded delivery log live in RAM.

The webhook body is:

```json
{
  "id": "<generation>:<seq>",
  "type": "message",
  "time": "2027-01-15T08:00:00Z",
  "device": {"pubkey": "...", "name": "Bridge"},
  "data": {}
}
```

Headers include `X-mcmpy-Event`, `X-mcmpy-Timestamp` and
`X-mcmpy-Signature: sha256=<hex>`, where the signature is HMAC-SHA256 over
`<timestamp>.<raw body>` using the destination secret. TLS verification is on
by default and may be disabled only per webhook with an explicit warning in
the UI. Secrets are write-only and never returned by the state API.

## Limits and security

- LAN HTTP with bearer tokens and pairing codes is the v1 transport. There is
  no TLS server on the app endpoint. Use it on a trusted LAN or place it behind
  a trusted reverse proxy.
- Pairing codes expire after five minutes, are single use and are rate
  limited. Tokens can be revoked at any time.
- Message events, direct messages and webhook events are opt-in. Message
  content is never persisted by the Bridge app.
- Alerts and diagnostics are read-only; reboot, firmware and manager actions
  remain in manager mode. Contact and channel management are available through
  the API with the `manage` scope.
- Webhook delivery queue, event ring, pairing codes, idempotency cache and
  delivery log are RAM-only. Node identity, channels, contacts, exposure
  preferences, hashed tokens and webhook destinations persist under the app
  config directory.
- CPython tests and the unix MicroPython smoke test cover pairing, tokens,
  scopes, contacts/channels, events, OpenAPI, webhooks and the web UI.
  Real-device WiFi, TLS webhook connectivity and on-air radio behavior still
  require validation on the target board.
