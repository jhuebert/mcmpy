"""Device-global radio service and persisted radio settings.

The radio is a singleton: nobody creates it, and all nodes on the device share
its fixed-schema ``RadioConfig`` stored at ``/config/radio/config.json``::

    from mcmpy import radio
    radio.config().freq_khz.set(869618)

Hardware is initialized lazily when the device loop starts (or explicitly via
``radio.init(profile=...)`` for advanced multi-profile setups). Manager mode
initializes the radio directly so settings can be applied live.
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
_last_apply_error = ""

RX_POWER_SAVING_OPTIONS = ("off", "conservative", "balanced", "max")

_RXPS_LEVELS = {"conservative": 3, "balanced": 6, "max": 8}
_RXPS_CATCH_P16 = (15.0, 14.0, 13.0, 12.0, 11.0, 10.0, 9.0, 8.0)
_RXPS_CATCH_P32 = (24.0, 20.0, 16.0, 14.0, 12.0, 10.0, 9.0, 8.0)
_RXPS_CAPTURE_COST = 6.0
_RXPS_MARGIN_PAD = 0.2
_RXPS_MIN_PERIOD_US = 1000
_RXPS_MAX_PERIOD_US = 30000000


def preamble_for_sf(sf):
    """MeshCore-compatible preamble: 32 symbols for SF<=8, 16 for SF>8."""
    return _boards.preamble_for_sf(sf)


def _ceil_int(value):
    whole = int(value)
    return whole + 1 if value > whole else whole


def _rxps_tick_to_us(tick):
    if tick <= 0:
        tick = 1
    return (tick * 125 + 7) // 8


def _rxps_snap_to_tick(us):
    return _rxps_tick_to_us((us * 8 + 62) // 125)


def _rxps_snap_up_to_tick(us):
    return _rxps_tick_to_us((us * 8 + 124) // 125)


def _rxps_transition_us():
    profile = _profile
    if profile is None:
        try:
            profile = _boards.embedded_profile()
        except Exception:
            profile = None
    radio_cfg = profile.get("radio") if isinstance(profile, dict) else None
    if isinstance(radio_cfg, dict) and radio_cfg.get("tcxo_voltage"):
        return int(radio_cfg.get("tcxo_start_us", 5000)) + 1000
    return 1000


def rx_power_saving_periods(mode, sf, bw_hz, preamble, transition_us=None):
    """Return guarded RXPS (rx_us, sleep_us) for a safe named preset.

    ``off`` returns None. The calculation mirrors the guarded level ladder and
    timer/floor rules from the MeshCore RXPowerSaving layer; only the safe
    guarded presets are exposed here.
    """
    mode = str(mode)
    if mode == "off":
        return None
    if mode not in _RXPS_LEVELS:
        raise ValueError("unknown RX power saving preset: %s" % mode)
    sf = int(sf)
    bw_hz = int(bw_hz)
    preamble = int(preamble)
    if sf < 5 or sf > 12 or bw_hz <= 0:
        raise ValueError("invalid SF/BW for RX power saving")
    if preamble == 0:
        preamble = preamble_for_sf(sf)
    if preamble < 16:
        raise ValueError("RX power saving requires a 16+ symbol preamble")
    profile = 32 if preamble >= 32 else 16
    level = _RXPS_LEVELS[mode]
    catch = (_RXPS_CATCH_P32 if profile == 32 else _RXPS_CATCH_P16)[level - 1]
    if catch < _RXPS_CAPTURE_COST:
        raise ValueError("RX power saving level cannot capture a preamble")
    transition = _rxps_transition_us() if transition_us is None else int(transition_us)
    symbol_us = ((1 << sf) * 1000000.0) / bw_hz
    sleep_symbols = profile - catch - _RXPS_MARGIN_PAD
    sleep_us = int(sleep_symbols * symbol_us)
    min_sleep_us = transition + 250
    if sleep_us < min_sleep_us:
        if min_sleep_us > (profile - _RXPS_CAPTURE_COST) * symbol_us:
            raise ValueError("RX power saving does not fit this SF/BW/preamble")
        sleep_us = min_sleep_us
    sleep_us = transition + _rxps_snap_to_tick(sleep_us - transition)
    sync_symbols = 6.25 if sf <= 6 else 4.25
    need_us = (profile + sync_symbols + 8.0 + 1.0) * symbol_us
    sleep_ticks = ((sleep_us - transition) * 8) // 125
    programmed_sleep_us = sleep_ticks * 15.625
    min_rx_us = (need_us - programmed_sleep_us) / 2.0
    rx_us = _ceil_int(min_rx_us if min_rx_us > 0.0 else symbol_us)
    rx_us = _rxps_snap_up_to_tick(rx_us)
    if rx_us < _RXPS_MIN_PERIOD_US or rx_us > _RXPS_MAX_PERIOD_US:
        raise ValueError("RX power saving does not fit this SF/BW/preamble")
    if sleep_us < _RXPS_MIN_PERIOD_US or sleep_us > _RXPS_MAX_PERIOD_US:
        raise ValueError("RX power saving does not fit this SF/BW/preamble")
    return int(rx_us), int(sleep_us)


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
    bw_hz = int(cfg.bw_hz.get())
    preamble_setting = int(cfg.preamble.get())
    preamble = preamble_setting or preamble_for_sf(sf)
    duty = float(cfg.tx_duty_cycle.get())
    airtime_factor = (100.0 / duty) - 1.0 if duty > 0 else 0.0
    mode = str(cfg.rx_power_saving.get())
    rx_us = 0
    sleep_us = 0
    rxps_error = ""
    if mode != "off":
        try:
            periods = rx_power_saving_periods(mode, sf, bw_hz, preamble)
        except ValueError as exc:
            rxps_error = str(exc)
        else:
            if periods is not None:
                rx_us, sleep_us = periods
    return {
        "freq_khz": int(cfg.freq_khz.get()),
        "bw_hz": bw_hz,
        "sf": sf,
        "cr": int(cfg.cr.get()),
        "tx_power": int(cfg.tx_power.get()),
        "preamble": preamble,
        "preamble_auto": preamble_setting == 0,
        "tx_duty_cycle": duty,
        "airtime_factor": airtime_factor,
        "cad_enabled": bool(cfg.cad_enabled.get()),
        "int_thresh": int(cfg.int_thresh.get()),
        "agc_reset_interval": int(cfg.agc_reset_interval.get()),
        "rx_power_saving": mode,
        "rx_power_saving_rx_us": rx_us,
        "rx_power_saving_sleep_us": sleep_us,
        "rx_power_saving_error": rxps_error,
        "rx_boosted_gain": bool(cfg.rx_boosted_gain.get()),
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
    """Apply effective radio settings to initialized hardware.

    Returns (applied, error). Saving config is independent from hardware
    availability so manager mode can warn and apps retry at next boot.
    """
    global _last_apply_error
    mod = _mod
    if not _initialized or mod is None:
        _last_apply_error = "radio not initialized"
        return False, _last_apply_error
    try:
        if not mod.radio_status()[0]:
            _last_apply_error = "radio not ready"
            return False, _last_apply_error
        st = _effective()
        if st["rx_power_saving_error"]:
            _last_apply_error = st["rx_power_saving_error"]
            return False, _last_apply_error
        rc = mod.radio_set_frequency(st["freq_khz"] * 1000)
        if rc != 0:
            _last_apply_error = "radio set frequency failed (%s)" % rc
            return False, _last_apply_error
        rc = mod.radio_set_modem(st["bw_hz"], st["sf"], st["cr"])
        if rc != 0:
            _last_apply_error = "radio set modem failed (%s)" % rc
            return False, _last_apply_error
        if hasattr(mod, "radio_set_preamble"):
            rc = mod.radio_set_preamble(st["preamble"])
            if rc != 0:
                _last_apply_error = "radio set preamble failed (%s)" % rc
                return False, _last_apply_error
        rc = mod.radio_set_tx_power(st["tx_power"])
        if rc != 0:
            _last_apply_error = "radio set tx power failed (%s)" % rc
            return False, _last_apply_error
        if hasattr(mod, "radio_set_rx_duty_cycle"):
            rc = mod.radio_set_rx_duty_cycle(
                st["rx_power_saving_rx_us"], st["rx_power_saving_sleep_us"]
            )
            if rc != 0:
                _last_apply_error = "radio set RX power saving failed (%s)" % rc
                return False, _last_apply_error
        if hasattr(mod, "radio_set_int_thresh"):
            rc = mod.radio_set_int_thresh(st["int_thresh"])
            if rc != 0:
                _last_apply_error = "radio set interference threshold failed (%s)" % rc
                return False, _last_apply_error
        if hasattr(mod, "radio_set_agc_reset_interval"):
            rc = mod.radio_set_agc_reset_interval(st["agc_reset_interval"])
            if rc != 0:
                _last_apply_error = "radio set AGC reset interval failed (%s)" % rc
                return False, _last_apply_error
        if hasattr(mod, "radio_set_rx_boost"):
            rc = mod.radio_set_rx_boost(1 if st["rx_boosted_gain"] else 0)
            if rc != 0:
                _last_apply_error = "radio set RX gain failed (%s)" % rc
                return False, _last_apply_error
        _last_apply_error = ""
        return True, ""
    except Exception as exc:
        _last_apply_error = str(exc) or type(exc).__name__
        return False, _last_apply_error


def update_config(values, save=True, strict_save=False):
    """Validate and apply a partial RadioConfig update as one batch."""
    if not isinstance(values, dict):
        raise ValueError("radio config update must be a mapping")
    cfg = _ensure_config()
    updates = {}
    for key, value in values.items():
        if key not in cfg._fields:
            raise KeyError(key)
        updates[key] = cfg._fields[key].definition.validate(value)
    merged = dict(cfg._values)
    merged.update(updates)
    sf = int(merged["sf"])
    bw_hz = int(merged["bw_hz"])
    preamble_setting = int(merged["preamble"])
    preamble = preamble_setting or preamble_for_sf(sf)
    mode = str(merged["rx_power_saving"])
    if mode != "off":
        rx_power_saving_periods(mode, sf, bw_hz, preamble)
    old_values = {key: cfg._values[key] for key in updates}
    was_dirty = cfg.is_dirty()
    for key, value in updates.items():
        cfg._set_internal(key, value)
    if save:
        try:
            cfg.save()
        except OSError:
            if strict_save:
                for key, value in old_values.items():
                    cfg._set_internal(key, value)
                if not was_dirty:
                    cfg.clear_dirty()
                raise
    applied, error = _apply_hardware()
    _propagate()
    return {"ok": True, "applied": applied, "error": error, "radio": _effective()}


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
    out["apply_error"] = _last_apply_error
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
    global _initialized, _mod, _parts, _last_apply_error
    if _mod is not None and _initialized:
        try:
            _mod.radio_deinit()
        except Exception:
            pass
    _initialized = False
    _mod = None
    _parts = None
    _last_apply_error = "radio not initialized"


def set_rx_duty_cycle(rx_ms, sleep_ms):
    """Raw low-power RX duty-cycle override (0, 0 = continuous RX)."""
    if rx_ms < 0 or sleep_ms < 0 or (rx_ms == 0) != (sleep_ms == 0):
        return False
    if _initialized and _mod is not None:
        try:
            return _mod.radio_set_rx_duty_cycle(int(rx_ms * 1000), int(sleep_ms * 1000)) == 0
        except Exception:
            return False
    return False


def sleep(warm=True):
    """Put the initialized radio into sleep (manager has no listening nodes)."""
    if _initialized and _mod is not None:
        fn = getattr(_mod, "radio_sleep", None)
        if fn is not None:
            try:
                return int(fn(1 if warm else 0)) == 0
            except Exception:
                return False
    return False


def poll(now_ms):
    """Poll the shared radio loop once for this device tick."""
    mod = _mod
    if mod is None:
        try:
            import _mcmpy as mod
        except ImportError:
            return
    fn = getattr(mod, "radio_poll", None)
    if fn is None:
        return
    try:
        fn(int(now_ms))
    except Exception:
        pass
