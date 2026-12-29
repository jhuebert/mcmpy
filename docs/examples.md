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
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.ADVERT),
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
                           [mesh.REQ, mesh.RESPONSE, mesh.PATH]),
            flt.ValueMatch(flt.Field.SRC_HASH, flt.Operator.IN, list(BAD_SRC)),
        ]),
        flt.Action(flt.ActionKind.DROP),
    ),
    flt.Rule(
        "drop-oversize",
        flt.All([
            flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IN,
                           [mesh.GRP_DATA, mesh.RAW_CUSTOM]),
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
# register explicitly on the node's low-level runtime for get/set commands:
rpt.runtime.register_config(SETTINGS)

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

Configure radio, identity, region, intervals and brokers in the app UI on port
8400. WiFi and the shared web password come from manager mode. The app supports
username/password, observer JWT and no authentication, explicit per-broker TLS
verification choices, bounded shared capture with independent broker cursors,
keepalive and reconnect backoff. See the app README for the documents, topics
and limits.

Connected images include `mcmpy.net`/`mcmpy.mqtt` plus the frozen
micropython-lib networking bundle (`umqtt.simple`/`umqtt.robust`, `ntptime`,
`requests`, `webrepl`).

## 7. Home Assistant over MQTT

Using the standard MicroPython `network`, `ntptime` and `umqtt.robust` modules
(frozen into mcmpy ESP32 images). For a non-blocking asyncio version see
section 12 (`mcmpy.net`/`mcmpy.mqtt`):

```python
import asyncio
import json
import network
import ntptime
from umqtt.robust import MQTTClient
import mcmpy as mesh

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


def on_ha_command(topic, payload):
    if topic != COMMAND_TOPIC.encode():
        return
    try:
        text = json.loads(payload).get("text", "")
    except Exception:
        text = payload.decode()
    if text:
        node.send_channel_message(HA.channel.get(), text)


@mesh.boot
async def start_ha():
    global client
    network.hostname("mcmpy-ha")      # mcmpy-ha.local via ESP32 mDNS
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect(HA.wifi_ssid.get(), HA.wifi_pwd.get())
    while not wlan.isconnected():
        await asyncio.sleep_ms(100)
    ntptime.settime()

    client = MQTTClient(
        "mcmpy-" + node.pubkey.hex()[:8],
        HA.broker.get(),
        port=1883,                    # 8883 + ssl=True for TLS
        user=HA.username.get() or None,
        password=HA.password.get() or None,
    )
    client.set_callback(on_ha_command)
    client.connect()
    client.subscribe(COMMAND_TOPIC)
    node_id = node.pubkey.hex()
    client.publish(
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


@node.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "home"),
)
def on_mesh_message(ctx):
    msg = ctx.source
    if client is not None:
        client.publish(STATE_TOPIC, json.dumps({
            "sender": msg.sender, "text": msg.text, "channel": msg.channel,
            "snr": msg.snr, "rssi": msg.rssi, "timestamp": msg.timestamp,
        }))


@mesh.every(seconds=1)
def poll_ha():
    if client is not None:
        try:
            client.check_msg()
        except OSError:
            pass
```

HA sends into the mesh by publishing `{"text":"..."}` to the command topic
(via an automation, script, or MQTT text entity). Mesh messages update the
discovered sensor. For an async/nonblocking broker client, use an asyncio
wrapper so blocking `umqtt` calls do not stall LoRa processing.

## 8. Web server and mDNS

ESP32 MicroPython builds include the Wi-Fi `network.WLAN` and ESP-IDF mDNS
hostname responder/query support (`.local`). `mcmpy.http` provides the small
HTTP server, request parsing, JSON responses, validation, auth, static file
and SSE helpers. Set the hostname before connecting WiFi:

```python
import network
import mcmpy as mesh
from mcmpy import battery, clock, http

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
    network.hostname("mcmpy-node")    # http://mcmpy-node.local/
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    # wlan.connect(ssid, password); wait until connected ...
    await http.start_server(dispatch, "0.0.0.0", 80)
```

`http.start_server(..., ssl=ctx)` can serve HTTPS when an SSL context is
available in the image. Use `http.handle_client(dispatch, reader, writer)` when
you supply your own `asyncio.start_server(...)`; static UI files can be served
through `http.StaticFiles` and live updates through `http.stream_events`. A
dispatch response may include a fourth headers dictionary, and
`http.write_response` streams file-backed bodies in chunks and handles `304`
responses without a body. `http.StaticFiles` prefers a sibling `<name>.gz` file
for each whitelisted asset, serves it with `Content-Encoding: gzip`, adds a
content ETag and `Cache-Control: public, no-cache`, and answers matching
`If-None-Match` requests with `304 Not Modified`. JSON request fields are
validated with the strict `http.want_int`/`want_str`/`want_float`/`want_bool`
helpers, and `http.check_auth` covers Basic/password-header auth. Device web
apps use the manager-owned `mesh.auth` service plus `http.cookie`,
`http.set_cookie_header` and `http.clear_cookie_header` for shared `mcmpy_session`
SSO cookies. `webrepl` (micropython-lib) is a separate REPL service, not a
website server.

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
    await net.connect_wifi("ssid", "password")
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
    await net.connect_wifi("ssid", "password")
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
contact when the kernel's 255-contact table is full. The app never advertises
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
  passwords, per-node filters/policies, radio settings, console, read-only
  WiFi status, access status, backup and restart/return to manager).
- **`apps/companions/`** (app id `companions`, port `8100`) manages multiple
  Companion nodes. It provides Home, Network per companion (contacts, channels,
  neighbours, regions, routes/traces/path discovery), Messages (channels and
  direct chats observed without draining inboxes, browser mirror and
  notifications), and Configure (companion cards with add/edit/remove, endpoint
  ports in `8101-8199`, BLE picker and live PIN, radio settings, console,
  read-only WiFi status, access status, backup and restart/return to manager).
  It has no Traffic view and no filter editor.

Both apps use the same manager-owned password and `mcmpy_session` SSO cookie.
Manager mode sets the salted hash in `/config/manager/config.json`; apps call
`mesh.auth` read-only and accept the cookie. One sign-in covers manager and all
apps on the same host, signing out clears it for all apps in that browser, and
changing the password invalidates every session. Both apps use shared WiFi
credentials and the saved hostname from `/config/network/config.json`.

Fresh app state lives under `/config/apps/repeater/state.json` and
`/config/apps/companions/state.json`; node configs live under their app scope.
Old `/config/apps/webui/` data is not migrated. The Companions app has no
small hard-coded companion cap: TCP ports stay in `8101-8199`, new companions
default to the next free port, and current firmware node-pool exhaustion is
reported per node instead of taking down the app. Radio settings are device
wide and editable from both apps until per-node radio settings land.

The JSON APIs are pure request dispatch on `RepeaterManager` and
`CompanionsManager`. Both expose `GET/POST/DELETE /api/session`,
`GET /api/state[?compact=1]`, `GET /api/events` (SSE), `GET /api/backup`,
`POST /api/backup/import`, `POST /api/radio`, `/api/clock/sync`,
`/api/reboot`, `/api/manager`, and per-node actions. The Repeater app adds
`/api/repeater`, `/api/packets`, `/api/filters`, `/api/filters/nodes/<id>`,
`/api/setup`, `/api/advert` and node regions/contacts/command/advert/discover/
trace plus `neighbors/remove` and `acl/remove`. The Companions app adds
`/api/companions` CRUD, `/api/ble`, `/api/messages`, `/api/messages/send`,
`/api/setup`, `/api/advert` and node channels/regions/contacts/command/advert/
path-discovery/trace/ble-pin plus `neighbors/remove`. Covered by
`tests/test_repeater.py`, `tests/test_companions.py`,
`tests/mpy_repeater_smoke.py` and `tests/mpy_companions_smoke.py`.

Install from manager mode with `tools/package_app.py apps/repeater` or
`apps/companions`, upload the zip, enable it, restart and open
`http://<device-ip>:8000/` or `:8100/`. Both include **Return to manager**.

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
network status and **Return to manager**. Open access is the default when no
manager password is set and is clearly marked.

Configuration persists in `/config/apps/bot/state.json` and the station node
config under `/config/apps/bot/station/`. The app has CPython tests in
`tests/test_bot.py` and a MicroPython unix-port smoke test in
`tests/mpy_bot_smoke.py`; it requires no C kernel or board image changes.

Bots can also post on a timer. Each bot supports up to four scheduled posts
with an enabled switch, channel, interval from 30 seconds to 7 days and a
template using `{time}` (UTC), `{date}` (UTC), `{uptime}` and `{battery}`.
Posts over the wire limit or missing token values are skipped and recorded in
the activity feed. Scheduled posts respect the bot enabled switch, per-schedule
enabled switch and global **Pause all replies** switch. First posts run one
interval after save or boot; missed intervals are skipped, never caught up in
a burst. The editor shows next run and last send time, and **Send now** posts
the saved schedule immediately. Schedule definitions persist; timing and
last-send state are RAM-only.

## 18. Bridge app, REST API and Home Assistant

`apps/bridge/` (app id `bridge`, port `8600`) is a standalone local API and
webhook app around one headless `Companion`. It is the device half of the
mcmpy Home Assistant integration and also connects scripts and other external
services without MQTT. See [apps/bridge/README.md](../apps/bridge/README.md)
for the full guide and API.

The app removes the default `Public` channel and starts with no channels. Add
hashtag or private channels, then choose exposed channels and whether direct
messages are exposed under Settings. Exposure is off by default: only
allowlisted channel messages and, if enabled, direct messages enter the API
event ring and match webhooks.

External clients authenticate with bearer tokens. The web UI creates
short-lived, single-use pairing codes or direct API tokens with `read`,
`send` and `manage` scopes. Tokens are shown once and stored as SHA-256
hashes. The API under `/api/v1` includes status, preferences, channels,
contacts, message sending with idempotency keys, cursor-based events and SSE,
plus an OpenAPI 3.1 document at `/api/v1/openapi.json`. Events are RAM-only in
a bounded 256-entry ring with a random generation per boot; clients detect a
device reboot and reset their cursor.

Outbound webhooks POST event JSON to configured URLs with an HMAC-SHA256
signature over the timestamp and raw body. A bounded RAM queue retries failed
deliveries with backoff and tracks delivered, failed, dropped and last error
counters. Webhook secrets and API tokens are write-only in the snapshot and
state API.

The app is covered by `tests/test_bridge.py` and
`tests/mpy_bridge_smoke.py`. It requires no C kernel or board image changes.
The Home Assistant repository at [mcmpy/homeassistant](https://github.com/mcmpy/homeassistant)
consumes the same API; pairing, events, entities, actions and hardware
validation are tracked in `docs/roadmap.md`.

## 19. Weather app and channel forecasts

`apps/weather/` (app id `weather`, port `8700`) is a standalone channel
weather service around one headless `Companion`. It uses Open-Meteo for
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

The app is covered by `tests/test_weather.py` and
`tests/mpy_weather_smoke.py`. Live Open-Meteo and NWS endpoints were checked
from the host, but hardware WiFi/TLS and on-air validation remain open in
`docs/roadmap.md`.

## 20. Trail game app

`apps/trail/` (app id `trail`, port `8800`) is a shared party wagon game for a
channel. See [apps/trail/README.md](../apps/trail/README.md) for the full guide.

The channel is the public story and spectator feed. Players `join` into a
bounded roster; active seats (1 to 12) submit one action per round using `go`,
`rest`, `hunt` or `forage`, while watchers see the digest and can queue for a
seat. When joined players exceed active seats, the roster rotates by one seat
at each round boundary. `status` and `help` have short cooldowns; the bot's
own sender name is ignored to avoid loops.

Rounds run every 30 to 86400 seconds (default 300) and consume food per active
player. Deterministic game RNG resolves actions, travel, hazards, supplies and
health. Reaching the destination or losing all health ends the game; the web
UI can start a new journey while keeping the party. Missed rounds are skipped
rather than caught up. Progress and roster persist under
`/config/apps/trail/state.json`; timers, pending actions and activity are
RAM-only.

The offline web UI shows journey state, active and waiting players, pending
actions, last digest, channels, activity, settings (channel, sender, seats,
round interval, radio) and **Return to manager**. The app is covered by
`tests/test_trail.py` and `tests/mpy_trail_smoke.py`; hardware validation
remains open in `docs/roadmap.md`.

## MicroPython networking notes

- **WiFi**: port/hardware-specific (`network.WLAN` on ESP32). Use
  `await net.connect_wifi(ssid, password, hostname=...)` or the raw
  `network` module.
- **MQTT**: `mcmpy.mqtt` is the optional async MQTT 3.1.1 client
  (`Client`/`Message`, QoS 0 publish/subscribe, async `connect`, `subscribe`,
  `next_message`, `publish_async`). URLs may use `mqtt://`, `mqtts://`,
  `ws://` or `wss://` for MQTT over WebSocket binary frames; `verify_tls=False`
  explicitly disables certificate and hostname validation, and `ping()` sends
  a keepalive that also detects a stalled connection. Firmware images also
  freeze `umqtt.simple`/`umqtt.robust` (synchronous clients) and `ntptime`
  from micropython-lib.
- **NTP**: `mcmpy.net.sync_time()` performs SNTP over UDP and steps the shared
  device clock; `ntptime` is also frozen into firmware images.
- **Outbound HTTP**: `mcmpy.net.http_request()` and `mcmpy.net.http_get_json()`
  perform non-blocking HTTP(S) requests over asyncio streams, with timeouts,
  TLS verification control, chunked response decoding and a response size cap.
  They are intended for small JSON APIs such as weather and alert feeds.
- **mDNS**: ESP32 MicroPython ports have the ESP-IDF mDNS responder/`.local`
  query support built in; `network.hostname("name")` before WLAN connect
  advertises `name.local`, and `socket.getaddrinfo("peer.local", ...)` performs
  mDNS queries. Arbitrary service discovery (e.g. `_meshcore._tcp`) is not a
  core API.
- **Web server**: `mcmpy.http` provides the small server, validation, auth,
  static-file and SSE helpers; `socket` and `asyncio.start_server` remain
  available for custom transports. `webrepl` is available from micropython-lib
  for REPL access.
