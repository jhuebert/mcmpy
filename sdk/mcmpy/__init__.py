"""mcmpy — MeshCore MicroPython app SDK.

Apps import this module and use decorators and core-owned handles:

    import mcmpy as mesh

    HOME = mesh.Channel("home")

    @mesh.gate("rx", types=mesh.TXT, channel=HOME, budget_ms=2)
    def filter(pkt):
        return mesh.DROP if pkt.snr < -12 else mesh.PASS

    @mesh.on("rx", types=mesh.TXT, channel=HOME)
    async def on_text(pkt):
        mesh.reply(pkt, b"echo:" + pkt.payload)

    @mesh.every(seconds=60)
    def heartbeat():
        ...
"""

from ._constants import (
    ACK,
    ACTION_DROP,
    ACTION_PASS,
    ADVERT,
    ANON_REQ,
    API_VERSION,
    CONTROL,
    DIRECT,
    DROP,
    EVENT_RX,
    EVENT_TIMER,
    EVENT_TX,
    FLOOD,
    GRP_DATA,
    GRP_TXT,
    MULTIPART,
    PASS,
    PATH,
    PAYLOAD_ACK,
    PAYLOAD_ADVERT,
    PAYLOAD_ANON_REQ,
    PAYLOAD_CONTROL,
    PAYLOAD_GRP_DATA,
    PAYLOAD_GRP_TXT,
    PAYLOAD_MULTIPART,
    PAYLOAD_PATH,
    PAYLOAD_RAW_CUSTOM,
    PAYLOAD_REQ,
    PAYLOAD_RESPONSE,
    PAYLOAD_TRACE,
    PAYLOAD_TXT_MSG,
    POLICY_BATTERY_GATE,
    POLICY_DROP_CHANNEL,
    POLICY_DROP_PREFIX,
    POLICY_DROP_TYPE,
    POLICY_QUIET_HOURS,
    POLICY_RATE_LIMIT,
    RAW,
    RAW_CUSTOM,
    REQ,
    RESPONSE,
    ROUTE_DIRECT,
    ROUTE_FLOOD,
    ROUTE_TRANSPORT_DIRECT,
    ROUTE_TRANSPORT_FLOOD,
    RX_DROPPED_GATE,
    RX_DUPLICATE,
    RX_FLAG_DIRECT_FORWARDED,
    RX_FLAG_DROPPED_GATE,
    RX_FLAG_DUPLICATE,
    RX_FLAG_FORWARDED,
    RX_FLAG_LOCAL,
    RX_INVALID,
    RX_LOCAL,
    RX_OK,
    RX_QUEUE_FULL,
    STAT_NAMES,
    TRACE,
    TRANSPORT_DIRECT,
    TRANSPORT_FLOOD,
    TXT,
    VERSION,
    Action,
    PacketType,
    Route,
)
from ._model import Channel, Contact, Packet, build_packet, parse_packet
from ._config import Bool, Config, Field, Float, Int, Str
from ._runtime import Runtime, get_runtime, use
from .node import Bot, Companion, Node, Radio, Repeater, init_radio, region_key

__version__ = VERSION

__all__ = [
    "VERSION",
    "API_VERSION",
    "Runtime",
    "Node",
    "Repeater",
    "Companion",
    "Bot",
    "Radio",
    "init_radio",
    "region_key",
    "use",
    "Channel",
    "Contact",
    "Packet",
    "Config",
    "Str",
    "Int",
    "Bool",
    "Float",
    "Field",
    "PacketType",
    "Route",
    "Action",
    "build_packet",
    "parse_packet",
]


def current_runtime():
    """Return the active Runtime (creating the default one if needed)."""
    return get_runtime()


def on(event, fn=None, types=None, channel=None):
    return get_runtime().on(event, fn, types, channel)


def gate(event="rx", fn=None, types=None, channel=None, budget_ms=2):
    return get_runtime().gate(event, fn, types, channel, budget_ms)


def every(seconds=None, fn=None):
    return get_runtime().every(seconds, fn)


def after(seconds=None, fn=None):
    return get_runtime().after(seconds, fn)


def command(name, fn=None, admin=False):
    return get_runtime().command(name, fn, admin)


def start(now_ms=None):
    return get_runtime().start(now_ms)


def step(now_ms=None):
    return get_runtime().step(now_ms)


def run(node=None, step_ms=5):
    """Run a node (``Repeater``/``Companion``/``Bot``), a ``Runtime``, or
    the default runtime when called as ``run(step_ms)``/``run()``."""
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        step_ms = node
        node = None
    if node is None:
        return get_runtime().run(step_ms)
    return node.run(step_ms)


def run_for(duration_ms, step_ms=5):
    return get_runtime().run_for(duration_ms, step_ms)


def run_background(step_ms=5):
    return get_runtime().run_background(step_ms)


def stop():
    return get_runtime().stop()


def run_with_repl(node=None, step_ms=5):
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        step_ms = node
        node = None
    if node is None:
        from .repl import run_with_repl as _run_with_repl

        return _run_with_repl(get_runtime(), step_ms)
    if hasattr(node, "run_with_repl") and hasattr(node, "runtime"):
        return node.run_with_repl(step_ms)
    from .repl import run_with_repl as _run_with_repl

    return _run_with_repl(node, step_ms)


def send(payload, route=FLOOD, payload_type=RAW_CUSTOM, path=b"", path_hash_size=1, delay_ms=0):
    return get_runtime().send(payload, route, payload_type, path, path_hash_size, delay_ms)


def send_raw(frame, delay_ms=0, priority=0):
    return get_runtime().send_raw(frame, delay_ms, priority)


def reply(pkt, payload, payload_type=RAW_CUSTOM, delay_ms=0):
    return get_runtime().reply(pkt, payload, payload_type, delay_ms)


def stats():
    return get_runtime().stats()


def reset_stats():
    return get_runtime().reset_stats()


def snapshot():
    return get_runtime().snapshot()


def restore(data):
    return get_runtime().restore(data)


def save_state(path):
    return get_runtime().save(path)


def load_state(path):
    return get_runtime().load(path)


def contacts():
    return get_runtime().contacts()


def contact_find(prefix):
    return get_runtime().contact_find(prefix)


def add_contact(pubkey, name, type=0, flags=0):
    return get_runtime().add_contact(pubkey, name, type, flags)


def remove_contact(prefix):
    return get_runtime().remove_contact(prefix)


def channels():
    return get_runtime().channels()


def channel(name):
    return get_runtime().channel(name)


def add_channel(name, psk=None, hash=None):
    return get_runtime().add_channel(name, psk, hash)


def remove_channel(name):
    return get_runtime().remove_channel(name)


def kv_set(key, value):
    return get_runtime().kv_set(key, value)


def kv_get(key):
    return get_runtime().kv_get(key)


def kv_del(key):
    return get_runtime().kv_del(key)


def kv_list():
    return get_runtime().kv_list()


def hooks():
    return get_runtime().hooks()


def errors():
    return get_runtime().errors()


def run_command(line, admin=False):
    return get_runtime().run_command(line, admin)


def cmd(line, admin=False):
    return get_runtime().run_command(line, admin)


def set_tx_hook(fn):
    return get_runtime().set_tx_hook(fn)


def set_name(name):
    return get_runtime().set_name(name)


def set_radio_params(freq_khz, bw_hz, sf, cr):
    return get_runtime().set_radio_params(freq_khz, bw_hz, sf, cr)


def set_tx_power(dbm):
    return get_runtime().set_tx_power(dbm)


def add_policy(rule_type, payload_type=None, prefix=b"", window_ms=0, limit=0, start_min=0, end_min=0, min_mv=0):
    return get_runtime().add_policy(
        rule_type, payload_type, prefix, window_ms, limit, start_min, end_min, min_mv
    )


def drop_prefix(prefix, payload_type=None):
    return get_runtime().drop_prefix(prefix, payload_type)


def drop_type(payload_type):
    return get_runtime().drop_type(payload_type)


def drop_channel(channel):
    return get_runtime().drop_channel(channel)


def rate_limit(limit, window_ms=1000, payload_type=None, prefix=b""):
    return get_runtime().rate_limit(limit, window_ms, payload_type, prefix)


def quiet_hours(start_min, end_min, payload_type=None):
    return get_runtime().quiet_hours(start_min, end_min, payload_type)


def battery_gate(min_mv, payload_type=None):
    return get_runtime().battery_gate(min_mv, payload_type)


def clear_policies():
    return get_runtime().clear_policies()


def set_rx_duty_cycle(rx_ms, sleep_ms):
    """Configure low-power RX duty cycle (rx_ms > 0, sleep_ms > 0; 0,0 = continuous)."""
    return get_runtime().set_rx_duty_cycle(rx_ms, sleep_ms)


def set_position(latitude, longitude):
    """Set node position in decimal degrees (stored as microdegrees)."""
    rt = get_runtime()
    rt.latitude = int(round(latitude * 1000000))
    rt.longitude = int(round(longitude * 1000000))
    return rt


def send_message(peer, text, txt_type=0, attempt=0, timestamp=None, delay_ms=0, track_ack=True, force_flood=False):
    return get_runtime().send_message(
        peer, text, txt_type, attempt, timestamp, delay_ms, track_ack, force_flood
    )


def send_channel_message(channel, text, timestamp=None, sender_name=None, path=None, path_hash_size=1, delay_ms=0):
    return get_runtime().send_channel_message(
        channel, text, timestamp, sender_name, path, path_hash_size, delay_ms
    )


def send_channel_data(channel, data_type, data=b"", path=None, path_hash_size=1, delay_ms=0):
    return get_runtime().send_channel_data(channel, data_type, data, path, path_hash_size, delay_ms)


def send_advert(**kwargs):
    return get_runtime().send_advert(**kwargs)


def send_request(peer, request, timeout_ms=8000, delay_ms=0, force_flood=False):
    return get_runtime().send_request(peer, request, timeout_ms, delay_ms, force_flood)


async def request(peer, request, timeout_ms=8000, delay_ms=0):
    return await get_runtime().request(peer, request, timeout_ms, delay_ms)


def send_response(peer, tag, data=b"", delay_ms=300):
    return get_runtime().send_response(peer, tag, data, delay_ms)


def next_message():
    return get_runtime().next_message()


def pending_messages():
    return get_runtime().pending_messages()


def add_message_listener(fn):
    return get_runtime().add_message_listener(fn)


def parse_advert(payload):
    return get_runtime().messaging.parse_advert(payload)


def verify_advert(advert):
    return get_runtime().messaging.verify_advert(advert)
