"""Optional async networking helpers for ESP32 devices.

Thin wrappers around MicroPython's ``network``/``socket`` modules that keep
user apps small.  WiFi station (STA), access point (AP), or both at once are
supported on ESP32::

    from mcmpy import net

    # Explicit, awaitable:
    await net.start_sta("ssid", "password", hostname="mcmpy-node")
    net.start_ap("mcmpy-node", "ap-password")      # open if password omitted
    net.stop_sta()                                  # AP stays up if started
    net.stop_ap()

    # Declarative: starts automatically with mesh.run() and applies the
    # configured mode (AP only, STA only with fallback AP, or AP + STA)
    net.configure(
        sta_ssid="ssid", sta_password="password",
        sta_hostname="mcmpy-node",
        ap_ssid="mcmpy-ap", ap_password="ap-password",
        ap_channel=6,
        mode="sta",
    )

    await net.sync_time()

On ports without WiFi these raise RuntimeError; NTP sync only needs an IP
route and works on CPython too.
"""

from . import _config as _config_mod
from . import clock as _clock
from ._config import NetworkConfig
from .util import _elapsed, _mono_ms, _sleep_ms, _spawn

_sta_iface = None
_ap_iface = None
_configured = None
_auto_registered = False
DEFAULT_AP_SSID = "mcmpy-manager"
DEFAULT_AP_PASSWORD = "mcmpy-setup"
MODE_AP = "ap"
MODE_STA = "sta"
MODE_STA_AP = "sta_ap"
DEFAULT_MODE = MODE_STA_AP
_MODES = (MODE_AP, MODE_STA, MODE_STA_AP)
_RECONNECT_MS = 15000
_LINK_POLL_MS = 2000
_supervisor_task = None
_supervisor_gen = 0
_ntp_task = None
_net_config = None
_ensure_state = "idle"
_ensure_error = ""


def _reset_ensure():
    global _ensure_state, _ensure_error
    _ensure_state = "idle"
    _ensure_error = ""


def normalize_mode(value):
    """Return a valid WiFi mode (``ap``, ``sta`` or ``sta_ap``)."""
    if value is None:
        return DEFAULT_MODE
    text = str(value).strip().lower()
    if not text:
        return DEFAULT_MODE
    if text in ("ap+sta", "sta+ap"):
        text = MODE_STA_AP
    if text not in _MODES:
        raise ValueError("mode must be ap, sta or sta_ap")
    return text


def config():
    """Return the device-global fixed-schema NetworkConfig.

    Manager mode and apps share this document at /config/network/config.json.
    """
    global _net_config
    path = _config_mod._default_path("network", True)
    if _net_config is None or _net_config.path != path:
        _net_config = NetworkConfig("network")
    return _net_config


def saved_config():
    """Return a configure() keyword dict from the shared NetworkConfig."""
    cfg = config()
    return {
        "mode": normalize_mode(cfg.mode.get()),
        "sta_ssid": cfg.sta_ssid.get() or None,
        "sta_password": cfg.sta_password.get() or None,
        "sta_hostname": cfg.sta_hostname.get() or None,
        "ap_ssid": cfg.ap_ssid.get() or None,
        "ap_password": cfg.ap_password.get() or None,
    }


async def connect_saved(hostname=None, timeout_ms=15000, sync_ntp=True):
    """Connect the saved STA network from ``net.config()``.

    Returns the assigned IP address, or an empty string when no STA SSID is
    configured.  Uses the saved hostname when ``hostname`` is omitted.
    """
    cfg = config()
    ssid = cfg.sta_ssid.get()
    if not ssid:
        return ""
    if hostname is None:
        hostname = cfg.sta_hostname.get() or None
    return await start_sta(
        ssid,
        cfg.sta_password.get() or None,
        hostname,
        timeout_ms=timeout_ms,
        sync_ntp=sync_ntp,
    )


def start_saved_ap(channel=None):
    """Start the configured setup AP (or default credentials) and return its IP."""
    _reset_ensure()
    cfg = config()
    return start_ap(
        cfg.ap_ssid.get() or DEFAULT_AP_SSID,
        cfg.ap_password.get() or DEFAULT_AP_PASSWORD,
        channel,
    )


async def ensure_started(hostname=None, timeout_ms=15000, sync_ntp=True):
    """Start the saved device network once and share it across apps.

    The first caller starts the configured mode, waits for the initial STA
    connection when one is configured, and starts the reconnect supervisor.
    Concurrent callers wait for that same attempt and receive the same result
    or error. Later callers reuse the ready state. LoRa-only apps never call
    this, so WiFi stays off.
    """
    global _ensure_state, _ensure_error
    if _ensure_state == "ready":
        return wifi_status()
    if _ensure_state == "error":
        if _sta_connected():
            _ensure_state = "ready"
            _ensure_error = ""
            return wifi_status()
        raise OSError(_ensure_error or "WiFi startup failed")
    if _ensure_state == "starting":
        while _ensure_state == "starting":
            await _sleep_ms(20)
        if _ensure_state == "ready":
            return wifi_status()
        raise OSError(_ensure_error or "WiFi startup failed")
    _ensure_state = "starting"
    _ensure_error = ""
    try:
        cfg = saved_config()
        if hostname is not None:
            cfg["sta_hostname"] = hostname
        cfg["timeout_ms"] = timeout_ms
        cfg["ntp"] = bool(sync_ntp)
        _stop_supervisor()
        _store_configured(cfg)
        _prepare_config(_configured)
        if cfg["mode"] != MODE_AP and cfg.get("sta_ssid"):
            await _connect_cfg_sta(_configured)
            if not _sta_connected():
                raise OSError("WiFi connection timed out")
            if cfg["mode"] == MODE_STA:
                stop_ap()
        _start_supervisor()
    except Exception as exc:
        try:
            _start_supervisor()
        except Exception:
            pass
        _ensure_state = "error"
        _ensure_error = str(exc) or repr(exc)
        raise
    _ensure_state = "ready"
    _ensure_error = ""
    return wifi_status()


async def start_saved(hostname=None, timeout_ms=15000, sync_ntp=True):
    """Start the shared saved network settings using their configured mode.

    Starts any required AP immediately and supervises STA connection,
    reconnect, and STA-only fallback/AP shutdown in the background.
    """
    _reset_ensure()
    cfg = saved_config()
    if hostname is not None:
        cfg["sta_hostname"] = hostname
    cfg["timeout_ms"] = timeout_ms
    cfg["ntp"] = bool(sync_ntp)
    _stop_supervisor()
    _store_configured(cfg)
    _prepare_config(_configured)
    _start_supervisor()
    return wifi_status()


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


async def start_sta(ssid, password=None, hostname=None, timeout_ms=15000, sync_ntp=True):
    """Connect the station interface and wait until it is associated.

    Returns the assigned IPv4 address string.  Raises RuntimeError on ports
    without a WiFi ``network`` module and OSError on timeout/failure.
    """
    _reset_ensure()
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
        start = _mono_ms()
        while not iface.isconnected():
            if _elapsed(start, _mono_ms()) >= timeout_ms:
                raise OSError("WiFi connection timed out")
            await _sleep_ms(100)
    cfg = iface.ifconfig()
    if sync_ntp:
        _start_ntp_sync()
    return cfg[0] if cfg else ""


async def connect_wifi(ssid, password=None, hostname=None, timeout_ms=15000, iface=None, sync_ntp=True):
    """Connect WiFi STA (backward-compatible alias for ``start_sta``)."""
    if iface is None:
        return await start_sta(ssid, password, hostname, timeout_ms, sync_ntp=sync_ntp)
    network = _import_network()
    global _sta_iface
    _sta_iface = iface
    return await start_sta(ssid, password, hostname, timeout_ms, sync_ntp=sync_ntp)


def _configure_ap_iface(ap, network, ssid, password, channel):
    auth_open = getattr(network, "AUTH_OPEN", None)
    auth_wpa = getattr(network, "AUTH_WPA_WPA2_PSK", None)
    if auth_wpa is None:
        auth_wpa = getattr(network, "AUTH_WPA2_PSK", None)
    kwargs = {"essid": ssid}
    if password:
        kwargs["password"] = password
        if auth_wpa is not None:
            kwargs["authmode"] = auth_wpa
    elif auth_open is not None:
        kwargs["authmode"] = auth_open
    if channel is not None:
        kwargs["channel"] = int(channel)
    ap.config(**kwargs)


def start_ap(ssid, password=None, channel=None):
    """Start the WiFi access point and return its IPv4 address.

    ``password`` omitted/empty creates an open AP; WPA/WPA2 requires at least
    8 characters.  Can run alone or simultaneously with a STA connection on
    ESP32 (STA+AP coexistence).
    """
    _reset_ensure()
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
    """Cancel supervised WiFi and deactivate both STA and AP interfaces."""
    _reset_ensure()
    _stop_supervisor()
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


def _scan_text(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).decode("utf-8", "replace")
    return str(value or "")


def scan_wifi():
    """Scan for nearby WiFi networks (best effort, STA interface).

    Returns a list of dicts sorted by signal strength with ``ssid``,
    ``bssid``, ``channel``, ``rssi`` and ``authmode`` where the port
    reports them. Raises RuntimeError on ports without WiFi or scan
    support. The STA interface is activated for the scan and left on.
    """
    network = _import_network()
    if not hasattr(network, "STA_IF"):
        raise RuntimeError("this port has no WiFi station interface")
    iface = _get_sta(network)
    scan = getattr(iface, "scan", None)
    if scan is None:
        raise RuntimeError("WiFi scan is not available on this port")
    was_active = bool(iface.active())
    if not was_active:
        iface.active(True)
    out = []
    try:
        for row in scan() or []:
            try:
                ssid = _scan_text(row[0]) if len(row) > 0 else ""
                bssid_raw = bytes(row[1]) if len(row) > 1 else b""
                channel = int(row[2]) if len(row) > 2 else None
                rssi = int(row[3]) if len(row) > 3 else None
                authmode = int(row[4]) if len(row) > 4 else None
            except Exception:
                continue
            bssid = ":".join("%02x" % b for b in bssid_raw)
            out.append(
                {
                    "ssid": ssid,
                    "bssid": bssid,
                    "channel": channel,
                    "rssi": rssi,
                    "authmode": authmode,
                }
            )
    finally:
        if not was_active:
            try:
                iface.active(False)
            except Exception:
                pass
    out.sort(key=lambda r: (r["rssi"] is None, -(r["rssi"] or 0), r["ssid"]))
    return out


def _configured_mode():
    if not isinstance(_configured, dict):
        return None
    try:
        return normalize_mode(_configured.get("mode"))
    except Exception:
        return None


def wifi_status():
    """Return ``{'mode', 'sta', 'ap', 'configured_mode', 'fallback'}`` state."""
    desired = _configured_mode()
    try:
        network = _import_network()
    except RuntimeError:
        return {
            "mode": "unavailable",
            "sta": {"present": False, "active": False, "ip": ""},
            "ap": {"present": False, "active": False, "ip": ""},
            "configured_mode": desired,
            "fallback": False,
        }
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
    fallback = bool(
        desired == MODE_STA and ap.get("active") and not sta.get("connected")
    )
    return {
        "mode": mode,
        "sta": sta,
        "ap": ap,
        "configured_mode": desired,
        "fallback": fallback,
    }


def _stop_supervisor():
    global _supervisor_gen, _supervisor_task
    _supervisor_gen += 1
    task = _supervisor_task
    _supervisor_task = None
    if task is not None:
        try:
            task.cancel()
        except Exception:
            pass


def _store_configured(cfg):
    global _configured
    _configured = {
        "mode": normalize_mode(cfg.get("mode")),
        "sta_ssid": cfg.get("sta_ssid") or None,
        "sta_password": cfg.get("sta_password") or None,
        "sta_hostname": cfg.get("sta_hostname") or None,
        "ap_ssid": cfg.get("ap_ssid") or None,
        "ap_password": cfg.get("ap_password") or None,
        "ap_channel": cfg.get("ap_channel"),
        "timeout_ms": int(cfg.get("timeout_ms") or 15000),
        "ntp": bool(cfg.get("ntp", True)),
    }
    return _configured


def _sta_connected():
    try:
        network = _import_network()
        if not hasattr(network, "STA_IF"):
            return False
        return bool(_get_sta(network).isconnected())
    except Exception:
        return False


def _ap_active():
    try:
        network = _import_network()
        if not hasattr(network, "AP_IF"):
            return False
        return bool(_get_ap(network).active())
    except Exception:
        return False


def _start_cfg_ap(cfg):
    ssid = cfg.get("ap_ssid")
    if not ssid:
        return ""
    return start_ap(ssid, cfg.get("ap_password") or None, cfg.get("ap_channel"))


def _ensure_fallback_ap(cfg):
    if cfg.get("ap_ssid") and not _ap_active():
        try:
            _start_cfg_ap(cfg)
        except Exception:
            pass


def _prepare_config(cfg):
    mode = cfg["mode"]
    if mode == MODE_AP:
        stop_sta()
        _start_cfg_ap(cfg)
        return
    if mode == MODE_STA and _sta_connected():
        stop_ap()
        return
    _start_cfg_ap(cfg)


async def _connect_cfg_sta(cfg):
    ssid = cfg.get("sta_ssid")
    if not ssid:
        return ""
    return await start_sta(
        ssid,
        cfg.get("sta_password"),
        cfg.get("sta_hostname"),
        cfg.get("timeout_ms", 15000),
        sync_ntp=cfg.get("ntp", True),
    )


def _start_supervisor():
    global _supervisor_task, _supervisor_gen
    old = _supervisor_task
    if old is not None:
        try:
            old.cancel()
        except Exception:
            pass
    _supervisor_gen += 1
    gen = _supervisor_gen
    _supervisor_task = _spawn(_supervisor_loop(gen))
    return _supervisor_task


async def _supervisor_loop(gen):
    while gen == _supervisor_gen:
        cfg = _configured
        if not cfg:
            return
        mode = cfg["mode"]
        if mode == MODE_AP:
            try:
                network = _import_network()
                if hasattr(network, "STA_IF") and _get_sta(network).active():
                    stop_sta()
            except Exception:
                pass
            if cfg.get("ap_ssid") and not _ap_active():
                try:
                    _start_cfg_ap(cfg)
                except Exception:
                    pass
            await _sleep_ms(_LINK_POLL_MS)
            continue
        if _sta_connected():
            if mode == MODE_STA:
                if _ap_active():
                    stop_ap()
            else:
                if cfg.get("ap_ssid") and not _ap_active():
                    try:
                        _start_cfg_ap(cfg)
                    except Exception:
                        pass
            if cfg.get("ntp", True):
                _start_ntp_sync()
            await _sleep_ms(_LINK_POLL_MS)
            continue
        if mode == MODE_STA:
            _ensure_fallback_ap(cfg)
        elif cfg.get("ap_ssid") and not _ap_active():
            try:
                _start_cfg_ap(cfg)
            except Exception:
                pass
        if not cfg.get("sta_ssid"):
            await _sleep_ms(_LINK_POLL_MS)
            continue
        try:
            await _connect_cfg_sta(cfg)
        except Exception:
            pass
        if gen != _supervisor_gen:
            return
        if _sta_connected():
            if mode == MODE_STA:
                stop_ap()
            await _sleep_ms(_LINK_POLL_MS)
        else:
            if mode == MODE_STA:
                _ensure_fallback_ap(cfg)
            await _sleep_ms(_RECONNECT_MS)


def configure(
    sta_ssid=None,
    sta_password=None,
    sta_hostname=None,
    ap_ssid=None,
    ap_password=None,
    ap_channel=None,
    timeout_ms=15000,
    ntp=True,
    mode=None,
):
    """Register WiFi settings to bring up automatically when ``mesh.run()`` starts.

    ``mode`` is ``ap`` (AP only), ``sta`` (STA only with fallback AP while
    disconnected), or ``sta_ap`` (both, the default).  Empty/None credentials
    disable that interface.  The first STA connect waits up to ``timeout_ms``;
    AP is started first so it is available while STA connects and while a
    STA-only connection is unavailable.  Calling ``configure()`` again
    replaces the configuration.  Explicit ``start_sta``/``start_ap`` calls
    remain available for manual control.  Once STA connects, NTP sync runs
    automatically in the background (``ntp=False`` disables it) so the
    shared clock tracks UTC.
    """
    global _auto_registered
    _reset_ensure()
    _stop_supervisor()
    _store_configured(
        {
            "mode": mode,
            "sta_ssid": sta_ssid,
            "sta_password": sta_password,
            "sta_hostname": sta_hostname,
            "ap_ssid": ap_ssid,
            "ap_password": ap_password,
            "ap_channel": ap_channel,
            "timeout_ms": timeout_ms,
            "ntp": ntp,
        }
    )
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
    _prepare_config(cfg)
    ip = ""
    if cfg["mode"] != MODE_AP:
        try:
            ip = await _connect_cfg_sta(cfg)
        except Exception:
            ip = ""
        if _sta_connected():
            if cfg["mode"] == MODE_STA:
                stop_ap()
        else:
            _ensure_fallback_ap(cfg)
    _start_supervisor()
    if ip:
        return ip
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
    last_exc = None
    # Try every resolved address: pool DNS rotation can return an
    # unreachable server first, which otherwise delays sync by minutes.
    for info in infos:
        addr = info[4]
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


_NTP_INTERVAL_S = 3600
_NTP_BACKOFF_S = (5, 15, 60)


async def _ntp_sync_loop():
    # Keep the shared clock on UTC while a STA connection provides an IP
    # route. Failures (offline, DNS down) only back off and retry; they
    # must never disturb WiFi or node operation.
    backoff = 0
    while True:
        try:
            await sync_time()
            backoff = 0
            delay = _NTP_INTERVAL_S
        except Exception:
            delay = _NTP_BACKOFF_S[min(backoff, len(_NTP_BACKOFF_S) - 1)]
            backoff += 1
        await _sleep_ms(delay * 1000)


def _start_ntp_sync():
    global _ntp_task
    if _ntp_task is None:
        _ntp_task = _spawn(_ntp_sync_loop())
    return _ntp_task


# -- small async HTTP client -------------------------------------------------


def parse_http_url(url):
    """Parse an ``http://`` or ``https://`` URL into (tls, host, port, path)."""
    text = str(url or "").strip()
    if text.startswith("https://"):
        tls = True
        rest = text[8:]
    elif text.startswith("http://"):
        tls = False
        rest = text[7:]
    else:
        raise ValueError("url must start with http:// or https://")
    if not rest:
        raise ValueError("url host is required")
    slash = rest.find("/")
    if slash >= 0:
        hostport = rest[:slash]
        path = rest[slash:]
    else:
        hostport = rest
        path = "/"
    if not path:
        path = "/"
    host = hostport
    port = 443 if tls else 80
    if ":" in hostport:
        host, port_text = hostport.rsplit(":", 1)
        try:
            port = int(port_text)
        except Exception:
            raise ValueError("invalid url port")
    if not host or any(ch in host for ch in " \r\n\t"):
        raise ValueError("invalid url host")
    if port < 1 or port > 65535:
        raise ValueError("invalid url port")
    return tls, host, port, path


def _client_ssl_context(verify_tls):
    try:
        import ssl as _ssl
    except Exception:
        return None
    if verify_tls:
        if hasattr(_ssl, "create_default_context"):
            try:
                return _ssl.create_default_context()
            except Exception:
                pass
    else:
        if hasattr(_ssl, "_create_unverified_context"):
            try:
                return _ssl._create_unverified_context()
            except Exception:
                pass
    if hasattr(_ssl, "SSLContext"):
        protocol = getattr(_ssl, "PROTOCOL_TLS_CLIENT", None)
        if protocol is None:
            protocol = getattr(_ssl, "PROTOCOL_TLS", None)
        try:
            ctx = _ssl.SSLContext(protocol)
            if not verify_tls:
                ctx.verify_mode = getattr(_ssl, "CERT_NONE", 0)
            return ctx
        except Exception:
            pass
    return None


async def _read_some(reader, count):
    readexactly = getattr(reader, "readexactly", None)
    if readexactly is not None:
        return await readexactly(count)
    chunks = []
    left = count
    while left > 0:
        chunk = await reader.read(left)
        if not chunk:
            break
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


async def _read_body(reader, status, headers, max_bytes):
    if status in (204, 304):
        return b""
    if headers.get("transfer-encoding", "").lower().find("chunked") >= 0:
        out = bytearray()
        while True:
            line = await reader.readline()
            if not line:
                break
            size_text = line.decode().strip().split(";", 1)[0]
            try:
                size = int(size_text, 16)
            except Exception:
                raise OSError("invalid chunked response")
            if size == 0:
                await reader.readline()
                break
            if len(out) + size > max_bytes:
                raise OSError("response too large")
            chunk = await _read_some(reader, size)
            if len(chunk) != size:
                raise OSError("truncated chunked response")
            out.extend(chunk)
            await reader.readline()
        return bytes(out)
    length = headers.get("content-length")
    if length is not None:
        try:
            count = int(length)
        except Exception:
            raise OSError("invalid content length")
        if count < 0 or count > max_bytes:
            raise OSError("response too large")
        data = await _read_some(reader, count)
        if len(data) != count:
            raise OSError("truncated response")
        return data
    out = bytearray()
    while True:
        chunk = await reader.read(512)
        if not chunk:
            break
        if len(out) + len(chunk) > max_bytes:
            raise OSError("response too large")
        out.extend(chunk)
    return bytes(out)


async def http_request(
    method,
    url,
    headers=None,
    body=None,
    timeout_ms=15000,
    verify_tls=True,
    max_bytes=65536,
):
    """Perform one async HTTP(S) request and return ``(status, body_bytes)``.

    Uses asyncio streams and never blocks the radio loop. ``max_bytes`` caps
    the response body. Callers should treat non-2xx responses themselves.
    """
    try:
        import asyncio as _asyncio
    except ImportError:
        raise RuntimeError("asyncio is unavailable on this port")

    tls, host, port, path = parse_http_url(url)
    body_bytes = bytes(body or b"")
    kwargs = {}
    if tls:
        ctx = _client_ssl_context(verify_tls)
        if ctx is not None:
            kwargs["ssl"] = ctx
    header_lines = []
    lower_keys = set()
    for key, value in (headers or {}).items():
        name = str(key)
        header_lines.append((name, str(value)))
        lower_keys.add(name.lower())
    if "host" not in lower_keys:
        header_lines.append(("Host", host if port in (80, 443) else "%s:%d" % (host, port)))
    if "user-agent" not in lower_keys:
        header_lines.append(("User-Agent", "mcmpy/1.0"))
    if "accept-encoding" not in lower_keys:
        header_lines.append(("Accept-Encoding", "identity"))
    header_lines.append(("Connection", "close"))
    if body_bytes and "content-length" not in lower_keys:
        header_lines.append(("Content-Length", str(len(body_bytes))))
    method = str(method or "GET").upper()

    async def _run():
        reader, writer = await _asyncio.open_connection(host, port, **kwargs)
        try:
            lines = ["%s %s HTTP/1.1\r\n" % (method, path)]
            for name, value in header_lines:
                lines.append("%s: %s\r\n" % (name, value))
            lines.append("\r\n")
            writer.write("".join(lines).encode())
            if body_bytes:
                writer.write(body_bytes)
            await writer.drain()
            status_line = await reader.readline()
            parts = status_line.decode().strip().split(" ", 2)
            if len(parts) < 2 or not parts[1].isdigit():
                raise OSError("invalid HTTP response")
            status = int(parts[1])
            response_headers = {}
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                text = line.decode().strip()
                if ":" in text:
                    key, value = text.split(":", 1)
                    response_headers[key.strip().lower()] = value.strip()
            data = await _read_body(reader, status, response_headers, max_bytes)
            return status, data
        finally:
            try:
                writer.close()
            except Exception:
                pass

    if timeout_ms and hasattr(_asyncio, "wait_for"):
        return await _asyncio.wait_for(_run(), timeout_ms / 1000.0)
    return await _run()


async def http_get_json(url, headers=None, timeout_ms=15000, verify_tls=True, max_bytes=65536):
    """GET a JSON document and raise OSError on a non-2xx or invalid body."""
    status, data = await http_request(
        "GET",
        url,
        headers=headers,
        timeout_ms=timeout_ms,
        verify_tls=verify_tls,
        max_bytes=max_bytes,
    )
    if status < 200 or status >= 300:
        raise OSError("HTTP status %d" % status)
    try:
        import json
    except ImportError:  # pragma: no cover
        import ujson as json
    try:
        return json.loads(data.decode("utf-8"))
    except Exception:
        raise OSError("invalid JSON response")
