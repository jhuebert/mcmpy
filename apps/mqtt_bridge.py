"""Home Assistant / MQTT bridge skeleton.

MicroPython already provides networking on connected boards; this app only
needs a client object (for example umqtt.robust.MQTTClient) attached from
main.py. It publishes packet events and a Home Assistant discovery config.

    import mqtt_bridge, umqtt.robust
    client = umqtt.robust.MQTTClient("mqtt.local", "mcmpy-repeater")
    client.connect()
    mqtt_bridge.attach(client)
"""
import mcmpy as mesh

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

CONFIG = mesh.Config(
    "mqtt",
    enabled=mesh.Bool(True, help="publish events"),
    topic=mesh.Str("meshcore/events", help="base MQTT topic"),
    discovery_prefix=mesh.Str("homeassistant", help="Home Assistant discovery prefix"),
    node_name=mesh.Str("mcmpy-repeater", help="device name used in discovery"),
    publish_messages=mesh.Bool(True, help="publish decrypted messages"),
    publish_adverts=mesh.Bool(True, help="publish verified adverts"),
)

_client = None


def attach(client):
    """Attach a client with publish(topic, payload) (e.g. umqtt)."""
    global _client
    _client = client


def detach():
    global _client
    _client = None


def _publish(topic, payload):
    if _client is None:
        return False
    if isinstance(payload, str):
        payload = payload.encode()
    _client.publish(topic, payload)
    return True


def ha_discovery_payload(node_name, base_topic, discovery_prefix="homeassistant"):
    """Return (topic, json_payload) for a Home Assistant MQTT sensor."""
    topic = "%s/sensor/%s/mesh_rx/config" % (discovery_prefix, node_name)
    state_topic = "%s/state" % base_topic
    payload = {
        "name": "%s mesh RX" % node_name,
        "unique_id": "%s_mesh_rx" % node_name,
        "state_topic": state_topic,
        "value_template": "{{ value_json.rx_valid }}",
        "json_attributes_topic": state_topic,
        "device": {
            "identifiers": [node_name],
            "name": node_name,
            "manufacturer": "mcmpy",
            "model": "MeshCore MicroPython repeater",
        },
    }
    return topic, json.dumps(payload)


@mesh.on("rx", types={mesh.RAW_CUSTOM, mesh.TXT, mesh.GRP_TXT, mesh.GRP_DATA})
def on_rx(pkt):
    if not CONFIG.enabled.get():
        return
    _publish(
        "%s/packet" % CONFIG.topic.get(),
        '{"type": %d, "route": %d, "snr": %.2f, "len": %d}'
        % (pkt.payload_type, pkt.route, pkt.snr, len(pkt.payload)),
    )


def _hex(data):
    return "".join("%02x" % b for b in bytes(data))


@mesh.on("message")
def on_message(msg):
    if not CONFIG.enabled.get() or not CONFIG.publish_messages.get():
        return
    _publish(
        "%s/message" % CONFIG.topic.get(),
        json.dumps(
            {
                "kind": msg.kind,
                "text": msg.text,
                "raw_text": msg.raw_text,
                "channel": msg.channel_name,
                "sender": msg.sender or msg.contact_name,
                "timestamp": msg.timestamp,
                "snr": round(msg.snr, 2),
                "data_type": msg.data_type,
            }
        ),
    )


@mesh.on("advert")
def on_advert(adv):
    if not CONFIG.enabled.get() or not CONFIG.publish_adverts.get():
        return
    if not adv.get("verified"):
        return
    _publish(
        "%s/advert" % CONFIG.topic.get(),
        json.dumps(
            {
                "pubkey": _hex(adv.get("pubkey", b"")),
                "name": adv.get("name", ""),
                "type": adv.get("adv_type", 0),
                "lat": adv.get("lat", 0),
                "lon": adv.get("lon", 0),
                "timestamp": adv.get("timestamp", 0),
                "snr": round(adv.get("snr", 0.0), 2),
            }
        ),
    )


def ha_discovery_message_payload(node_name, base_topic, discovery_prefix="homeassistant"):
    """Home Assistant MQTT sensor for the most recent decrypted message."""
    topic = "%s/sensor/%s/mesh_message/config" % (discovery_prefix, node_name)
    payload = {
        "name": "%s last mesh message" % node_name,
        "unique_id": "%s_mesh_message" % node_name,
        "state_topic": "%s/message" % base_topic,
        "value_template": "{{ value_json.text }}",
        "json_attributes_topic": "%s/message" % base_topic,
        "device": {
            "identifiers": [node_name],
            "name": node_name,
            "manufacturer": "mcmpy",
            "model": "MeshCore MicroPython repeater",
        },
    }
    return topic, json.dumps(payload)


@mesh.every(seconds=60)
def announce_and_publish_stats():
    if not CONFIG.enabled.get() or _client is None:
        return
    topic, payload = ha_discovery_payload(CONFIG.node_name.get(), CONFIG.topic.get(), CONFIG.discovery_prefix.get())
    _publish(topic, payload)
    topic, payload = ha_discovery_message_payload(
        CONFIG.node_name.get(), CONFIG.topic.get(), CONFIG.discovery_prefix.get()
    )
    _publish(topic, payload)
    st = mesh.stats()
    _publish(
        "%s/state" % CONFIG.topic.get(),
        '{"rx_valid": %d, "rx_forwarded": %d, "rx_dup": %d, "tx_total": %d}'
        % (st["rx_valid"], st["rx_forwarded"], st["rx_dup"], st["tx_total"]),
    )


@mesh.command("mqtt")
def mqtt_status(args):
    return "attached" if _client is not None else "detached"
