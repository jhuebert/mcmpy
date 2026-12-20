"""Device-global radio service.

The radio is a singleton: nobody creates it, and it carries settings for all
nodes attached to the device::

    from mcmpy import radio
    radio.settings(freq_khz=869525, bw_hz=62500, sf=8, cr=5, tx_power=20)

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
    "tx_power": 20,
}
_profile = None
_board_id = ""
board = ""
_parts = None
_mod = None
_initialized = False


def _valid(freq_khz, bw_hz, sf, cr):
    return (
        100000 <= freq_khz <= 2500000
        and 7000 <= bw_hz <= 500000
        and 5 <= sf <= 12
        and 5 <= cr <= 8
    )


def _auto_profile(boards_dir):
    try:
        names = os.listdir(boards_dir)
    except OSError:
        names = []
    ids = sorted(n[:-5] for n in names if n.endswith(".json"))
    if len(ids) == 1:
        return _boards.find_profile(ids[0], boards_dir)
    if not ids:
        raise ValueError(
            "no board profile found in %s; copy boards/<id>.json from the "
            "mcmpy repo to the device, or pass a profile id/dict" % boards_dir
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


def settings(freq_khz=None, bw_hz=None, sf=None, cr=None, tx_power=None):
    """Get or update device-wide LoRa settings (any subset)."""
    vals = dict(_settings)
    if freq_khz is not None:
        vals["freq_khz"] = int(freq_khz)
    if bw_hz is not None:
        vals["bw_hz"] = int(bw_hz)
    if sf is not None:
        vals["sf"] = int(sf)
    if cr is not None:
        vals["cr"] = int(cr)
    if tx_power is not None:
        vals["tx_power"] = int(tx_power)
    if not _valid(vals["freq_khz"], vals["bw_hz"], vals["sf"], vals["cr"]):
        raise ValueError("radio settings out of range")
    if not (-9 <= vals["tx_power"] <= 29):
        raise ValueError("tx power out of range")
    changed = vals != _settings
    _settings.update(vals)
    if changed:
        _apply_hardware()
        _propagate()
    return status()


def status():
    out = dict(_settings)
    out["board"] = _board_id
    out["initialized"] = _initialized
    return out


def init(profile=None, boards_dir=DEFAULT_BOARDS_DIR, machine=None, radio=None):
    """Explicitly initialize the global radio (advanced).

    With no profile argument the single board profile in ``boards_dir`` is
    auto-detected.  Device start() calls this automatically when hardware is
    available.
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
    _apply_hardware()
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



