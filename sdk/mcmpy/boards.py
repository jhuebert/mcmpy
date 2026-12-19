"""Board profile validation and SX1262 radio bring-up helper.

Profiles live in boards/*.json. The loader is MicroPython-compatible (no
os.path dependency); init_radio() builds machine.SPI/Pin objects and calls
_mcmpy.radio_init() with the profile's wiring and radio defaults.
"""

import os

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("profile must be a JSON object")
    for key in ("id", "mcu", "radio", "defaults"):
        if key not in profile:
            raise ValueError("profile missing %r" % (key,))
    if not isinstance(profile["id"], str) or not profile["id"]:
        raise ValueError("id must be a non-empty string")
    if not isinstance(profile["mcu"], str) or not profile["mcu"]:
        raise ValueError("mcu must be a non-empty string")
    image = profile.get("image", "kernel")
    if image not in ("kernel", "connected"):
        raise ValueError("image must be 'kernel' or 'connected'")
    radio = profile["radio"]
    if not isinstance(radio, dict):
        raise ValueError("radio must be an object")
    if not isinstance(radio.get("chip"), str) or not radio["chip"]:
        raise ValueError("radio.chip required")
    spi = radio.get("spi")
    if not isinstance(spi, dict):
        raise ValueError("radio.spi must be an object")
    for pin_name in ("sck", "mosi", "miso", "cs"):
        if not _is_int(spi.get(pin_name)):
            raise ValueError("radio.spi.%s must be an integer" % pin_name)
    pins = radio.get("pins", {})
    if not isinstance(pins, dict):
        raise ValueError("radio.pins must be an object")
    for pin_name in ("reset", "busy", "dio1", "rxen", "txen"):
        if pin_name in pins and pins[pin_name] is not None and not _is_int(pins[pin_name]):
            raise ValueError("radio.pins.%s must be an integer or null" % pin_name)
    if "tx_power_dbm" in radio and not _is_int(radio["tx_power_dbm"]):
        raise ValueError("radio.tx_power_dbm must be an integer")
    if "tcxo_voltage" in radio:
        v = radio["tcxo_voltage"]
        if v is not None and (not _is_num(v) or v < 1.6 or v > 3.3):
            raise ValueError("radio.tcxo_voltage must be null or 1.6..3.3")
    defaults = profile["defaults"]
    if not isinstance(defaults, dict):
        raise ValueError("defaults must be an object")
    for key in ("freq_mhz", "bw_khz", "sf", "cr"):
        if key not in defaults:
            raise ValueError("defaults.%s required" % key)
    if not _is_num(defaults["freq_mhz"]) or defaults["freq_mhz"] <= 0:
        raise ValueError("defaults.freq_mhz must be > 0")
    if defaults["bw_khz"] not in (7.8, 10.4, 15.6, 20.8, 31.25, 41.7, 62.5, 125, 250, 500):
        raise ValueError("defaults.bw_khz unsupported")
    if not _is_int(defaults["sf"]) or not (5 <= defaults["sf"] <= 12):
        raise ValueError("defaults.sf must be 5..12")
    if not _is_int(defaults["cr"]) or not (5 <= defaults["cr"] <= 8):
        raise ValueError("defaults.cr must be 5..8")
    return profile


def load_profile(path):
    with open(path, "r") as f:
        profile = json.loads(f.read())
    return validate_profile(profile)


def find_profile(profile_id, boards_dir="boards"):
    path = _join(boards_dir, profile_id + ".json")
    if not _exists(path):
        raise ValueError("board profile %r not found in %s" % (profile_id, boards_dir))
    return load_profile(path)


def radio_config(profile):
    """Build _mcmpy.radio_init keyword arguments from a validated profile."""
    radio = profile["radio"]
    defaults = profile["defaults"]
    tcxo_v = radio.get("tcxo_voltage")
    tcxo_mv = int(tcxo_v * 1000 + 0.5) if tcxo_v else 0
    return {
        "freq_hz": int(defaults["freq_mhz"] * 1000000 + 0.5),
        "bw_hz": int(defaults["bw_khz"] * 1000 + 0.5),
        "sf": defaults["sf"],
        "cr": defaults["cr"],
        "tx_power": radio.get("tx_power_dbm", 22),
        "tcxo_mv": tcxo_mv,
        "tcxo_start_us": radio.get("tcxo_start_us", 5000),
        "sync_word": radio.get("sync_word", 0x1424),
        "crc_on": 1,
        "invert_iq": 0,
        "rx_boost": 1 if radio.get("rx_boosted_gain", True) else 0,
        "dio2_rf_switch": 1 if radio.get("rf_switch", "dio2") == "dio2" else 0,
    }


def init_radio(profile, machine=None, radio=None):
    """Create machine.SPI/Pin objects and initialize _mcmpy's SX1262 driver.

    Returns a dict of the created objects (keep it alive while running) plus
    the radio config. Pass fake machine/radio modules in tests.
    """
    validate_profile(profile)
    if machine is None:
        import machine
    if radio is None:
        import _mcmpy as radio
    r = profile["radio"]
    spi_cfg = r["spi"]
    pins = r.get("pins", {})
    Pin = machine.Pin
    spi = machine.SPI(
        spi_cfg.get("bus", 1),
        baudrate=spi_cfg.get("baudrate", 2000000),
        polarity=0,
        phase=0,
        sck=Pin(spi_cfg["sck"]),
        mosi=Pin(spi_cfg["mosi"]),
        miso=Pin(spi_cfg["miso"]),
    )
    cs = Pin(spi_cfg["cs"], Pin.OUT, value=1)
    busy = Pin(pins["busy"], Pin.IN) if pins.get("busy") is not None else None
    reset = Pin(pins["reset"], Pin.OUT, value=1) if pins.get("reset") is not None else None
    rxen = Pin(pins["rxen"], Pin.OUT, value=0) if pins.get("rxen") is not None else None
    txen = Pin(pins["txen"], Pin.OUT, value=0) if pins.get("txen") is not None else None
    antenna = None
    if rxen is not None or txen is not None:
        def antenna(tx):
            if rxen is not None:
                rxen.value(0 if tx else 1)
            if txen is not None:
                txen.value(1 if tx else 0)
    cfg = radio_config(profile)
    radio.radio_init(spi, cs, busy, reset=reset, antenna=antenna, **cfg)
    return {
        "spi": spi,
        "cs": cs,
        "busy": busy,
        "reset": reset,
        "rxen": rxen,
        "txen": txen,
        "antenna": antenna,
        "config": cfg,
    }
