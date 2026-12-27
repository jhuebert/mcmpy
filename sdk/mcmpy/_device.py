"""Device-wide loop, shared radio fan-out and device-level events/timers."""

import time

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

from . import clock as _clock
from . import radio as _radio
from ._backend import ed25519_verify
from ._constants import (
    PAYLOAD_ADVERT,
    PAYLOAD_ANON_REQ,
    PAYLOAD_PATH,
    PAYLOAD_REQ,
    PAYLOAD_RESPONSE,
    PAYLOAD_TXT_MSG,
    RX_FLAG_DUPLICATE,
    ROUTE_DIRECT,
    ROUTE_TRANSPORT_DIRECT,
)
from ._model import Packet
from .messaging import Messenger
from .util import _mono_ms, _normalize_types, _record_error
from .util import _run_background, _run_until_complete
from .util import _sleep_ms, _spawn

_NOARG = object()


class Device:
    def __init__(self):
        self.reset()

    def reset(self):
        self.nodes = []
        self._handlers = []  # (event, fn, types, channel, verified)
        self._timer_specs = []
        self._timers = {}  # id -> [fn, due_ms, period_ms, periodic]
        self._next_timer_id = 1
        self._deliveries = []
        self._delivery_seq = 0
        self.transmissions = []
        self.now_ms = 0
        self.default_snr_db = -5.0
        self._started = False
        self._running = False
        self._errors = []
        self._pending_coros = []
        self._mono_clock = False
        self._global_rx_wanted = False
        self._last_global_rx = None
        self.simulate_air = False

    # -- nodes ------------------------------------------------------------

    def add_node(self, node):
        if node in self.nodes:
            return node
        from .node import Repeater

        if isinstance(node, Repeater):
            for existing in self.nodes:
                if isinstance(existing, Repeater):
                    raise ValueError("a device may have only one Repeater node")
        if getattr(node, "ble", False):
            for existing in self.nodes:
                if getattr(existing, "ble", False):
                    raise ValueError("a device may have only one BLE-enabled companion")
        rt = getattr(node, "runtime", None)
        if rt is not None:
            self.validate_radio_preset(
                node, _radio.preset_key(rt.freq_khz, rt.bw_hz, rt.sf)
            )
        self.nodes.append(node)
        node._device = self
        try:
            node.runtime.set_tx_hook(
                lambda frame, airtime, _n=node: self._on_node_tx(_n, frame, airtime)
            )
        except Exception:
            pass
        if self._global_rx_wanted:
            self._attach_runtime_rx_listener(node.runtime)
        return node

    def remove_node(self, node):
        try:
            self.nodes.remove(node)
            return True
        except ValueError:
            return False

    def nodes_of(self, cls=None):
        if cls is None:
            return list(self.nodes)
        return [n for n in self.nodes if isinstance(n, cls)]

    def _attach_runtime_rx_listener(self, runtime):
        listener = lambda kind, pkt: self._on_runtime_event(kind, pkt)
        runtime._device_rx_listener = listener
        runtime.add_event_listener(listener)

    def _enable_global_rx(self):
        if self._global_rx_wanted:
            return
        self._global_rx_wanted = True
        for node in self.nodes:
            self._attach_runtime_rx_listener(node.runtime)

    def _on_runtime_event(self, kind, pkt):
        if kind != "rx":
            return
        key = (bytes(pkt.raw), pkt.timestamp_ms)
        if self._last_global_rx == key:
            return
        self._last_global_rx = key
        self._dispatch("rx", pkt)
        if pkt.payload_type == PAYLOAD_ADVERT and not (pkt.flags & RX_FLAG_DUPLICATE):
            adv = self._verify_advert(pkt)
            if adv is not None:
                self._dispatch("advert", adv)

    # -- automatically derived radio presets -------------------------------

    def _radio_key(self, node):
        rt = getattr(node, "runtime", None)
        if rt is None:
            return None
        return _radio.preset_key(rt.freq_khz, rt.bw_hz, rt.sf)

    def validate_radio_preset(self, node, key):
        keys = set([key])
        for other in self.nodes:
            if other is node:
                continue
            other_key = self._radio_key(other)
            if other_key is not None:
                keys.add(other_key)
        if len(keys) > 2:
            raise ValueError("at most two radio presets are supported")

    def radio_preset_groups(self):
        groups = []
        for node in self.nodes:
            rt = getattr(node, "runtime", None)
            if rt is None:
                continue
            key = _radio.preset_key(rt.freq_khz, rt.bw_hz, rt.sf)
            group = None
            for existing in groups:
                if existing["key"] == key:
                    group = existing
                    break
            if group is None:
                group = {
                    "key": key,
                    "freq_khz": int(rt.freq_khz),
                    "bw_hz": int(rt.bw_hz),
                    "sf": int(rt.sf),
                    "cr": int(rt.cr),
                    "preamble": int(rt.preamble),
                    "nodes": [],
                }
                groups.append(group)
            if int(rt.preamble) > group["preamble"]:
                group["preamble"] = int(rt.preamble)
            group["nodes"].append(node)
        return groups

    def _same_radio_preset(self, a, b):
        key_a = self._radio_key(a)
        key_b = self._radio_key(b)
        return key_a is not None and key_a == key_b

    # -- registration decorators -----------------------------------------

    def on(self, event, fn=None, types=None, channel=None, verified=None):
        if fn is None:
            return lambda f: self.on(event, f, types, channel, verified)
        if event not in ("rx", "tx", "advert", "boot", "shutdown"):
            raise ValueError("unknown device event %r" % (event,))
        entry = (event, fn, _normalize_types(types), channel, verified)
        self._handlers.append(entry)
        if event in ("rx", "advert"):
            self._enable_global_rx()
        return fn

    def boot(self, fn=None):
        if fn is None:
            return lambda f: self.boot(f)
        return self.on("boot", fn, types=None, channel=None, verified=None)

    def shutdown(self, fn=None):
        if fn is None:
            return lambda f: self.shutdown(f)
        return self.on("shutdown", fn, types=None, channel=None, verified=None)

    def every(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.every(seconds, f)
        spec = [fn, int(seconds * 1000), True, None]
        self._timer_specs.append(spec)
        if self._started:
            self._register_timer(spec)
        return fn

    def after(self, seconds=None, fn=None):
        if fn is None:
            return lambda f: self.after(seconds, f)
        spec = [fn, int(seconds * 1000), False, None]
        self._timer_specs.append(spec)
        if self._started:
            self._register_timer(spec)
        return fn

    def _register_timer(self, spec):
        fn, ms, periodic = spec[0], spec[1], spec[2]
        if ms <= 0:
            ms = 1
        tid = self._next_timer_id
        self._next_timer_id += 1
        self._timers[tid] = [fn, self.now_ms + ms, ms if periodic else 0, periodic]
        spec[3] = tid
        return tid

    def _log_error(self, where, exc):
        _record_error(self._errors, where, exc, 32, "mcmpy device error")

    def errors(self):
        return list(self._errors)

    def _invoke(self, fn, arg=_NOARG):
        try:
            res = fn() if arg is _NOARG else fn(arg)
        except Exception as exc:
            self._log_error(getattr(fn, "__name__", "handler"), exc)
            return None
        if res is not None and hasattr(res, "send") and not isinstance(
            res, (bytes, bytearray, str, int, float, bool, tuple, list, dict)
        ):
            # Coroutine-like object returned by an async handler.
            try:
                asyncio.get_running_loop()
                if _spawn(res) is None:
                    self._pending_coros.append(res)
            except Exception:
                self._pending_coros.append(res)
        return res

    def _drain_pending(self):
        if not self._pending_coros or asyncio is None:
            return
        pending = self._pending_coros
        self._pending_coros = []
        for coro in pending:
            _spawn(coro)

    def _dispatch(self, event, obj=None):
        for h_event, fn, types, channel, verified in list(self._handlers):
            if h_event != event:
                continue
            if event in ("rx", "tx") and obj is not None and types is not None:
                if obj.payload_type not in types:
                    continue
            if event == "advert" and verified is not None and obj is not None:
                if bool(obj.get("verified")) != bool(verified):
                    continue
            self._invoke(fn, obj if obj is not None else _NOARG)

    # -- lifecycle --------------------------------------------------------

    def start(self, now_ms=None):
        if self._started:
            return self
        if now_ms is not None:
            self.now_ms = now_ms
            _clock._set_now_ms(now_ms)
            self._mono_clock = False
        else:
            self.now_ms = _mono_ms()
            _clock._set_now_ms(self.now_ms)
        # Hardware is optional on CPython / ports without a board profile.
        try:
            _radio._ensure_init()
        except Exception:
            pass
        for spec in self._timer_specs:
            if spec[3] is None:
                self._register_timer(spec)
        self._started = True
        try:
            from . import _apps

            _apps.mark_app_healthy()
        except Exception:
            pass
        for node in list(self.nodes):
            try:
                node._ensure_runtime_started(self.now_ms)
            except Exception as exc:
                self._log_error("node_start", exc)
        self._dispatch("boot", None)
        return self

    def stop(self):
        self._running = False
        if self._started:
            self._dispatch("shutdown", None)
        for node in list(self.nodes):
            try:
                node.stop()
            except Exception as exc:
                self._log_error("node_stop", exc)
        self._started = False
        return self

    def is_running(self):
        return bool(self._running)

    # -- radio/transport --------------------------------------------------

    def _schedule_radio_tx(self, source_node, frame, airtime_ms):
        now = self.now_ms
        airtime = airtime_ms if airtime_ms and airtime_ms > 0 else 1
        self.transmissions.append((now, source_node, bytes(frame), airtime))
        self._delivery_seq += 1
        self._deliveries.append(
            (now + airtime, self._delivery_seq, source_node, bytes(frame),
             self.default_snr_db, -80, self._radio_key(source_node))
        )

    def _is_local_direct(self, pkt, source):
        """True when a direct packet is addressed to a co-located node.

        Mirrors the C radio loop: direct first-hop hash match, or a
        zero-hop direct datagram whose destination prefix byte matches a
        co-located node's public key. Such frames are delivered locally
        instead of being transmitted on LoRa.
        """
        if pkt is None or pkt.route not in (ROUTE_DIRECT, ROUTE_TRANSPORT_DIRECT):
            return False
        others = [
            n for n in self.nodes
            if n is not source and self._same_radio_preset(source, n)
        ]
        if not others:
            return False

        def _pubkey(n):
            try:
                return bytes(n.runtime.pubkey)
            except Exception:
                return b""

        if pkt.path_hash_count > 0:
            hs = pkt.path_hash_size or 1
            first = bytes(pkt.path[:hs])
            return any(_pubkey(n)[:hs] == first for n in others)
        if pkt.payload_type not in (
            PAYLOAD_REQ,
            PAYLOAD_RESPONSE,
            PAYLOAD_TXT_MSG,
            PAYLOAD_PATH,
            PAYLOAD_ANON_REQ,
        ):
            return False
        if not pkt.payload:
            return False
        return any(_pubkey(n)[:1] == bytes(pkt.payload[:1]) for n in others)

    def _on_node_tx(self, node, frame, airtime_ms):
        pkt = None
        try:
            pkt = Packet(frame, origin=node)
        except Exception:
            pass
        # Device TX event only for packets the node actually transmitted.
        # Origin is available on Packet.origin.
        if pkt is not None:
            self._dispatch("tx", pkt)
        if self.simulate_air:
            if self._is_local_direct(pkt, node):
                # Addressed to a co-located node: deliver locally (like
                # the C radio loop on hardware) with no LoRa transmission.
                self.inject_rx(frame, self.default_snr_db, -80, source=node)
            else:
                self._schedule_radio_tx(node, frame, airtime_ms)
        else:
            now = self.now_ms
            airtime = airtime_ms if airtime_ms and airtime_ms > 0 else 1
            self.transmissions.append((now, node, bytes(frame), airtime))

    def _verify_advert(self, pkt):
        try:
            adv = Messenger.parse_advert(pkt.payload)
        except Exception:
            return None
        import struct

        signed = adv["pubkey"] + struct.pack("<I", adv["timestamp"]) + adv["appdata"]
        adv["verified"] = bool(ed25519_verify(adv["pubkey"], signed, adv["signature"]))
        adv["snr"] = pkt.snr
        adv["rssi"] = pkt.rssi
        return adv

    def inject_rx(self, frame, snr_db=-5.0, rssi=-60, source=None, preset=None):
        """Offer one received radio frame to matching nodes on the device.

        With ``source`` the frame is treated as transmitted on that node's
        preset, so only nodes sharing its (freq, bw, sf) preset receive it.
        With ``preset`` only nodes on that explicit preset receive it. With
        neither, all nodes are offered the frame.
        """
        now = self.now_ms
        targets = []
        for node in list(self.nodes):
            if source is not None and node is source:
                continue
            if preset is not None:
                if self._radio_key(node) != preset:
                    continue
            elif source is not None and not self._same_radio_preset(source, node):
                continue
            targets.append(node)
        if not targets and (source is not None or preset is not None):
            return None
        pkt = None
        try:
            pkt = Packet(frame, int(round(snr_db * 4)), rssi, now)
        except Exception:
            pass
        if pkt is not None:
            self._last_global_rx = (bytes(pkt.raw), pkt.timestamp_ms)
            self._dispatch("rx", pkt)
            if pkt.payload_type == PAYLOAD_ADVERT:
                adv = self._verify_advert(pkt)
                if adv is not None:
                    self._dispatch("advert", adv)
        snr_q4 = int(round(snr_db * 4))
        for node in targets:
            rt = node.runtime
            rt.now_ms = now
            try:
                rt.backend.inject_rx(frame, snr_q4, rssi, now)
            except Exception as exc:
                self._log_error("inject_rx", exc)
        return pkt

    def _deliver_due(self, now):
        due = [d for d in self._deliveries if d[0] <= now]
        if not due:
            return
        self._deliveries = [d for d in self._deliveries if d[0] > now]
        due.sort(key=lambda d: (d[0], d[1]))
        for _due, _seq, src, frame, snr_db, rssi, preset in due:
            self.inject_rx(frame, snr_db, rssi, source=src, preset=preset)

    # -- stepping ---------------------------------------------------------

    def _run_timers(self, now):
        for tid in list(self._timers.keys()):
            entry = self._timers.get(tid)
            if entry is None:
                continue
            fn, due_ms, period_ms, periodic = entry
            if due_ms > now:
                continue
            if periodic:
                entry[1] = now + period_ms
            else:
                del self._timers[tid]
            self._invoke(fn)

    def step(self, now_ms=None):
        if not self._started:
            self.start(now_ms)
        if now_ms is not None:
            self.now_ms = now_ms
            _clock._set_now_ms(now_ms)
        else:
            self.now_ms = _mono_ms()
            _clock._set_now_ms(self.now_ms)
        now = self.now_ms
        self._deliver_due(now)
        self._run_timers(now)
        for node in list(self.nodes):
            rt = node.runtime
            rt.now_ms = now
            try:
                rt.step(now)
            except Exception as exc:
                self._log_error("node_step", exc)
            try:
                node._flush_config_if_dirty()
            except Exception:
                pass
        return self.now_ms

    def run_for(self, duration_ms, step_ms=5):
        self.start(self.now_ms if self._started else 0)
        target = self.now_ms + duration_ms
        while self.now_ms < target:
            self.now_ms += step_ms
            self.step(self.now_ms)
        return self.now_ms

    async def _main_forever(self, step_ms):
        self.start()
        while self._running:
            self.step()
            self._drain_pending()
            for node in list(self.nodes):
                node.runtime._drain_pending()
            await _sleep_ms(step_ms)

    def run(self, step_ms=5):
        self._running = True
        if asyncio is None:
            self.start()
            while self._running:
                self.step()
                try:
                    time.sleep_ms(step_ms)
                except AttributeError:
                    time.sleep(step_ms / 1000.0)
        else:
            _run_until_complete(self._main_forever(step_ms))

    def run_background(self, step_ms=5):
        return _run_background(self, step_ms)

    def run_with_repl(self, step_ms=5):
        try:
            self.run_background(step_ms)
            return True
        except ImportError:
            try:
                self.run(step_ms)
            except KeyboardInterrupt:
                pass
            return False


_device = None


def get_device():
    global _device
    if _device is None:
        _device = Device()
    return _device


def reset_device():
    global _device
    if _device is not None:
        try:
            _device.reset()
        except Exception:
            pass
    _device = None
