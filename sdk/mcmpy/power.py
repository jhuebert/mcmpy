"""Device-global power saving policy and idle light sleep helpers.

``PowerConfig`` at ``/config/power/config.json`` owns the single persisted
``powersaving`` switch. When enabled in an app boot it caps the ESP32-S3 CPU
at 80 MHz, lets WiFi start on demand, and enters light sleep when the device is
idle with the radio IRQ line as a wake source. Manager mode ignores the sleep,
WiFi idle and CPU cap while it runs.
"""

from . import _config as _config_mod
from ._config import PowerConfig
from .util import _elapsed, _mono_ms

POWERSAVING_FIRST_SLEEP_MS = 120000
WIFI_BOOT_WINDOW_MS = 120000
WIFI_IDLE_MS = 120000
SAVING_CPU_FREQ_HZ = 80000000
SLEEP_CHUNK_MS = 1000
USB_HOLD_MS = 5000

_power_config = None
_booted = False
_app_mode = True
_boot_ms = 0
_default_cpu_hz = None
_cpu_limited = False
_sleep_count = 0
_last_sleep_ms = 0
_usb_seen = False
_usb_last_seen = 0
_machine_override = None
_usb_probe_override = None


def config():
    """Return the device-global fixed-schema PowerConfig."""
    global _power_config
    path = _config_mod._default_path("power", True)
    if _power_config is None or _power_config.path != path:
        _power_config = PowerConfig("power")
    return _power_config


def powersaving():
    """Return True when the persisted power saving mode is enabled."""
    return bool(config().powersaving.get())


def _reset_runtime():
    global _booted, _app_mode, _boot_ms, _default_cpu_hz, _cpu_limited
    global _sleep_count, _last_sleep_ms, _usb_seen, _usb_last_seen
    global _machine_override, _usb_probe_override
    _booted = False
    _app_mode = True
    _boot_ms = 0
    _default_cpu_hz = None
    _cpu_limited = False
    _sleep_count = 0
    _last_sleep_ms = 0
    _usb_seen = False
    _usb_last_seen = 0
    _machine_override = None
    _usb_probe_override = None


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


def _apply_cpu():
    global _cpu_limited
    machine = _machine_module()
    freq = getattr(machine, "freq", None) if machine is not None else None
    if freq is None:
        return False
    _capture_default_cpu()
    current = _read_cpu_freq()
    if not _default_cpu_hz:
        return False
    target = (
        SAVING_CPU_FREQ_HZ
        if (_app_mode and powersaving())
        else _default_cpu_hz
    )
    if current == target:
        _cpu_limited = target != _default_cpu_hz
        return True
    try:
        freq(target)
    except Exception:
        return False
    _cpu_limited = target != _default_cpu_hz
    return True


def boot(manager=False):
    """Prepare power policy once for this boot.

    App boots apply the 80 MHz cap when powersaving is on. Manager mode keeps
    the board default clock so uploads and the UI stay responsive.
    """
    global _booted, _app_mode, _boot_ms
    if _booted:
        return
    _booted = True
    _app_mode = not manager
    _boot_ms = _mono_ms()
    _capture_default_cpu()
    _apply_cpu()
    try:
        from . import net

        net._power_boot(manager)
    except Exception:
        pass


def set_enabled(enabled, apply_live=True):
    """Persist powersaving and optionally apply it to the running app."""
    global _booted
    enabled = bool(enabled)
    if enabled:
        try:
            from . import _apps

            conflicts = _apps.network_required_apps()
        except Exception:
            conflicts = []
        if conflicts:
            raise ValueError(
                "app %s requires network; disable it first" % conflicts[0]
            )
    cfg = config()
    cfg.powersaving.set(enabled)
    try:
        cfg.save()
    except OSError:
        pass
    if apply_live:
        if not _booted:
            _booted = True
            _app_mode = True
            _capture_default_cpu()
        _apply_cpu()
        try:
            from . import net

            net._power_mode_changed()
        except Exception:
            pass
    return status()


def save_enabled(enabled):
    """Save powersaving from manager mode without changing manager clocks."""
    return set_enabled(enabled, apply_live=False)


def status():
    freq = _read_cpu_freq()
    return {
        "powersaving": powersaving(),
        "cpu_freq_hz": freq,
        "default_cpu_freq_hz": _default_cpu_hz or freq,
        "cpu_limited": bool(_cpu_limited),
        "first_sleep_ms": POWERSAVING_FIRST_SLEEP_MS,
        "wifi_boot_window_ms": WIFI_BOOT_WINDOW_MS,
        "wifi_idle_ms": WIFI_IDLE_MS,
        "sleep_count": _sleep_count,
        "last_sleep_ms": _last_sleep_ms,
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


def _ble_active(device):
    for node in getattr(device, "nodes", None) or ():
        if getattr(node, "ble", False):
            return True
    return False


def _radio_pending():
    try:
        import _mcmpy

        st = _mcmpy.radio_status()
        if len(st) < 14:
            return False
        return bool(int(st[2]) or int(st[8]) or int(st[13]))
    except Exception:
        return False


def _dio1_pin():
    try:
        from . import radio

        parts = getattr(radio, "_parts", None) or {}
        return parts.get("dio1")
    except Exception:
        return None


def _sleep_api():
    try:
        import esp32
        import machine
    except Exception:
        return None, None
    if not hasattr(machine, "lightsleep") or not hasattr(esp32, "wake_on_gpio"):
        return None, None
    return machine, esp32


def _wifi_active():
    try:
        from . import net

        st = net.wifi_status()
    except Exception:
        return False
    return st.get("mode") not in (None, "off", "unavailable")


def idle_sleep(device=None):
    """Enter one bounded light sleep if the device is idle.

    Returns the milliseconds spent asleep, or 0 when not eligible. Wakes on
    the SX1262 DIO1 line or the timer, whichever comes first.
    """
    global _sleep_count, _last_sleep_ms
    if not powersaving() or not _app_mode or not _booted:
        return 0
    now = _mono_ms()
    if _elapsed(_boot_ms, now) < POWERSAVING_FIRST_SLEEP_MS:
        return 0
    if _wifi_active():
        return 0
    if usb_hold(now):
        return 0
    if device is None:
        try:
            from . import _device

            device = _device.get_device()
        except Exception:
            device = None
    if device is not None and _ble_active(device):
        return 0
    if _radio_pending():
        return 0
    dio1 = _dio1_pin()
    if dio1 is None:
        return 0
    try:
        if dio1.value():
            return 0
    except Exception:
        return 0
    machine, esp32 = _sleep_api()
    if machine is None:
        return 0
    wait_ms = SLEEP_CHUNK_MS
    if device is not None:
        due = getattr(device, "_next_due_ms", None)
        if due is not None:
            try:
                due_ms = due(now)
            except Exception:
                due_ms = 0
            if due_ms is not None:
                if due_ms <= 0:
                    return 0
                wait_ms = min(wait_ms, int(due_ms))
    if wait_ms < 2:
        return 0
    try:
        esp32.wake_on_gpio([dio1], getattr(esp32, "WAKEUP_ANY_HIGH", True))
        start = _mono_ms()
        machine.lightsleep(int(wait_ms))
    except Exception:
        return 0
    slept = _elapsed(start, _mono_ms())
    _sleep_count += 1
    _last_sleep_ms = slept
    return slept if slept > 0 else 1

