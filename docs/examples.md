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

## 6. MQTT observer as user application

Observer behaviour is not a firmware module: it is an app using device-level
`@mesh.listen(flt.Events.DEVICE_RX|DEVICE_TX)`, immutable shared packets, `util.Queue`, and user-side
schema/JWT encoding. Connected images include `mcmpy.net`/`mcmpy.mqtt` plus
the frozen micropython-lib networking bundle (`umqtt.simple`/`umqtt.robust`,
`ntptime`, `requests`, `webrepl`).

```python
import json
import mcmpy as mesh
from mcmpy import clock, util

OBS = mesh.Config(
    "mqtt_observer",
    iata=mesh.Str("SEA", min_len=3, max_len=3),
    origin=mesh.Str(""),
    interval=mesh.Int(300, min=1, max=3600),
)
queue = util.Queue(8)                 # RAM only, drop-oldest
node = mesh.Companion("observer", port=None, ble=False)

# Device RX capture includes duplicate frames, before node stage decisions.
@mesh.listen(flt.Events.DEVICE_RX)
def capture_rx(ctx):
    queue.push(("rx", ctx.source))

@mesh.listen(flt.Events.DEVICE_TX)
def capture_tx(ctx):
    queue.push(("tx", ctx.source))

def packet_doc(pkt, direction, origin):
    # App-local formatting matching the MeshCore observer schema.
    doc = {
        "timestamp": clock.iso(),
        "hash": pkt.packet_hash.hex().upper(),
        "origin": origin,
        "type": "PACKET",
        "direction": direction,
        "len": str(len(pkt.raw)),
        "packet_type": str(pkt.payload_type),
        "route": pkt.route_char,
        "payload_len": str(pkt.payload_len),
        "raw": pkt.raw.hex().upper(),
        "origin_id": node.pubkey.hex().upper(),
    }
    if direction == "rx":
        doc["SNR"] = str(pkt.snr)
        doc["RSSI"] = str(pkt.rssi)
        doc["score"] = str(int(pkt.score * 1000))
        if pkt.is_direct:
            doc["path"] = [t.hex() for t in pkt.path_tokens()]
    return doc
```

Authentication and the MQTT client loop are app code too (Ed25519 JWT for
public MeshCore analyzers or username/password for a private broker).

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
helpers, and `http.check_auth` covers Basic auth (plus the manager
`X-Mcmpy-Password` header). `webrepl` (micropython-lib) is a separate REPL
service, not a website server.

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

## 14. Remote repeater commands over RF

`apps/repeater_remote_admin/main.py` shows a password-gated direct
message handler on a repeater: a client connected to another device's companion
adds the repeater contact and sends `"<password> status"`. Built-in encrypted
status/telemetry/path-discovery requests work without app code. Repeater core
auto-adverts are built in (zero-hop off by default, flood every 47 h; no boot
advert), so the example does not register advert timers. Manual
`send_advert()` calls and custom `@mesh.every` / `@mesh.after` advert timers
remain available if you want a different schedule.

## 15. MeshCore room server (fancy companion)

`apps/room_server/` (app id `room_server`) is a runnable, wire-compatible MeshCore room server
built on a headless `Companion("room", adv_type=mesh.ADV_TYPE_ROOM)`. A room
server is just a companion that stores posts and uses the room login/sync
protocol:

- room clients discover it from a `ADV_TYPE_ROOM` advert and log in with an
  encrypted ANON_REQ carrying timestamp, sync timestamp and password; valid
  logins get `RESP_SERVER_LOGIN_OK`, permissions, server timestamp and
  firmware level (admin, guest/read-write and optional read-only modes)
- logged-in clients send plain contact messages; the room ACKs them, stores
  the last 32 posts in a ring and pushes unseen posts to other logged-in
  clients as `TXT_TYPE_SIGNED_PLAIN` messages carrying the original author's
  4-byte pubkey prefix
- post pushes are ACKed by clients to advance each client's `sync_since`, and
  retried on timeout with a failure cap
- admin clients can send `TXT_TYPE_CLI_COMMAND` over RF; the room replies
  `TXT_TYPE_CLI_DATA`, and `room.post <text>` publishes a system post from the
  room identity
- room login handlers use `@room.listen(flt.Events.REQUEST, ...)` with
  `ctx.claim()` to claim the request and suppress mcmpy's built-in request
  responder; client posts use a `MESSAGE` listener whose condition matches
  `Field.MESSAGE_KIND == "contact"`

Rooms are companions and never auto-advertise: call `room.send_advert()`, or
use the built-in `advert` CLI command (`room.run_command("advert zero",
role="admin")`), or add an explicit `@mesh.every` timer if you want periodic
adverts. The example keeps posts in RAM (matching MeshCore's 32-post ring);
change `ADMIN_PASSWORD` / `GUEST_PASSWORD` before deploying.

Install it from manager mode (zip `apps/room_server/`, or use the release
bundle `mcmpy-app-room_server-1.0.0.zip`). Its node config lives under
`/config/apps/room_server/room/` because the app runs with its own config scope.

## 16. Direct-message BBS bot

`apps/bbs/` (app id `bbs`) is a lightweight persistent BBS bot for direct
messages. It is a headless `Companion` using a message listener with a contact
condition and a small JSON post file (`/config/apps/bbs/bbs/posts.json`):

```python
@node.listen(
    flt.Events.MESSAGE,
    when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
)
def on_dm(ctx):
    msg = ctx.source
    reply = handle_command(msg)
    if reply:
        ctx.reply(reply)        # DM back to the sender
```

Commands accepted over DM:

```text
post <text>     add a post
read [id]       read one post (or the latest 3)
latest          read the newest post
del <id>        delete your own post
help            list commands
```

DMs only decrypt when the sender is in the BBS contact table. Contacts are
added automatically from signed named adverts, or provision user contacts with
`bbs.add_contact("alice", pubkey)` (users add the BBS pubkey as a contact on
their side). The bot also exposes admin CLI commands `bbs.post <text>` and
`bbs.clear` (admin companion CLI or `node.run_command()`). Posts are stored
atomically with `mcmpy.storage` and survive restarts; DM replies and requests
use normal MeshCore ACKs.

Install it from manager mode (zip `apps/bbs/`, or release bundle
`mcmpy-app-bbs-1.0.0.zip`).

## 17. Execute MicroPython from the companion/repeater CLI

mcmpy's CLI dispatcher is already generic: `@node.command(..., role=...)`
works for companion `RUN_CLI_COMMAND` frames and for `node.run_command(line)`.
`examples/python_cli.py` therefore keeps Python execution as an app policy
rather than baking it into the core:

```python
# install examples/python_cli.py in your app package or import it from an app
from python_cli import install_python_command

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
`TXT_TYPE_CLI_COMMAND` handling with `node.run_command(cmd, role="admin")`
(see `apps/room_server/main.py`).

## 18. OpenHop-style WebUI (repeater + companions over HTTP)

`apps/webui/` (app id `webui`) is the full offline WebUI app for ESP32
boards, such as the XIAO S3 WIO. It is a directory with `app.json`,
`main.py` (state, JSON API, HTTP and Server-Sent Events server),
`index.html`, `style.css`, `app.js`, `favicon.svg` and locally bundled
`fonts/` (Instrument Sans and IBM Plex Mono under the SIL Open Font License),
installed under `/apps/webui/`. It needs no internet, CDN or third-party
runtime asset: every byte is served from the device flash. Fresh state starts
with the repeater disabled and no companions. First-run setup offers enabling
the repeater (restart, then identity setup) or adding a companion. Repeaters
never expose messaging, channels or contacts. It is a deliberate stress test
of the framework.

Version `2.0.0` is a ground-up UI/UX redesign as a calm field instrument,
phone-first for daily operation with complete desktop layouts, a light-first
palette and a full night mode. The frontend is a single shell with five
destinations and one persistent node scope instead of ten tabs with separate
node selectors:

- **Home**: station attention items (pending restart, first-run setup,
  unsynced clock, open access, errors, pending nodes), RX/TX history chart and
  counters, device radio specs and RF health (battery, noise floor, CAD busy,
  effective preamble, TX duty), nodes on the radio with per-node stats and
  companion inbox counts, companion inbox summary, storage/heap/browser
  mirror/device ring counts, and quick actions for advert, neighbour discovery,
  clock sync, advanced console and setup.
- **Network**: app-level node scope bar; companion Contacts (searchable list
  with detail split view: public key copy, route chain, hash width, last seen,
  chat, path discovery and remove) and Channels (hashtag and private PSK
  add/remove), Neighbours (SNR, heard/advert times, path and forget) and
  Regions/flood scopes for both kinds, Repeater ACL clients, and Routes and
  traces (companion flood path discovery with forward/return paths, and direct
  traces with per-hop SNR).
- **Messages**: browser chat for companions (channels and DMs to chat/client
  contacts; repeater, room server, sensor and unknown contacts are excluded)
  with favorites, mute, search, unread badges and mobile list-to-chat
  navigation; searchable
  message pane, per-conversation drafts, byte-aware composer limits,
  click-to-mention sender names, hop/path/SNR and ACK metadata, outgoing ACK
  tracking, browser notifications, mark read and clear browser history.
  Repeater scope shows a companion-only notice with a switch action. The WebUI
  registers `on("message")` observers only for companions: it never drains
  companion inboxes, so messages remain queued for an eventual TCP/BLE client,
  and headless companions are still visible in the browser. Browser date and
  time displays follow the user's locale and timezone while device timestamps
  remain UTC. Recent history is mirrored in browser `localStorage` (scoped per
  station), so chat survives page reloads and device reboots without storing
  messages on the device.
- **Traffic**: live packet ring (RX/TX, type, route, hops, SNR/RSSI, path,
  payload and raw hex inspector) with search, type/route filters and stream
  pause; metric band (packet count, payload types, routes, signal), RF context
  pulse chart, recent adverts and combined activity/error list.
- **Configure**: focused settings sections: Radio (frequency, bandwidth, SF,
  CR, TX power, preamble 0 = auto, TX duty cycle percentage default 50%
  matching upstream MeshCore, applied through `radio.config()` and the runtime
  duty-cycle setting, with RF health); Repeater (name, position with browser
  geolocation fill, owner info, guest/read-only/admin passwords,
  allow-read-only, repeat, advert location policy, zero-hop and flood advert
  intervals in hours, path hash mode, multi-ACK, enabled switch, zero-hop or
  flood advert now, neighbour discovery); Companions (chat companion cards
  with role, endpoint, BLE state, inbox and pending badges; manual
  add/edit/remove, advert, live BLE PIN, and the single-companion BLE picker
  with BLE name `MeshCore-<name>`, defaulting to no companions, with fixed
  default idle timeout and heartbeat); Advanced console (per-node CLI via
  `node.run_command` with quick commands and per-node output); WiFi status
  (read-only shared network view, provisioned in manager mode); Security
  (shared WebUI password, session state, open-access warning); Backup
  (topology export/import, secrets redacted by default); and Power and manager
  (restart with pending-change summary, return to manager, boot and hardware
  details).

Radio and repeater forms stage edits behind a sticky change bar with unsaved
count, **Discard** and **Apply changes**; leaving with unsaved changes asks
before discarding. Structural changes set a global `device.reboot_required`
state and a **Restart needed** chip whose summary lists what changed before
restarting. A command palette (`Ctrl+K`/`Cmd+K`) jumps between destinations,
settings sections, nodes and actions.

One shared WebUI password protects the console through a designed sign-in
screen and `X-Mcmpy-Session` token sessions instead of HTTP Basic Auth. Static
assets remain public; API and SSE routes require a valid token when a password
is set. Sessions live in `sessionStorage`, slide on use, expire after 12 hours
of inactivity (up to 12 active), end on sign-out, restart, password change or
backup import, and five failed sign-ins lock sign-in for 30 seconds. Password
setup returns a fresh token for the current browser. Passwordless open access
remains supported and is clearly marked on Home and in Configure -> Security.
Live updates use authenticated SSE (`GET /api/events`) streamed with `fetch()`
and the session header, with automatic polling fallback.

Desired topology is persisted in `/config/apps/webui/state.json` (repeater
enabled, companion list with config names/ports/roles, `ble_id`, WebUI
password, setup flag) and nodes are built from it on every boot. Fresh state
disables the repeater and has no companions; existing saved state and
companion entries are preserved. Disabling the repeater while keeping
companions runs a companions-only station. Node configs and learned state live
under `/config/apps/webui/<name>/` because the app runs with its own config
scope.
Device-global WiFi credentials are shared
with manager mode through `/config/network/config.json`; the WebUI only reads
them and leaves provisioning to manager mode. The C kernel owns a fixed pool
of node slots and cannot free them live, so adding/removing companions,
changing a companion port, picking a different BLE companion, and toggling the
repeater are saved and apply **on reboot**: the page shows a global restart
state after such a change and polls the device back online. Removing a
companion clears `ble_id` if it pointed at it and keeps its saved
`/config/apps/webui/<name>/` identity on flash. WiFi passwords are never
returned by the API.

The app starts WiFi through `net.ensure_started()` using the shared network mode:
STA modes join with hostname `mcmpy-webui` (`sta` keeps the fallback setup AP
active while the home network is unavailable and turns it off after joining),
AP modes run the setup AP, and the selected combination is honored. This keeps
the UI reachable at `http://192.168.4.1:8080/` when the setup AP is active.
Install the app from manager mode:

```bash
tools/package_app.py apps/webui
# compiles main.py to main.mpy by default; add --no-mpy for a source zip
# index.html, style.css and app.js are packaged as .gz static assets
# upload dist/mcmpy-app-webui-2.0.0.zip in manager mode: Apps -> Install app
# then open http://<device-IP>:8080/  (or http://mcmpy-webui.local:8080/
# on mDNS-capable networks)
```

The package manifest lists every packaged file explicitly. The WebUI marks
`index.html`, `style.css` and `app.js` with `"compress": true`, so the installed
app contains `index.html.gz`, `style.css.gz` and `app.js.gz`; fonts and the
favicon stay plain. `StaticFiles` serves the compressed bytes directly with
`Content-Encoding: gzip`, an ETag and `Cache-Control: public, no-cache`, and
browsers revalidate unchanged assets with `If-None-Match` and `304` responses.
A source checkout still serves the plain files with ETags.

Version `2.0.0` is a breaking frontend and API change; existing device data
(identities, keys, contacts, channels, node configs and the configured WebUI
password) stays intact. Browser-local mirror keys moved to `mcmpy-webui:v2:*`
so old browser history may be cleared. HTTP Basic Auth is removed.

The JSON API (static `/`, `/style.css`, `/app.js`, `/favicon.svg`,
`/fonts/instrument-sans.woff2`, `/fonts/plex-mono-400.woff2`,
`/fonts/plex-mono-500.woff2`; `GET/POST/DELETE /api/session`;
`GET /api/state`, `/api/messages`, `/api/packets`, `/api/events` SSE,
`/api/backup`; `POST /api/repeater`, `/api/radio`, `/api/companions`,
`/api/companions/<id>[/delete]`, `/api/ble`, `/api/security`, `/api/setup`,
`/api/clock/sync`, `/api/advert`, `/api/messages/send`, `/api/backup/import`,
`/api/reboot`, `/api/manager`, and per-node
`/api/nodes/<id>/channels|regions|contacts|command|advert|discover|ble-pin|path-discovery|trace`
plus `neighbors/remove` and `acl/remove`) is pure request dispatch on
`WebUIManager`, covered by `tests/test_webui.py` and
`tests/mpy_webui_smoke.py`. Channels, contacts and message sending reject the
repeater with HTTP 400, and repeater snapshots omit those collections.
`GET /api/state` returns the repeater and companions once under `nodes`;
`GET /api/state?compact=1` omits the large per-node collections (`contacts`,
`channels`, `regions`, `neighbors`, `acl_clients`) for periodic UI polling.
Packet and message history on the device is bounded RAM only; the browser
mirror is the durable copy, per browser.

## 19. Channel Bots app

`apps/bot/` (app id `bot`) is a standalone channel automation app with a web
UI on port `8090`, using the shared WiFi settings and hostname `mcmpy-bots`.
See [apps/bot/README.md](../apps/bot/README.md) for the full guide and API.

The app owns one shared headless `Companion` with an autogenerated key. It
never advertises, exposes no BLE or TCP companion endpoint, ignores direct
messages and registers no commands. Named bots are local responders on that
station. Each bot has its own channels, enabled state, minimum reply interval
and ordered rules. Rules match channel, optional exact sender names, a
case-sensitive device regex with captures and optional packet conditions
(route, hops, SNR). The first matching rule owns that bot's response; matching
bots answer independently. Replies send the bot name as the channel sender,
never the shared station name.

Reply tokens use only the received message: `{match}`, `{1}` capture groups,
`{sender}`, `{channel}`, `{message}`, `{hops}`, `{path}`, `{snr}`, `{rssi}` and
`{route}`. Use `{{` and `}}` for literal braces. Missing values and replies
over the MeshCore wire limit skip the reply and record the reason. Per-bot
pacing and the persisted **Pause all replies** switch control replies; activity
and pacing state are memory-only.

The web UI provides bot cards and a rule editor with device-side **Try it**
preview (same MicroPython regex and renderer, no transmission), channel
management with write-only private keys, a live bounded activity feed and
settings for an optional password, station identity, read-only network status
and **Return to manager**. Open access is the default and is clearly marked,
matching WebUI.

Configuration persists in `/config/apps/bot/state.json` and the station node
config under `/config/apps/bot/station/`. The app has CPython tests in
`tests/test_bot.py` and a MicroPython unix-port smoke test in
`tests/mpy_bot_smoke.py`; it requires no C kernel or board image changes.

## MicroPython networking notes

- **WiFi**: port/hardware-specific (`network.WLAN` on ESP32). Use
  `await net.connect_wifi(ssid, password, hostname=...)` or the raw
  `network` module.
- **MQTT**: `mcmpy.mqtt` is the optional async MQTT 3.1.1 client
  (`Client`/`Message`, QoS 0 publish/subscribe, async `connect`, `subscribe`,
  `next_message`, `publish_async`; no WebSocket support). Firmware images
  also freeze `umqtt.simple`/`umqtt.robust` (synchronous clients) and
  `ntptime` from micropython-lib.
- **NTP**: `mcmpy.net.sync_time()` performs SNTP over UDP and steps the shared
  device clock; `ntptime` is also frozen into firmware images.
- **mDNS**: ESP32 MicroPython ports have the ESP-IDF mDNS responder/`.local`
  query support built in; `network.hostname("name")` before WLAN connect
  advertises `name.local`, and `socket.getaddrinfo("peer.local", ...)` performs
  mDNS queries. Arbitrary service discovery (e.g. `_meshcore._tcp`) is not a
  core API.
- **Web server**: `mcmpy.http` provides the small server, validation, auth,
  static-file and SSE helpers; `socket` and `asyncio.start_server` remain
  available for custom transports. `webrepl` is available from micropython-lib
  for REPL access.
