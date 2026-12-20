"""Device-wide battery voltage service."""

_mv = None
_adc = None
_adc_pin = None


def configure(pin=None, multiplier=2.0, offset_mv=0.0, vref_mv=3300.0, machine=None):
    """Configure a board ADC voltage provider.

    ``pin=None`` disables the ADC provider.  The reading is
    ``raw / 65535 * vref_mv * multiplier + offset_mv``.
    """
    global _adc, _adc_pin
    if pin is None:
        _adc = None
        _adc_pin = None
        return None
    if machine is None:
        import machine
    adc_pin = machine.Pin(pin)
    adc = machine.ADC(adc_pin)
    try:
        adc.atten(machine.ADC.ATTN_11DB)
    except Exception:
        pass
    multiplier = float(multiplier)
    offset_mv = float(offset_mv)
    vref_mv = float(vref_mv)

    def _read():
        raw = adc.read_u16()
        return int(raw * vref_mv * multiplier / 65535.0 + offset_mv)

    _adc = _read
    _adc_pin = pin
    return _adc


def _configure_profile(profile, machine=None):
    """Configure battery ADC from a board profile's optional battery section."""
    if not isinstance(profile, dict):
        return None
    cfg = profile.get("battery")
    if not isinstance(cfg, dict) or cfg.get("adc_pin") is None:
        return None
    return configure(
        cfg.get("adc_pin"),
        multiplier=cfg.get("multiplier", 2.0),
        offset_mv=cfg.get("offset_mv", 0.0),
        vref_mv=cfg.get("vref_mv", 3300.0),
        machine=machine,
    )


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
