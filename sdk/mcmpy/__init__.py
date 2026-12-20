"""mcmpy — MeshCore MicroPython SDK.

Primary API:
  * ``radio``, ``clock``, ``battery``: device-global hardware services.
  * ``Config`` (generic typed schema) plus fixed ``RepeaterConfig`` /
    ``CompanionConfig``.
  * ``Repeater`` / ``Companion`` nodes sharing one radio.
  * Device-level decorators: ``@mesh.boot``, ``@mesh.every``,
    ``@mesh.after``, ``@mesh.on("rx"|"tx"|"advert")``.
  * Node-level: ``@node.on("message", ...)``, ``@node.gate("forward")``,
    ``@node.command(..., role=...)``.
  * Generic helpers live in ``mcmpy.util``.

The older ``Runtime`` API and ``with rt:`` module-level decorators remain
available as the advanced escape hatch.
"""

from . import battery, clock, mqtt, net, radio, util
from . import telemetry
from ._constants import (
    ACK,
    ACTION_DROP,
    ACTION_FORWARD,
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
    FORWARD,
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
from ._model import Advert, Channel, Contact, Packet, build_packet, parse_packet
from ._config import (
    Bool,
    BoundField,
    Bytes,
    CompanionConfig,
    Config,
    Field,
    Float,
    Int,
    RepeaterConfig,
    Str,
)
from ._device import get_device, reset_device
from ._runtime import Runtime, get_runtime, use
from .node import (
    BaseNode,
    Companion,
    Repeater,
    current_radio,
    init_radio,
    region_key,
)

__version__ = VERSION

# Firmware build timestamp (Unix seconds) used e.g. to reject stale adverts.
BUILD_EPOCH = 1767225600


def build_epoch():
    return BUILD_EPOCH


__all__ = [
    "VERSION",
    "API_VERSION",
    "Runtime",
    "BaseNode",
    "Repeater",
    "Companion",
    "radio",
    "clock",
    "battery",
    "util",
    "net",
    "mqtt",
    "telemetry",
    "init_radio",
    "current_radio",
    "region_key",
    "use",
    "get_runtime",
    "get_device",
    "Channel",
    "Contact",
    "Packet",
    "Advert",
    "Config",
    "RepeaterConfig",
    "CompanionConfig",
    "Str",
    "Int",
    "Bool",
    "Float",
    "Bytes",
    "Field",
    "BoundField",
    "PacketType",
    "Route",
    "Action",
    "build_packet",
    "parse_packet",
    "build_epoch",
    "BUILD_EPOCH",
]


# -- target selection: active Runtime vs device manager -------------------

def _device_has_nodes():
    try:
        return bool(get_device().nodes)
    except Exception:
        return False


def _runtime_target_for_global_api():
    from . import _runtime

    if _runtime._active_var is not None:
        try:
            rt = _runtime._active_var.get()
            if rt is not None and getattr(rt, "_in_context", False):
                return rt
        except Exception:
            pass
    active = getattr(_runtime, "_active_runtime", None)
    if active is not None and getattr(active, "_in_context", False):
        return active
    if _device_has_nodes():
        return None  # use device
    if active is not None:
        return active
    return get_runtime()


def current_runtime():
    """Return the active Runtime (creating the default one if needed)."""
    return get_runtime()


# -- module-level decorators ----------------------------------------------

def on(event, fn=None, types=None, channel=None, kind=None, contact=None, verified=None):
    if fn is None:
        return lambda f: on(
            event, f, types=types, channel=channel, kind=kind,
            contact=contact, verified=verified,
        )
    rt = _runtime_target_for_global_api()
    if rt is None and event in ("rx", "tx", "advert", "boot", "shutdown"):
        return get_device().on(event, fn, types=types, channel=channel, verified=verified)
    if rt is None:
        rt = get_runtime()
    if kind is None and contact is None and verified is None:
        return rt.on(event, fn, types, channel)

    def _filtered(obj):
        if kind is not None and getattr(obj, "kind", None) != kind:
            return None
        if contact is not None:
            if getattr(obj, "contact_name", None) != contact and getattr(obj, "pubkey", None) != contact:
                return None
        if verified is not None:
            flag = getattr(obj, "verified", None)
            if flag is None and hasattr(obj, "get"):
                flag = obj.get("verified")
            if bool(flag) != bool(verified):
                return None
        return fn(obj)

    return rt.on(event, _filtered, types, channel)


def boot(fn=None):
    if fn is None:
        return lambda f: boot(f)
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().boot(fn)
    return rt.on("boot", fn)


def shutdown(fn=None):
    if fn is None:
        return lambda f: shutdown(f)
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().shutdown(fn)
    return rt.on("shutdown", fn)


def gate(event="rx", fn=None, types=None, channel=None, budget_ms=2):
    if callable(event) and fn is None:
        fn = event
        event = "rx"
    if fn is None:
        return lambda f: gate(event, f, types, channel, budget_ms)
    return get_runtime().gate(event, fn, types, channel, budget_ms)


def every(seconds=None, fn=None):
    if fn is None:
        return lambda f: every(seconds, f)
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().every(seconds, fn)
    return rt.every(seconds, fn)


def after(seconds=None, fn=None):
    if fn is None:
        return lambda f: after(seconds, f)
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().after(seconds, fn)
    return rt.after(seconds, fn)


def command(name, fn=None, admin=False, role=None, roles=None):
    if fn is None:
        return lambda f: command(name, f, admin=admin, role=role, roles=roles)
    return get_runtime().command(name, fn, admin=admin, role=role, roles=roles)


# -- lifecycle / module-level runtime compatibility -----------------------

def start(now_ms=None):
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().start(now_ms)
    return rt.start(now_ms)


def step(now_ms=None):
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().step(now_ms)
    return rt.step(now_ms)


def run(node=None, step_ms=5):
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        step_ms = node
        node = None
    if node is None:
        rt = _runtime_target_for_global_api()
        if rt is None:
            return get_device().run(step_ms)
        return rt.run(step_ms)
    if isinstance(node, Runtime):
        return node.run(step_ms)
    return get_device().run(step_ms)


def run_for(duration_ms, step_ms=5):
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().run_for(duration_ms, step_ms)
    return get_runtime().run_for(duration_ms, step_ms)


def run_background(step_ms=5):
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().run_background(step_ms)
    return get_runtime().run_background(step_ms)


def stop():
    rt = _runtime_target_for_global_api()
    if rt is None:
        return get_device().stop()
    return get_runtime().stop()


def run_with_repl(node=None, step_ms=5):
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        step_ms = node
        node = None
    if node is not None and isinstance(node, Runtime):
        from .repl import run_with_repl as _run_with_repl

        return _run_with_repl(node, step_ms)
    rt = _runtime_target_for_global_api() if node is None else None
    if node is not None or rt is None:
        return get_device().run_with_repl(step_ms)
    from .repl import run_with_repl as _run_with_repl

    return _run_with_repl(rt, step_ms)


def reset():
    """Reset the device manager (useful for tests and reconfiguration)."""
    reset_device()


# -- legacy runtime helpers (advanced) ------------------------------------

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


def run_command(line, admin=False, role=None):
    return get_runtime().run_command(line, admin=admin, role=role)


def cmd(line, admin=False, role=None):
    return get_runtime().run_command(line, admin=admin, role=role)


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
    return get_runtime().set_rx_duty_cycle(rx_ms, sleep_ms)


def set_position(latitude, longitude):
    rt = get_runtime()
    rt.latitude = int(round(latitude * 1000000))
    rt.longitude = int(round(longitude * 1000000))
    return rt


def send_message(peer, text, **kwargs):
    return get_runtime().send_message(peer, text, **kwargs)


def send_channel_message(channel, text, **kwargs):
    return get_runtime().send_channel_message(channel, text, **kwargs)


def send_channel_data(channel, data_type, data=b"", **kwargs):
    return get_runtime().send_channel_data(channel, data_type, data, **kwargs)


def send_advert(**kwargs):
    return get_runtime().send_advert(**kwargs)


def send_request(peer, request, **kwargs):
    return get_runtime().send_request(peer, request, **kwargs)


async def request(peer, request, **kwargs):
    return await get_runtime().request(peer, request, **kwargs)


def send_response(peer, tag, data=b"", **kwargs):
    return get_runtime().send_response(peer, tag, data, **kwargs)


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
