"""Device-global radio service.

The radio is a singleton: nobody creates it, and all nodes on the device share
its fixed-schema ``RadioConfig`` stored at ``/config/radio/config.json``::

    from mcmpy import radio
    radio.config().freq_khz.set(869618)

Hardware is initialized lazily when the device loop starts (or explicitly via
``radio.init(profile=...)`` for advanced multi-profile setups).
"""

import os

from . import _config as _config_mod
from . import boards as _boards
from ._config import RadioConfig

DEFAULT_BOARDS_DIR = "/boards"

_radio_config = None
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


def _effective():
    cfg = _ensure_config()
    sf = int(cfg.sf.get())
    preamble_setting = int(cfg.preamble.get())
    return {
        "freq_khz": int(cfg.freq_khz.get()),
        "bw_hz": int(cfg.bw_hz.get()),
        "sf": sf,
        "cr": int(cfg.cr.get()),
        "tx_power": int(cfg.tx_power.get()),
        "preamble": preamble_setting or preamble_for_sf(sf),
        "preamble_auto": preamble_setting == 0,
    }


def _on_config_changed(cfg, name, value):
    _apply_hardware()
    _propagate()


def _ensure_config():
    global _radio_config
    path = _config_mod._default_path("radio", True)
    if _radio_config is None or _radio_config.path != path:
        cfg = RadioConfig("radio")
        cfg.add_listener(_on_config_changed)
        _radio_config = cfg
    return _radio_config


def config():
    """Return the device-global fixed-schema RadioConfig."""
    return _ensure_config()


def _apply_hardware():
    mod = _mod
    if not _initialized or mod is None:
        return
    try:
        if not mod.radio_status()[0]:
            return
        st = _effective()
        mod.radio_set_frequency(st["freq_khz"] * 1000)
        mod.radio_set_modem(st["bw_hz"], st["sf"], st["cr"])
        if hasattr(mod, "radio_set_preamble"):
            mod.radio_set_preamble(st["preamble"])
        mod.radio_set_tx_power(st["tx_power"])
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


def status():
    out = _effective()
    out["board"] = _board_id
    out["initialized"] = _initialized
    noise_floor = 0
    cad_busy = 0
    rx_frames = 0
    tx_dropped = 0
    tx_queue_len = 0
    tx_queue_capacity = 0
    tx_queue_limit = 0
    kernel_count = 0
    kernel_capacity = 0
    tx_in_flight = False
    last_rx_snr_db = 0
    last_rx_rssi_dbm = 0
    if _mod is not None and hasattr(_mod, "radio_status"):
        try:
            st = _mod.radio_status()
            if len(st) > 6:
                noise_floor = int(st[6])
            if len(st) > 7:
                cad_busy = int(st[7])
            if len(st) > 3:
                rx_frames = int(st[3])
            if len(st) > 4:
                tx_dropped = int(st[4])
            if len(st) > 8:
                tx_queue_len = int(st[8])
            if len(st) > 9:
                tx_queue_capacity = int(st[9])
            if len(st) > 10:
                tx_queue_limit = int(st[10])
            if len(st) > 11:
                kernel_count = int(st[11])
            if len(st) > 12:
                kernel_capacity = int(st[12])
            if len(st) > 13:
                tx_in_flight = bool(st[13])
            if len(st) > 14:
                last_rx_snr_db = int(st[14]) / 4.0
            if len(st) > 15:
                last_rx_rssi_dbm = int(st[15])
        except Exception:
            pass
    out["noise_floor_dbm"] = noise_floor
    out["cad_busy_count"] = cad_busy
    out["rx_frames"] = rx_frames
    out["tx_dropped"] = tx_dropped
    out["tx_queue_len"] = tx_queue_len
    out["tx_queue_capacity"] = tx_queue_capacity
    out["tx_queue_limit"] = tx_queue_limit
    out["kernel_count"] = kernel_count
    out["kernel_capacity"] = kernel_capacity
    out["tx_in_flight"] = tx_in_flight
    out["last_rx_snr_db"] = last_rx_snr_db if rx_frames > 0 else None
    out["last_rx_rssi_dbm"] = last_rx_rssi_dbm if rx_frames > 0 else None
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
        __import__("machine")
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
