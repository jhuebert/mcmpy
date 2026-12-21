# mcmpy SDK examples

These examples use the fundamental node API. Autosave is on by default for
all `Config` objects, so provisioning blocks do not need an explicit `save()`:
dirty config is flushed by the node/device lifecycle and field mutations.

```python
import mcmpy as mesh
from mcmpy import battery, clock, util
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


@bot.on("message", channel="#test")
def on_test(msg):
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

## 2. Repeater battery gate

The gate only controls forwarding; node-originated messages/adverts are
unaffected. State/debounce/drop counters are RAM-only.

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


@rpt.gate("forward", budget_ms=1)
def battery_gate(pkt):
    return mesh.DROP if switch.active else mesh.PASS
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


@mesh.on("advert")
def learn_time(adv):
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

Forward gates run in registration order. `PASS` continues, `DROP` refuses
relay, `FORWARD` relays immediately and skips later gates. Content fields
(`channel`, `sender`, `text`) are populated from this node's channel keys; raw
packet fields (`channel_hash`, `hops`, `path_hash_size`, `src_hash`, `region`,
`snr`, `payload_len`, ...) are always available. Direct-routed group traffic
is not decrypted for content rules, matching MeshCore repeater behaviour.

```python
rpt = mesh.Repeater("filtered_rpt")
rpt.add_region("#oma")
for name in ("#memes", "#weather", "#wardriving", "#local", "#test"):
    rpt.add_channel(name)           # keys needed for content filters

SENDER_LIMIT = util.RateLimiter(60, max_keys=256)
BLOCKED_SENDERS = {"SpamBot", "BeaconBot"}
BAD_SRC = (0xA7, 0x11)


@rpt.gate("forward", budget_ms=2)
def forward_filters(pkt):
    # allowlist rule first; FORWARD is terminal
    if pkt.channel == "#weather" and pkt.sender == "WeatherStation":
        return mesh.FORWARD

    if pkt.is_group:
        if pkt.channel == "#memes":
            return mesh.DROP
        if pkt.channel == "#wardriving" and pkt.hops >= 2:
            return mesh.DROP
        if pkt.channel in ("#local", "#weather") and pkt.sender in BLOCKED_SENDERS:
            return mesh.DROP
        if (pkt.channel == "#test" and pkt.sender == "SpamBot"
                and pkt.text and pkt.text.startswith("BEACON")
                and pkt.hops >= 2):
            return mesh.DROP
        if pkt.sender and not SENDER_LIMIT.allow(pkt.sender):
            return mesh.DROP

    if pkt.payload_type == mesh.ADVERT:
        if pkt.snr < -15.0 or pkt.hops >= 4:
            return mesh.DROP

    if pkt.is_flood and pkt.region is None:
        return mesh.DROP
    if pkt.payload_type in (mesh.REQ, mesh.RESPONSE, mesh.PATH) and pkt.src_hash in BAD_SRC:
        return mesh.DROP
    if pkt.payload_type in (mesh.GRP_DATA, mesh.RAW_CUSTOM) and pkt.payload_len > 120:
        return mesh.DROP
    if pkt.is_flood and pkt.path_hash_size == 4:
        return mesh.DROP
    return mesh.PASS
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
def show_config(args):
    return "interval=%d label=%s" % (SETTINGS.interval.get(), SETTINGS.label.get())


@rpt.command("interval", role="admin")
def set_interval(args):
    try:
        SETTINGS.interval.set(int(args.strip()))
    except (ValueError, TypeError):
        return "usage: interval <5..3600>"
    return "interval=%d" % SETTINGS.interval.get()


@rpt.command("maint", role="admin")
def maint(args):
    cmd = args.strip().lower()
    if cmd not in ("on", "off", "status"):
        return "usage: maint on|off|status"
    if cmd != "status":
        STATE["maintenance"] = (cmd == "on")
    return "maintenance %s" % ("on" if STATE["maintenance"] else "off")


@rpt.gate("forward")
def maintenance_gate(pkt):
    return mesh.DROP if STATE["maintenance"] else mesh.PASS
```

## 6. MQTT observer as user application

Observer behaviour is not a firmware module: it is an app using device-level
`@mesh.on("rx"|"tx")`, immutable shared packets, `util.Queue`, and user-side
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

# Observer capture happens before node gates/forwarding/dedup decisions.
@mesh.on("rx")
def capture_rx(pkt):
    queue.push(("rx", pkt))

@mesh.on("tx")
def capture_tx(pkt):
    queue.push(("tx", pkt))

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
(frozen into mcmpy connected images; RP2040 kernel image has no WiFi). For a
non-blocking asyncio version see section 12 (`mcmpy.net`/`mcmpy.mqtt`):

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


@node.on("message", channel="home")
def on_mesh_message(msg):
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
hostname responder/query support (`.local`). Web servers can be written
directly with `asyncio.start_server`; set the hostname before connecting WiFi:

```python
import asyncio
import json
import network
import mcmpy as mesh
from mcmpy import battery, clock

PAGE = b"""<!doctype html><html><body><h1>mcmpy node</h1>
<pre id="s">loading...</pre><script>
async function r(){const x=await fetch('/api/status');
document.getElementById('s').textContent=await x.text()}
r();setInterval(r,5000)</script></body></html>"""


async def handle_http(reader, writer):
    try:
        line = await reader.readline()
        if not line:
            return
        method, path, _ = line.decode().split(" ", 2)
        while True:
            h = await reader.readline()
            if h in (b"\r\n", b"\n", b""):
                break
        if method == "GET" and path == "/":
            status, ctype, body = "200 OK", "text/html", PAGE
        elif method == "GET" and path == "/api/status":
            status, ctype = "200 OK", "application/json"
            body = json.dumps({
                "name": node.name(),
                "pubkey": node.pubkey.hex().upper(),
                "battery_mv": battery.voltage_mv() or 0,
                "now": clock.now_seconds(),
                "stats": node.stats(),
            }).encode()
        else:
            status, ctype, body = "404 Not Found", "text/plain", b"not found"
        writer.write((
            "HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
            "Connection: close\r\n\r\n" % (status, ctype, len(body))
        ).encode())
        writer.write(body)
        await writer.drain()
    finally:
        writer.close()


@mesh.boot
async def start_web():
    network.hostname("mcmpy-node")    # http://mcmpy-node.local/
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    # wlan.connect(ssid, password); wait until connected ...
    await asyncio.start_server(handle_http, "0.0.0.0", 80)
```

`asyncio.start_server(..., ssl=ctx)` can serve HTTPS when an SSL context is
available in the image. `webrepl` (micropython-lib) is a separate REPL service,
not a website server.

## 9. Sensor telemetry companion

```python
sensor = mesh.Companion("greenhouse", port=5000, ble=False)
sensor.position(47.6, -122.3)


@mesh.boot
def init_sensor():
    update_telemetry()


@mesh.every(seconds=30)
def update_telemetry():
    sensor.telemetry_lpp = (
        mesh.telemetry.encode_voltage(1, (battery.voltage_mv() or 0) / 1000.0)
        + mesh.telemetry.encode_temperature(2, read_temp_c())
        + mesh.telemetry.encode_humidity(3, read_humidity_pct())
    )
```

Clients connected to the companion endpoint use standard owner/status/
telemetry requests; the built-in responder answers from `telemetry_lpp`.
Companions never advertise automatically — a client can request an advert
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


@rpt.gate("forward")
def edge_policy(pkt):
    if pkt.channel_hash == OPS_HASH:
        return mesh.DROP       # local-only ops chatter
    if state["maintenance"]:
        return mesh.DROP
    return mesh.PASS


@ops.on("message", channel="ops")
def ops_command(msg):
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

`templates/main_repeater_remote_admin.py` shows a password-gated direct
message handler on a repeater: a client connected to another device's companion
adds the repeater contact and sends `"<password> status"`. Built-in encrypted
status/telemetry/path-discovery requests work without app code. Repeater core
auto-adverts are built in (zero-hop every 120 s, flood every 47 h by default;
no boot advert), so the example does not register advert timers. Manual
`send_advert()` calls and custom `@mesh.every` / `@mesh.after` advert timers
remain available if you want a different schedule.

## 15. MeshCore room server (fancy companion)

`examples/room_server.py` is a runnable, wire-compatible MeshCore room server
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
- room login handlers return `True` from `@room.on("request")` to claim the
  request and suppress mcmpy's built-in request responder; client posts use
  `@room.dm`

Rooms are companions and never auto-advertise: call `room.send_advert()`, or
use the built-in `advert` CLI command (`room.run_command("advert zero",
role="admin")`), or add an explicit `@mesh.every` timer if you want periodic
adverts. The example keeps posts in RAM (matching MeshCore's 32-post ring);
change `ADMIN_PASSWORD` / `GUEST_PASSWORD` before deploying.

```bash
tools/deploy.sh xiao_s3_wio --main examples/room_server.py --port /dev/ttyACM0
```

## 16. Direct-message BBS bot

`examples/bbs.py` is a lightweight persistent BBS bot for direct messages. It
is a headless `Companion` using the `@node.dm` decorator and a small JSON post
file (`/bbs/posts.json`):

```python
@node.dm
def on_dm(msg):
    reply = handle_command(msg)
    if reply:
        msg.reply(reply)        # DM back to the sender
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

```bash
tools/deploy.sh heltec_v42 --main examples/bbs.py --port /dev/ttyACM0
```

## 17. Execute MicroPython from the companion/repeater CLI

mcmpy's CLI dispatcher is already generic: `@node.command(..., role=...)`
works for companion `RUN_CLI_COMMAND` frames and for `node.run_command(line)`.
`examples/python_cli.py` therefore keeps Python execution as an app policy
rather than baking it into the core:

```python
# copy examples/python_cli.py next to /main.py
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
(see `examples/room_server.py`).

## 18. OpenHop-style WebUI (repeater + companions over HTTP)

`examples/webui.py` is a self-contained web UI app for connected boards
(ESP32-S3 with WiFi, such as the XIAO S3 WIO). It serves a styled
single-page UI plus a small JSON API on port 8080 (`WEBUI_PORT` at the top
of the file) and boots one repeater (optional) plus a list of companions
sharing the one radio:

- **Overview**: device board/version, storage, battery, uptime, WiFi IP,
  repeater/radio/companion summary cards, one-click repeater advert and
  reboot.
- **Repeater**: name, position, owner info, guest/read-only passwords,
  allow-read-only, repeat, advert location policy, zero-hop and flood
  advert intervals, path hash mode, multi-ACK, new admin password, and the
  enabled switch. Field changes apply to the running node immediately.
- **Radio**: frequency (MHz), bandwidth, SF, CR, TX power, preamble
  (0 = auto). Saved through `radio.config()` and applied to hardware
  immediately.
- **Companions**: table of companions (name, pubkey, TCP/headless endpoint,
  BLE badge, admin, advert/remove actions), an add-companion form
  (name, TCP port with 0 = headless, admin), and a **BLE picker**: choose
  exactly one companion (or none) to expose over BLE; its BLE name is
  `MeshCore-<name>`.
- **Network**: WiFi STA SSID/password and an optional WebUI password
  (HTTP Basic, user name ignored). With no WebUI password set, anyone on
  the LAN can change settings, so set one on untrusted networks.

Desired topology is persisted in `/config/webui/state.json` (repeater
enabled, companion list with config names/ports/admin flags, `ble_id`,
WiFi credentials, WebUI password) and nodes are built from it on every
boot. The C kernel owns a fixed pool of node slots and cannot free them
live, so adding/removing companions, changing a companion port, picking
a different BLE companion, toggling the repeater, and changing WiFi are
saved and apply **on reboot**: the page shows a reboot banner after such
a change and polls the device back online. Removing a companion clears
`ble_id` if it pointed at it and keeps its saved `/config/<name>/`
identity on flash. WiFi passwords are never returned by the API.

Set `WIFI_SSID` / `WIFI_PASSWORD` at the top of the file before deploying
(or leave them blank and set them later in the Network tab). The app
joins STA with hostname `mcmpy-webui`; if no SSID is configured or the
join fails, it starts a fallback setup AP (`mcmpy-webui` /
`mcmpy-webui`) so the UI stays reachable at `http://192.168.4.1:8080/`:

```bash
tools/deploy.sh xiao_s3_wio --main examples/webui.py --port /dev/ttyACM0
# then open http://<device-IP>:8080/  (or http://mcmpy-webui.local:8080/
# on mDNS-capable networks; port 80 works too if you change WEBUI_PORT)
```

The JSON API (`GET /`, `GET /api/state`, `POST /api/repeater`,
`POST /api/radio`, `POST /api/companions`,
`POST /api/companions/<id>[/delete]`, `POST /api/ble`, `POST /api/wifi`,
`POST /api/security`, `POST /api/advert`, `POST /api/reboot`) is pure
request dispatch on `WebUIManager`, covered by `tests/test_webui.py` and
`tests/mpy_webui_smoke.py`.

## 19. Full-featured fork repeater (packet filter, fleet, ham, mesh clock)

`examples/repeater_fork.py` is a self-contained application that ports the
jhuebert/MeshCore fork `simple_repeater` feature set (`repeater-filter`
branch) onto the public SDK. It boots one `Repeater` and adds, as app code
only (nothing is wired into the firmware defaults):

- **Packet filter**: the fork `filter` CLI (`add`/`insert`/`replace`/`list`/
  `get`/`enable`/`disable`/`move`/`del`/`clear`/`stats`, `chan add|del|list`,
  advert `ratelimit`), with type/route/hops/len/snr/rssi/src/path/hsize/
  chan/chanhash/region/sender/text/prob/throttle conditions and drop/forward
  actions. Sender/text patterns use the built-in `re` engine behind a thin
  TinyRegex translator (no groups, `|` alternation, byte-counting `.`).
- **SpamGuard-lite and dead-pair backoff**: `filter spam ...` and
  `filter deadpair ...`, each on its own switch like the fork.
- **Battery gate**: `battery [off|<suspend-mV> [resume-mV]]` with hysteresis
  and 3-reading debounce, plus fleet battery alerts.
- **Chat bot**: `bot on|off`, `bot name`, `bot chan` with the fork
  test/ping/help triggers on one keyed channel.
- **Fleet manager**: `fleet chan set|clear`, tags, reply window and seen
  table CLI. Keyed-channel scripts (`!id`, `!tags`, `!ack`, `!at`, `!delay`)
  run deferred with full CLI privilege, dedup per boot, and
  repeat-confirmed ack replies.
- **Mesh clock sync**: `clock mesh on|off|slots|tolerance|mode|timeout|
  trusted|stats`. Median-of-adverts consensus with optional trusted
  signers and automatic failover. The build floor is 2025-01-01 UTC.
- **Ham mode**: `ham on|off|callsign|tx|channel|stats`, callsign-in-name
  gating, public/encrypted traffic classification and the 10 minute
  station-ID advert timer.

State persists as JSON in `features.json` next to the node config through
`storage.atomic_write`; counters, learned tables, queues and seen keys are
RAM-only, as in the fork. CLI replies and wire behaviour match the fork;
config files do not interchange with fork firmware (different storage).

```bash
tools/deploy.sh xiao_s3_wio --main examples/repeater_fork.py --port /dev/ttyACM0
```

Not included yet: Radio2 second preset and RXPS levels (deferred in mcmpy
core), base-firmware OTA (mcmpy images and apps update through
`tools/deploy.sh` instead), and ham per-packet TX power switching, which
needs kernel per-packet power support for queued forwards. Ham traffic
currently transmits at the normal `set tx` power; classification, CLI,
stats and the ID timer already run. Covered by
`tests/test_repeater_filter.py` and `tests/mpy_repeater_fork_smoke.py`.

## MicroPython networking notes

- **WiFi**: port/hardware-specific (`network.WLAN` on ESP32). Use
  `await net.connect_wifi(ssid, password, hostname=...)` or the raw
  `network` module; RP2040 Waveshare LoRa `kernel` images have no WiFi/BLE/TLS
  (networking helpers raise RuntimeError).
- **MQTT**: `mcmpy.mqtt` is the optional async MQTT 3.1.1 client
  (`Client`/`Message`, QoS 0 publish/subscribe, async `connect`, `subscribe`,
  `next_message`, `publish_async`; no WebSocket support). Connected images
  also freeze `umqtt.simple`/`umqtt.robust` (synchronous clients) and
  `ntptime` from micropython-lib; kernel images omit network extras.
- **NTP**: `mcmpy.net.sync_time()` performs SNTP over UDP and steps the shared
  device clock; `ntptime` is also frozen into connected images.
- **mDNS**: ESP32 MicroPython ports have the ESP-IDF mDNS responder/`.local`
  query support built in; `network.hostname("name")` before WLAN connect
  advertises `name.local`, and `socket.getaddrinfo("peer.local", ...)` performs
  mDNS queries. Arbitrary service discovery (e.g. `_meshcore._tcp`) is not a
  core API.
- **Web server**: no framework built in; `socket` and `asyncio.start_server`
  are available. `webrepl` is available from micropython-lib for REPL access.
