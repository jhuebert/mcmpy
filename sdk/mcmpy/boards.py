"""Board profile validation and SX1262 radio bring-up helper.

Profiles live in boards/*.json. The loader is MicroPython-compatible (no
os.path dependency); init_radio() builds machine.SPI/Pin objects and calls
_mcmpy.radio_init() with the profile's wiring and radio defaults.
"""

import time

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

from . import storage as _storage


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def preamble_for_sf(sf):
    """MeshCore-compatible LoRa preamble length: 32 symbols for SF<=8 else 16."""
    return 32 if int(sf) <= 8 else 16


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_control_table(table, label):
    if not isinstance(table, dict):
        raise ValueError("%s must be an object" % label)
    for key, value in table.items():
        if not isinstance(key, str) or not key:
            raise ValueError("%s control names must be strings" % label)
        if isinstance(value, bool):
            continue
        if not _is_int(value) or value not in (0, 1):
            raise ValueError("%s.%s must be 0 or 1" % (label, key))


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
    if "flash_mb" in profile and (not _is_int(profile["flash_mb"]) or profile["flash_mb"] < 1):
        raise ValueError("flash_mb must be a positive integer")
    if "ram_kb" in profile and (not _is_int(profile["ram_kb"]) or profile["ram_kb"] < 1):
        raise ValueError("ram_kb must be a positive integer")
    if "psram" in profile and not isinstance(profile["psram"], bool):
        raise ValueError("psram must be a boolean")
    if "psram_mb" in profile and (not _is_int(profile["psram_mb"]) or profile["psram_mb"] < 0):
        raise ValueError("psram_mb must be a non-negative integer")
    if "mpy_board" in profile and (not isinstance(profile["mpy_board"], str) or not profile["mpy_board"]):
        raise ValueError("mpy_board must be a non-empty string")
    radio = profile["radio"]
    if not isinstance(radio, dict):
        raise ValueError("radio must be an object")
    if not isinstance(radio.get("chip"), str) or not radio["chip"]:
        raise ValueError("radio.chip required")
    if radio["chip"] not in ("sx1262", "lr1110"):
        raise ValueError("radio.chip must be 'sx1262' or 'lr1110'")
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
    if "tx_power_dbm" in radio:
        p = radio["tx_power_dbm"]
        if not _is_int(p) or not (-9 <= p <= 22):
            raise ValueError("radio.tx_power_dbm must be an integer -9..22")
    if "tcxo_voltage" in radio:
        v = radio["tcxo_voltage"]
        if v is not None and (not _is_num(v) or v < 1.6 or v > 3.3):
            raise ValueError("radio.tcxo_voltage must be null or 1.6..3.3")
    if "tcxo_start_us" in radio:
        v = radio["tcxo_start_us"]
        if not _is_int(v) or not (0 <= v <= 1000000):
            raise ValueError("radio.tcxo_start_us must be an integer 0..1000000")
    if "sync_word" in radio:
        v = radio["sync_word"]
        if not _is_int(v) or not (0 <= v <= 0xFFFF):
            raise ValueError("radio.sync_word must be an integer 0..65535")
    if "rf_switch" in radio and radio["rf_switch"] not in ("dio2", "none"):
        raise ValueError("radio.rf_switch must be 'dio2' or 'none'")
    if "rf_switch_table" in radio:
        table = radio["rf_switch_table"]
        if not isinstance(table, dict):
            raise ValueError("radio.rf_switch_table must be an object")
        for name in ("enable", "standby", "rx", "tx", "tx_hp", "gnss"):
            if name in table:
                value = table[name]
                if not _is_int(value) or not (0 <= value <= 255):
                    raise ValueError("radio.rf_switch_table.%s must be 0..255" % name)
    for key in ("rx_boosted_gain", "crc_on", "invert_iq"):
        if key in radio and not isinstance(radio[key], bool):
            raise ValueError("radio.%s must be a boolean" % key)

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
    if "preamble" in defaults:
        p = defaults["preamble"]
        if not _is_int(p) or not (1 <= p <= 65535):
            raise ValueError("defaults.preamble must be an integer 1..65535")

    # Optional front-end module (FEM/LNA/PA) truth table and limits.
    if "fem" in profile:
        fem = profile["fem"]
        if not isinstance(fem, dict):
            raise ValueError("fem must be an object")
        if "type" in fem and (not isinstance(fem["type"], str) or not fem["type"]):
            raise ValueError("fem.type must be a non-empty string")
        for side in ("rx", "tx"):
            if side in fem:
                _validate_control_table(fem[side], "fem.%s" % side)
        if "pins" in fem:
            fpins = fem["pins"]
            if not isinstance(fpins, dict):
                raise ValueError("fem.pins must be an object")
            for name, pin in fpins.items():
                if not isinstance(name, str) or not name:
                    raise ValueError("fem.pins names must be strings")
                if pin is not None and not _is_int(pin):
                    raise ValueError("fem.pins.%s must be an integer or null" % name)
        if "pa_max_dbm" in fem:
            v = fem["pa_max_dbm"]
            if not _is_int(v) or not (-9 <= v <= 30):
                raise ValueError("fem.pa_max_dbm must be an integer -9..30")
        if "settle_us" in fem:
            v = fem["settle_us"]
            if not _is_int(v) or not (0 <= v <= 1000000):
                raise ValueError("fem.settle_us must be an integer 0..1000000")

    # Optional battery ADC calibration.
    if "battery" in profile:
        b = profile["battery"]
        if not isinstance(b, dict):
            raise ValueError("battery must be an object")
        if "adc_pin" in b and b["adc_pin"] is not None and not _is_int(b["adc_pin"]):
            raise ValueError("battery.adc_pin must be an integer or null")
        if "multiplier" in b:
            v = b["multiplier"]
            if not _is_num(v) or v <= 0:
                raise ValueError("battery.multiplier must be > 0")
        if "offset_mv" in b:
            v = b["offset_mv"]
            if not _is_num(v) or not (-5000 <= v <= 5000):
                raise ValueError("battery.offset_mv must be -5000..5000")
        if "vref_mv" in b:
            v = b["vref_mv"]
            if not _is_num(v) or not (1000 <= v <= 5000):
                raise ValueError("battery.vref_mv must be 1000..5000")
    return profile


def load_profile(path):
    with open(path, "r") as f:
        profile = json.loads(f.read())
    return validate_profile(profile)


def embedded_profile():
    """Return the board profile frozen into this firmware, if any.

    Images built by ``tools/build_image.sh <board>`` freeze a generated
    ``_mcmpy_board`` module containing the selected ``boards/<id>.json`` so no
    profile needs to be copied to the device filesystem.
    """
    try:
        import _mcmpy_board
    except ImportError:
        return None
    profile = getattr(_mcmpy_board, "PROFILE", None)
    if profile is None:
        return None
    return validate_profile(profile)


def find_profile(profile_id, boards_dir="boards"):
    path = _join(boards_dir, profile_id + ".json")
    if _storage._exists(path):
        return load_profile(path)
    profile = embedded_profile()
    if profile is not None and profile.get("id") == profile_id:
        return profile
    raise ValueError("board profile %r not found in %s" % (profile_id, boards_dir))


def radio_config(profile):
    """Build _mcmpy.radio_init keyword arguments from a validated profile."""
    radio = profile["radio"]
    defaults = profile["defaults"]
    tcxo_v = radio.get("tcxo_voltage")
    tcxo_mv = int(tcxo_v * 1000 + 0.5) if tcxo_v else 0
    tx_power = radio.get("tx_power_dbm", 22)
    fem = profile.get("fem")
    if fem and "pa_max_dbm" in fem:
        tx_power = min(tx_power, fem["pa_max_dbm"])
    chip = radio.get("chip", "sx1262")
    cfg = {
        "chip": chip,
        "freq_hz": int(defaults["freq_mhz"] * 1000000 + 0.5),
        "bw_hz": int(defaults["bw_khz"] * 1000 + 0.5),
        "sf": defaults["sf"],
        "cr": defaults["cr"],
        "preamble": defaults.get("preamble", preamble_for_sf(defaults["sf"])),
        "tx_power": tx_power,
        "tcxo_mv": tcxo_mv,
        "tcxo_start_us": radio.get("tcxo_start_us", 5000),
        "sync_word": radio.get("sync_word", 0x12 if chip == "lr1110" else 0x1424),
        "crc_on": 1 if radio.get("crc_on", True) else 0,
        "invert_iq": 1 if radio.get("invert_iq", False) else 0,
        "rx_boost": 1 if radio.get("rx_boosted_gain", True) else 0,
    }
    if chip == "lr1110":
        table = radio.get("rf_switch_table", {})
        cfg["rf_switch_enable"] = table.get("enable", 0)
        cfg["rf_switch_standby"] = table.get("standby", 0)
        cfg["rf_switch_rx"] = table.get("rx", 0)
        cfg["rf_switch_tx"] = table.get("tx", 0)
        cfg["rf_switch_tx_hp"] = table.get("tx_hp", 0)
        cfg["rf_switch_gnss"] = table.get("gnss", 0)
    else:
        cfg["dio2_rf_switch"] = 1 if radio.get("rf_switch", "dio2") == "dio2" else 0
    return cfg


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
    fem = profile.get("fem") or {}
    fem_pins = {}
    fem_pin_map = fem.get("pins", {})
    fem_rx = fem.get("rx")
    fem_tx = fem.get("tx")
    if fem_rx is not None or fem_tx is not None:
        rxen = None
        txen = None
        control_names = set()
        if isinstance(fem_rx, dict):
            control_names.update(fem_rx)
        if isinstance(fem_tx, dict):
            control_names.update(fem_tx)
        for name in sorted(control_names):
            pin_num = fem_pin_map.get(name)
            if pin_num is None and name == "rxen":
                pin_num = pins.get("rxen")
            elif pin_num is None and name == "txen":
                pin_num = pins.get("txen")
            if pin_num is not None:
                fem_pins[name] = Pin(pin_num, Pin.OUT, value=0)
    antenna = None
    if fem_pins or rxen is not None or txen is not None:
        settle_us = int(fem.get("settle_us", 0) or 0)
        default_rx = fem_rx if isinstance(fem_rx, dict) else {"rxen": 1, "txen": 0}
        default_tx = fem_tx if isinstance(fem_tx, dict) else {"rxen": 0, "txen": 1}

        def _sleep_settle():
            if settle_us <= 0:
                return
            fn = getattr(time, "sleep_us", None)
            if fn is not None:
                fn(settle_us)
            else:
                time.sleep(settle_us / 1000000.0)

        def antenna(tx):
            state = default_tx if tx else default_rx
            for name, pin in fem_pins.items():
                if name in state:
                    pin.value(1 if state[name] else 0)
            if rxen is not None:
                rxen.value(0 if tx else 1)
            if txen is not None:
                txen.value(1 if tx else 0)
            _sleep_settle()

    cfg = radio_config(profile)
    radio.radio_init(spi, cs, busy, reset=reset, antenna=antenna, **cfg)
    return {
        "spi": spi,
        "cs": cs,
        "busy": busy,
        "reset": reset,
        "rxen": rxen,
        "txen": txen,
        "fem_pins": fem_pins,
        "antenna": antenna,
        "config": cfg,
    }
