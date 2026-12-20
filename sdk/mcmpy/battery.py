"""Device-wide battery voltage service."""

_mv = None
_adc = None


def voltage_mv():
    """Return battery voltage in millivolts, or None if unavailable.

    A board/application integration can supply the reading through
    ``set_voltage_provider(fn)``; on bare CPython this returns None unless a
    simulated value is set with ``set_voltage_mv()``.
    """
    if callable(_mv):
        try:
            return _mv()
        except Exception:
            return None
    if _mv is not None:
        return int(_mv)
    if _adc is not None:
        try:
            return int(_adc())
        except Exception:
            return None
    return None


def set_voltage_mv(value):
    """Set a fixed simulated reading (or None to disable)."""
    global _mv
    _mv = value


def set_voltage_provider(fn):
    global _mv
    _mv = fn
