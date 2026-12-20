"""Optional async networking helpers for connected images.

Thin wrappers around MicroPython's ``network``/``socket`` modules that keep
user apps small.  WiFi station (STA), access point (AP), or both at once are
supported on ESP32::

    from mcmpy import net

    # Explicit, awaitable:
    await net.start_sta("ssid", "password", hostname="mcmpy-node")
    net.start_ap("mcmpy-node", "ap-password")      # open if password omitted
    net.stop_sta()                                  # AP stays up if started
    net.stop_ap()

    # Declarative: starts automatically with mesh.run() (STA, AP, or both)
    net.configure(
        sta_ssid="ssid", sta_password="password",
        sta_hostname="mcmpy-node",
        ap_ssid="mcmpy-ap", ap_password="ap-password",
        ap_channel=6,
    )

    await net.sync_time()

On ports without WiFi these raise RuntimeError; NTP sync only needs an IP
route and works on CPython too.
"""

import time

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

from . import clock as _clock

_sta_iface = None
_ap_iface = None
_configured = None
_auto_registered = False


def _sleep_ms(ms):
    if asyncio is None:
        return None
    if hasattr(asyncio, "sleep_ms"):
        return asyncio.sleep_ms(ms)
    return asyncio.sleep(ms / 1000.0)


def _elapsed_ms(start, end):
    if hasattr(time, "ticks_ms") and hasattr(time, "ticks_diff"):
        return time.ticks_diff(end, start)
    return int((end - start) * 1000)


def _now_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return time.monotonic()


def _import_network():
    try:
        import network
    except ImportError:
        raise RuntimeError("WiFi is not available on this port")
    return network


def _get_sta(network, iface=None):
    global _sta_iface
    if iface is not None:
        return iface
    if _sta_iface is None:
        if not hasattr(network, "STA_IF"):
            raise RuntimeError("this port has no WiFi station interface")
        _sta_iface = network.WLAN(network.STA_IF)
    return _sta_iface


def _get_ap(network, iface=None):
    global _ap_iface
    if iface is not None:
        return iface
    if _ap_iface is None:
        if not hasattr(network, "AP_IF"):
            raise RuntimeError("this port has no WiFi access-point interface")
        _ap_iface = network.WLAN(network.AP_IF)
    return _ap_iface


def hostname(name):
    """Set the DHCP/mDNS hostname where the port supports it."""
    network = _import_network()
    fn = getattr(network, "hostname", None)
    if fn is None:
        raise RuntimeError("hostname configuration is not supported on this port")
    return fn(name)


async def start_sta(ssid, password=None, hostname=None, timeout_ms=15000):
    """Connect the station interface and wait until it is associated.

    Returns the assigned IPv4 address string.  Raises RuntimeError on ports
    without a WiFi ``network`` module and OSError on timeout/failure.
    """
    network = _import_network()
    if not ssid:
        raise ValueError("STA SSID must be non-empty")
    if hostname:
        fn = getattr(network, "hostname", None)
        if fn is not None:
            fn(hostname)
    iface = _get_sta(network)
    if not iface.active():
        iface.active(True)
    if not iface.isconnected():
        if password:
            iface.connect(ssid, password)
        else:
            iface.connect(ssid)
        start = _now_ms()
        while not iface.isconnected():
            if _elapsed_ms(start, _now_ms()) >= timeout_ms:
                raise OSError("WiFi connection timed out")
            await _sleep_ms(100)
    cfg = iface.ifconfig()
    return cfg[0] if cfg else ""


async def connect_wifi(ssid, password=None, hostname=None, timeout_ms=15000, iface=None):
    """Connect WiFi STA (backward-compatible alias for ``start_sta``)."""
    if iface is None:
        return await start_sta(ssid, password, hostname, timeout_ms)
    network = _import_network()
    global _sta_iface
    _sta_iface = iface
    return await start_sta(ssid, password, hostname, timeout_ms)


def _configure_ap_iface(ap, network, ssid, password, channel):
    auth_open = getattr(network, "AUTH_OPEN", None)
    auth_wpa = getattr(network, "AUTH_WPA_WPA2_PSK", None)
    if auth_wpa is None:
        auth_wpa = getattr(network, "AUTH_WPA2_PSK", None)
    if password:
        if auth_wpa is not None:
            if channel is not None:
                ap.config(essid=ssid, password=password, authmode=auth_wpa, channel=int(channel))
            else:
                ap.config(essid=ssid, password=password, authmode=auth_wpa)
        else:
            if channel is not None:
                ap.config(essid=ssid, password=password, channel=int(channel))
            else:
                ap.config(essid=ssid, password=password)
    else:
        if auth_open is not None:
            if channel is not None:
                ap.config(essid=ssid, authmode=auth_open, channel=int(channel))
            else:
                ap.config(essid=ssid, authmode=auth_open)
        else:
            if channel is not None:
                ap.config(essid=ssid, channel=int(channel))
            else:
                ap.config(essid=ssid)


def start_ap(ssid, password=None, channel=None):
    """Start the WiFi access point and return its IPv4 address.

    ``password`` omitted/empty creates an open AP; WPA/WPA2 requires at least
    8 characters.  Can run alone or simultaneously with a STA connection on
    ESP32 (STA+AP coexistence).
    """
    network = _import_network()
    if not ssid:
        raise ValueError("AP SSID must be non-empty")
    ap = _get_ap(network)
    if not ap.active():
        ap.active(True)
    try:
        _configure_ap_iface(ap, network, ssid, password, channel)
    except TypeError:
        # Some ports use ssid= instead of essid= or reject channel/authmode.
        if password:
            try:
                ap.config(ssid=ssid, password=password)
            except TypeError:
                ap.config(essid=ssid, password=password)
        else:
            try:
                ap.config(ssid=ssid)
            except TypeError:
                ap.config(essid=ssid)
    cfg = ap.ifconfig()
    return cfg[0] if cfg else ""


def stop_sta():
    """Disconnect and deactivate the STA interface (AP is unaffected)."""
    global _sta_iface
    if _sta_iface is not None:
        try:
            _sta_iface.disconnect()
        except Exception:
            pass
        try:
            _sta_iface.active(False)
        except Exception:
            pass
    else:
        try:
            network = _import_network()
            if hasattr(network, "STA_IF"):
                network.WLAN(network.STA_IF).active(False)
        except Exception:
            pass
    return True


def stop_ap():
    """Deactivate the AP interface (STA is unaffected)."""
    global _ap_iface
    if _ap_iface is not None:
        try:
            _ap_iface.active(False)
        except Exception:
            pass
    else:
        try:
            network = _import_network()
            if hasattr(network, "AP_IF"):
                network.WLAN(network.AP_IF).active(False)
        except Exception:
            pass
    return True


def stop_wifi():
    """Deactivate both STA and AP interfaces."""
    stop_sta()
    stop_ap()
    return True


def _iface_status(iface, sta=False):
    info = {"present": iface is not None, "active": False, "ip": ""}
    if iface is None:
        return info
    try:
        info["active"] = bool(iface.active())
    except Exception:
        info["active"] = False
    if sta:
        try:
            info["connected"] = bool(iface.isconnected())
        except Exception:
            info["connected"] = False
    try:
        cfg = iface.ifconfig()
        if cfg:
            info["ip"] = cfg[0]
            if len(cfg) > 1:
                info["netmask"] = cfg[1]
            if len(cfg) > 2:
                info["gateway"] = cfg[2]
            if len(cfg) > 3:
                info["dns"] = cfg[3]
    except Exception:
        pass
    return info


def wifi_status():
    """Return ``{'mode', 'sta', 'ap'}`` with active/IP state for both ifaces."""
    try:
        network = _import_network()
    except RuntimeError:
        return {"mode": "unavailable", "sta": {"present": False, "active": False, "ip": ""},
                "ap": {"present": False, "active": False, "ip": ""}}
    sta = _iface_status(_get_sta(network) if hasattr(network, "STA_IF") else None, sta=True)
    ap = _iface_status(_get_ap(network) if hasattr(network, "AP_IF") else None)
    if sta["active"] and ap["active"]:
        mode = "sta+ap"
    elif sta["active"]:
        mode = "sta"
    elif ap["active"]:
        mode = "ap"
    else:
        mode = "off"
    return {"mode": mode, "sta": sta, "ap": ap}


def configure(
    sta_ssid=None,
    sta_password=None,
    sta_hostname=None,
    ap_ssid=None,
    ap_password=None,
    ap_channel=None,
    timeout_ms=15000,
):
    """Register WiFi settings to bring up automatically when ``mesh.run()`` starts.

    STA only, AP only, or both simultaneously (ESP32 STA+AP coexistence).
    Empty/None means disabled.  The first STA connect waits up to
    ``timeout_ms``; AP is started first so it is available while STA connects.
    Calling ``configure()`` again replaces the configuration.  Explicit
    ``start_sta``/``start_ap`` calls remain available for manual control.
    """
    global _configured, _auto_registered
    _configured = {
        "sta_ssid": sta_ssid or None,
        "sta_password": sta_password or None,
        "sta_hostname": sta_hostname or None,
        "ap_ssid": ap_ssid or None,
        "ap_password": ap_password or None,
        "ap_channel": ap_channel,
        "timeout_ms": timeout_ms,
    }
    if not _auto_registered:
        from . import _device

        _device.get_device().boot(_auto_boot)
        _auto_registered = True
    return _configured


async def apply_configured():
    """Apply the configuration registered with ``configure()`` now."""
    cfg = _configured
    if not cfg:
        return None
    if cfg["ap_ssid"]:
        start_ap(cfg["ap_ssid"], cfg["ap_password"], cfg["ap_channel"])
    if cfg["sta_ssid"]:
        return await start_sta(
            cfg["sta_ssid"],
            cfg["sta_password"],
            cfg["sta_hostname"],
            cfg["timeout_ms"],
        )
    return wifi_status()


async def _auto_boot():
    await apply_configured()


async def sync_time(host="pool.ntp.org", port=123, timeout_s=3.0, retries=2):
    """Fetch UTC time with SNTP and step the shared device clock.

    Returns the Unix epoch seconds written to ``mcmpy.clock``.
    """
    import socket

    infos = socket.getaddrinfo(host, port)
    if not infos:
        raise OSError("could not resolve NTP host %r" % (host,))
    addr = infos[0][4]
    last_exc = None
    for _ in range(max(1, retries)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(timeout_s)
            request = b"\x1b" + b"\x00" * 47
            sock.sendto(request, addr)
            data, _peer = sock.recvfrom(48)
            if len(data) < 48:
                raise OSError("short NTP response")
            secs = (
                (data[40] << 24)
                | (data[41] << 16)
                | (data[42] << 8)
                | data[43]
            ) - 2208988800
            frac = (
                (data[44] << 24)
                | (data[45] << 16)
                | (data[46] << 8)
                | data[47]
            )
            epoch = secs + int((frac + (1 << 31)) >> 32)
            if secs < 0:
                raise OSError("invalid NTP timestamp")
            _clock.set_unix(epoch)
            return epoch
        except Exception as exc:
            last_exc = exc
        finally:
            try:
                sock.close()
            except Exception:
                pass
    raise OSError("NTP sync failed: %r" % (last_exc,))
