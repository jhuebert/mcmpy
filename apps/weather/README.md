# Weather

Channel weather forecasts, `wx [city or zip]` lookups and optional emergency
alerts on port `8700`.

The Weather app owns one headless MeshCore `Companion`, attaches to configured
channels and uses Open-Meteo forecasts and geocoding. NWS alerts are optional
and cover US locations only. No API key or MQTT broker is required. The
manifest declares `network: "required"`, so the app holds a WiFi session while
it runs, including under device power saving. Internet failures are recorded
and never post stale data.

Use the shared web password and `mcmpy_session` cookie from manager mode on
`http://<device-ip>:8700/`. WiFi, LoRa radio and firmware settings remain in
manager mode. Use **Return to manager** in the shared profile menu.

## Setup

1. Install and enable Weather in manager mode. The manifest declares
   `network: "required"`, so disable the app to stop the WiFi hold.
2. Configure shared WiFi in manager mode so the clock can synchronise and
   Open-Meteo can be reached.
3. Open `http://<device-ip>:8700/` and sign in.
4. Under **Channels** add the channels to use. Hashtag channels derive their
   key from the name; private channels need a 16 or 32 byte hex key.
5. Under **Settings** set the location (for example `Portland, OR` or
   `97035`), units, sender name, schedule channel and any alert options.
   Enabling scheduled forecasts or alerts requires a location and channel.
6. Use **Post forecast now** to verify the fetch, or send `wx 97035` on the
   configured channel.

The app creates its headless companion without a default public channel. No
channel is enabled until you add one.

## Channel commands

When **Allow wx city or zip commands** is enabled, channel messages starting
with `wx` are handled on any channel attached to the Weather companion:

| Message | Reply |
| --- | --- |
| `wx 97035` | Current conditions and today plus tomorrow for that zip or place |
| `wx Portland, OR` | Same for a geocoded place name |
| `wx` | The configured scheduled location, or help if none is set |
| `wx help` | A short usage hint |

Replies use the configured sender name prefix, so the default channel message
looks like `Weather: Lake Oswego, Oregon: now 19C clear, rain 15%; today
22/11, Sat 23/12`. Messages are fitted to the MeshCore 160-byte channel
budget, including the sender prefix. Messages from the app's own sender name
or station name are ignored to avoid loops. Direct messages are ignored.

Each sender has a 20 second command cooldown to limit API use and airtime.
Geocoding results and forecasts are cached in RAM (16 entries each, forecast
TTL 10 minutes). Geocoding falls back to Open-Meteo place search, which
matches postal codes for many places; ambiguous or missing places return a
short error behavior as configured.

## Scheduled forecasts and quiet hours

When scheduled forecasts are enabled, the app posts a digest to the schedule
channel every configured interval (300 to 86400 seconds, default 3600). The
first post happens one interval after the app starts, so a reboot does not
immediately flood the channel. Missed intervals are skipped rather than
caught up.

Quiet hours optionally suppress automatic scheduled posts. Configure start and
end hours in the location's local time (from the Open-Meteo UTC offset). Manual
**Post forecast now** ignores quiet hours. A failed fetch records the error in
the web UI and activity log and posts nothing; the next interval tries again.

## Emergency alerts

Optional alerts use the US National Weather Service API
(`api.weather.gov/alerts/active`) for the configured location. NWS alerts
cover US locations only; other locations record an API error without posting.

- Alert checks run every 120 to 3600 seconds (default 300) and only when
  alerts are enabled and a location and channel are configured.
- Choose severities from Extreme, Severe, Moderate, Minor and Unknown. The
  default is Extreme and Severe.
- The first successful check after boot, enabling alerts, changing the
  location, alert channel or severity set establishes a silent baseline of
  active alerts so a reboot does not rebroadcast every warning.
- Later checks post only new alert IDs that match the severity list and then
  remember them in a bounded RAM list of 128. The same alert is not posted
  twice. Alert messages look like `ALERT Severe: Flood Warning (Portland)`
  and fit the 160-byte channel budget.
- Alerts ignore quiet hours. **Check alerts now** queues an immediate check.
- Alert checks do not mark a baseline on failure, so recovery still baselines
  correctly and does not burst old alerts.

## Web UI

The offline web UI uses the shared mcmpy web foundation: system fonts, shared
tokens and components, responsive navigation, topbar theme control and profile
menu with **Open launcher**, **Restart station**, **Return to manager** and
**Sign out**, the shared auth flow, dialogs and polling. Radio settings are not
duplicated here; they stay in manager mode. It contains:

- **Overview**: identity, last forecast, last/next schedule and alert status,
  pending jobs, cache counts, errors and manual post/check buttons.
- **Channels**: add and remove hashtag or private channels with write-only
  private keys.
- **Activity**: bounded RAM-only list of sent replies, scheduled posts,
  alert baselines/posts, quiet-hour skips, queue drops and errors.
- **Settings**: node and sender name, location query, units, schedule and
  quiet hours, command and error-reply switches, NWS alerts and severities.

Settings, channel keys and node identity persist in
`/config/apps/weather/state.json` and the app-scoped node config. Forecasts,
geocodes, alert dedupe state, activity, timers and job queue are RAM-only.

## Network failure behavior

All internet access goes through the shared
`mcmpy.net.http_request()`/`http_get_json()` asyncio client with TLS
verification, timeouts and a response size cap. Fetches require a valid UTC
clock and run one at a time in an app-owned background task, so they never
block LoRa receive, transmit or the web UI.

- Unavailable WiFi, DNS, TLS or HTTP errors mark the status error, increment
  the queue drop counters for overflow, and leave the last good result only
  as display state. Scheduled and alert jobs do not post on failure.
- On-demand `wx` commands can post a short `Weather unavailable` reply. This
  is controlled by the **Reply when a wx lookup fails** setting and still
  respects the per-sender command cooldown.
- No fetched data is written to flash, and no catch-up burst is sent after a
  reconnect.

## Limits

- Forecasts come from Open-Meteo's free API and alerts from NWS; both require
  internet access and are subject to their rate limits and coverage.
- NWS alerts are US-only. Open-Meteo geocoding matches postal codes for many
  places but is a place search, not a guaranteed postcode database.
- Only one scheduled location and one channel pair per app are configured in
  this version. Add another Weather app package is not supported; run one
  instance.
- The app is covered by `tests/test_weather.py` and
  `tests/mpy_weather_smoke.py`. Host and MicroPython unix tests use fake JSON
  responses and simulated channel sends, so WiFi, TLS and on-air channel
  behavior still require validation on the target ESP32 board.
