"""Device system helpers shared by manager mode and installed apps.

Board, memory, storage, WiFi and error snapshots plus the safe device reset
and manager-boot request used by app web consoles.
"""

import os

from . import net as _net
from . import storage as _storage


def reset():
    """Reset the device, or exit on a host without a ``machine`` module."""
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


def request_manager_boot(reset=False):
    """Set the manager boot flag so the next reset enters manager mode."""
    from . import _apps

    return _apps.request_manager_boot(reset=reset)


def text(value):
    """Return a text value, decoding bytes defensively."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:
            return ""
    return str(value or "")


def error_dicts(errors):
    """Normalize recent device error tuples into JSON-safe dicts."""
    out = []
    for err in errors or []:
        if isinstance(err, (list, tuple)) and len(err) >= 2:
            out.append({"where": str(err[0]), "error": str(err[1])})
        else:
            out.append({"where": "error", "error": str(err)})
    return out[-16:]


def recent_errors(app=None):
    """Return normalized errors recorded by an app or the shared device."""
    try:
        if app is not None:
            errors = app.errors()
        else:
            from . import _device

            errors = _device.get_device().errors()
    except Exception:
        errors = []
    return error_dicts(errors)


def board_info(radio_status=None):
    """Return board profile, machine and reset-cause details.

    Pass an existing ``radio.status()`` dict to avoid a duplicate status call.
    """
    if radio_status is None:
        try:
            from . import radio

            st = radio.status() or {}
        except Exception:
            st = {}
    else:
        st = radio_status
    profile = None
    try:
        from . import boards

        profile = boards.embedded_profile()
    except Exception:
        profile = None
    board = st.get("board") or ""
    if not board and isinstance(profile, dict):
        board = profile.get("id") or ""
    machine_name = ""
    try:
        machine_name = os.uname().machine  # noqa: B018 - MicroPython uname
    except Exception:
        pass
    flash_mb = int(profile.get("flash_mb") or 0) if isinstance(profile, dict) else 0
    try:
        import esp

        detected = int(esp.flash_size()) // (1024 * 1024)
        if detected > 0:
            flash_mb = detected
    except Exception:
        pass
    info = {
        "board": board,
        "board_name": (profile.get("name") if isinstance(profile, dict) else "") or board,
        "mcu": (profile.get("mcu") if isinstance(profile, dict) else "") or "",
        "machine": machine_name,
        "flash_mb": flash_mb,
        "ram_kb": int(profile.get("ram_kb") or 0) if isinstance(profile, dict) else 0,
        "psram": bool(profile.get("psram")) if isinstance(profile, dict) else False,
        "psram_mb": int(profile.get("psram_mb") or 0) if isinstance(profile, dict) else 0,
    }
    try:
        import machine

        info["cpu_freq_hz"] = int(machine.freq())
    except Exception:
        info["cpu_freq_hz"] = None
    try:
        import machine

        code = int(machine.reset_cause())
        names = (
            ("PWRON_RESET", "Power on"),
            ("HARD_RESET", "Hard reset"),
            ("WDT_RESET", "Watchdog reset"),
            ("DEEPSLEEP_RESET", "Deep sleep wake"),
            ("SOFT_RESET", "Soft reset"),
        )
        label = "Cause %d" % code
        for attr, name in names:
            value = getattr(machine, attr, None)
            if value is not None and int(value) == code:
                label = name
                break
        info["reset_cause"] = label
    except Exception:
        info["reset_cause"] = None
    return info


def memory_info():
    """Return heap usage from ``gc`` when available."""
    free = None
    used = None
    try:
        import gc

        free = int(gc.mem_free())
        if hasattr(gc, "mem_alloc"):
            used = int(gc.mem_alloc())
    except Exception:
        pass
    total = free + used if free is not None and used is not None else None
    return {"free_bytes": free, "used_bytes": used, "total_bytes": total}


def storage_info():
    """Return filesystem usage in KiB for the root volume."""
    used_kb, total_kb = _storage.statvfs_kb("/", cached=True)
    free_kb = max(0, total_kb - used_kb) if total_kb else 0
    return {
        "used_kb": used_kb,
        "total_kb": total_kb,
        "free_kb": free_kb,
    }


def wifi_info():
    """Return WiFi status plus power-save/TX settings and STA signal info."""
    try:
        status = _net.wifi_status() or {}
    except Exception:
        status = {}
    wifi = {
        "mode": status.get("mode") or "unavailable",
        "configured_mode": status.get("configured_mode"),
        "fallback": bool(status.get("fallback")),
        "sta": dict(status.get("sta") or {}),
        "ap": dict(status.get("ap") or {}),
    }
    try:
        cfg = _net.config()
        wifi["pm"] = str(cfg.wifi_pm.get())
        wifi["tx_power"] = float(cfg.wifi_tx_power.get())
    except Exception:
        pass
    try:
        import network

        iface = network.WLAN(network.STA_IF)
        connected = False
        try:
            connected = bool(iface.active() and iface.isconnected())
        except Exception:
            connected = False
        if connected:
            wifi["sta"]["connected"] = True
            try:
                wifi["sta"]["rssi"] = int(iface.status("rssi"))
            except Exception:
                pass
            try:
                ssid = iface.config("essid")
                if ssid:
                    wifi["sta"]["ssid"] = text(ssid)
            except Exception:
                pass
    except Exception:
        pass
    return wifi


def network_snapshot():
    """Return the compact WiFi status shape used by app state snapshots."""
    try:
        status = _net.wifi_status()
    except Exception:
        return {
            "mode": "unavailable",
            "sta": {},
            "ap": {},
            "configured_mode": "sta_ap",
            "fallback": False,
        }
    sta = status.get("sta") or {}
    ap = status.get("ap") or {}
    return {
        "mode": status.get("mode", "off"),
        "configured_mode": status.get("configured_mode", "sta_ap"),
        "fallback": bool(status.get("fallback")),
        "sta": {
            "present": bool(sta.get("present")),
            "active": bool(sta.get("active")),
            "connected": bool(sta.get("connected")),
            "ip": sta.get("ip") or "",
        },
        "ap": {
            "present": bool(ap.get("present")),
            "active": bool(ap.get("active")),
            "ip": ap.get("ip") or "",
        },
    }