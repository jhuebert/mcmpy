# mcmpy API guide

Available on MicroPython (compiled `_mcmpy` module) and CPython (ctypes +
virtual mesh). See [docs/examples.md](examples.md) for complete focused apps.

```python
import mcmpy as mesh
from mcmpy import auth, battery, clock, http, power, radio, util
```

## Simple node API (the fundamental path)

A device has one global radio and zero or more logical nodes. One `Repeater`
maximum; multiple `Companion`s allowed (including headless bots/sensors with
`port=None, ble=False`). RX frames fan out to all nodes; each node decrypts,
filters, handles and (for a repeater) forwards independently.

### Device services

- **`radio`**: global singleton for shared radio hardware and configuration,
  managed from manager mode's **LoRa** view; apps do not expose radio editors:
  - `radio.config()` -> fixed-schema `RadioConfig` stored at
    `/config/radio/config.json` with fields `freq_khz` (default 869618),
    `bw_hz` (62500, one of the SX1262 discrete bandwidths 7800, 10400,
    15600, 20800, 31250, 41700, 62500, 125000, 250000 or 500000 Hz), `sf` (8),
    `cr` (5), `tx_power` (22), `preamble`
    (0 = automatic by SF: 32 symbols for SF<=8, 16 for SF>8; 1..65535 pins
    an explicit length), `tx_duty_cycle` (50.0 percent, 1..100),
    `cad_enabled` (True), `rx_power_saving` (`off`, `conservative`, `balanced`,
    `max`), and `rx_boosted_gain` (default True; False uses non-boosted RX gain
    for lower current with 1-2 dB less sensitivity). Field changes validate,
    autosave, and propagate to every node;
    enforced radio fields apply immediately to hardware and the radio loop.
    Construction and reads do not write flash. All LoRa settings are
    device-wide and owned only here; repeaters and companions do not keep
    radio, duty-cycle or CAD fields in node configs.
  - `radio.update_config(values, save=True, strict_save=False)` validates a
    partial update as one batch (including the combined RX power saving timing
    and preamble), writes the global config, applies hardware, and propagates
    the effective settings to every node. A hardware apply failure rolls the
    live radio back to the last successfully applied state while keeping the
    validated config saved; `radio.status()["apply_error"]` reports the
    failure. Manager `POST /api/radio` uses this path.
  - RX power saving presets are safe guarded levels derived from SF, bandwidth
    and the effective preamble. `radio.rx_power_saving_periods(mode, sf, bw_hz,
    preamble, transition_us=None)` returns the guarded `(rx_us, sleep_us)`
    timing or `None` for `off`, and raises `ValueError` for an invalid geometry.
    The derived values appear in `radio.status()` as `rx_power_saving_rx_us`
    and `rx_power_saving_sleep_us`; invalid configs report
    `rx_power_saving_error`.
  - `radio.status()` -> dict with `board`, `initialized`, `apply_error`,
    effective values (`preamble` resolved, `preamble_auto` derived from
    `config().preamble == 0`, plus `tx_duty_cycle`, `airtime_factor`,
    `cad_enabled`, `rx_power_saving`, `rx_power_saving_rx_us`,
    `rx_power_saving_sleep_us`,
    `rx_power_saving_error`, `rx_boosted_gain`), `noise_floor_dbm`,
    `cad_busy_count`, `rx_frames`, `tx_dropped`, `tx_queue_len`,
    `tx_queue_capacity`, `tx_queue_limit`, `kernel_count`, `kernel_capacity`,
    `tx_in_flight`, `last_rx_snr_db` and `last_rx_rssi_dbm`. Queue and
    attached-kernel counts report live use, allocated capacity and applicable
    ceilings; last RX values are `None` until a frame has been received.
  - `radio.board` -> board profile id string
  - `radio.init(profile=None, boards_dir="/boards", machine=None, radio=None)`
    advanced explicit hardware init. Normal `mesh.run()` initializes from the
    single `/boards/*.json` profile, or the board profile embedded in the
    firmware image (`_mcmpy_board`) when no `/boards/` profile is present.
    Manager mode initializes the radio at startup without a kernel so radio
    settings apply live, then puts the radio to sleep until an app starts;
    `mcmpy_radio_loop_init()` also accepts a NULL kernel.
    Supported profiles include Heltec V3/V4/V4.2/V4.3/V4-R8 and Seeed XIAO
    S3 WIO; see [radio.md](radio.md).
  - `radio.deinit()` releases the initialized radio.
  - Companion `SET_RADIO_PARAMS`/`SET_RADIO_TX_POWER` and repeater CLI
    `set radio`/`set freq`/`set tx`/`set dutycycle`/`set af`/`set cad` update
    the same global `RadioConfig` immediately for every node on the device.
    `SET_TUNING_PARAMS`/`GET_TUNING_PARAMS` keep `rxdelay` per node while the
    airtime/duty-cycle component updates the global radio config.
- **`power`**: device-global power tuning and idle sleep:
  - `power.config()` -> fixed-schema `PowerConfig` at
    `/config/power/config.json`, device-wide and shared by every app:
    - `wifi_auto_stop` (bool, default `False`): allow WiFi to stop after the
      120 second idle session. CPU frequency, CPU light sleep, idle tick, BLE
      settings and Bluetooth modem sleep apply in both modes and are
      independent of this switch.
    - `cpu_max_mhz`, `cpu_min_mhz` (defaults 240; valid values 80, 160 or 240,
      min <= max): ESP32-S3 CPU frequency limits. Boot clamps legacy invalid
      values to 80 MHz; manager and CLI reject unsupported values.
    - `cpu_light_sleep` (bool, default `False`): ESP-IDF automatic tickless
      light sleep when FreeRTOS tasks are idle.
    - `idle_tick_ms` (default 5, 1..1000): application device loop idle tick.
      On ESP32 the asyncio scheduler's idle poll uses the native tickless wait,
      and a BLE link in its fast profile or pending radio queue/in-flight TX
      work keeps a 10 ms cadence. A due kernel timer or outbound frame caps
      the sleep to its remaining delay instead of waiting a full idle tick.
    - `ble_adv_ms` (default 100, 20..10240), `ble_tx_dbm` (default 3, -12..9),
      `ble_conn_ms` (default 0, 0..2000; 0 lets the phone choose),
      `ble_lat` (default 0, 0..9), `ble_sync_ms` (default 0, 0..1000; 0
      disables fast-profile switching), `ble_quiet_s` (default 2, 1..3600) and
      `ble_sleep` (bool, default `False`) control BLE advertising, TX power,
      connected timing and controller modem sleep. Connected parameter updates
      start on the fast profile after encryption and authentication complete
      (no bonding requirement), use an iOS-safe interval window and 4..6 second
      supervision timeout, retry failed requests, and drop to the idle profile
      after the quiet timeout. Multi-frame command responses use shorter
      notification spacing than independent responses.
  - `power.wifi_auto_stop()` returns the saved WiFi auto-stop flag; apps may
    read it for status and command replies. `power.status()` returns the
    tuning fields plus live state (`cpu_freq_hz`, `default_cpu_freq_hz`,
    `cpu_limited`, `pm_light_sleep`, `pm_error`, `ble_sleep_applied`,
    `watchdog_active`, `watchdog_timeout_ms`, `wifi_boot_window_ms`,
    `wifi_idle_ms` and `preset`). Manager adds
    `network_required` and `presets`.
  - `power.presets()` returns the recommended presets (`plugged_in`,
    `battery`, `min_power`, `fast` and `max_performance`) with all PowerConfig
    values, a description and measured XIAO bench idle-current guidance.
    `power.preset_id(values=None)` returns the matching preset id or
    `custom` when any field differs. Manager exposes the list as
    `state.power.presets` and the current id as `state.power.preset`.
  - `power.save_config(values, apply=True)` validates a partial update, saves
    it and applies it live. `power.set_wifi_auto_stop(enabled, apply_live_now=True)`
    and `power.save_wifi_auto_stop(enabled)` update the WiFi auto-stop switch.
    Preset values can be submitted through the same API; changing any field
    that no longer matches a preset reports `custom`.
  - `power.touch_activity()` records recent HTTP, companion or BLE activity;
    the app device loop runs at a 10 ms cadence for two seconds after activity
    before returning to `idle_tick_ms`.
  - On ports with `machine.WDT` (ESP32 MicroPython), the device and manager
    loops arm a 30 second task watchdog once and feed it on every loop pass;
    a loop hung for 30 seconds resets the board instead of staying silent.
  - With `wifi_auto_stop` on, WiFi starts on demand from the saved network for
    a 120 second app boot window and while HTTP/SSE or companion TCP sessions
    are active, then stops after 120 seconds idle. The built-in launcher on
    port `80` uses the same on-demand startup in app mode. Apps with manifest
    `network: "required"` (Observer and AI Chat) hold a WiFi session for as
    long as the app runs. With `wifi_auto_stop` off, started WiFi stays up.
  - Light sleep is independent of the switch: it is used when CPU light sleep
    is enabled and the asyncio scheduler has no ready work. The native
    tickless wait lets FreeRTOS idle enter automatic sleep instead of polling
    every millisecond. USB console hosts hold sleep off for 5 seconds after
    unplug; active BLE events, radio TX/CAD work and WiFi constrain sleep as
    required. Manager mode keeps WiFi up, applies CPU/BLE/radio tuning live,
    and sleeps its loop at a 200 ms idle cadence, dropping to 10 ms for two
    seconds after manager HTTP requests so UI and OTA traffic stays
    responsive.
  - RX power saving and RX gain remain separate `RadioConfig` settings;
    `wifi_auto_stop` never changes them. The admin `mcmpy power` CLI prints the
    live power status and tuning fields.
- **`clock`** — shared device clock:
  - `clock.now_ms()`, `clock.now_seconds()`, `clock.set_unix(epoch)`,
    `clock.adjust(seconds)`, `clock.uptime_seconds()` (`uptime_seconds` uses
    wrap-safe tick differences, and companion/repeater status replies report
    it instead of raw millisecond ticks)
  - `clock.iso()`, `clock.hms()`, `clock.dmy()` UTC formatters
  - `mesh.build_epoch()` / `mesh.BUILD_EPOCH` firmware build timestamp.
- **`battery`** — `battery.voltage_mv()` (None if unsupported);
  `set_voltage_mv()` / `set_voltage_provider(fn)` for integration/simulation;
  `battery.configure(pin, multiplier=2.0, offset_mv=0, vref_mv=3300,
  machine=None)` for an ADC divider; board profiles can declare
  `battery: {adc_pin, multiplier, offset_mv, vref_mv}` and `radio.init()`
  configures it automatically.
- **`auth`**: device-global shared web authentication service owned by
  manager mode:
  - `auth.required()` / `auth.password_set()` return whether the shared password
    is configured; `auth.verify_password(password)` checks a sign-in.
  - `auth.set_password(password)` / `auth.clear_password()` update the salted
    SHA-256 credential stored by manager in `/config/manager/config.json`.
    Passwords require at least 8 characters and never appear in plaintext.
    Manager mode is the writer; installed apps use the read-only operations.
  - `auth.issue_session(now_s=None)` returns a stateless HMAC-SHA256 signed
    token with a 12-hour expiry, or `""` in open access.
    `auth.verify_session(token)`, `auth.remaining_s(token)` and
    `auth.refresh_session(token)` validate and slide a session near half-life.
    Changing the password rotates the signing key and invalidates every token.
  - `auth.status()` returns `auth_required`, `password_set`, `open_access`,
    `manager_managed` and `expires_in_s`.
  - `http.cookie(headers, name)` reads a cookie;
    `http.set_cookie_header(name, value, max_age=..., path="/",
    http_only=True, same_site="Strict")` and `http.clear_cookie_header(name,
    path="/")` build `Set-Cookie` values. The shared cookie name is
    `auth.cookie_name` (`mcmpy_session`), Host-only and Path=`/`, so manager
    and all web apps on the same host share one sign-in; signing out clears the
    cookie for every app in that browser.
- **`net`**: optional WiFi/NTP helpers for ESP32 devices:
  - Modes: `ap` (AP only), `sta` (STA only with fallback AP while
    disconnected), or `sta_ap` (AP and STA together, default).
    `net.normalize_mode(value)` validates these names. In `sta` mode the setup
    AP stays available while the home network is unavailable and turns off
    after STA connects; if the link drops or the device moves, the fallback AP
    returns while the supervisor retries the saved network.
  - STA: `await net.start_sta(ssid, password=None, hostname=None,
    timeout_ms=15000)`, `net.stop_sta()`. Where the port supports scanning,
    station connect scans first and targets the strongest BSSID matching the
    SSID (falling back to an unqualified connect when the port has no scan or
    rejects the `bssid` keyword).
  - AP: `net.start_ap(ssid, password=None, channel=None)` (open when password
    omitted), `net.stop_ap()`
  - Declarative: `net.configure(..., mode="sta")` applies the mode and starts
    the reconnect/fallback supervisor automatically with `mesh.run()` (no boot
    handler needed; empty/None SSIDs disable that interface). Each mode can
    also be driven manually with `start_ap` + `start_sta` (ESP32 STA+AP
    coexistence). `await net.apply_configured()` applies it immediately and
    starts supervision; `net.stop_wifi()` cancels supervision and stops both
    interfaces. `net.wifi_status()` returns `{'mode': 'off'|'sta'|'ap'|'sta+ap',
    'sta': ..., 'ap': ..., 'configured_mode': ..., 'fallback': bool}`.
    `net.scan_wifi()` returns nearby networks as `{ssid, bssid, channel, rssi,
    authmode}` dicts sorted by signal (best effort; restores STA activation
    state after scanning; raises RuntimeError where the port has no STA scan
    support).
  - Shared device config: `net.config()` returns the global fixed-schema
    `NetworkConfig` stored at `/config/network/config.json` (`mode`,
    `sta_ssid`, `sta_password`, `sta_hostname`, `ap_ssid`, `ap_password`,
    `wifi_pm` = `default`/`none`/`min_modem`/`max_modem` (default
    `min_modem`), and `wifi_tx_power` in dBm with 0 keeping the board default);
    manager mode and apps share it. `net.apply_wifi_settings()` applies power-save and TX power
    live; `start_sta()`/`start_ap()` apply them on connection, and
    `wifi_status()` reports the active STA power-save mode. `net.saved_config()` returns the keyword
    dict for `net.configure(**net.saved_config())`. `await
    net.start_saved(hostname=None, timeout_ms=15000, sync_ntp=True)` starts the
    saved mode immediately, including STA-only fallback AP and background
    reconnect supervision. `await net.ensure_started(hostname=None,
    timeout_ms=15000, sync_ntp=True)` is the shared on-demand network startup
    for apps: the first caller starts the saved mode and waits for the initial
    connection, concurrent callers receive the same result or error, later
    callers reuse the ready state. LoRa-only apps do not trigger WiFi
    themselves; the built-in station launcher uses the same on-demand startup
    when app mode boots.
    An error is returned to each caller, which decides whether startup fails.
    `await net.connect_saved(hostname=None,
    timeout_ms=15000, sync_ntp=True)` connects the saved STA settings only
    (using the saved hostname unless overridden) and returns the IP or `""`
    when no STA SSID is configured. `net.start_saved_ap(channel=None)` starts
    the saved setup AP, falling back to `net.DEFAULT_AP_SSID` /
    `net.DEFAULT_AP_PASSWORD`. `net.update_config(values, save=True)`
    validates and persists a partial `NetworkConfig` update (including `mode`
    and AP fields) through the same path manager and CLI use.
    `net.wifi_enable()` starts the saved network on demand and
    `net.wifi_disable()` stops it; `net.touch_activity()` refreshes the WiFi
    session idle timer, and `net.session_begin()` / `net.session_end()` hold
    WiFi on for a non-HTTP session such as companion TCP or a network-required
    app. With `wifi_auto_stop` on, apps call `net.ensure_started()` during the boot
    window; unconfigured default AP settings are not auto-started in apps.
  - `await net.sync_time(host=..., port=123)` (SNTP -> shared clock);
    `net.hostname(name)`. Raises RuntimeError for WiFi on ports without
    `network`. NTP sync starts automatically in the background when STA
    connects (and re-syncs hourly with retry backoff while offline), so
    companion/repeater clocks track UTC; opt out with
    `net.configure(..., ntp=False)` or `start_sta(..., sync_ntp=False)`.
  - Outbound HTTP: `await net.http_request(method, url, headers=None,
    body=None, timeout_ms=15000, verify_tls=True, max_bytes=65536)` performs
    one async HTTP(S) request and returns `(status, body_bytes)`.
    `await net.http_get_json(url, headers=None, timeout_ms=15000,
    verify_tls=True, max_bytes=65536)` decodes a JSON response and raises
    `OSError` on non-2xx or invalid JSON. `net.parse_http_url(url)` returns
    `(tls, host, port, path)`. The client uses asyncio streams, sends
    `Connection: close` and `Accept-Encoding: identity`, handles chunked and
    content-length responses and caps the response body without blocking the
    radio loop.
- **`mqtt`**: optional async MQTT 3.1.1 client (`mqtt.Client(url,
  client_id=..., username=..., password=..., keepalive=60, ssl=None,
  verify_tls=True)`): `await connect(timeout_ms=...)`,
  `await subscribe(topic)`, `await next_message(timeout_ms)` ->
  `Message(topic, payload)`, `publish(topic, payload, retain=False)` (QoS 0
  queue; `await client.publish_async(...)` or `await client.drain()`),
  `await ping(timeout_ms=...)` for a keepalive round trip that detects a
  stalled transport, and `await disconnect()`. URLs support `mqtt://`,
  `mqtts://`, `ws://` and `wss://`; WebSocket URLs may include a path.
  `verify_tls=False` explicitly disables certificate and hostname validation.
  Avoids blocking the radio/companion loop.
- **`http`**: small HTTP server and request helpers for app web UIs and APIs:
  - `await http.start_server(dispatch, host="0.0.0.0", port=80,
    max_body=131072, stream=None, on_close=None, ssl=None)` and
    `await http.handle_client(dispatch, reader, writer, ...)` accept
    `dispatch(method, path, body, headers)` returning
    `(status, content_type, body)`. They parse requests, handle `HEAD` and
    body limits, write responses with chunked drains and close connections.
    Optional `stream(method, path, headers, writer)` can return True after
    writing a long-lived response (SSE); `on_close()` runs after the socket
    closes. `await http.write_response(writer, status, ctype, payload=b"",
    head=False, headers=None)` writes a response directly.
  - Request/response helpers: `http.split_path(path)` ->
    `(path_only, query_dict)`, `http.parse_json_body(body)` -> dict,
    `http.json_response(status, doc, headers=None)` -> response tuple (adds a
    fourth headers mapping when given), `http.header(headers, name)` for a
    case-insensitive request header lookup, and `http.bearer_token(headers)`
    for `Authorization: Bearer <token>`.
  - Strict JSON validation: `http.want_str(data, key, default=None,
    max_len=None, allow_empty=True, required=False)`, `http.want_int(...,
    default=None, min=None, max=None, required=False)`, `http.want_float(...)`
    and `http.want_bool(...)`. Native JSON types are required; numeric strings
    and booleans-as-ints are rejected with `ValueError`.
  - Cookie helpers: `http.cookie(headers, name)` reads a request cookie;
    `http.set_cookie_header(...)` and `http.clear_cookie_header(...)` build
    `Set-Cookie` values. Shared web apps use `mesh.auth` sessions presented
    via the shared `mcmpy_session` cookie for browsers or
    `Authorization: Bearer <token>` for non-browser clients; see `mesh.web`.
  - Static files: `http.StaticFiles(root, files=None, cache=False)`. With
    `files` omitted, the whitelist is derived from the `app.json` manifest
    in `root`: every non-Python listed file is served at `/<path>`, with `/`
    and `/index.html` for `index.html` and `/favicon.ico` for `favicon.svg`.
    An explicit `files` mapping of request paths to a filename or a
    `(filename, content_type)` pair is also accepted.
    `.response(method, path, headers=None)` returns a four-item response tuple
    for matching `GET`/`HEAD` requests or `None`. It prefers a sibling
    `<filename>.gz` file with `Content-Encoding: gzip`, streams file-backed
    bodies with `http.FileBody`, and includes a content ETag and
    `Cache-Control: public, no-cache`; matching `If-None-Match` requests
    return `304 Not Modified`. `http.content_type(filename)` maps common
    extensions (including `.woff2`). Dispatch responses may add a fourth
    headers dictionary; `http.write_response(..., headers=None)` emits it and
    omits body headers for `204`/`304` responses.
  - SSE: `http.sse_event(event)` formats one event; `await http.stream_events(
    writer, events_after, since=0, limit=64, interval_ms=500, ping_polls=30)`
    writes the SSE response and polls `events_after(since, limit)` with
    keepalive comments until the stream closes.
- **`web`**: shared installed-app web helpers built on `http` and `auth`:
  - `web.AuthError` maps sign-in/session failures to HTTP 401. `web.SessionGate`
    owns per-app login lockout, `login(data)`, `logout`, `status(headers)`,
    `headers(token)`, `session_route(method, path_only, body, headers)` and
    `refresh(result, headers)` for near-expiry sliding cookies.
  - `web.request_token(headers)` returns the shared cookie or Bearer token;
    `web.authorized(headers)` and `web.session_status(headers)` evaluate and
    report shared authentication for a request.
  - `web.UNAUTHORIZED_BODY`, `web.sse_payload(events_after, since=0,
    limit=128)` and `await web.stream_events_request(gate, events_after,
    method, path, headers, writer)` serve the standard authenticated SSE
    endpoint. `await web.app_client(manager, reader, writer, max_body=...,
    events_after=None, reboot_delay_ms=1000)` handles one app connection with
    optional SSE and delayed reboot close; `await web.start_web(title,
    manager, handle_client_fn)` starts the app server and prints its URL.
    `web.default_asset_dir(...)` resolves installed and development asset
    directories.
  - `web.WebApp` is the shared installed-app manager base. Call
    `self.init_web(reset_fn=..., port=...)` to get `web_session`,
    `pending_reboot`, `pending_manager` and `reboot_now()`.
    `auth_snapshot(reboot_required=None, open_access=False, **extra)` and
    `with_auth(doc, ...)` shape standard auth/reboot snapshot fields;
    `request_reboot(manager=False)` updates the flags. Its `dispatch(method,
    path, body, headers)` handles static assets, the shared
    `/mcmpy-ui.css` and `/mcmpy-ui.js` routes, `/api/session`, authentication,
    `GET /api/state` (via `snapshot()` or `state_response(query)`),
    `POST /api/security`, `POST /api/manager` and `POST /api/reboot`, then calls
    the app's `handle_api(method, path_only, query, body, headers)` for its own
    routes. Apps override `error_status(exc)` for extra mapped status codes
    (for example 409/403) and `internal_error_response(exc)` for custom error
    logging.
  - `web.shared_asset_response(method, path, headers=None)` serves the shared
    browser assets. The source files live in `webui/`; firmware builds generate
    a frozen `_webui_assets` module from them. `window.McmpyUI` exposes the
    optional shared nav, topbar, auth flow, dialog, restart and unsaved-change
    helpers, request/session helpers, theme control, toasts, polling, formatting
    and icons. Built-in apps and manager mode use the same shared assets and
    flows; see `docs/webui.md`.
- **`system`**: shared device diagnostics and lifecycle helpers:
  - `system.board_info()`, `system.memory_info()`, `system.storage_info()`,
    `system.wifi_info()`, `system.network_snapshot()`, `system.recent_errors(app=None)`
    and `system.error_dicts(errors)` produce the JSON shapes used by manager
    mode and the Stats/Observer apps.
  - `system.reset()` resets the device (or exits on a host without `machine`);
    `system.request_manager_boot(reset=False)` sets the manager boot flag.
- **`nodeadmin`**: reusable read-only JSON snapshot helpers for node-admin apps:
  `hex_value`, `stats_dict`, `contact_dict`, `contacts_snapshot`,
  `neighbors_snapshot`, `regions_snapshot`, `channels_snapshot` and
  `node_fields`.
- **`util`**: generic non-MeshCore helpers:
  - `util.EventLog(limit=64, time_fn=None)` -> `.emit(kind, data)` returns
    `{seq, type, [time], data}`, `.after(since=0, limit=64, latest=False)`,
    `.snapshot(limit=None)`, `.clear()`, `.seq`, and list-like access.
  - `util.RateLimiter(seconds, max_keys=None)` -> `.allow(key=None)`, `.reset()`
  - `util.Hysteresis(low, high, samples=3)` -> `.update(value) -> changed`,
    `.active`, `.reset()`
  - `util.Queue(limit=8)` -> `.push/.append` (drops oldest), `.pop()`,
    `.peek()`, `.empty()`, `len()`
  - `util.median(values)` (upper-middle for even counts), `util.average(values)`
    (always returns a float; None for empty), `util.jitter_ms(lo, hi)`,
    `util.ring_append(items, item, limit)`, `util.hex_value(value)`,
    `util.hex_bytes(value, label, length=None, allow_empty=False, error=None,
    clean=False)`, `util.mono_ms()`, `util.elapsed_ms(start, now=None)` and
    `await util.sleep_ms(ms)`.
### Config

`Config` is a generic, schema-backed persistent JSON document. There is no
generic key/value `get`/`set`: fields are defined once and accessed through
typed handles.

```python
cfg = mesh.Config(
    "filter",
    min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold"),
    interval=mesh.Int(60, min=1, max=3600),
    label=mesh.Str("home", max_len=16),
    enabled=mesh.Bool(True),
    token=mesh.Bytes(b"...", max_len=32, secret=True),
)

cfg.min_snr.schema()    # {name, type, default, min, max, ..., help, secret}
cfg.schema()            # dict of all field schemas
cfg.autosave()          # True by default; .autosave(False) for manual save
cfg.save()              # immediate persistence (explicit/manual mode)
```

Every field starts at its declared default when no persisted value is loaded;
construction writes nothing.

Each config directory holds its main document as `config.json`. Config files
are plain flat JSON key/value objects mapping field names to values, with no
wrapper or metadata header:

```json
{"min_snr": -5.0, "interval": 60, "label": "home", "enabled": true, "token": "2e2e2e"}
```

- Field types: `mesh.Str`, `mesh.Int`, `mesh.Float`, `mesh.Bool`,
  `mesh.Bytes` with min/max/length/secret constraints. Programmatic `.set()`
  requires native typed values; CLI/companion parsing uses the schema.
  `Bytes` values are stored as hex strings.
- Schema evolution: unknown/deleted persisted keys are ignored on load and
  missing fields take their defaults. The next save writes the current schema,
  so deleted keys disappear and newly added fields (including defaults) are
  saved. Fixed node configs still carry a `version` field like any other key.
- Autosave defaults on: field changes write atomically; explicit `.save()` is
  only needed for immediate durability or standalone configs without a loop.
- `cfg.config_name`, `cfg.path` (always `<root>/<name>/`, default
  `/config/<name>/` for standalone use outside an app; `app.config(name, ...)`
  creates configs under `/config/apps/<app-id>/<name>/`); duplicate config
  field names/methods rejected. Device-global configs (`RadioConfig`,
  `net.config()`, manager settings) stay directly under `/config/`. The
  explicit `AppContext` exposes `app.config_dir()` for its config root with
  trailing `/` and `app.config_dir("name")` for a named directory; there is no
  global current-app state.
- `cfg` standalone does not require any node. A node's CLI/companion `get`/
  `set` config commands only see configs explicitly registered on the node
  with `node.register_config(SETTINGS)`; device-level `Config` objects are not
  implicitly attached to any node.

**Fixed configs**:
- `Repeater` and `Companion` create a fixed-schema config internally from the
  config name passed to the constructor and expose it through `node.config()`.
  The closed schema covers `version`, `name`, `private_key`, `public_key`,
  `latitude`, `longitude`, `multi_acks`, companion/repeater settings such as
  `repeat`, `path_hash_mode`, `autoadd_config`, `autoadd_max_hops`,
  `manual_add_contacts`, `telemetry_modes`, `advert_loc_policy`, `ble_pin`,
  per-node forwarding tuning/flood settings, `guest_password`,
  `read_only_password`, `allow_read_only`, `owner_info`, `default_scope_*`,
  and `state`. Global radio tuning, TX duty cycle, CAD and RX power saving are
  not node fields. Fresh
  configs take schema defaults directly (for example Repeater `repeat=True`,
  `advert_loc_policy=2`, `direct_tx_delay_factor=0.3`; a fresh node's display
  name defaults to the config name). Core node implementations own writes to
  those fields; user code uses node methods. User-specific settings always use
  separate generic `Config` objects. Passing a config object to a node
  constructor raises `TypeError`; pass the config name string instead.
- `RadioConfig` is the device-global fixed schema returned by `radio.config()`
  and stored at `/config/radio/config.json`; see the radio service above.
  Radio tuning, TX duty cycle, CAD enable and RX power saving are not stored
  in node configs. Manager mode's **LoRa** view owns editing them.

### Nodes

All nodes extend abstract **`BaseNode`** (not instantiated directly):

```python
rpt = mesh.Repeater("rpt_config")       # one Repeater per device

c1 = mesh.Companion("c_config", port=5000, ble=False,
                    admin=True, read_only=False, allow_secrets=True,
                    idle_timeout_s=28800, heartbeat_s=15, tls_cert="", tls_key="",
                    role=None, adv_type=None,
                    public_channel=True)  # TCP binds 0.0.0.0 only; no host arg
bot = mesh.Companion("bot_config")      # headless defaults
cfg = bot.config()                      # fixed-schema config object
```

- `app.Repeater("name")` and `app.Companion("name")` create app-owned nodes
  whose configs live under `/config/apps/<app-id>/<name>/`. Direct
  `mesh.Repeater("name")`/`mesh.Companion("name")` constructors are for
  tests, REPL work and standalone usage and use `/config/<name>/`. Construction
  does not write flash by itself.
- `Companion` defaults to **`admin=True, port=None, ble=False`**, so
  `Companion("bot")` is an admin-capable headless bot/sensor with no network
  endpoint. Pass `admin=False` for client-only sessions. Set `port=5000` for TCP
  and/or `ble=True` for BLE; both servers start/stop automatically with the
  node (no `@mesh.boot` handler or manual server calls) and share the same
  session ACL/role options. At most one TCP port per companion; at most one
  BLE-enabled companion per device; one companion connection slot exists per
  companion across transports. `adv_type` defaults to Chat
  (`ADV_TYPE_CHAT`); pass `adv_type=mesh.ADV_TYPE_ROOM` for a room-server
  companion (SELF_INFO and the built-in `advert` CLI command use it). A fresh
  companion auto-creates MeshCore's `Public` channel; pass `public_channel=False`
  to start with no channels and free all kernel channel slots. Companions
  never auto-advertise.
- Construction loads persisted node state from the config (`state` snapshot,
  position, identity, regions, contacts, channels); missing fields take their
  defaults. Autosave persists mutations; `node.start()` flushes
  dirty/generated state.

Common methods on `BaseNode`:

- `config()` returns the node's fixed-schema config object.
- `register_config(config)` attaches a generic `Config` so the node's CLI and
  companion `get`/`set` commands can read and update it.
- Identity: `name()` getter / `name("hilltop")` setter; `private_key(key)`
  setter only (32-byte seed or 64-byte MeshCore Ed25519 private key);
  `pubkey` read-only bytes property; `position()` getter returning
  `(lat, lon)` degrees / `position(lat, lon)` setter;
  `set_position_microdegrees(lat, lon)`; `admin_password(pw)` setter only
  (stores a salted verifier; `None` clears); `guest_password(pw)`,
  `read_only_password(pw)`, `owner_info(text)`, `allow_read_only(bool)`
  getters/setters for repeater/server access control.
- Regions: `add_region(name, psk=None)` (canonicalises `#`; public names derive
  `sha256(name_bytes[:30])[:16]` with an implicit `#` for non-hashtag names,
  private `$name` regions require an explicit 16-byte `psk`, wildcard `*` is
  rejected; sets default flood scope, registers region channel and region
  metadata for `pkt.region`), `remove_region(name)`, `set_default_scope(name)`
  to set a configured region as the default flood scope or `""` to clear it,
  `regions` list of `(name, key)`.
- Channels: `add_channel("#test")` derives key from hashtag name;
  `add_channel("home", psk=bytes)` private channel; optional `hash=`;
  `remove_channel(name)`, `channel(name)` returns `Channel(name, hash)` handle
  or None, `channels()` list. PSKs stay in C kernel (not exposed on handles);
  channel name or handle is the shorthand used in decorators/filters. The
  1-byte hash is the raw `pkt.channel_hash`; decryption tries matching keys.
- Contacts: `add_contact(name, pubkey, type=1, flags=0, **meta)` where
  `pubkey` is 32 bytes (the old `(pubkey, name)` order is gone);
  `remove_contact(ref)` accepts Contact/name/pubkey prefix; `contact(ref)`,
  `contact_find(prefix)`, `contacts()`. `Contact` handles carry
  `out_path`/`out_path_len` (encoded hash width and hop count) for the
  learned direct route.
- Neighbours and repeater ACL: `neighbors()` returns zero-hop repeater
  neighbours heard by the node as `{pubkey, name, snr, heard_timestamp,
  advert_timestamp}` dicts; `remove_neighbor(ref)` forgets one by
  Contact/name/hex prefix. On a `Repeater`, `acl_clients()` returns
  persisted ACL clients as `{pubkey, permissions, shared_login,
  last_activity, last_timestamp, out_path_len}` dicts,
  `remove_acl_client(ref)` removes and persists one, and
  `discover_neighbors()` sends a node-discovery request. Neighbour ages use
  monotonic uptime (wall-clock steps do not change them), the table is capped
  at 50 entries with oldest eviction, and discovery replies use random
  per-node jitter. The repeater ACL is
  capped at 32 entries; shared guest/read-only logins stay in RAM, unsaved
  entries evict first, and saved grants are never evicted by shared logins.
  Login, request and CLI replay marks start 10 seconds below the boot clock.
- Companion inbox: `pending_messages()`, `next_message()` (consumes),
  `clear_inbox()`, and `inbox_limit()` get/set the companion inbox cap
  (`None` = heap-limited, the default). Observing a node through
  `on("message")` never drains the inbox; a finite cap is recommended for
  long-running observer apps (oldest channel message drops first).
- Messaging: `send_channel_message`, `send_message(..., txt_type=...,
  signed_prefix=None)`, `send_dm(contact, text, **kwargs)` (alias for a
  contact DM to a specific Contact/name/pubkey), `send_channel_data`,
  `send_advert`, `send_request`, `await request`, `send_response`,
  `send_trace(path, hash_size=1)` (direct TRACE through concatenated hop
  hash tokens; the return path arrives as a `trace` event),
  `send_path_discovery(peer)` / `await path_discovery(peer)` (flood probe;
  the awaited form returns peer, tag, data, return `in_path` with its
  encoded length, and the contact's learned forward `out_path`),
  `send_login(peer, password, sync_since=None)` (defaults to the contact's
  stored room sync timestamp), `reply`, `send_raw`, `send`.
  `send_message`/`send_dm` return a `SendResult` with the expected `ack` and
  track DM ACKs; matched ACKs emit `ack` events and companion
  `PUSH_CODE_SEND_CONFIRMED`. `signed_prefix` overrides the 4-byte author
  prefix on `TXT_TYPE_SIGNED_PLAIN` (room-server post pushes). `send_login`
  sends MeshCore's room (`timestamp, sync_since, password`) or
  repeater/sensor (`timestamp, password`) ANON_REQ and matches the reply by
  peer key. Exported wire constants: `ADV_TYPE_CHAT/REPEATER/ROOM/SENSOR`,
  `TXT_TYPE_PLAIN/CLI_DATA/SIGNED_PLAIN/CLI_COMMAND`,
  `REQ_TYPE_GET_STATUS/KEEP_ALIVE/GET_TELEMETRY_DATA/GET_OWNER_INFO`,
  `RESP_SERVER_LOGIN_OK`.
  Inbound contact text must be valid UTF-8 with MeshCore zero padding (plus
  the optional extended-attempt byte); malformed or unsupported text is
  dropped before ACKs or delivery. A `Repeater` accepts TXT text only from
  admin ACL clients and refuses its own replayed CLI replies. Request and
  login responses are correlated by peer and tag so an unrelated reply cannot
  complete a pending login.
- Companion/repeater settings: `node.multi_acks(bool)`,
  `node.repeat(bool)`, `node.path_hash_mode(0..2)`,
  `node.autoadd_config(0..255)`, `node.manual_add_contacts(0..255)`,
  `node.advert_loc_policy(0..2)` and (on `Companion`) `node.ble_pin(0..999999)`
  get/set persisted core fields and keep the runtime synced with the node
  config. `node.configure_headless(path_hash_mode=1)` applies channel-only
  headless defaults: forwarding and multi-acks off, contact auto-add disabled
  (`manual_add_contacts=1`, `autoadd_config=0`), selected path hash width, and
  direct datagrams (including DMs and built-in RF request/control replies)
  suppressed. Existing contacts are left
  untouched; future advert processing does not add or update contacts or advert
  blobs. Headless apps such as AI Chat, Bots and Observer call it explicitly. `repeat` toggles companion forwarding; `path_hash_mode` selects the
  flood path hash size (1/2/3 bytes); `autoadd_config` and
  `manual_add_contacts` are the contact auto-add/manual-add bitmasks;
  `advert_loc_policy` controls whether adverts include position; `ble_pin`
  sets the BLE pairing PIN (`0` uses the 123456 default) and applies live to a
  running BLE service. Only the BLE-enabled companion exposes or updates its
  PIN: non-BLE companions report `0` and raise `ValueError` on update.
  `ble_name()` returns the live `MeshCore-<node name>` BLE GAP name derived
  from the node name; renaming the node updates the BLE transport and idle
  advertising. Direct DM ACKs use the contact's learned `out_path`,
  falling back to a flooded ACK when no route is known; plain DM ACKs carry
  MeshCore's 6-byte format. With `multi_acks` enabled, a direct-routed DM ACK
  sends a MeshCore multipart ACK (`PacketType.MULTIPART` with
  `(1 << 4) | PacketType.ACK` and the ACK bytes) first and the normal final ACK
  300 ms later; flood DMs keep a single path-return ACK. Receiving a flood PATH
  or a flood RESPONSE from a contact with a known route teaches the peer a
  direct return path.
- Diagnostics: `stats()` (per-node C kernel counters), `reset_stats()`,
  `errors()`, `now_ms()`, `now_seconds()`, `uptime_seconds()`, `sign(data)` ->
  Ed25519 signature. `mesh.get_device().diagnostics()` returns a read-only
  aggregate snapshot across live nodes: `active_nodes`; `memory` (`kernel_bytes`,
  `table_bytes`, `total_bytes`); `resources` for `contacts`, `channels`, `kv`,
  `timers`, `events`, `outbound` and `dedup`, each with aggregate `used`,
  `allocated`, `limit_per_node` and `combined_limit` (`limit_per_node` times
  active node count, plus `slots` for timers); summed `stats` for every
  `STAT_NAMES` counter; and `errors` with device error ring use/limit and
  aggregate node error count. It returns plain copies without node names,
  public keys or node handles, so apps can display device diagnostics without
  reaching other apps' nodes.
- Telemetry: `@node.telemetry(channel=None, kind=mesh.LPP_*, permission=mesh.TELEM_PERM_*)`
  or `node.add_telemetry(...)` registers a synchronous no-argument provider
  callback returning a scalar or tuple value (`None` omits it); `@node.raw_telemetry(permission=...)`
  or `node.add_raw_telemetry(...)` registers a callback returning complete LPP
  bytes. See the telemetry service section below.
- Lifecycle: `start(now_ms=None)` starts the node runtime (normally
  `mesh.run()` starts all nodes); `stop()` syncs config.
  `node.save()` forces a config snapshot/save. Register app-facing settings
  with `node.register_config(config)` and use the documented node methods
  rather than accessing runtime internals.

### Telemetry service

Both `Repeater` and `Companion` expose the same callback API. The service owns
channel allocation, permission checks, CayenneLPP encoding, payload size limits
and repeater subscription sampling; usage is independent of event contexts,
listeners, responders or policies.

- Register providers with `@node.telemetry(channel=None, kind=...,
  permission=...)` / `node.add_telemetry(callback, channel=None, kind=...,
  permission=...)`, and raw LPP providers with `@node.raw_telemetry(permission=...)`
  / `node.add_raw_telemetry(callback, ...)`. `remove_telemetry(ref=None,
  channel=None, kind=None)` accepts the returned handle, callback, channel or
  kind and returns whether anything was removed. `permission=` is mandatory
  and is a non-zero `TELEM_PERM_*` mask. Explicit channels are fixed from 2
  to 255; `channel=None` allocates the lowest unused channel from 2 upward.
  Channel 1 is reserved for built-in battery voltage and cannot be registered
  or overridden. Duplicate `(channel, type)` pairs raise `ValueError`;
  multiple types may share a channel. The RAM-only registry accepts up to 32
  entries and is rebuilt by app startup code (nothing is persisted).
- Typed callbacks run synchronously only when a request or subscription sample
  needs them and their permission is granted. They return a scalar (or a
  tuple for `LPP_GPS`, `LPP_ACCELEROMETER`, `LPP_GYROMETER` and `LPP_COLOUR`),
  or `None` to omit the entry. Exceptions are recorded in `node.errors()` and
  the sensor is skipped. Encoder values outside the field range raise
  `mesh.LPPRangeError` (`mesh.telemetry.LPPRangeError`, a `ValueError`); the
  service records the error and skips that sensor instead of clamping. Raw
  callbacks return complete LPP bytes (for example `LPP_POLYLINE` data) or
  `None`.
- `mesh.telemetry.encode(channel, kind, value)` accepts an upstream `LPP_*`
  type byte and scalar or tuple value; `mesh.telemetry.decode(data)` returns
  `{"channel", "type", "name", "value"}` dicts and stops at the LPP channel 0
  end marker. `mesh.telemetry.merge(*chunks)` concatenates LPP bytes.
  Permission, mode, channel, type, size and multiplier constants use upstream
  MeshCore names and values and are exported from `mcmpy` (`TELEM_PERM_*`,
  `TELEM_MODE_*`, `TELEM_CHANNEL_SELF`, `LPP_*`). `channel` 0..255 is accepted
  by the low-level codec; node registrations require 2..255.
- The unified payload builder emits the built-in channel 1 voltage first from
  the shared `battery.voltage_mv()` service, then permitted providers
  in registration order, skipping entries that exceed the caller's LPP budget.
- `Companion` request telemetry derives base/location/environment grants from
  `telemetry_modes` (deny, honour sender contact flags, or allow all),
  intersected with the request's inverse mask; no reply is sent without base
  permission. Companion self-telemetry grants all categories after session ACL
  checks. `Repeater` telemetry uses the inverse request mask for authenticated
  non-guests and gives guests built-in base voltage only.
- `Repeater` handles `REQ_TYPE_SUBSCRIBE` / `REQ_TYPE_UNSUBSCRIBE` for clients
  with read-only or higher ACL role. Accepted subscriptions require a concrete
  region scope and store the push tag, capped timeout (max 3600 s), captured
  scope and validated LPP `min_deltas` (max 14 bytes, walked at MeshCore's
  `getDataSize` widths with zero padding) in RAM. One internal 60 s sampler
  timer exists only while a subscription is active; app timers cannot remove
  it. Sampling uses all telemetry categories at the wire widths, compares
  values with strict upstream deltas against RAM-only previous snapshots
  (initial previous values are zero, and snapshots survive unsubscribe and
  resubscribe), and pushes `RESPONSE` packets carrying push tag, unique
  timestamp and full LPP directly when a route is known or flooded in the
  subscribed scope. Expired, unsubscribed and removed-client state is cleared.
  Access-list replies are bounded to the actual direct or flooded path packet
  budget.

### Device-level lifecycle, timers and events

Lifecycle and timers are device-wide, not tied to a repeater. Inside an app
use the app-scoped `@app.boot`, `@app.shutdown`, `@app.every(seconds)` and
`@app.after(seconds)` so failed-startup cleanup can remove them. The global `mesh.*`
equivalents are for standalone scripts, REPL work and tests:

```python
@app.boot
@app.shutdown
@app.every(seconds=30)
@app.after(seconds=2.5)
def tick():
    ...
```

Typed device observers in an app use `@app.listen(event, when=None)` or
`app.listen(event, handler, when=None)` (the global `mesh.listen` form is for
standalone scripts and tests). Device events are
`filtering.Events.DEVICE_RX`, `DEVICE_TX`, `DEVICE_ADVERT` and
`PACKET_OUTCOME`. `DEVICE_RX` is the pre-node-filter raw frame observer and
also sees duplicate frames; `DEVICE_TX` carries `Packet.origin`;
`DEVICE_ADVERT` carries the verified/unverified `Advert` mapping;
`PACKET_OUTCOME` carries a per-frame outcome record with stage decisions and
is covered under the filtering toolkit below. Both the decorator and explicit
form return a subscription handle with `close()`.

```python
from mcmpy import filtering as flt

@mesh.listen(
    flt.Events.DEVICE_RX,
    when=flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM),
)
def on_raw(ctx):
    frame = ctx.source          # shared immutable Packet
    print(frame.payload)
```

Handlers receive an `mcmpy.events.EventContext`, not a mutated source object.
`ctx.source` is the immutable packet, message, advert mapping, request mapping
or other event object. `ctx.facts` holds the values used for matching;
`ctx.captures` holds named MicroPython `re` match objects from successful
positive branches. `ctx.event`, `ctx.node`, `ctx.device` and `ctx.subscription`
complete the context.

Listener return values are ignored. Effects are explicit context calls:
`ctx.claim()` claims a protocol request (synchronous handlers only) so built-in
automatic responders stay silent, and `ctx.reply(text)` requests a reply on a
message event. Effects are applied by the owning service only after the handler
returns successfully. An effect that is not allowed on the event raises
`ValueError`. Multiple matching listeners all run in registration order; one
listener cannot stop the others. Async handlers are scheduled as asyncio tasks
and can perform ordinary async I/O and sending after an await.

Fact providers supply application fields without precomputing values on every
frame. `node.add_provider(event, fields, fn)` or
`app.add_provider(event, fields, fn)` registers a read-only provider. Providers
run only when an active condition on that event references
one of their fields. A provider exception leaves those fields unknown and is
recorded in `node.errors()`.

### Node events, stages, responders and commands

Node listeners use `@node.listen(event, when=None)` or
`node.listen(event, handler, when=None)`. Node events are
`filtering.Events.RX`, `TX`, `MESSAGE`, `ADVERT`, `REQUEST`, `RESPONSE`, `ACK`,
`PATH`, `TRACE`, `CONTROL`, `COMMAND` and `DECISION`. Conditions are validated
against each event's descriptor when registered: for example a rule referring
to `Field.TEXT` on an admission stage or `Field.ADVERT_VERIFIED` on `MESSAGE` is
rejected immediately. Available fields are exported by
`flt.export_catalog()`.

```python
@node.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(
        flt.Field.TEXT, flt.Operator.REGEX, r"^cmd (\w+)$", capture="arg"
    ),
)
def on_cmd(ctx):
    ctx.reply("ok " + ctx.captures["arg"].group(1))
```

Core field names are stable strings such as `packet.payload_type`,
`message.channel`, `message.sender`, `message.text`, `message.kind`,
`advert.verified`, `request.data`, `command.args` and `node.battery_mv`.
`Field.SENDER`, `Field.TEXT` and `Field.CHANNEL` are the shared decoded
message fields (also available on decoded `RX`/`TX` views and `RELAY`);
`Field.PACKET_PAYLOAD` exposes raw payload bytes. Operators
are `IS`, `IN`, `INTERVAL`, `REGEX` and `CONTAINS`. Compose conditions with
`All`, `Any` and `Not`; matching is three-valued (`TRUE`, `FALSE`, `UNKNOWN`)
and `Not(unknown)` stays unknown. `Predicate(fn)` adds a runtime-only custom
condition for in-code policies; it cannot be serialized to JSON.

#### Stage policies

Decisions are installed as compiled policies on named stages:

- `Stages.ADMIT` runs before local delivery and relaying. Its packet view has
  wire fields only (no decryption). A drop returns `RX_DROPPED_GATE`.
- `Stages.RELAY` runs before forwarding. Its packet view includes decrypted
  `channel`, `sender` and `text` when this node has the keys. A drop refuses
  forwarding but still allows local node handling, matching a relay filter.

`node.set_policy(stage, policy)` accepts a `FilterPolicy` or a `StagePolicy`
(`AdmissionPolicy` / `RelayPolicy`). Installation validates field availability,
effects and adaptive checks, increments the stage revision, and swaps the plan
atomically. An invalid revision leaves the previous plan active. It returns a
stage handle with `replace(policy)` and `close()`. `node.remove_policy(stage,
revision=None)`, `node.policy(stage)` and `node.stage_revision(stage)` inspect
and remove policies.

```python
plan = flt.RelayPolicy(
    guards_before=(("builtin:loops", guard_policy),),
    operator=("user", user_policy),
    adaptive=[("advert_limiter", flt.AdvertLimiter(limit=4, window_ms=60000))],
    guards_after=(("builtin:fallback", fallback_policy),),
)
node.set_policy(flt.Stages.RELAY, plan)
```

Evaluation order is fixed: mandatory before-guards run to completion; the
operator policy uses first match (`DROP`, `FORWARD` or `ALLOW`); drop stops;
`ALLOW` marks the packet exempt from adaptive checks; non-exempt adaptive checks
probe in order and may veto; after-guards run unless already dropped. Guards
must be enforcing and contain only drop rules, so neither user rules nor an
adaptive exemption can bypass a mandatory guard. A shadow policy reports the
intended verdict with `decision.enforce == False` and changes neither traffic
nor learned state.

Adaptive checks have two phases. `probe(facts, now_ms)` is read-only and
returns `(veto, observation)`. Observations are committed by the runtime only
after the C kernel reports the packet's real outcome (admission accepted or
packet actually forwarded), so dropped, kernel-blocked and shadow traffic never
pollutes learned state. Fixed kernel checks (deduplication, hop limits, loops,
regions, airtime and duty cycle) remain in C and are not policy rules.

#### Responders

Responders are node services with ordered reply policies:

```python
node.add_responder("help", flt.FilterPolicy(rules=[
    flt.Rule(
        "help",
        flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#help"),
            flt.ValueMatch(
                flt.Field.TEXT, flt.Operator.REGEX, r"^help (\w+)$", capture="topic"
            ),
        ]),
        flt.Action(
            flt.ActionKind.REPLY,
            reply=flt.ReplyTemplate([
                flt.TemplatePart.literal("Try #"),
                flt.TemplatePart.capture("topic", 1),
                flt.TemplatePart.literal(" - battery "),
                flt.TemplatePart.node_state(flt.NodeField.BATTERY_MV),
            ], cooldown_s=30),
        ),
    )
]))
```

Responder rules only allow `REPLY`. For each inbound message, responders run in
registration order and the first matching responder owns the response; a
cooldown suppresses that response without falling through to another responder.
The service owns self-message suppression, duplicate suppression, cooldown
keys and reply routing. Message properties and regex captures are frozen at
match time; node-state values are read while rendering the reply. A missing
required state value fails the whole reply rather than sending partial text.
Template output is bounded by `MAX_REPLY_LEN`; the bot still chooses any
application-specific truncation. `node.remove_responder(handle_or_record)`
removes one and `node.responders()` lists active policies.
`node.add_state_provider(field, fn)` adds a node-state value usable by
`TemplatePart.node_state`; built-ins include `BATTERY_MV`, `UPTIME_S`,
`NOW_S` and `NODE_NAME`.

#### Commands

`@node.command(name, fn=None, role=None, roles=None, admin=False, when=None)`
or `node.command(name, handler, ...)` returns a `CommandSubscription` handle.
Authorization is mandatory and checked before condition matching or the
handler. The handler receives a `CommandContext` with `name`, `args`, `role`,
`facts`, `captures` and `context.reply(text)`; the return value is ignored.
`when` can match command facts (`Field.COMMAND_NAME`, `COMMAND_ARGS`,
`COMMAND_ROLE`) using the same condition vocabulary and captures. A failed
condition leaves the command unknown. Roles are named strings (`role="admin"`,
`roles=("admin", "operator")`); local `node.run_command` defaults to `owner`
(allows all), companion sessions carry `admin` or `client`. `admin=True` is a
shortcut for `role="admin"`.

#### Diagnostics and introspection

Each stage policy keeps per-rule counters and timings. `node.decision_records()`
returns bounded RAM-only `DecisionRecord` objects with stage, source, rule id,
verdict, effect, reason, enforcement mode, elapsed microseconds and errors.
`node.decision_dicts()` returns serializable dictionaries and
`node.clear_decisions()` resets the ring. `node.hooks()` lists active
listeners, policy revisions, rules, responders, commands and timers. Local
diagnostics are never added to MeshCore frames or companion protocol pushes.
Every decision is also dispatched as an observation-only `DECISION` event with
`Field.DECISION_STAGE`, `DECISION_RULE`, `DECISION_SOURCE`, `DECISION_VERDICT`,
`DECISION_EFFECT` and `DECISION_ENFORCE` facts.

`node.add_provider`, `node.add_state_provider`, `node.add_responder` and
`node.set_policy` return handles or fields that can be passed to their matching
remove methods. Lifecycle callbacks inside apps use `@app.boot`,
`@app.shutdown`, `@app.every` and `@app.after`.

### Filtering toolkit

`mcmpy.filtering` provides reusable, RAM-bounded rule evaluation, policy files
and state helpers independent of any app or node. Regex matching uses
MicroPython `re`, so byte-oriented matching, ASCII classes, supported syntax
and lack of Unicode case folding or normalization are the contract. Fixed
vocabularies are grouped constants (`Operator`, `ActionKind`, `Field`,
`Events`, `Stages`, `Mode`, `Verdict`, `PartKind`, `ValueType`); persisted
files store stable readable names, never numeric constant values.

- **Facts and conditions**: `Facts.from_packet`, `from_message`, `from_advert`,
  `from_request`, `from_response`, `from_ack`, `from_path`, `from_control`,
  `from_trace`, `from_command`, `from_decision` or `Facts(values)` build known
  facts. Missing values are `UNKNOWN`. `ValueMatch(field, operator, value,
  capture=None)` supports `IS`, `IN`, `INTERVAL`, `REGEX` and `CONTAINS`.
  `PathMatch(hashes, anchor="any")` matches a sliding chain of 1 to 4 adjacent
  flood path hashes with anchors `any`, `first`, `last` or `whole`, comparing
  the leading `min(hash length, path hash size)` bytes. Packet facts include
  `packet.hash`, `packet.path_hash_size` and `packet.path_bytes`. Captures are
  kept only from successful positive branches; `Not` never publishes captures
  and failed `Any` branches do not either.
- **Rules and actions**: `Rule(id, when, then, enabled=True, probability=100,
  throttle_s=0)` pairs a condition with `Action(kind, reason="", reply=None)`.
  Kinds are `DROP`, `FORWARD`, `ALLOW` and `REPLY`. Probability is a
  deterministic FNV-1a roll over the rule id and packet hash. `throttle_s` is a
  per-rule rate gate: the first matching packet in each window slips past and
  further matches inside the window decide the rule. Failed gates fall through
  to the next rule. `ReplyTemplate` contains `TemplatePart` literal,
  message-field, named capture with group number, or node-state items.
  `render(facts, captures, state_values)` returns `None` if a required value is
  unavailable and bounds output by `MAX_REPLY_LEN`.
- **Policies and stages**: `FilterPolicy(enabled=True, default=..., mode=...,
  rules=[...])` is an ordered first-match document; `Mode.SHADOW` reports intent
  without enforcement. `StagePolicy`, `AdmissionPolicy` and `RelayPolicy`
  compose before-guards, operator, adaptive checks and after-guards.
  `FilterPlan(sources)` remains available for simple ordered static plans.
  `Decision` carries rule, source, verdict, effect, reason, captures, replies,
  adaptive exemption, observations and errors without applying effects.
- **Adaptive and matching state**: `AdvertLimiter` (time-windowed origin
  history committed only for forwarded adverts), `RateLimitCheck` (two-phase
  per-window limit), `QuietHoursCheck`, `BatteryGateCheck`, `SpamFilter`
  (signals, warm-up, bounded history, observation mode by default with
  optional `enforce=True` veto threshold), and
  `DeadPairFilter` (pending request/reply correlation with throttled probes).
  Generic primitives remain available: `BoundedTable` with TTL and custom
  eviction, `BloomFilter`, `RotatingBloom`, `RateGate` with
  `probe`/`commit`/`allow`, `Correlator`, `Scorer`, `canonical_text` and stable
  `fingerprint`/`text_fingerprint`/`sender_text_fingerprint`/
  `token_fingerprint` helpers. All learned state is RAM-only.
- **Policy files**: `FilterFile(path, kind, model_cls).load()/save(model)`
  stores one JSON document with a `kind`/`format`/`document` envelope. Multiple
  independent files are supported and nothing assumes one per app. Native
  nested objects and arrays are validated by the model classes. Saves validate
  first and use `storage.atomic_write`; loads fall back to `.bak`, never write
  defaults and raise for an existing invalid file. Constructing or loading a
  store writes nothing.
- **Relay filter document**: `RelayFilterDocument` is the single-repeater
  filter document used by the Repeater app. It holds ordered `RelayRule`
  entries (id, name, enabled, `drop` or `allow`, semantic match fields,
  probability and throttle), service settings for `advert_limiter`
  (`enabled`, `hours`) and `dead_pair` (`enabled`), and filter-owned
  `RelayChannel` keys. Rule predicates cover payload types, route, hop, length,
  SNR and RSSI intervals, source hashes, path chains and anchors, path hash
  widths, channel names and hash, regions, sender regex and text regex.
  Hashtag channel keys derive from the channel name; other channels need a 16
  or 32 byte key. `compile()` validates and returns the relay `StagePolicy`,
  adaptive service objects, filter channel list and active flag. Channel keys
  are passed to `runtime.set_filter_channels(...)` so relay-stage decryption
  uses them without touching the node's own channel store.
- **Packet outcome event**: device listeners for `Events.PACKET_OUTCOME`
  receive one record per received frame with `node_pubkey`, timestamp, type,
  route, hops, SNR, RSSI, packet hash, decoded channel/sender/text when the
  filter keys decrypt them, an `outcome` (`forwarded`, `blocked`, `local`,
  `duplicate` or `transit`) and a `decisions` list carrying stage, rule id,
  source, effect, verdict, enforcement and errors. Stage-dropped packets are
  included even though they never reach node event handlers.
- **Repeater app integration**: the Repeater app stores
  `/config/apps/repeater/filters.json` as a `repeater.filters` file, applies it
  at boot and while active without needing a browser connection, and exposes
  `GET /api/filters`, `PUT /api/filters` (expected `revision` plus whole
  `document`), `POST /api/filters/reset`, `POST /api/filters/stats/reset`,
  `POST /api/filters/channels`, `DELETE /api/filters/channels`,
  `GET /api/packets` and `GET /api/state`. Invalid revisions or documents leave
  the active plan unchanged. Standard repeater configuration stays in MeshCore
  clients.

```python
from mcmpy import filtering as flt

store = flt.FilterFile(
    app.config_dir() + "filters.json",
    "repeater.filters",
    flt.RelayFilterDocument,
)
doc = store.load()
compiled = doc.compile()
node.runtime.set_filter_channels(compiled["channels"])
if compiled["active"]:
    node.set_policy(flt.Stages.RELAY, compiled["policy"])
```

### Packet, Message and Advert helpers

Wire route and payload constants are named by the `mesh.Route`
(`TRANSPORT_FLOOD`, `FLOOD`, `DIRECT`, `TRANSPORT_DIRECT`) and
`mesh.PacketType` (`REQ`, `RESPONSE`, `TXT`, `ACK`, `ADVERT`, `GRP_TXT`,
`GRP_DATA`, `ANON_REQ`, `PATH`, `TRACE`, `MULTIPART`, `CONTROL`,
`RAW_CUSTOM`) namespaces; the canonical `ROUTE_*` and `PAYLOAD_*` constants are
also exported from `mcmpy`.

- **`Packet`** is **immutable read-only** (attribute assignment raises). Fields:
  `raw`, `route`, `payload_type`, `payload_version`, `transport`, `path`,
  `path_hash_size`, `path_hash_count`, `payload`, `snr`, `snr_q4`, `rssi`,
  `timestamp_ms`, `flags`, `detail`, `origin` (TX). Node-local view adds
  `channel`, `sender`, `text`, `region`.
- Packet helpers: `payload_len`, `hops`, `is_flood`, `is_direct`, `is_group`,
  `route_char` (`"D"`/`"F"`), `payload_type_name`, `channel_hash`,
  `src_hash` (req/response/txt/path source hash byte), `packet_hash`, `score`,
  `forwarded`, `dropped`, `path_tokens()`, `path_text(max_chars=None, upper=True, sep=" ")`.
  `mesh.format_path(raw, hash_size=1, max_chars=None, upper=True, sep=" ")`
  formats raw grouped path bytes with the same options.
  Fork filter inputs map to: `type` -> `payload_type`/`payload_type_name`;
  `route` -> `route`/`is_flood`/`is_direct`; `hops` -> `hops`; `len` ->
  `payload_len`; `snr`/`rssi`; `src` -> `src_hash`; `path`/`hsize` ->
  `path`/`path_hash_size`/`path_tokens`; `chan` -> node view `channel`;
  `chanhash` -> `channel_hash`; `region` -> node view `region`; `sender`/`text`
  -> node view `sender`/`text`. `prob`, `throttle` and `action` are covered by
  `Rule(probability=..., throttle_s=...)` and `ActionKind.DROP`/`FORWARD`.
- **`Advert`** is a dict subclass supporting attribute access (`adv.verified`,
  `adv.pubkey`, `adv.timestamp`, `adv.name`, `adv.lat`, `adv.lon`, `adv.snr`,
  `adv.rssi`, ...).
- **`Message`** fields: `kind`, `text` (body only; the `"sender: "` wire prefix
  is split off), `sender`, `raw_text` (original decoded text), `channel`/
  `channel_name`, `contact`/`pubkey`/`contact_name`, `data`/`data_type` for
  channel data (for signed contact text, `data` is the 4-byte author prefix),
  `timestamp`, `snr`, `rssi`, `hops`, `path`,
  `path_hash_size`, `path_text(...)`, `is_flood`, `txt_type`, `raw`.
  `msg.reply(text, sender_name=None, delay_ms=0, timestamp=None)` replies on
  the same channel/contact (channel replies preserve flood semantics and sender
  name).

### Apps and manager mode

Apps are standalone Python packages under `/apps/<id>/` with an `app.json`
manifest and an `__init__.py` marker. Any number of installed apps can be
enabled in the manager; enabling or disabling takes effect on the next boot.
A frozen boot hook loads all enabled apps into one shared device loop. There
is no legacy `/main.py` boot path: with no runnable enabled app the device
enters manager mode. While enabled apps run, a built-in read-only **launcher**
also serves port `80` (the manager port) and lists the successfully started
apps with links to their declared web UIs. Manager mode remains exclusive and
never runs at the same time as the launcher or apps. An app manifest has `id`,
`name`, `version`, `description` (optional), `api_version`, `entry`, `files`,
optional `port` and optional `network` (`"optional"` default or `"required"`).
Unknown fields are rejected. `port` is an optional integer `1..65535` for the
app's HTTP UI; port `80` is reserved for manager mode and the launcher.
Omitted `port` means a headless app, which the launcher still lists without a
link. `network: "required"` marks an internet/WiFi-dependent app such as
Observer or AI Chat; it holds WiFi up through a network session while the app
runs instead of conflicting with `wifi_auto_stop`. `id` must be a valid lowercase
Python package identifier (`a-z`, `0-9`, `_`, starting with a letter). `entry`
is a required extensionless Python module path such as `main` for `main.py`;
mcmpy imports the app as
`<id>.<entry>` and resolves the installed source or compiled file, preferring
source when both exist. `files` is a required non-empty list of
`{"path": "..."}` objects with an optional boolean `compress` flag (default
false). Paths are relative regular files, unique, and must include both
`__init__.py` and `<entry>.py`; generated files such as `.mpy`, `.pyc`,
`.pyo` and temporary files are rejected, as is `compress: true` on Python
files or an existing `.gz` path. `app.json` itself is always included
implicitly. `api_version` is the minimum SDK API level the app requires;
manager validation rejects manifests newer than the platform
`mesh.API_VERSION` but accepts older values, so a version 1 app is allowed on
a platform at API version 2. That is a one-sided gate, not a compatibility
guarantee: during active development mcmpy's own backwards compatibility is
not a contract.

Each app's entry module defines `setup(app)`, called with an explicit
`mesh.AppContext` (`app`). Apps never call `mesh.run()`, use global
`app_config_dir`, or enumerate other apps. App-scoped APIs:

- `app.id`, `app.name`, `app.version`, `app.description`, `app.port`,
  `app.app_dir` (`app.port` is the manifest HTTP port or `None` for a headless
  app; built-in web apps pass it to their server so the manifest and launcher
  link stay aligned)
- `app.config_dir(name=None)` -> `/config/apps/<id>/` with trailing `/`
- `app.config(name=None, autosave=True, **fields)` -> typed `Config` rooted
  in the app's private config directory
- `app.Repeater(config_name, ...)` and `app.Companion(config_name, ...)`:
  create app-owned nodes; node persistence and node configs scope under the
  app directory
- `app.listen(event, handler=None, when=None)` and
  `app.add_provider(event, fields, fn=None, name=None)` for device-wide typed
  listeners and fact providers
- `app.every(seconds)`, `app.after(seconds)`, `app.boot(fn)`,
  `app.shutdown(fn)` for app-owned timers and lifecycle hooks
- `app.create_task(coro)`, `await app.start_server(host, port, handler)` and
  `app.track_server(server)` for app-owned async work
- `app.errors()` returns recent shared device-loop errors for diagnostics

Nodes created through `app` expose the full node API (`node.listen`,
`node.command`, `node.set_policy`, `node.add_responder`, telemetry providers,
messages, channels, contacts and so on). Helper modules import within their
own package (`from <id> import helper` or relative imports), so two apps can
both have `main.py`, `helper.py` or `utils.py` without collisions. The
packaging tool rejects imports outside the app package or frozen
SDK/platform modules.

Radio, network and manager configs remain device-global. Shared WiFi mode and
credentials plus LoRa radio settings are provisioned in manager mode; apps
request shared network startup with `await net.ensure_started(...)` and do not
duplicate provisioning or expose radio configuration editors. One
repeater, one BLE-enabled companion and the kernel node slot pool are
device-wide limits; a conflicting app fails during startup and is skipped
while other apps keep running.

Enabled apps, per-app failure counts, quarantine state and last errors live in
`/config/manager/apps.json`. If setup or startup of an app fails, the runtime
rolls back everything that app registered (device listeners, timers, hooks,
providers, tasks, servers and nodes with node listeners, commands, stage
policies, responders and telemetry) and continues with the remaining apps.
After `MAX_BOOT_FAILURES` failed starts the app is quarantined and skipped on
later boots until it is re-enabled or reinstalled. Manager mode
starts when no runnable app remains, when the boot flag is set, or when the
recovery button gesture is seen. Manager mode handles files, app
enable/disable/install/uninstall plus shared WiFi and LoRa radio
settings over device-served HTTP and requires the shared web password stored
as a salted hash in `/config/manager/config.json`, managed through
`mesh.auth`. The launcher uses the same shared auth/session gate and serves
`GET /api/state`, `GET/POST/DELETE /api/session`, `POST /api/reboot` and
`POST /api/manager`; it has no write/config endpoints. Manager mode starts when
no runnable app remains, when the boot flag is set, or when the recovery
button gesture is seen.

`tools/package_app.py` builds installable zips from the manifest `files` list
only, with no directory scan or implicit exclusions. It compiles listed `.py`
files to `.mpy` by default and leaves the manifest unchanged; pass `--no-mpy`
to package source files instead. A `compress: true` file is gzipped into
`<path>.gz` and the original is omitted; `http.StaticFiles` resolves the
logical name to the compressed file and serves it with `Content-Encoding:
gzip`, a content ETag and conditional requests. Both source and compiled
packages run on supported MicroPython firmware. Installed manifests from
before the `files` field are invalid and require reinstalling the app. See
`docs/user-guide.md` for the user flow and `apps/repeater/README.md`,
`apps/companions/README.md` and `apps/bot/README.md` for the premier apps.

Apps with a browser UI, terminal/CLI or other user-facing control surface
should provide a clear **Return to manager** action that confirms and calls
`mesh.reboot_to_manager()`; web apps with the shared nav, topbar and auth flow
use the shared profile menu and redirect to manager mode after the reboot
window. That call
only sets the boot flag and resets: manager mode is not an app and never starts
in-process. Connected firmware also exposes the admin `mcmpy manager boot` and
`mcmpy power` CLI commands on companions and repeaters; `mcmpy manager boot`
sets the same boot flag without resetting, so a later `reboot` enters manager
mode. Headless apps should
document the recovery button gesture during boot, the boot flag path, or the
CLI command. Ordinary restarts of healthy apps stay with the enabled apps. See `apps/README.md` for app authoring guidance.

### Persistence & memory model

- Node config directories hold an atomic flat JSON key/value document at
  `<config-dir>/config.json` (`.tmp` → rename with `.bak` fallback via
  `mcmpy.storage`). Under an app, `<config-dir>` is
  `/config/apps/<app-id>/<name>/`. Radio tuning, duty cycle, CAD and RX power
  saving live in the fixed `RadioConfig` at `/config/radio/config.json`; node
  configs do not carry radio `sys.*` KV entries or duty/CAD fields.
  Device-global network settings live at
  `/config/network/config.json`, power saving settings at
  `/config/power/config.json` and manager settings (including the shared web
  password salt/hash) at `/config/manager/config.json`. Autosave is default;
  snapshot state includes identity
  seed/pubkey, name, contacts + learned paths/meta, channels/PSKs,
  KV/regions/admin verifier. Own position is stored in config fields and
  re-applied on load. Contact advert blobs for companion export/share are
  stored in `<config-dir>/adverts.json` (pubkey hex → raw advert hex) so
  shared/exported contacts survive reboot; Repeater ACL state uses
  `<config-dir>/acl.json`. Public storage helpers: `storage.exists(path)`,
  `storage.load_json(path, default=None)` (falls back to `.bak`),
  `storage.save_json(path, doc)` (atomic write with trailing newline),
  `storage.atomic_write(path, data)` and `storage.read_file(path)`.
- Ephemeral/RAM-only, never written to flash: RX/TX packets, message inbox
  (no fixed count cap by default; set one with `node.inbox_limit(N)` or
  `Messenger(max_inbox=N)`),
  pending ACK/request futures, dedup/seen caches, companion session/outbox
  state, stats/errors/timers/rate-limit state.
- Packet buffers are shared at device level; `Packet` objects are immutable.
  Messages decrypt per node (different identities/keys) and reference the
  same raw frame bytes.
- C kernel state uses heap tables throughout: events, outbound, dedup,
  contacts, channels, KV and timers start at small or zero initial capacities
  and grow on demand up to fixed ceilings. Raising a ceiling later does not
  change static or initial allocation sizes. Per-node kernels are created on
  demand by `_mcmpy` and released when a node is disposed, so node count is
  limited by available RAM; the shared radio loop's kernel list and TX queue
  also grow dynamically within their own ceilings.
- Firmware images freeze the selected board profile as `_mcmpy_board`; a single
  `/boards/*.json` file overrides it. ESP32 images freeze the full SDK plus
  micropython-lib `ssl`, `requests` and `mip`, the boot hook and manager mode,
  and the manager UI HTML, CSS and JS as gzip byte constants. The legacy `supervisor`, signed `bundle`/`distribution`, legacy
  `companion` app helpers and `sim` modules have been removed.

## Internal runtime engine

The low-level `mcmpy._runtime.Runtime` engine wraps one C kernel handle and
backs the public node classes and the CPython ctypes/virtual-mesh tests; it is
not part of the public SDK exported by `mcmpy.__init__`. The supported public surface
is the device/node API above. The CPython virtual-mesh test helper lives in
`tests/virtual_mesh.py`. There is no Supervisor or signed app-bundle
distribution layer, and no legacy JSON-lines companion session; apps and
manager mode are plain filesystem/app-scoped-config features described above.

### Companion protocol

Binary MeshCore/OpenHop framing over TCP (`Companion(port=...)`), BLE
(`ble=True`), or in-memory transports lives in
`mcmpy.meshcore_companion` / `mcmpy.ble_companion`. One connection slot per
companion node; `SessionACL` controls admin/read-only/secrets/writes; optional
TLS uses `tls_cert=` + `tls_key=`. Commands/events/config map to the node APIs
above; roles are passed to CLI command dispatch. BLE uses `bluetooth`/
`ubluetooth` where available.
