"""Device-global power tuning and ESP-IDF power management helpers.

``PowerConfig`` at ``/config/power/config.json`` owns the persisted tuning
knobs. ``wifi_auto_stop`` controls whether WiFi may stop after its idle session
window; CPU frequency, automatic tickless light sleep, idle tick, BLE timing
and Bluetooth sleep are independent settings that apply in both modes.
Manager mode keeps WiFi up but still applies the live tuning settings.
"""

from . import _config as _config_mod
from ._config import PowerConfig
from .util import _elapsed, _mono_ms

WIFI_BOOT_WINDOW_MS = 120000
WIFI_IDLE_MS = 120000
USB_HOLD_MS = 5000
WATCHDOG_TIMEOUT_MS = 30000

_power_config = None
_booted = False
_app_mode = True
_default_cpu_hz = None
_cpu_limited = False
_pm_enabled = False
_pm_error = ""
_ble_sleep_applied = False
_usb_seen = False
_usb_last_seen = 0
_usb_locked = False
_machine_override = None
_usb_probe_override = None
_pm_error_detail = ""
_activity_ms = 0
ACTIVITY_BOOST_MS = 2000
_watchdog = None
_watchdog_active = False

_POWER_PRESETS = (
    {
        "id": "plugged_in",
        "name": "Plugged in",
        "description": "WiFi stays up; 80 MHz CPU, tickless light sleep and 100 ms idle tick with 10 ms bursts during active use. Bench idle draw on XIAO S3 WIO: about 14-18 mA WiFi and radio, or about 29 mA with a BLE companion; jittery meter, spikes to about 69 mA.",
        "values": {
            "wifi_auto_stop": False,
            "cpu_max_mhz": 80,
            "cpu_min_mhz": 80,
            "cpu_light_sleep": True,
            "idle_tick_ms": 100,
            "ble_adv_ms": 1000,
            "ble_tx_dbm": 3,
            "ble_conn_ms": 200,
            "ble_lat": 4,
            "ble_sync_ms": 30,
            "ble_quiet_s": 5,
            "ble_sleep": True,
        },
    },
    {
        "id": "battery",
        "name": "Battery",
        "description": "WiFi stops after 120 s idle; 80 MHz CPU, light sleep and 500 ms idle tick with 10 ms active bursts. Bench idle draw: about 4 mA repeater-only, about 8 mA with a BLE companion, or about 8 mA with network-required WiFi.",
        "values": {
            "wifi_auto_stop": True,
            "cpu_max_mhz": 80,
            "cpu_min_mhz": 80,
            "cpu_light_sleep": True,
            "idle_tick_ms": 500,
            "ble_adv_ms": 1000,
            "ble_tx_dbm": 3,
            "ble_conn_ms": 200,
            "ble_lat": 4,
            "ble_sync_ms": 30,
            "ble_quiet_s": 5,
            "ble_sleep": True,
        },
    },
    {
        "id": "min_power",
        "name": "Minimum power",
        "description": "Lowest idle energy: 1000 ms idle tick and slower 2000 ms BLE advertising; initial response can take about a second. Bench idle draw: about 4 mA repeater-only, about 6 mA with a BLE companion, or about 8 mA with WiFi held up.",
        "values": {
            "wifi_auto_stop": True,
            "cpu_max_mhz": 80,
            "cpu_min_mhz": 80,
            "cpu_light_sleep": True,
            "idle_tick_ms": 1000,
            "ble_adv_ms": 2000,
            "ble_tx_dbm": 3,
            "ble_conn_ms": 200,
            "ble_lat": 4,
            "ble_sync_ms": 30,
            "ble_quiet_s": 5,
            "ble_sleep": True,
        },
    },
    {
        "id": "fast",
        "name": "Fast response",
        "description": "WiFi stays up; 160 MHz CPU, 20 ms idle tick and fast BLE timing for maximum responsiveness and more heat. Bench idle draw: about 33-36 mA with WiFi/BLE and radio; jittery meter, spikes to about 64 mA.",
        "values": {
            "wifi_auto_stop": False,
            "cpu_max_mhz": 160,
            "cpu_min_mhz": 80,
            "cpu_light_sleep": True,
            "idle_tick_ms": 20,
            "ble_adv_ms": 200,
            "ble_tx_dbm": 3,
            "ble_conn_ms": 30,
            "ble_lat": 0,
            "ble_sync_ms": 15,
            "ble_quiet_s": 2,
            "ble_sleep": True,
        },
    },
    {
        "id": "max_performance",
        "name": "Max performance",
        "description": "Maximum throughput: 240 MHz CPU, 10 ms idle tick and fast BLE timing with WiFi up; tickless light sleep stays enabled. Bench idle draw: about 39 mA on Observer, 44 mA on Repeater, or 48 mA with a BLE companion; jittery meter, spikes to about 74 mA.",
        "values": {
            "wifi_auto_stop": False,
            "cpu_max_mhz": 240,
            "cpu_min_mhz": 240,
            "cpu_light_sleep": True,
            "idle_tick_ms": 10,
            "ble_adv_ms": 200,
            "ble_tx_dbm": 3,
            "ble_conn_ms": 30,
            "ble_lat": 0,
            "ble_sync_ms": 15,
            "ble_quiet_s": 2,
            "ble_sleep": True,
        },
    },
)


def _power_values():
    cfg = config()
    return {name: cfg._fields[name].get() for name in cfg._fields}


def presets():
    """Return the recommended PowerConfig presets."""
    return [
        {
            "id": item["id"],
            "name": item["name"],
            "description": item["description"],
            "values": dict(item["values"]),
        }
        for item in _POWER_PRESETS
    ]


def preset_id(values=None):
    """Return the matching preset id, or ``custom`` for tuned values."""
    if values is None:
        values = _power_values()
    for item in _POWER_PRESETS:
        expected = item["values"]
        if all(values.get(key) == value for key, value in expected.items()):
            return item["id"]
    return "custom"


def config():
    """Return the device-global fixed-schema PowerConfig."""
    global _power_config
    path = _config_mod._default_path("power", True)
    if _power_config is None or _power_config.path != path:
        _power_config = PowerConfig("power")
    return _power_config


def wifi_auto_stop():
    """Return True when WiFi may stop after the idle session window."""
    return bool(config().wifi_auto_stop.get())


def idle_tick_ms():
    """Return the configured device loop idle tick in milliseconds."""
    try:
        value = int(config().idle_tick_ms.get())
    except Exception:
        value = 5
    return value if value >= 1 else 1


def touch_activity(now_ms=None):
    """Mark recent user/network activity for the temporary fast loop tick."""
    global _activity_ms
    _activity_ms = _mono_ms() if now_ms is None else int(now_ms)


def _pending_radio_work():
    try:
        from . import radio

        return radio._pending_work()
    except Exception:
        return False


def _next_due_ms(device):
    best = None
    now = getattr(device, "now_ms", 0)
    for node in getattr(device, "nodes", None) or ():
        runtime = getattr(node, "runtime", None)
        fn = getattr(runtime, "next_due_ms", None)
        if fn is None:
            continue
        try:
            delay = fn(now)
        except Exception:
            continue
        if isinstance(delay, int) and delay >= 0:
            if best is None or delay < best:
                best = delay
    return best


def device_tick_ms(device=None):
    """Return the loop tick, staying responsive during recent activity.

    Sleep at the configured idle tick while idle, then use a 10 ms cadence for
    ACTIVITY_BOOST_MS after HTTP, companion or BLE activity so active use stays
    quick before returning to low power. Pending radio queue/in-flight work and
    a due kernel timer or outbound frame short-circuit the idle tick.
    """
    tick = idle_tick_ms()
    fast = 10 if tick > 10 else tick
    if _activity_ms and _elapsed(_activity_ms, _mono_ms()) < ACTIVITY_BOOST_MS:
        return fast
    if device is not None:
        for node in getattr(device, "nodes", None) or ():
            service = getattr(node, "_ble_service", None)
            transport = getattr(service, "transport", None)
            fn = getattr(transport, "is_link_active", None)
            if fn is not None:
                try:
                    if fn():
                        return fast
                except Exception:
                    pass
        if _pending_radio_work():
            return fast
        due = _next_due_ms(device)
        if due is not None:
            if due <= 0:
                return fast
            if due < tick:
                return due if due > 0 else 1
    return tick


def manager_tick_ms():
    """Manager idle cadence: 200 ms max; requests boost it to 10 ms."""
    tick = idle_tick_ms()
    return 200 if tick > 200 else tick


def wait_ms(ms):
    """Block the MicroPython task for up to ms, waking on task notifications.

    FreeRTOS tickless idle needs the task blocked long enough for the idle
    task to enter automatic light sleep. Returns True if woken early, False
    on timeout, or None when the native helper is unavailable so callers can
    fall back to asyncio sleeps.
    """
    try:
        import _mcmpy

        fn = getattr(_mcmpy, "wait_ms", None)
        if fn is not None:
            result = fn(int(ms))
            if result is None:
                return None
            return bool(result)
    except Exception:
        pass
    return None


class _TicklessPoller:
    """Wrap asyncio's poller so scheduler idle waits use tickless sleep."""

    def __init__(self, poller, wait_fn):
        self._poller = poller
        self._wait = wait_fn

    def register(self, obj, eventmask=None):
        if eventmask is None:
            return self._poller.register(obj)
        return self._poller.register(obj, eventmask)

    def modify(self, obj, eventmask):
        return self._poller.modify(obj, eventmask)

    def unregister(self, obj):
        return self._poller.unregister(obj)

    def _poll(self, timeout, flags):
        try:
            events = self._poller.ipoll(timeout, flags)
        except TypeError:
            events = self._poller.ipoll(timeout)
        # MicroPython's poll iterator reuses one result tuple per event.
        return [(ev[0], ev[1]) for ev in events]

    def ipoll(self, timeout=-1, flags=0):
        if timeout == 0 or timeout is None:
            return self._poll(0, flags)
        events = self._poll(0, flags)
        if events:
            return events
        wait_fn = self._wait
        if timeout < 0:
            while True:
                try:
                    result = wait_fn(1000)
                except Exception:
                    return self._poll(timeout, flags)
                if result is None:
                    return self._poll(timeout, flags)
                events = self._poll(0, flags)
                if events:
                    return events
        try:
            result = wait_fn(timeout)
        except Exception:
            return self._poll(timeout, flags)
        if result is None:
            return self._poll(timeout, flags)
        return self._poll(0, flags)


_tickless_installed = False


def install_tickless():
    """Route asyncio's idle poll wait through the native tickless helper."""
    global _tickless_installed
    if _tickless_installed:
        return True
    try:
        import sys

        if "esp32" not in str(getattr(sys, "platform", "")):
            return False
    except Exception:
        return False
    try:
        import _mcmpy

        wait_fn = getattr(_mcmpy, "wait_ms", None)
    except Exception:
        return False
    if wait_fn is None:
        return False
    try:
        import asyncio.core as core

        io_queue = getattr(core, "_io_queue", None)
        poller = getattr(io_queue, "poller", None)
    except Exception:
        return False
    if io_queue is None or poller is None:
        return False
    if not isinstance(poller, _TicklessPoller):
        io_queue.poller = _TicklessPoller(poller, wait_fn)
    _tickless_installed = True
    return True


def _reset_runtime():
    global _booted, _app_mode, _default_cpu_hz, _cpu_limited
    global _pm_enabled, _pm_error, _ble_sleep_applied
    global _usb_seen, _usb_last_seen, _usb_locked
    global _machine_override, _usb_probe_override, _activity_ms
    global _watchdog, _watchdog_active
    _booted = False
    _app_mode = True
    _default_cpu_hz = None
    _cpu_limited = False
    _pm_enabled = False
    _pm_error = ""
    _pm_error_detail = ""
    _ble_sleep_applied = False
    _usb_seen = False
    _usb_last_seen = 0
    _usb_locked = False
    _machine_override = None
    _usb_probe_override = None
    _activity_ms = 0
    _watchdog = None
    _watchdog_active = False


def _machine_module():
    if _machine_override is not None:
        return _machine_override
    try:
        import machine

        return machine
    except Exception:
        return None


def _read_cpu_freq():
    machine = _machine_module()
    freq = getattr(machine, "freq", None) if machine is not None else None
    if freq is None:
        return 0
    try:
        return int(freq())
    except Exception:
        return 0


def _capture_default_cpu():
    global _default_cpu_hz
    if _default_cpu_hz is None:
        hz = _read_cpu_freq()
        if hz:
            _default_cpu_hz = hz


def _configure_pm(max_mhz, min_mhz, light_sleep):
    global _pm_error_detail
    _pm_error_detail = ""
    try:
        import _mcmpy

        fn = getattr(_mcmpy, "pm_configure", None)
        if fn is not None:
            return int(fn(int(max_mhz), int(min_mhz), 1 if light_sleep else 0))
    except ImportError:
        pass
    except Exception as exc:
        _pm_error_detail = repr(exc)
        return -1
    machine = _machine_module()
    freq = getattr(machine, "freq", None) if machine is not None else None
    if freq is None:
        _pm_error_detail = "no PM backend"
        return -1
    try:
        freq(int(max_mhz) * 1000000)
    except Exception as exc:
        _pm_error_detail = repr(exc)
        return -1
    return 0 if not light_sleep else -2


def _safe_cpu_mhz(value):
    value = int(value)
    if value >= 240:
        return 240
    if value >= 160:
        return 160
    return 80


def _apply_pm():
    global _cpu_limited, _pm_enabled, _pm_error
    cfg = config()
    max_mhz = _safe_cpu_mhz(cfg.cpu_max_mhz.get())
    min_mhz = _safe_cpu_mhz(cfg.cpu_min_mhz.get())
    if min_mhz > max_mhz:
        min_mhz = max_mhz
    light = bool(cfg.cpu_light_sleep.get())
    _capture_default_cpu()
    rc = _configure_pm(max_mhz, min_mhz, light)
    if rc == 0:
        _pm_enabled = bool(light)
        _pm_error = ""
    elif rc == -2:
        _pm_enabled = False
        _pm_error = "automatic light sleep unavailable"
    else:
        _pm_enabled = False
        _pm_error = "pm_configure failed (%s)" % (rc,)
        if _pm_error_detail:
            _pm_error += ": " + _pm_error_detail
    target = max_mhz * 1000000
    _cpu_limited = bool(_default_cpu_hz and target != _default_cpu_hz)
    return rc == 0


def apply_ble_sleep():
    """Apply the persisted Bluetooth modem sleep setting when supported."""
    global _ble_sleep_applied
    enabled = bool(config().ble_sleep.get())
    try:
        import _mcmpy

        fn = getattr(_mcmpy, "bt_sleep", None)
        if fn is None:
            _ble_sleep_applied = False
            return False
        rc = int(fn(1 if enabled else 0))
    except ImportError:
        _ble_sleep_applied = False
        return False
    except Exception:
        _ble_sleep_applied = False
        return False
    _ble_sleep_applied = bool(enabled and rc == 0)
    return rc == 0


def _apply_usb_lock():
    global _usb_locked
    want = usb_hold()
    if want == _usb_locked:
        return
    try:
        import _mcmpy

        fn = getattr(_mcmpy, "pm_no_sleep", None)
        if fn is not None:
            rc = int(fn(1 if want else 0))
            if rc == 0:
                _usb_locked = want
    except Exception:
        pass


def watchdog_begin():
    """Start the optional port task watchdog with a 30 s hang budget."""
    global _watchdog, _watchdog_active
    if _watchdog_active:
        return True
    machine = _machine_module()
    cls = getattr(machine, "WDT", None) if machine is not None else None
    if cls is None:
        return False
    try:
        _watchdog = cls(timeout=WATCHDOG_TIMEOUT_MS)
    except Exception:
        _watchdog = None
        return False
    _watchdog_active = True
    return True


def feed_watchdog():
    """Feed the task watchdog; no-op when the port has none or it failed."""
    wdt = _watchdog
    if wdt is None:
        return False
    try:
        wdt.feed()
    except Exception:
        return False
    return True


def boot(manager=False):
    """Apply the persisted power policy once for this boot."""
    global _booted, _app_mode
    if _booted:
        return
    _booted = True
    _app_mode = not manager
    _capture_default_cpu()
    _apply_pm()
    apply_ble_sleep()
    try:
        from . import net

        net._power_boot(manager)
    except Exception:
        pass


def apply_live():
    """Re-apply the persisted PM/BLE/WiFi power settings."""
    global _booted
    if not _booted:
        _booted = True
        _capture_default_cpu()
    _apply_pm()
    apply_ble_sleep()
    try:
        from . import net

        net._power_mode_changed()
    except Exception:
        pass
    return status()


def save_config(values, apply=True):
    """Validate and persist a partial PowerConfig update."""
    if not isinstance(values, dict):
        raise ValueError("power update must be a mapping")
    cfg = config()
    updates = {}
    for key, value in values.items():
        if key not in cfg._fields:
            raise KeyError(key)
        updates[key] = cfg._fields[key].definition.validate(value)
    if "cpu_max_mhz" in updates or "cpu_min_mhz" in updates:
        for key in ("cpu_max_mhz", "cpu_min_mhz"):
            if key in updates and updates[key] not in (80, 160, 240):
                raise ValueError("CPU frequency must be 80, 160 or 240 MHz")
        merged = dict(cfg._values)
        merged.update(updates)
        if (
            "cpu_max_mhz" in updates
            and "cpu_min_mhz" not in updates
            and int(merged["cpu_min_mhz"]) > int(merged["cpu_max_mhz"])
        ):
            updates["cpu_min_mhz"] = int(merged["cpu_max_mhz"])
            merged["cpu_min_mhz"] = updates["cpu_min_mhz"]
        if int(merged["cpu_min_mhz"]) > int(merged["cpu_max_mhz"]):
            raise ValueError("cpu_min_mhz must not exceed cpu_max_mhz")
    old = {key: cfg._values[key] for key in updates}
    for key, value in updates.items():
        cfg._set_internal(key, value)
    try:
        cfg.save()
    except OSError:
        for key, value in old.items():
            cfg._set_internal(key, value)
        raise
    if apply:
        return apply_live()
    return status()


def set_wifi_auto_stop(enabled, apply_live_now=True):
    """Persist WiFi auto-stop and apply it live when requested."""
    return save_config({"wifi_auto_stop": bool(enabled)}, apply=apply_live_now)


def save_wifi_auto_stop(enabled):
    """Persist wifi_auto_stop without touching live state (tests/manager)."""
    return set_wifi_auto_stop(enabled, apply_live_now=False)


def status():
    cfg = config()
    freq = _read_cpu_freq()
    max_mhz = int(cfg.cpu_max_mhz.get())
    min_mhz = int(cfg.cpu_min_mhz.get())
    if min_mhz > max_mhz:
        min_mhz = max_mhz
    return {
        "preset": preset_id(),
        "wifi_auto_stop": bool(cfg.wifi_auto_stop.get()),
        "cpu_max_mhz": max_mhz,
        "cpu_min_mhz": min_mhz,
        "cpu_light_sleep": bool(cfg.cpu_light_sleep.get()),
        "idle_tick_ms": idle_tick_ms(),
        "ble_adv_ms": int(cfg.ble_adv_ms.get()),
        "ble_tx_dbm": int(cfg.ble_tx_dbm.get()),
        "ble_conn_ms": int(cfg.ble_conn_ms.get()),
        "ble_lat": int(cfg.ble_lat.get()),
        "ble_sync_ms": int(cfg.ble_sync_ms.get()),
        "ble_quiet_s": int(cfg.ble_quiet_s.get()),
        "ble_sleep": bool(cfg.ble_sleep.get()),
        "cpu_freq_hz": freq,
        "default_cpu_freq_hz": _default_cpu_hz or freq,
        "cpu_limited": bool(_cpu_limited),
        "pm_light_sleep": bool(_pm_enabled),
        "pm_error": _pm_error,
        "ble_sleep_applied": bool(_ble_sleep_applied),
        "watchdog_active": bool(_watchdog_active),
        "watchdog_timeout_ms": WATCHDOG_TIMEOUT_MS if _watchdog_active else 0,
        "wifi_boot_window_ms": WIFI_BOOT_WINDOW_MS,
        "wifi_idle_ms": WIFI_IDLE_MS,
    }


def _usb_connected():
    if _usb_probe_override is not None:
        return bool(_usb_probe_override())
    try:
        import _mcmpy

        fn = getattr(_mcmpy, "usb_console_connected", None)
        if fn is None:
            return False
        return bool(fn())
    except Exception:
        return False


def usb_hold(now_ms=None):
    """True while a USB console host is attached and for 5s after unplug."""
    global _usb_seen, _usb_last_seen
    now = _mono_ms() if now_ms is None else int(now_ms)
    if _usb_connected():
        _usb_seen = True
        _usb_last_seen = now
    if not _usb_seen:
        return False
    return _elapsed(_usb_last_seen, now) < USB_HOLD_MS


def update_idle_guards(now_ms=None):
    """Apply host/upload holds that prevent automatic light sleep."""
    _apply_usb_lock()
