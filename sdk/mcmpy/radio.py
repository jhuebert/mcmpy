"""Device-global radio service.

The radio is a singleton: nobody creates it, and it carries settings for all
nodes attached to the device::

    from mcmpy import radio
    radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

Hardware is initialized lazily when the device loop starts (or explicitly via
``radio.init(profile=...)`` for advanced multi-profile setups).
"""

import os

from . import boards as _boards

DEFAULT_BOARDS_DIR = "/boards"

_settings = {
    "freq_khz": 869525,
    "bw_hz": 62500,
    "sf": 8,
    "cr": 5,
    "preamble": _boards.preamble_for_sf(8),
    "tx_power": 20,
}
_user_set = set()
_preamble_auto = True


def preamble_for_sf(sf):
    """MeshCore-compatible preamble: 32 symbols for SF<=8, 16 for SF>8."""
    return _boards.preamble_for_sf(sf)
_profile = None
_board_id = ""
board = ""
_parts = None
_mod = None
_initialized = False


def _valid_params(freq_khz, bw_hz, sf, cr, min_freq_khz=100000):
    return (
        min_freq_khz <= freq_khz <= 2500000
        and 7000 <= bw_hz <= 500000
        and 5 <= sf <= 12
        and 5 <= cr <= 8
    )


def _valid(freq_khz, bw_hz, sf, cr, preamble=32):
    return _valid_params(freq_khz, bw_hz, sf, cr) and 1 <= preamble <= 65535


def _auto_profile(boards_dir):
    try:
        names = os.listdir(boards_dir)
    except OSError:
        names = []
    ids = sorted(n[:-5] for n in names if n.endswith(".json"))
    if len(ids) == 1:
        return _boards.find_profile(ids[0], boards_dir)
    if not ids:
        profile = _boards.embedded_profile()
        if profile is not None:
            return profile
        raise ValueError(
            "no board profile found in %s and this image has no embedded "
            "board profile; use a prebuilt mcmpy image or copy boards/<id>.json "
            "to the device, or pass a profile id/dict" % boards_dir
        )
    raise ValueError(
        "multiple board profiles in %s (%s); pass one explicitly, "
        "e.g. radio.init(%r)" % (boards_dir, ", ".join(ids), ids[0])
    )


def _apply_hardware():
    mod = _mod
    if not _initialized or mod is None:
        return
    try:
        if not mod.radio_status()[0]:
            return
        mod.radio_set_frequency(_settings["freq_khz"] * 1000)
        mod.radio_set_modem(_settings["bw_hz"], _settings["sf"], _settings["cr"])
        if hasattr(mod, "radio_set_preamble"):
            mod.radio_set_preamble(_settings["preamble"])
        mod.radio_set_tx_power(_settings["tx_power"])
    except Exception:
        pass


def _propagate():
    try:
        from . import _device

        dev = _device.get_device()
        if dev is not None:
            dev._apply_radio_settings()
    except Exception:
        pass


def settings(freq_khz=None, bw_hz=None, sf=None, cr=None, tx_power=None, preamble=None):
    """Get or update device-wide LoRa settings (any subset).

    Default coding rate is 5 (4/5) and default bandwidth is 62.5 kHz.
    ``preamble`` defaults to automatic MeshCore-compatible behavior: 32
    symbols for SF<=8 and 16 symbols for SF>8, tracked when ``sf`` changes.
    Pass an integer to pin an explicit preamble length, or ``"auto"`` to return
    to the SF-based default. Changing preamble is a network-wide compatibility
    decision: every node on the mesh must use the same value.
    """
    global _preamble_auto
    vals = dict(_settings)
    new_auto = _preamble_auto
    supplied = []
    for key, value in (
        ("freq_khz", freq_khz),
        ("bw_hz", bw_hz),
        ("sf", sf),
        ("cr", cr),
        ("tx_power", tx_power),
    ):
        if value is not None:
            vals[key] = int(value)
            supplied.append(key)
    if preamble is not None:
        supplied.append("preamble")
        if isinstance(preamble, str) and preamble == "auto":
            new_auto = True
        elif isinstance(preamble, bool):
            raise TypeError("preamble must be an integer or 'auto'")
        else:
            vals["preamble"] = int(preamble)
            new_auto = False
    if new_auto:
        vals["preamble"] = preamble_for_sf(vals["sf"])
    if not _valid(vals["freq_khz"], vals["bw_hz"], vals["sf"], vals["cr"], vals["preamble"]):
        raise ValueError("radio settings out of range")
    if not (-9 <= vals["tx_power"] <= 29):
        raise ValueError("tx power out of range")
    changed = vals != _settings or new_auto != _preamble_auto
    _settings.update(vals)
    _preamble_auto = new_auto
    for key in supplied:
        _user_set.add(key)
    if changed:
        _apply_hardware()
        _propagate()
    return status()


def status():
    out = dict(_settings)
    out["preamble_auto"] = _preamble_auto
    out["board"] = _board_id
    out["initialized"] = _initialized
    return out


def init(profile=None, boards_dir=DEFAULT_BOARDS_DIR, machine=None, radio=None):
    """Explicitly initialize the global radio (advanced).

    With no profile argument the single board profile in ``boards_dir`` is
    auto-detected, falling back to the profile embedded in the firmware image.
    Device start() calls this automatically when hardware is available.
    """
    global _profile, _board_id, board, _parts, _mod, _initialized
    if profile is None:
        profile = _auto_profile(boards_dir)
    elif isinstance(profile, str):
        profile = _boards.find_profile(profile, boards_dir)
    else:
        _boards.validate_profile(profile)
    radio_mod = radio
    if radio_mod is None:
        try:
            import _mcmpy as radio_mod
        except ImportError:
            radio_mod = None
    if radio_mod is None:
        raise RuntimeError("no radio module available")
    parts = _boards.init_radio(profile, machine=machine, radio=radio_mod)
    _profile = profile
    _board_id = profile.get("id", "")
    board = _board_id
    _parts = parts
    _mod = radio_mod
    _initialized = True
    defaults = {
        "freq_khz": int(parts["config"]["freq_hz"] // 1000),
        "bw_hz": parts["config"]["bw_hz"],
        "sf": parts["config"]["sf"],
        "cr": parts["config"]["cr"],
        "tx_power": parts["config"]["tx_power"],
    }
    for key, value in defaults.items():
        if key not in _user_set:
            _settings[key] = value
    global _preamble_auto
    if "preamble" not in _user_set:
        profile_defaults = profile.get("defaults", {})
        if "preamble" in profile_defaults:
            _settings["preamble"] = int(parts["config"]["preamble"])
            _preamble_auto = False
        else:
            _preamble_auto = True
            _settings["preamble"] = preamble_for_sf(_settings["sf"])
    _apply_hardware()
    # Board-profile battery ADC configuration (if any).
    try:
        from . import battery

        battery._configure_profile(profile, machine=machine)
    except Exception:
        pass
    return status()


def _ensure_init(boards_dir=DEFAULT_BOARDS_DIR, machine=None, radio_mod=None):
    global _board_id, _mod, _initialized
    if _initialized:
        return True
    try:
        import machine as _machine  # noqa: F401
    except ImportError:
        return False
    try:
        init(boards_dir=boards_dir, machine=machine, radio=radio_mod)
        return True
    except Exception:
        return False


def deinit():
    global _initialized, _mod, _parts
    if _mod is not None and _initialized:
        try:
            _mod.radio_deinit()
        except Exception:
            pass
    _initialized = False
    _mod = None
    _parts = None


def set_rx_duty_cycle(rx_ms, sleep_ms):
    if rx_ms < 0 or sleep_ms < 0 or (rx_ms == 0) != (sleep_ms == 0):
        return False
    if _initialized and _mod is not None:
        try:
            return _mod.radio_set_rx_duty_cycle(int(rx_ms), int(sleep_ms)) == 0
        except Exception:
            return False
    return False



