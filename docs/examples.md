# mcmpy SDK examples

These examples use the fundamental node API. Autosave is on by default for
all `Config` objects, so provisioning blocks do not need an explicit `save()`:
dirty config is flushed by the node/device lifecycle and field mutations.

```python
import mcmpy as mesh
from mcmpy import battery, clock, filtering as flt, util
```

## Common node setup

`Config` fields are typed handles: `cfg.field.get()`, `cfg.field.set(value)`,
`cfg.field.schema()`. Node configs have fixed core schemas and reject extra
fields; user settings use a separate `mesh.Config`.

```python
rpt = mesh.Repeater("hilltop")
rpt.private_key(bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"))
rpt.set_position(45.5, -122.5)
rpt.add_region("#oma")

app = mesh.Config(
    "snr_filter",
    min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold (dB)"),
)
```

## 1. `#test` chat bot companion

A bot is a headless `Companion` (`port=None, ble=False`) with a message
handler. Case-insensitive exact triggers; global 5-second reply gate; replies
use the received path and preserve incoming scope/profile.

```python
bot = mesh.Companion("test-bot", port=None, ble=False)
bot.private_key(bytes.fromhex("..."))
bot.add_channel("#test")                # hashtag key derived from name

BOT_NAME = "TestBot"
TRIGGERS = {
    "test": "path", "path": "path", "mt": "path",
    "t": "path", "p": "path", "m": "path",
    "ping": "ping", "help": "help", "h": "help",
}
REPLY_LIMIT = util.RateLimiter(5)


@bot.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#test"),
)
def on_test(ctx):
    msg = ctx.source
    kind = TRIGGERS.get((msg.text or "").strip().lower())
    if kind is None or not REPLY_LIMIT.allow():
        return
    sender = msg.sender or "unknown"
    if kind == "ping":
        body = "@[%s]" % sender
    elif kind == "help":
        body = "Commands: ping, test"
    elif msg.hops == 0:
        body = "@[%s] 0h\ndirect" % sender
    else:
        body = "@[%s] %dh\n%s" % (sender, msg.hops, msg.path_text(max_chars=48))
    msg.reply(body, sender_name=BOT_NAME, delay_ms=util.jitter_ms(1000, 3000))
```

## 2. Repeater battery relay policy

The relay stage only controls forwarding; node-originated messages/adverts
and local handling are unaffected. State/debounce state is RAM-only.

```python
GATE = mesh.Config(
    "battery_gate",
    suspend_mv=mesh.Int(3300, min=1, max=10000),
    resume_mv=mesh.Int(3500, min=1, max=10000),
)
switch = util.Hysteresis(
    GATE.suspend_mv.get(), GATE.resume_mv.get(), samples=3
)


def sample_battery():
    mv = battery.voltage_mv()
    if mv is not None:
        switch.update(mv)


@mesh.boot
def sample_on_boot():
    sample_battery()


@mesh.every(seconds=30)
def sample_periodically():
    sample_battery()


rpt.set_policy(
    flt.Stages.RELAY,
    flt.RelayPolicy(
        operator=("battery", flt.FilterPolicy(rules=[
            flt.Rule(
                "battery-low",
                flt.Predicate(lambda facts: switch.active),
                flt.Action(flt.ActionKind.DROP, reason="battery low"),
            )
        ]))
    ),
)
```

## 3. Mesh clock sync

Not a built-in firmware feature: user code consumes global advert events and
the shared device clock. Algorithm constants are script-local.

```python
BUILD_EPOCH = mesh.build_epoch()
SLOTS = 33
MIN_AGREE = 22
TOLERANCE_S = 60
MIN_STEP_S = 60
samples = {}


@mesh.listen(flt.Events.DEVICE_ADVERT)
def learn_time(ctx):
    adv = ctx.source
    if not adv.verified or adv.pubkey == rpt.pubkey:
        return
    if adv.timestamp < BUILD_EPOCH or adv.pubkey in samples:
        return

    samples[adv.pubkey] = adv.timestamp - clock.now_seconds()
    if len(samples) < SLOTS:
        return

    offsets = list(samples.values())
    samples.clear()
    median = util.median(offsets)
    agree = 0
    for offset in offsets:
        if abs(offset - median) <= TOLERANCE_S:
            agree += 1
    if agree >= MIN_AGREE and abs(median) > MIN_STEP_S:
        clock.set_unix(clock.now_seconds() + median)
```

## 4. Hard-coded forwarding filters

Relay stage plans use one condition vocabulary and first-match rules. Content
fields (`message.channel`, `message.sender`, `message.text`) are populated from
this node's channel keys; wire fields (`packet.payload_type`, `packet.channel_hash`,
`packet.hops`, `packet.snr`, `packet.payload`, `packet.origin`, ...) are always
available. Direct-routed group traffic is not decrypted for content rules,
matching MeshCore repeater behaviour. `Predicate` handles dynamic state that is
not a declarative field (for example a rate limiter), while `AdvertLimiter`
handles committed advert history.

```python
rpt = mesh.Repeater("filtered_rpt")
rpt.add_region("#oma")
for name in ("#memes", "#weather", "#wardriving", "#local", "#test"):
    rpt.add_channel(name)           # keys needed for content filters

SENDER_LIMIT = util.RateLimiter(60, max_keys=256)
BLOCKED_SENDERS = ("SpamBot", "BeaconBot")
BAD_SRC = (0xA7, 0x11)

rules = [
    flt.Rule(
        "allow-weather",
        flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#weather"),
            flt.ValueMatch(flt.Field.SENDER, flt.Operator.IS, "WeatherStation"),
        ]),
        flt.Action(flt.ActionKind.FORWARD),
    ),
    flt.Rule(
        "drop-memes",
        flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#memes"),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-wardriving-hops",
        flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#wardriving"),
            flt.ValueMatch(flt.Field.HOPS, flt.Operator.INTERVAL, [2, None]),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-blocked-senders",
        flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IN, ["#local", "#weather"]),
            flt.ValueMatch(flt.Field.SENDER, flt.Operator.IN, list(BLOCKED_SENDERS)),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-spam-beacon",
        flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#test"),
            flt.ValueMatch(flt.Field.SENDER, flt.Operator.IS, "SpamBot"),
            flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, "^BEACON"),
            flt.ValueMatch(flt.Field.HOPS, flt.Operator.INTERVAL, [2, None]),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "sender-rate",
        flt.Predicate(
            lambda facts: facts.get(flt.Field.SENDER) is not flt.MISSING
            and not SENDER_LIMIT.allow(facts.get(flt.Field.SENDER))
        ),
        flt.Action(flt.ActionKind.DROP, reason="sender rate"),
    ),
    flt.Rule(
        "drop-weak-advert",
        flt.All([
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.ADVERT),
            flt.Any([
                flt.ValueMatch(flt.Field.SNR, flt.Operator.INTERVAL, [None, -15.0]),
                flt.ValueMatch(flt.Field.HOPS, flt.Operator.INTERVAL, [4, None]),
            ]),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-unscoped-flood",
        flt.All([
            flt.ValueMatch(flt.Field.IS_FLOOD, flt.Operator.IS, True),
            flt.ValueMatch(flt.Field.REGION, flt.Operator.IS, ""),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-bad-source",
        flt.All([
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IN,
                           [mesh.PacketType.REQ, mesh.PacketType.RESPONSE, mesh.PacketType.PATH]),
            flt.ValueMatch(flt.Field.SRC_HASH, flt.Operator.IN, list(BAD_SRC)),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-oversize",
        flt.All([
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IN,
                           [mesh.PacketType.GRP_DATA, mesh.PacketType.RAW_CUSTOM]),
            flt.ValueMatch(flt.Field.LENGTH, flt.Operator.INTERVAL, [121, None]),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
]
rpt.set_policy(flt.Stages.RELAY, flt.RelayPolicy(operator=("user", flt.FilterPolicy(rules=rules))))
```

## 5. CLI commands that set config or runtime state

`role` / `roles` replace boolean `admin`; local `node.run_command()` defaults
to `owner`, companion CLI sessions carry a role (default `admin` for admin
sessions, `client` otherwise).

```python
SETTINGS = mesh.Config(
    "node_settings",
    interval=mesh.Int(30, min=5, max=3600),
    label=mesh.Str("node", max_len=16),
)
# Standalone Config objects are not implicitly attached to a node's CLI;
# register explicitly on the node for get/set commands:
rpt.register_config(SETTINGS)

STATE = {"maintenance": False}


@rpt.command("config")
def show_config(ctx):
    ctx.reply("interval=%d label=%s" % (SETTINGS.interval.get(), SETTINGS.label.get()))


@rpt.command("interval", role="admin")
def set_interval(ctx):
    try:
        SETTINGS.interval.set(int(ctx.args.strip()))
    except (ValueError, TypeError):
        ctx.reply("usage: interval <5..3600>")
        return
    ctx.reply("interval=%d" % SETTINGS.interval.get())


@rpt.command("maint", role="admin")
def maint(ctx):
    cmd = ctx.args.strip().lower()
    if cmd not in ("on", "off", "status"):
        ctx.reply("usage: maint on|off|status")
        return
    if cmd != "status":
        STATE["maintenance"] = (cmd == "on")
    ctx.reply("maintenance %s" % ("on" if STATE["maintenance"] else "off"))


rpt.set_policy(
    flt.Stages.RELAY,
    flt.RelayPolicy(
        operator=("maintenance", flt.FilterPolicy(rules=[
            flt.Rule(
                "maintenance",
                flt.Predicate(lambda facts: STATE["maintenance"]),
                flt.Action(flt.ActionKind.DROP),
            )
        ]))
    ),
)
```

## 6. Observer app

Observer behaviour is not a firmware module. The installable
[`apps/observer`](../apps/observer/README.md) app captures device RX and TX
frames before node filtering, owns a dedicated headless Companion identity and
publishes MeshCore packet, status and passive neighbour documents to up to six
custom MQTT or WebSocket brokers.

Configure identity, region, intervals and brokers in the app UI on port 8400.
WiFi, LoRa radio settings and the shared web password come from manager mode.
The app supports
username/password, observer JWT and no authentication, explicit per-broker TLS
verification choices, bounded shared capture with independent broker cursors,
keepalive and reconnect backoff. See the app README for the documents, topics
and limits.

Connected images include `mcmpy.net`/`mcmpy.mqtt` plus frozen micropython-lib
`ssl`, `requests` and `mip` modules.

## 7. Home Assistant over MQTT

Using the nonblocking `mcmpy.net` and `mcmpy.mqtt` helpers (frozen into mcmpy
ESP32 images). Use an `mqtts://` URL for TLS; `verify_tls=False` disables
certificate and hostname checks explicitly.

```python
import json
import mcmpy as mesh
from mcmpy import filtering as flt, mqtt, net

HA = mesh.Config(
    "home_assistant",
    wifi_ssid=mesh.Str(""),
    wifi_pwd=mesh.Str("", secret=True),
    broker=mesh.Str("192.168.1.10"),
    username=mesh.Str(""),
    password=mesh.Str("", secret=True),
    base_topic=mesh.Str("mcmpy/ha-bridge"),
    channel=mesh.Str("home"),
)
node = mesh.Companion("ha-bridge", port=None, ble=False)
node.add_channel("home", psk=bytes.fromhex("..."))

BASE = HA.base_topic.get()
STATE_TOPIC = BASE + "/last_message"
COMMAND_TOPIC = BASE + "/send"
client = None


@node.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "home"),
)
async def on_mesh_message(ctx):
    msg = ctx.source
    if client is not None:
        await client.publish_async(STATE_TOPIC, json.dumps({
            "sender": msg.sender, "text": msg.text, "channel": msg.channel,
            "snr": msg.snr, "rssi": msg.rssi, "timestamp": msg.timestamp,
        }))


@mesh.boot
async def start_ha():
    global client
    await net.start_sta(
        HA.wifi_ssid.get(), HA.wifi_pwd.get() or None, hostname="mcmpy-ha"
    )
    await net.sync_time()
    client = mqtt.Client(
        "mqtt://%s:1883" % HA.broker.get(),
        client_id="mcmpy-" + node.pubkey.hex()[:8],
        username=HA.username.get() or None,
        password=HA.password.get() or None,
    )
    await client.connect()
    await client.subscribe(COMMAND_TOPIC)
    node_id = node.pubkey.hex()
    await client.publish_async(
        "homeassistant/sensor/%s/last_message/config" % node_id,
        json.dumps({
            "name": "MeshCore last message",
            "unique_id": "%s_last_message" % node_id,
            "state_topic": STATE_TOPIC,
            "value_template": "{{ value_json.text }}",
            "json_attributes_topic": STATE_TOPIC,
        }),
        retain=True,
    )
    while True:
        message = await client.next_message(timeout_ms=25000)
        if message is None:
            await client.ping(timeout_ms=5000)
            continue
        if message.topic != COMMAND_TOPIC:
            continue
        try:
            text = json.loads(message.payload).get("text", "")
        except Exception:
            text = message.payload.decode()
        if text:
            node.send_channel_message(HA.channel.get(), text)
```

HA sends into the mesh by publishing `{"text":"..."}` to the command topic
(via an automation, script, or MQTT text entity). Mesh messages update the
discovered sensor. Both publishing and the subscription loop use the shared
asyncio device loop without blocking LoRa processing.

## 8. Web server and mDNS

ESP32 MicroPython builds include WiFi and ESP-IDF mDNS hostname
responder/query support (`.local`). `mcmpy.http` provides the small HTTP
server, request parsing, JSON responses, validation, static file and SSE
helpers, and `mcmpy.web` supplies the shared session/SSE app helpers, the
`WebApp` lifecycle base and shared `/mcmpy-ui.css` and `/mcmpy-ui.js` browser
assets. Set the hostname through `net.start_sta(..., hostname=...)` or
`net.hostname(...)`:

```python
import mcmpy as mesh
from mcmpy import battery, clock, http, net

PAGE = b"""<!doctype html><html><body><h1>mcmpy node</h1>
<pre id="s">loading...</pre><script>
async function r(){const x=await fetch('/api/status');
document.getElementById('s').textContent=await x.text()}
r();setInterval(r,5000)</script></body></html>"""


def dispatch(method, path, body, headers):
    path, query = http.split_path(path)
    if method == "GET" and path == "/":
        return 200, "text/html", PAGE
    if method == "GET" and path == "/api/status":
        return http.json_response(200, {
            "name": node.name(),
            "pubkey": node.pubkey.hex().upper(),
            "battery_mv": battery.voltage_mv() or 0,
            "now": clock.now_seconds(),
            "stats": node.stats(),
        })
    return http.json_response(404, {"error": "not found"})


@mesh.boot
async def start_web():
    await net.start_sta("ssid", "password", hostname="mcmpy-node")
    await http.start_server(dispatch, "0.0.0.0", 80)
```

`http.start_server(..., ssl=ctx)` can serve HTTPS when an SSL context is
available in the image. Use `http.handle_client(dispatch, reader, writer)` when
you supply your own `asyncio.start_server(...)`; static UI files can be served
through `http.StaticFiles` and live updates through `http.stream_events`. A
dispatch response may include a fourth headers dictionary, and
`http.write_response` streams file-backed bodies in chunks and handles `304`
responses without a body. `http.StaticFiles(root)` derives its whitelist from
`root/app.json` and serves each listed non-Python file at `/<path>` (plus `/`
for `index.html` and `/favicon.ico` for `favicon.svg`), preferring a sibling
`<name>.gz` file with `Content-Encoding: gzip`, adding a content ETag and
`Cache-Control: public, no-cache`, and answering matching `If-None-Match`
requests with `304 Not Modified`. JSON request fields are validated with the
strict `http.want_int`/`want_str`/`want_float`/`want_bool` helpers. Device web
apps use the manager-owned `mesh.auth` service through `mesh.web.WebApp`
(shared `mcmpy_session` SSO cookie for browsers and
`Authorization: Bearer <token>` for non-browser clients), plus `http.cookie`,
`http.set_cookie_header` and `http.clear_cookie_header`. `WebApp.dispatch`
owns the shared session, security, reboot, manager-mode and state envelope;
apps implement `handle_api(...)` for their own routes. The shared browser
helper is loaded from `/mcmpy-ui.js` and its base stylesheet/fonts from
`/mcmpy-ui.css`.

## 9. Sensor telemetry companion

Register typed sensor providers once at startup. The built-in channel 1
battery voltage is refreshed from `battery` automatically, channels 2 and 3 are
explicit here, and the companion `telemetry_modes` permission settings gate
which requests can read environment telemetry. Callbacks run only when a
telemetry request or subscription sample needs them.

```python
sensor = mesh.Companion("greenhouse", port=5000, ble=False)
sensor.position(47.6, -122.3)


@sensor.telemetry(channel=2, kind=mesh.LPP_TEMPERATURE, permission=mesh.TELEM_PERM_ENVIRONMENT)
def temperature():
    return read_temp_c()


@sensor.telemetry(channel=3, kind=mesh.LPP_RELATIVE_HUMIDITY, permission=mesh.TELEM_PERM_ENVIRONMENT)
def humidity():
    return read_humidity_pct()
```

Omitting `channel` allocates the lowest unused channel from 2 upward. Use
`@sensor.raw_telemetry(permission=...)` when a provider must return complete
LPP bytes (for example a polyline or multiple entries); typed kinds are the
exported `mesh.LPP_*` constants. Registration requires an explicit
`permission=`; the RAM-only registry holds at most 32 entries and must be
recreated on boot. `sensor.remove_telemetry(handle_or_callback)` removes one.
Exceptions and out-of-range values are recorded in `sensor.errors()` and the
affected sensor is skipped.

Clients connected to the companion endpoint use standard owner/status/
telemetry requests. Companion request permissions come from `telemetry_modes`
(deny, honour sender contact flags, or allow all) intersected with the request
inverse mask, and no reply is sent without base permission. Companion self
telemetry (`SEND_TELEMETRY_REQ` without a recipient) grants all categories
after session ACL checks. Repeater nodes use the same providers for their
telemetry requests and subscription pushes; see the telemetry service section
in `docs/api.md`.

Companions never advertise automatically: a client can request an advert
(`SEND_SELF_ADVERT`), or app code can call `sensor.send_advert()` explicitly.

## 10. Repeater + private ops companion sharing one radio

Every RX frame fans out to all nodes; only the repeater forwards. The private
ops channel hash is never relayed, while the ops companion decrypts and acts
on it. The operator can connect to the ops companion on TCP port 5000.
Traffic between the co-located nodes themselves (for example a companion
client logging in to the repeater, or one companion DMing another) is
looped back locally and direct packets to a co-located node are not
transmitted on LoRa; flood packets still go on air and are also delivered
to the co-located kernels.

```python
rpt = mesh.Repeater("edge-rpt")
ops_psk = bytes.fromhex("...")
ops = mesh.Companion("edge-ops", port=5000, ble=False)
ops.private_key(bytes.fromhex("..."))
ops.add_channel("ops", psk=ops_psk)
OPS_HASH = ops.channel("ops").hash
state = {"maintenance": False}


rpt.set_policy(
    flt.Stages.RELAY,
    flt.RelayPolicy(
        operator=("ops", flt.FilterPolicy(rules=[
            flt.Rule(
                "ops-local-only",
                flt.ValueMatch(flt.Field.CHANNEL_HASH, flt.Operator.IS, OPS_HASH),
                flt.Action(flt.ActionKind.DROP),
            ),
            flt.Rule(
                "maintenance",
                flt.Predicate(lambda facts: state["maintenance"]),
                flt.Action(flt.ActionKind.DROP),
            ),
        ]))
    ),
)


@ops.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "ops"),
)
def ops_command(ctx):
    msg = ctx.source
    cmd = (msg.text or "").strip().lower()
    if cmd == "maintenance on":
        state["maintenance"] = True
        msg.reply("maintenance on")
    elif cmd == "maintenance off":
        state["maintenance"] = False
        msg.reply("maintenance off")
    elif cmd == "status":
        msg.reply("maintenance %s" % ("on" if state["maintenance"] else "off"))
```

## 11. Client-controlled GPIO companion

A MeshCore/OpenHop companion client connected over TCP/BLE can issue CLI
commands; role-gating and optional admin password protect state changes.

```python
from machine import Pin

relay = Pin(5, Pin.OUT, value=0)
node = mesh.Companion("relay", port=5000, ble=False, admin=True)
node.admin_password("change-me")


@node.command("relay", role="admin")
def relay_command(args):
    cmd = (args or "").strip().lower()
    if cmd == "on":
        relay.value(1)
        return "relay on"
    if cmd == "off":
        relay.value(0)
        return "relay off"
    if cmd == "status":
        return "relay %s" % ("on" if relay.value() else "off")
    return "usage: relay on|off|status"
```

## 12. Internet MQTT → mesh bridge

```python
import json
from mcmpy import net, mqtt    # optional async network/MQTT helpers (frozen SDK)

node = mesh.Companion("outbox-bridge", port=None, ble=False)
node.add_channel("house", psk=bytes.fromhex("..."))


@mesh.boot
async def bridge():
    await net.start_sta("ssid", "password")
    await net.sync_time()
    client = mqtt.Client("mqtts://broker.example:8883",
                         client_id=node.pubkey.hex(),
                         username="mesh", password="secret")
    await client.connect()
    await client.subscribe("mesh/outbox")
    while True:
        message = await client.next_message()
        try:
            req = json.loads(message.payload)
            if req.get("channel") == "house" and req.get("text"):
                node.send_channel_message("house", req["text"])
        except Exception:
            pass
```

`client.publish(topic, payload, retain=False)` queues a QoS 0 PUBLISH without
blocking the radio loop; use `await client.publish_async(...)` or
`await client.drain()` to flush. Incoming QoS 1/2 messages are acknowledged
automatically.

## 13. GPS/NTP time beacon feeding mesh clock sync

```python
beacon = mesh.Companion("time-beacon", port=None, ble=False)
beacon.name("gps-time")
beacon.private_key(bytes.fromhex("..."))
beacon.position(47.6, -122.3)


@mesh.boot
async def sync_clock():
    await net.start_sta("ssid", "password")
    await net.sync_time()          # updates the shared device clock


# No automatic adverts: call beacon.send_advert() explicitly when a signed
# advert with the accurate clock timestamp should be sent out.
```

## 14. Direct-message BBS app

`apps/bbs/` (app id `bbs`) is a `Companion` bulletin board for MeshCore direct
messages with an operator web console on port `8300`. Its DM command surface
follows the MeshCore user experience of Supply Drop BBS: accounts and
Aide/Sysop validation, public and private rooms, paged reading and writing,
Mail, profiles, blocking and moderation. The console uses shared WiFi and the
shared manager password and SSO cookie; it manages accounts, rooms, public
messages, policy, live sessions and activity. Mail contents stay hidden from
the browser and API.

Users add the BBS node's public key as a contact and send DMs to it. The first
account registered becomes a Sysop; later accounts stay Unvalidated until an
Aide or Sysop validates them. A compact command tour:

```text
REGISTER <user> [password]   LOGIN <user> [password]   Q
K  C <room|id>  M  G  N  F [id]  R [id]  S  .FF
E [text]  E @user <text>     .  C
WHOAMI  PROFILE  PASSWD  B <user>  W  U  WHOIS <user>
H  H all  H MAIL  H READ  H POST  H USERS  H NAV  H ACCT
PENDING  V <user>  BAN <user>  TIMEOUT <user> <days>  UNBAN <user>
.ER  .EU <user>  .C <name>  .DR <name>  .DU <user>  .PW <user>
.AIDE <user>  .SYSOP <user>  .USER <user>
OPENACCESS  CLOSEACCESS  GUESTROOM <name>|OFF
```

Drafts are staged with `E` and sent with `.`, cancelled with `C`, and a
repeated `.` or `C` replays the confirmation. `K` lists accessible rooms with
real IDs and unread markers, paging by byte budget. `N` reads new messages in
batches of five; rooms can be switched to newest-first with `.ER`. Reading
mode supports `F`, `R`, `F/R <id>`, `E`, `D`, `H` and `X`.

Mail is private to sender and recipient, with unread notifications shown on
login or the next DM and system notices from `bbs`. Blocking hides a sender's
messages and unblocking reports skipped-message catch-up IDs. `.ER` and
`.EU` are working prompt workflows for room and user settings (see
[`apps/bbs/README.md`](../apps/bbs/README.md) for exact prompts and rules).

Senders enter the BBS contact table from signed chat adverts; the app configures
the node to auto-add chat adverts only and prunes the oldest non-account
contact when the kernel's 100-contact table is full. The app never advertises
automatically; use **Send chat advert now** in the console or call
`send_advert()` explicitly. Replies longer than one DM are split at 156 UTF-8
bytes and paced one chunk at a time with ACK or timeout, using normal MeshCore
ACKs.

State is bounded and stored atomically with `mcmpy.storage` under
`/config/apps/bbs/`: accounts, rooms, policy, blocks, read pointers and
14-day node credentials in `state.json`, and one message list per room in
`msgs/<room_id>.json` (Mail is room `2`). Limits are 32 accounts, 12 rooms,
24 messages per public room, 64 Mail messages, 512-byte bodies, 8 blocks per
account and 16 RAM sessions, with oldest-first eviction. Sessions, prompts,
drafts and the 64-entry operator activity feed are RAM-only. Mail listing and
deletion are rejected by the web API (HTTP 403); the snapshot exposes only the
aggregate Mail count. Old `posts.json` data is ignored.

Open the console at `http://<device-ip>:8300/` after enabling and rebooting.
It provides Overview, Rooms, Accounts, Activity and Settings views, including
room and account management, one-time password reset modals, guest-room and
verification policy controls, session monitoring and **Return to manager**.
See [`apps/bbs/README.md`](../apps/bbs/README.md) for the API route summary.
Install it from manager mode (zip `apps/bbs/`, or release bundle
`mcmpy-app-bbs-2.1.0.zip`).

## 15. Execute MicroPython from the companion/repeater CLI

mcmpy's CLI dispatcher is already generic: `@node.command(..., role=...)`
works for companion `RUN_CLI_COMMAND` frames and for `node.run_command(line)`.
`examples/python_cli/` is an installable example app package that keeps Python
execution as an app policy rather than baking it into the core:

```python
# examples/python_cli/main.py exports install_python_command
from python_cli.main import install_python_command

node = mesh.Companion("shell", port=5000, ble=False, admin=True)
install_python_command(node, "py", "admin")
```

`py` evaluates expressions and executes statements in a persistent namespace
(`mesh`, `node`, `clock`, `battery`, `radio`, `util`, `net`, `mqtt` are preloaded), captures
`print()` output, returns the last expression value, and reports exceptions as
`error: Type: message`. Over TCP/BLE with an admin companion session:

```bash
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "py 1 + 2"
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "py x = 5"
python3 tools/companion_ping.py 192.168.1.50 --port 5000 --cli "py x * 3"
```

The same function can be attached to a repeater:

```python
rpt = mesh.Repeater("hilltop")
install_python_command(rpt, "py", "admin")
# local console/command path: rpt.run_command("py 1 + 2", role="admin")
```

**Security:** `py` is arbitrary code execution with full hardware/filesystem
access. It is registered only for `role="admin"`, so non-admin companion
sessions cannot call it, but only enable `admin=True` on a trusted network or
behind TLS/ACL controls. For a MeshCore-style RF remote CLI, combine
`TXT_TYPE_CLI_COMMAND` handling with `node.run_command(cmd, role="admin")`.

## 16. Repeater and Companions apps

The former monolithic WebUI is split into two standalone premier apps that
share one radio and one manager-owned web password:

- **`apps/repeater/`** (app id `repeater`, port `8000`) always owns the single
  Repeater node. It provides Home, Network (contacts, neighbours, regions, ACL,
  routes and traces), Traffic (live packet stream, inspector, adverts and RF
  diagnostics), and Configure (identity/position, adverts, forwarding,
  passwords, per-node filters/policies and console). Restart is in the profile
  menu and Configure header; Return to manager is in the profile menu. App
  backup and restore live in manager mode.
- **`apps/companions/`** (app id `companions`, port `8100`) is a focused
  companion manager for multiple Companion nodes. It provides **Companions**
  (companion cards with add/edit/remove, endpoint ports in `8101-8199`,
  role/read-only/secrets flags, public key copy, zero-hop and flood adverts,
  BLE picker and live PIN). Day-to-day companion use such as contacts, channels, messaging,
  routes, path discovery and traces belongs in a client connected over TCP or
  BLE. Removing a companion stops its endpoint immediately and erases its saved
  node config directory. It has no console, clock sync, access, power, Traffic
  view or filter editor.

Both apps use the shared responsive navigation, auth flow, dialogs and topbar,
including **Open launcher**, and the same manager-owned password and
`mcmpy_session` SSO cookie. Their manifests declare ports `8000` and `8100`,
so the built-in launcher links to them while apps run on port `80`.
Manager mode sets the salted hash in `/config/manager/config.json`; apps call
`mesh.auth` read-only and accept the cookie (or an `Authorization: Bearer
<token>` header from a non-browser client). One sign-in covers manager and all
apps on the same host, signing out clears it for all apps in that browser, and
changing the password invalidates every session. Both apps use shared WiFi
credentials and the saved hostname from `/config/network/config.json`.

Fresh app state lives under `/config/apps/repeater/state.json` and
`/config/apps/companions/state.json`; node configs live under their app scope.
Old `/config/apps/webui/` data is not migrated. The Companions app has no
small hard-coded companion cap: TCP ports stay in `8101-8199`, new companions
default to the next free port, and current firmware node-pool exhaustion is
reported per node instead of taking down the app. Shared LoRa radio settings,
TX duty cycle, CAD and RX power saving are edited centrally in manager mode's
LoRa view (`POST /api/radio`) and apply to every node; app snapshots and UIs
carry no radio configuration.

The JSON APIs are pure request dispatch on `RepeaterManager` and
`CompanionsManager`. The Repeater app exposes
`GET/POST/DELETE /api/session`, `GET /api/state[?compact=1]`, `GET /api/events`
(SSE), `/api/clock/sync`, `/api/reboot`, `/api/manager`, `/api/repeater`,
`/api/packets`, `/api/filters`,
`/api/filters/nodes/<id>`, `/api/setup`, `/api/advert` and node
regions/contacts/command/advert/discover/trace plus `neighbors/remove` and
`acl/remove`. The Companions app exposes `GET/POST/DELETE /api/session`,
`GET /api/state`, `/api/reboot`, `/api/manager`, `/api/companions` CRUD,
`/api/ble`, and node advert and ble-pin actions. Complete app and config
backup/restore is handled in manager mode. Covered by `tests/test_repeater.py`,
`tests/test_companions.py`, `tests/mpy_repeater_smoke.py` and
`tests/mpy_companions_smoke.py`.

Install from manager mode with `tools/package_app.py apps/repeater` or
`apps/companions`, upload the zip, enable it, restart and open the launcher at
`http://<device-ip>/`, or go directly to `http://<device-ip>:8000/` or
`:8100/`. Both include **Open launcher** and **Return to manager** in the
profile menu.

## 17. Channel Bots app

`apps/bot/` (app id `bot`) is a standalone channel automation app with a web
UI on port `8200`, using the shared WiFi settings. See
[apps/bot/README.md](../apps/bot/README.md) for the full guide and API.

The app owns one shared headless `Companion` with an autogenerated key. It
never advertises, exposes no BLE or TCP companion endpoint, ignores direct
messages and registers no commands. Named bots are local responders on that
station. Each bot has its own channels, enabled state, minimum reply interval
and ordered rules. Rules match channel, optional exact sender names and a
case-sensitive device regex with captures. The first matching rule owns that
bot's response; matching bots answer independently. Replies send the bot name
as the channel sender, never the shared station name.

Reply tokens use only the received message and its path metadata: `{match}`,
`{1}` capture groups, `{sender}`, `{message}`, `{hops}` and `{path}`. Use `{{`
and `}}` for literal braces. Missing values and replies
over the MeshCore wire limit skip the reply and record the reason. Per-bot
pacing and the persisted **Pause all replies** switch control replies; activity
and pacing state are memory-only.

The web UI provides bot cards and a rule editor with device-side **Try it**
preview (same MicroPython regex and renderer, no transmission), channel
management with write-only private keys, a live bounded activity feed and
settings with manager-managed access status, station identity, read-only
network status and **Return to manager** in the profile menu. Open access is
the default when no manager password is set.

Configuration persists in `/config/apps/bot/state.json` and the station node
config under `/config/apps/bot/station/`. The app has CPython tests in
`tests/test_bot.py` and a MicroPython unix-port smoke test in
`tests/mpy_bot_smoke.py`; it requires no C kernel or board image changes.

## 18. AI Chat app

`apps/aichat/` (app id `aichat`) is a standalone channel AI companion with a
configuration web UI on port `8600` and a `network: "required"` manifest entry
because model requests need WiFi. See
[apps/aichat/README.md](../apps/aichat/README.md) for the full guide.

The app owns one headless `Companion` with one configured hashtag or private
channel. It never advertises, exposes no BLE or TCP companion endpoint, ignores
direct messages and registers no commands. Every message on the configured
channel is recorded in a bounded transcript and batched to an
OpenAI-compatible chat completions endpoint. The model receives a fixed system
prompt, tunable name and personality, relative ages, recent history and its own
private memory notes. It acts only through three function tools:
`send_message`, `set_wakeup` and `update_memory`. Plain assistant text is never
posted. At most one channel message is sent per response, strictly under 140
UTF-8 bytes and fitting the 160-byte wire message after the sender prefix.
Wake-ups use relative uptime delays, live in RAM and are dropped on reboot.
Pacing, hourly caps, one retry for failed message-triggered requests and stale
reply discard run on the device. The API key and channel key are write-only,
redacted from errors and never included in prompts; context is sent to the
configured model endpoint.

Configuration and memory persist in `/config/apps/aichat/state.json` and
`/config/apps/aichat/memory.json`, with the station node config under the app
directory. Shared async HTTP helpers live in `mcmpy.net` (`net.http_request`,
`net.http_get_json`) and are tested in `tests/test_net_http.py` and
`tests/mpy_net_http_smoke.py`. The app has CPython tests in
`tests/test_aichat.py`, a MicroPython unix-port smoke test in
`tests/mpy_aichat_smoke.py`, and no C kernel changes. The SDK net helper is
frozen into firmware images, so images must be rebuilt for firmware updates.

## 19. Weather app and channel forecasts

`apps/weather/` (app id `weather`, port `8700`) is a standalone channel
weather service around one headless `Companion`, with a `network: "required"`
manifest entry because forecasts and alerts need WiFi. It uses Open-Meteo for
geocoding and forecasts and the NWS API for optional US emergency alerts, with
no API key. See [apps/weather/README.md](../apps/weather/README.md) for the
full guide.

Add one or more channels, configure a location such as `Portland, OR` or
`97035`, units and sender name, then enable commands, a scheduled forecast
post and optional alerts. Channel messages like `wx 97035` or `wx Portland, OR`
reply with a compact forecast. `wx` without a query uses the configured
location. Per-sender cooldowns, a bounded job queue and RAM caches (forecast
TTL 10 minutes) limit airtime and API use.

Scheduled posts run on an interval with optional quiet hours in the location's
local time. First posts happen one interval after boot, missed intervals are
skipped and nothing is posted on fetch failure. NWS alerts are baseline
silent on the first successful check after boot or configuration change, then
new matching alert IDs are posted once within a 128-entry RAM dedupe list.
Alerts ignore quiet hours and NWS coverage is US-only.

All network access uses the shared `mcmpy.net.http_request()`/`http_get_json()`
client with TLS verification, timeouts and response caps. Fetches require a
valid UTC clock and never block the radio loop. Failures are visible in the
web UI and activity feed; `wx` failure replies are configurable. Forecasts,
geocodes, alert dedupe state, activity and timers are RAM-only. Settings and
node identity/channels persist under `/config/apps/weather/`.

The offline web UI uses the shared mcmpy foundation and profile menu; radio
configuration stays in manager mode. The app is covered by
`tests/test_weather.py` and `tests/mpy_weather_smoke.py`. Host and MicroPython
unix tests use fake JSON responses, while live endpoints, hardware WiFi/TLS
and on-air validation remain open in `docs/roadmap.md`.

## MicroPython networking notes

- **WiFi**: port/hardware-specific (`network.WLAN` on ESP32). Use
  `await net.start_sta(ssid, password, hostname=...)` or the raw `network`
  module; apps use `await net.ensure_started()` to honor the saved manager
  network configuration.
- **MQTT**: `mcmpy.mqtt` is the optional async MQTT 3.1.1 client
  (`Client`/`Message`, QoS 0 publish/subscribe, async `connect`, `subscribe`,
  `next_message`, `publish_async`). URLs may use `mqtt://`, `mqtts://`,
  `ws://` or `wss://` for MQTT over WebSocket binary frames; `verify_tls=False`
  explicitly disables certificate and hostname validation, and `ping()` sends
  a keepalive that also detects a stalled connection. Firmware images freeze
  micropython-lib `ssl`, `requests` and `mip` (`ssl` also supports `requests`
  and TLS clients).
- **Outbound HTTP**: `mcmpy.net.http_request()` and `http_get_json()` perform
  one async HTTP(S) request over asyncio streams with a response body cap and
  optional TLS verification. Use them for model endpoints or other JSON APIs
  instead of blocking `requests`; the AI Chat app uses this path.
- **NTP**: `mcmpy.net.sync_time()` performs SNTP over UDP and steps the shared
  device clock; `net.start_sta(..., sync_ntp=True)` starts background time
  sync automatically.
- **mDNS**: ESP32 MicroPython ports have the ESP-IDF mDNS responder/`.local`
  query support built in; `net.start_sta(hostname="name")` (or
  `network.hostname("name")` before WLAN connect) advertises `name.local`, and
  `socket.getaddrinfo("peer.local", ...)` performs mDNS queries. Arbitrary
  service discovery (e.g. `_meshcore._tcp`) is not a core API.
- **Web server**: `mcmpy.http` provides the small server, validation,
  manifest-driven static-file and SSE helpers, and `mcmpy.web` adds shared
  session/cookie/Bearer auth and app server helpers; `socket` and
  `asyncio.start_server` remain available for custom transports.
