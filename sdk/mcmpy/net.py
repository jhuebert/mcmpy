"""Optional async networking helpers for connected images.

Thin wrappers around MicroPython's ``network``/``socket`` modules that keep
user apps small::

    from mcmpy import net
    await net.connect_wifi("ssid", "password", hostname="mcmpy-node")
    await net.sync_time()

On ports without WiFi ``connect_wifi`` raises RuntimeError; NTP sync only needs
an IP route and works on CPython too.
"""

import time

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

from . import clock as _clock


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


def hostname(name):
    """Set the DHCP/mDNS hostname where the port supports it."""
    import network

    fn = getattr(network, "hostname", None)
    if fn is None:
        raise RuntimeError("hostname configuration is not supported on this port")
    return fn(name)


async def connect_wifi(ssid, password=None, hostname=None, timeout_ms=15000, iface=None):
    """Connect the station interface and wait until it is associated.

    Returns the assigned IPv4 address string.  Raises RuntimeError on ports
    without a WiFi ``network`` module and OSError on timeout/failure.
    """
    try:
        import network
    except ImportError:
        raise RuntimeError("WiFi is not available on this port")
    if hostname:
        fn = getattr(network, "hostname", None)
        if fn is not None:
            fn(hostname)
    if iface is None:
        iface = network.WLAN(network.STA_IF)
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
