"""Physical radio hardware service.

Nodes own their radio settings through ``node.radio``; this module initializes
the single transceiver and reports hardware diagnostics and the automatic
preset schedule. Hardware is initialized lazily when the device loop starts
(or explicitly via ``radio.init(profile=...)`` for advanced setups).
"""

import os

from . import boards as _boards

DEFAULT_BOARDS_DIR = "/boards"

_profile = None
_board_id = ""
board = ""
_parts = None
_mod = None
_initialized = False


def preamble_for_sf(sf):
    """MeshCore-compatible preamble: 32 symbols for SF<=8, 16 for SF>8."""
    return _boards.preamble_for_sf(sf)


def _valid_params(freq_khz, bw_hz, sf, cr, min_freq_khz=100000):
    return (
        min_freq_khz <= freq_khz <= 2500000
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


def preset_key(freq_khz, bw_hz, sf):
    """Return the preset identity used by the automatic radio schedule."""
    return (int(freq_khz), int(bw_hz), int(sf))


def status():
    out = {
        "board": _board_id,
        "initialized": _initialized,
        "noise_floor_dbm": 0,
        "cad_busy_count": 0,
        "schedule": {
            "preset_count": 0,
            "time_sharing": False,
            "current": None,
            "visit_ms": 0,
            "lossy": False,
            "retune_count": 0,
            "retune_failures": 0,
            "overflow": False,
        },
    }
    if _mod is not None and hasattr(_mod, "radio_status"):
        try:
            st = _mod.radio_status()
            if len(st) > 6:
                out["noise_floor_dbm"] = int(st[6])
            if len(st) > 7:
                out["cad_busy_count"] = int(st[7])
        except Exception:
            pass
    if _mod is not None and hasattr(_mod, "radio_schedule"):
        try:
            s = _mod.radio_schedule()
            out["schedule"] = {
                "preset_count": int(s[0]),
                "time_sharing": bool(s[1]),
                "current": {
                    "freq_khz": int(s[2]),
                    "bw_hz": int(s[3]),
                    "sf": int(s[4]),
                    "preamble": int(s[5]),
                    "cr": int(s[6]),
                } if s[0] else None,
                "visit_ms": int(s[7]),
                "lossy": bool(s[8]),
                "retune_count": int(s[9]),
                "retune_failures": int(s[10]),
                "overflow": bool(s[11]),
            }
        except Exception:
            pass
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
