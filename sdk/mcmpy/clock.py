"""Device-wide UTC clock service (shared by all nodes)."""

import time

_offset_s = 0
_now_ms_override = None
_boot_now_ms = None


def _mono_ms_raw():
    if hasattr(time, "ticks_ms"):
        return int(time.ticks_ms())
    if hasattr(time, "monotonic"):
        return int(time.monotonic() * 1000)
    return 0


_boot_mono_ms = _mono_ms_raw()


def now_ms():
    """Monotonic-ish device time in milliseconds (driven by device loop)."""
    global _now_ms_override
    if _now_ms_override is not None:
        return _now_ms_override
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _set_now_ms(value):
    global _now_ms_override, _boot_now_ms
    if value is not None and _now_ms_override is None:
        _boot_now_ms = int(value)
    _now_ms_override = value


def _epoch_base():
    # Some embedded ports use a 2000-01-01 epoch for time.time()/gmtime()
    # while MeshCore timestamps are Unix epoch seconds.
    try:
        return 946684800 if time.gmtime(0)[0] == 2000 else 0
    except Exception:
        return 0


def _base_time():
    try:
        return int(time.time()) + _epoch_base()
    except Exception:
        return 0


def now_seconds():
    return _base_time() + int(_offset_s)


def set_unix(epoch):
    """Step the shared device clock to a Unix-epoch timestamp."""
    global _offset_s
    _offset_s = int(epoch) - _base_time()
    return now_seconds()


def adjust(seconds):
    global _offset_s
    _offset_s += int(seconds)


def _diff_ms(start, end):
    if hasattr(time, "ticks_diff"):
        try:
            return int(time.ticks_diff(int(end), int(start)))
        except Exception:
            pass
    return int(end) - int(start)


def uptime_seconds():
    """Seconds since boot from the monotonic clock (never wall-clock steps).

    NTP sync and manual ``set_unix`` steps must not change uptime. When the
    device loop drives a simulated ``now_ms`` override, uptime is measured
    from the first override value instead of the raw ticks clock. Both paths
    use ticks_diff where available so the port's ticks wrap does not reset it.
    """
    if _now_ms_override is not None:
        base = _boot_now_ms if _boot_now_ms is not None else int(_now_ms_override)
        return max(0, _diff_ms(base, _now_ms_override) // 1000)
    now = _mono_ms_raw()
    return max(0, _diff_ms(_boot_mono_ms, now) // 1000)


def _gmtime(epoch):
    try:
        # Convert Unix epoch seconds to the port's gmtime() epoch when it
        # differs (embedded MicroPython ports commonly use 2000-01-01).
        return time.gmtime(int(epoch) - _epoch_base())
    except Exception:
        return (1970, 1, 1, 0, 0, 0, 3, 1)


def iso(epoch=None):
    tm = _gmtime(now_seconds() if epoch is None else epoch)
    return "%04d-%02d-%02dT%02d:%02d:%02d+00:00" % (
        tm[0], tm[1], tm[2], tm[3], tm[4], tm[5]
    )


def hms(epoch=None):
    tm = _gmtime(now_seconds() if epoch is None else epoch)
    return "%02d:%02d:%02d" % (tm[3], tm[4], tm[5])


def dmy(epoch=None):
    tm = _gmtime(now_seconds() if epoch is None else epoch)
    return "%02d/%02d/%04d" % (tm[2], tm[1], tm[0])
