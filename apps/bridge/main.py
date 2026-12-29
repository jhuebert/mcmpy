# mcmpy Bridge app: REST/SSE API, pairing tokens, webhooks and web UI.
#
# Owns one headless Companion node plus app-local API tokens, message exposure
# preferences and webhook destinations. The HTTP API under /api/v1 uses bearer
# tokens and a response/event model designed for the mcmpy Home Assistant
# integration and other external services. The web UI on port 8600 uses the
# shared manager password and SSO cookie like the other premier apps.
#
# Events, pairing codes, idempotency cache and webhook delivery queues are
# RAM-only. Node identity, channels, contacts, exposure preferences, tokens
# (hashed) and webhook destinations persist under the app config directory.
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

import time

import mcmpy as mesh
from mcmpy import auth, battery, clock, filtering as flt, http, net, radio, storage

from . import openapi as openapi_doc

APP_ID = "bridge"
APP_NAME = "Bridge"
APP_VERSION = "1.0.0"
BRIDGE_PORT = 8600
MAX_BODY = 65536
STATE_VERSION = 1
API_VERSION = openapi_doc.API_VERSION
MIN_VALID_TIME = 1735689600

MAX_TOKENS = 16
MAX_PAIR_CODES = 8
PAIR_CODE_TTL_S = 300
MAX_WEBHOOKS = 8
MAX_EVENTS = 256
MAX_WEBHOOK_QUEUE = 64
MAX_WEBHOOK_ATTEMPTS = 4
WEBHOOK_TIMEOUT_MS = 8000
WEBHOOK_POLL_MS = 200
MAX_IDEMPOTENCY = 64
MAX_SENT_TEXT_BYTES = 160
MAX_NAME_BYTES = 31
MAX_EVENT_ACTIVITY = 24

SCOPES = ("read", "send", "manage")
EVENT_TYPES = ("message", "message_sent", "advert", "contact", "channel")

SESSION_HEADER = "x-mcmpy-session"
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
AUTH_RETRY_MS = 30000
ASSET_DIR = "/bridge"
STATIC_FILES = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "application/javascript"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
    "/fonts/instrument-sans.woff2": ("fonts/instrument-sans.woff2", "font/woff2"),
    "/fonts/plex-mono-400.woff2": ("fonts/plex-mono-400.woff2", "font/woff2"),
    "/fonts/plex-mono-500.woff2": ("fonts/plex-mono-500.woff2", "font/woff2"),
}


class _AuthError(Exception):
    """Missing or invalid web session or API token."""


class _Forbidden(Exception):
    """Valid token without the required scope."""


class _Conflict(Exception):
    """Resource already exists."""


# -- small helpers -------------------------------------------------------------


def _text(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return bytes(value).decode("utf-8", "replace")
        except Exception:
            return ""
    return str(value or "")


def _utf8_len(value):
    return len(str(value).encode("utf-8"))


def _clean_text(value, label, max_len, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % label)
    text = value.strip()
    if not text and not allow_empty:
        raise ValueError("%s must not be empty" % label)
    if len(text) > max_len:
        raise ValueError("%s is too long (max %d characters)" % (label, max_len))
    for ch in text:
        code = ord(ch)
        if code == 0 or (code < 32 and ch not in "\n\t") or code == 127:
            raise ValueError("%s contains a control character" % label)
    return text


def _clean_name(value, label, max_bytes=MAX_NAME_BYTES):
    text = _clean_text(value, label, max_bytes)
    if _utf8_len(text) > max_bytes:
        raise ValueError("%s is longer than %d bytes" % (label, max_bytes))
    return text


def _clean_channel_name(value):
    if not isinstance(value, str):
        raise ValueError("channel name must be a string")
    text = value.strip()
    if not text:
        raise ValueError("channel name must not be empty")
    if _utf8_len(text) > MAX_NAME_BYTES:
        raise ValueError("channel name is longer than %d bytes" % MAX_NAME_BYTES)
    for ch in text:
        code = ord(ch)
        if code == 0 or code < 32 or code == 127:
            raise ValueError("channel name contains a control character")
    return text


def _hex_bytes(value, label, length=None, allow_empty=False):
    text = str(value or "").strip().replace(" ", "").replace(":", "")
    if not text and allow_empty:
        return b""
    try:
        raw = bytes.fromhex(text)
    except Exception:
        raise ValueError("%s must be valid hex" % label)
    if length is not None and len(raw) != length:
        raise ValueError("%s must be %d bytes" % (label, length))
    return raw


def _bool_value(data, key, default=None):
    value = data.get(key, default)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean" % key)
    return value


def _int_value(data, key, default, lo, hi):
    value = data.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % key)
    if value < lo or value > hi:
        raise ValueError("%s must be %d..%d" % (key, lo, hi))
    return value


def _unquote(text):
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "%" and i + 2 < n:
            try:
                out.append(chr(int(text[i + 1 : i + 3], 16)))
                i += 3
                continue
            except Exception:
                pass
        out.append(ch)
        i += 1
    return "".join(out)


def _random_hex(n):
    try:
        return bytes(os.urandom(n)).hex()
    except Exception:
        now = int(clock.now_seconds()) & 0xFFFFFFFF
        ms = int(clock.now_ms()) & 0xFFFFFFFF
        return ("%08x%08x" % (ms, now))[: n * 2]


def _sha256_hex(data):
    import hashlib

    return bytes(hashlib.sha256(data).digest()).hex()


def _const_eq(a, b):
    if len(a) != len(b):
        return False
    diff = 0
    for i in range(len(a)):
        diff |= ord(a[i]) ^ ord(b[i])
    return diff == 0


def _hmac_sha256(key, data):
    import hashlib

    key = bytes(key)
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    if len(key) < 64:
        key = key + b"\x00" * (64 - len(key))
    inner = bytearray(key)
    outer = bytearray(key)
    for i in range(64):
        inner[i] ^= 0x36
        outer[i] ^= 0x5C
    digest = hashlib.sha256(bytes(inner) + bytes(data)).digest()
    return hashlib.sha256(bytes(outer) + digest).digest()


def _iso(epoch):
    try:
        days = int(epoch) // 86400
        secs = int(epoch) % 86400
        hour = secs // 3600
        minute = (secs % 3600) // 60
        second = secs % 60
        (year, month, day, _wd, _yd) = _civil_from_days(days)
        return "%04d-%02d-%02dT%02d:%02d:%02dZ" % (
            year, month, day, hour, minute, second
        )
    except Exception:
        return ""


def _civil_from_days(z):
    z += 719468
    era = (z if z >= 0 else z - 146096) // 146097
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = mp + 3 if mp < 10 else mp - 9
    if m <= 2:
        y += 1
    return (y, m, d, 0, 0)


def _sleep_ms(ms):
    if hasattr(asyncio, "sleep_ms"):
        return asyncio.sleep_ms(ms)
    return asyncio.sleep(ms / 1000.0)


def _mono_ms():
    if hasattr(time, "ticks_ms"):
        return int(time.ticks_ms())
    return int(time.monotonic() * 1000)


def _elapsed_ms(start, now=None):
    if now is None:
        now = _mono_ms()
    if hasattr(time, "ticks_diff"):
        try:
            return int(time.ticks_diff(now, start))
        except Exception:
            pass
    return int(now - start)


def _clock_valid():
    try:
        return int(clock.now_seconds()) >= MIN_VALID_TIME
    except Exception:
        return False


def _ring_append(items, item, limit):
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _firmware_version():
    return str(getattr(mesh, "VERSION", "") or "0")


def _model_name():
    try:
        from mcmpy import boards

        profile = boards.embedded_profile()
        if isinstance(profile, dict) and profile.get("id"):
            return str(profile["id"])
    except Exception:
        pass
    return "mcmpy"


def _board_name():
    try:
        from mcmpy import boards

        profile = boards.embedded_profile()
        if isinstance(profile, dict):
            return str(profile.get("name") or profile.get("id") or "")
    except Exception:
        pass
    return ""


def _radio_values():
    cfg = radio.config()
    out = {}
    for key, default in (
        ("freq_khz", 0),
        ("bw_hz", 0),
        ("sf", 0),
        ("cr", 0),
        ("tx_power", 0),
        ("preamble", 0),
    ):
        try:
            out[key] = int(getattr(cfg, key).get())
        except Exception:
            out[key] = default
    return out


def _radio_text(values):
    return "%.3fMHz %.1fkHz SF%d CR%d %ddBm" % (
        values.get("freq_khz", 0) / 1000.0,
        values.get("bw_hz", 0) / 1000.0,
        values.get("sf", 0),
        values.get("cr", 0),
        values.get("tx_power", 0),
    )


def _noise_floor():
    try:
        stats = radio.stats()
        value = stats.get("noise_floor_dbm")
        return int(value) if value is not None else None
    except Exception:
        return None


def _wifi_info():
    try:
        status = net.wifi_status() or {}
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
        import network

        iface = network.WLAN(network.STA_IF)
        if iface.active() and iface.isconnected():
            wifi["sta"]["connected"] = True
            try:
                wifi["sta"]["rssi"] = int(iface.status("rssi"))
            except Exception:
                pass
    except Exception:
        pass
    return wifi


def _memory_free():
    try:
        import gc

        return int(gc.mem_free())
    except Exception:
        return None


def _uptime_s():
    try:
        return int(clock.uptime_seconds())
    except Exception:
        return 0


def _battery_mv():
    try:
        value = battery.voltage_mv()
        return int(value) if value is not None else None
    except Exception:
        return None


def _default_reset():
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


def _ssl_context(verify_tls):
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


def _split_url(url):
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


async def _post_json(url, body, headers, verify_tls, timeout_ms=WEBHOOK_TIMEOUT_MS):
    """POST raw bytes to an HTTP(S) URL using asyncio streams."""
    tls, host, port, path = _split_url(url)
    body = bytes(body or b"")
    kwargs = {}
    if tls:
        ctx = _ssl_context(verify_tls)
        if ctx is not None:
            kwargs["ssl"] = ctx

    async def _run():
        reader, writer = await asyncio.open_connection(host, port, **kwargs)
        lines = [
            "POST %s HTTP/1.1\r\n" % path,
            "Host: %s\r\n" % host,
            "User-Agent: mcmpy-bridge/1.0\r\n",
            "Content-Type: application/json\r\n",
            "Content-Length: %d\r\n" % len(body),
            "Connection: close\r\n",
        ]
        for key, value in (headers or {}).items():
            lines.append("%s: %s\r\n" % (key, value))
        lines.append("\r\n")
        writer.write("".join(lines).encode())
        writer.write(body)
        await writer.drain()
        status_line = await reader.readline()
        parts = _text(status_line).strip().split(" ", 2)
        status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
        # Drain a bounded amount of the response so servers do not see a reset
        # before they have finished writing headers. The body is not used.
        try:
            left = 4096
            while left > 0:
                chunk = await reader.read(min(512, left))
                if not chunk:
                    break
                left -= len(chunk)
        except Exception:
            pass
        try:
            writer.close()
        except Exception:
            pass
        return status

    if timeout_ms and hasattr(asyncio, "wait_for"):
        return await asyncio.wait_for(_run(), timeout_ms / 1000.0)
    return await _run()


# -- persistence ---------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/bridge/state.json"


def _default_state():
    return {
        "version": STATE_VERSION,
        "settings": {
            "name": "Bridge",
            "expose_channels": [],
            "allow_dms": False,
        },
        "tokens": [],
        "webhooks": [],
    }


def _normalize_scopes(scopes):
    if not isinstance(scopes, (list, tuple)):
        raise ValueError("scopes must be a list")
    out = []
    for scope in scopes:
        if scope not in SCOPES:
            raise ValueError("unknown scope: %s" % (scope,))
        if scope not in out:
            out.append(scope)
    if not out:
        raise ValueError("at least one scope is required")
    return out


def _normalize_token(doc):
    if not isinstance(doc, dict):
        return None
    token_hash = doc.get("token_hash")
    if not isinstance(token_hash, str) or len(token_hash) != 64:
        return None
    scopes = []
    raw_scopes = doc.get("scopes")
    if isinstance(raw_scopes, list):
        for scope in raw_scopes:
            if scope in SCOPES and scope not in scopes:
                scopes.append(scope)
    if "read" not in scopes:
        scopes.insert(0, "read")
    return {
        "id": str(doc.get("id") or ""),
        "name": str(doc.get("name") or "API client")[:64],
        "token_hash": token_hash.lower(),
        "scopes": scopes,
        "created": int(doc.get("created") or 0),
        "last_used": int(doc.get("last_used") or 0),
    }


def _normalize_webhook(doc):
    if not isinstance(doc, dict):
        return None
    events = []
    raw_events = doc.get("events")
    if isinstance(raw_events, list):
        for event in raw_events:
            if event == "*" or event in EVENT_TYPES:
                if event not in events:
                    events.append(event)
    if not events:
        events = ["message"]
    return {
        "id": str(doc.get("id") or ""),
        "name": str(doc.get("name") or "Webhook")[:64],
        "url": str(doc.get("url") or "")[:512],
        "events": events,
        "enabled": bool(doc.get("enabled", True)),
        "secret": str(doc.get("secret") or "")[:128],
        "verify_tls": bool(doc.get("verify_tls", True)),
        "created": int(doc.get("created") or 0),
    }


def _normalize_state(doc):
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    settings = doc.get("settings")
    if isinstance(settings, dict):
        cur = state["settings"]
        if isinstance(settings.get("name"), str) and settings["name"].strip():
            cur["name"] = settings["name"].strip()[:31]
        channels = []
        raw_channels = settings.get("expose_channels")
        if isinstance(raw_channels, list):
            for name in raw_channels:
                if isinstance(name, str) and name and name not in channels:
                    channels.append(name)
        cur["expose_channels"] = channels[:255]
        if isinstance(settings.get("allow_dms"), bool):
            cur["allow_dms"] = settings["allow_dms"]
    tokens = doc.get("tokens")
    if isinstance(tokens, list):
        for item in tokens[:MAX_TOKENS]:
            tok = _normalize_token(item)
            if tok is not None:
                if not tok["id"] or any(t["id"] == tok["id"] for t in state["tokens"]):
                    continue
                state["tokens"].append(tok)
    webhooks = doc.get("webhooks")
    if isinstance(webhooks, list):
        for item in webhooks[:MAX_WEBHOOKS]:
            hook = _normalize_webhook(item)
            if hook is not None:
                if not hook["id"] or any(w["id"] == hook["id"] for w in state["webhooks"]):
                    continue
                state["webhooks"].append(hook)
    return state


def _load_state(path):
    doc = storage.load_json(path, None)
    if not isinstance(doc, dict):
        return _default_state()
    return _normalize_state(doc)


def _save_state(path, state):
    storage.save_json(path, state)


def _next_id(prefix, items):
    used = []
    for item in items:
        used.append(str(item.get("id") or ""))
    n = 1
    while (prefix + str(n)) in used:
        n += 1
    return prefix + str(n)


def _public_token(tok):
    return {
        "id": tok["id"],
        "token_id": tok["id"],
        "name": tok["name"],
        "scopes": list(tok["scopes"]),
        "created": tok["created"],
        "last_used": tok["last_used"],
    }


def _public_webhook(hook, runtime=None):
    out = {
        "id": hook["id"],
        "name": hook["name"],
        "url": hook["url"],
        "events": list(hook["events"]),
        "enabled": bool(hook["enabled"]),
        "verify_tls": bool(hook["verify_tls"]),
        "secret_set": bool(hook.get("secret")),
        "created": hook["created"],
    }
    if runtime is not None:
        out["runtime"] = {
            "delivered": runtime.get("delivered", 0),
            "failed": runtime.get("failed", 0),
            "dropped": runtime.get("dropped", 0),
            "queued": runtime.get("queued", 0),
            "last_error": runtime.get("last_error", ""),
            "last_delivery": runtime.get("last_delivery", 0),
        }
    return out


def _clean_error(exc, *secrets):
    text = "%s: %s" % (type(exc).__name__, exc)
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), "[redacted]")
    if len(text) > 180:
        text = text[:177] + "..."
    return text


class BridgeManager:
    """Owns bridge node, API tokens, event ring, webhooks and HTTP dispatch."""

    def __init__(
        self,
        state,
        state_path,
        node,
        reset_fn=None,
        port=BRIDGE_PORT,
        asset_dir=None,
        app=None,
        post_fn=None,
        clock_valid_fn=None,
    ):
        self.state = _normalize_state(state)
        self.state_path = state_path
        self.node = node
        self.app = app
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        self.post_json = post_fn or _post_json
        self._clock_valid = clock_valid_fn or _clock_valid

        settings = self.state["settings"]
        try:
            # Companion creates MeshCore's public channel on a fresh node.
            # A headless bridge starts with no channels; every exposed
            # channel is added explicitly.
            channels = node.channels()
            if len(channels) == 1 and str(channels[0].name) == "Public":
                psks = node.runtime._channel_psks()
                default_psk = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
                if psks.get("Public") == default_psk:
                    node.remove_channel("Public")
            changed = False
            if node.name() != settings["name"]:
                node.name(settings["name"])
                changed = True
            if getattr(node, "repeat", None) and node.repeat():
                node.repeat(False)
                changed = True
            if changed:
                node.save()
        except Exception:
            pass

        self.events = []
        self.event_seq = 0
        self.event_dropped = 0
        self.generation = _random_hex(8)
        self._webhook_runtime = {}
        for hook in self.state["webhooks"]:
            self._webhook_runtime[hook["id"]] = self._new_runtime()
        self._webhook_queue = []
        self._webhook_log = []
        self._webhook_drops = 0
        self._running = False
        self._worker = None
        self._pair_codes = []
        self._pair_failures = 0
        self._pair_blocked_until = 0
        self._sent_cache = []
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self.pending_reboot = False
        self.pending_manager = False
        self._task = None
        self._listeners = []
        if hasattr(node, "listen"):
            try:
                self._listeners.append(
                    node.listen(flt.Events.MESSAGE, self._on_message_event)
                )
            except Exception:
                pass
            try:
                self._listeners.append(
                    node.listen(flt.Events.ADVERT, self._on_advert_event)
                )
            except Exception:
                pass

    def _new_runtime(self):
        return {
            "delivered": 0,
            "failed": 0,
            "dropped": 0,
            "queued": 0,
            "last_error": "",
            "last_delivery": 0,
        }

    def _create_task(self, coro):
        if self.app is not None:
            return self.app.create_task(coro)
        if asyncio is None:
            return None
        try:
            return asyncio.ensure_future(coro)
        except AttributeError:
            return asyncio.create_task(coro)

    # -- lifecycle ---------------------------------------------------------

    async def start(self):
        if asyncio is None or self._running:
            return
        self._running = True
        self._task = self._create_task(self._webhook_worker())

    async def stop(self):
        self._running = False
        task = self._task
        self._task = None
        if task is not None:
            try:
                task.cancel()
            except Exception:
                pass
            try:
                await task
            except BaseException:
                pass

    async def _webhook_worker(self):
        while self._running:
            try:
                await self.flush_webhooks()
            except Exception:
                pass
            await _sleep_ms(WEBHOOK_POLL_MS)

    # -- node listeners ----------------------------------------------------

    def _on_message_event(self, ctx):
        try:
            self.record_message(ctx.source)
        except Exception as exc:
            self._log("message", exc)

    def _on_advert_event(self, ctx):
        try:
            self.record_advert(ctx.source)
        except Exception as exc:
            self._log("advert", exc)

    def _log(self, where, exc):
        try:
            print("mcmpy Bridge %s error: %s" % (where, exc))
        except Exception:
            pass

    # -- node accessors ----------------------------------------------------

    def _save_node(self):
        try:
            self.node.save()
        except Exception:
            pass

    def _channel_names(self):
        try:
            return [str(c.name) for c in self.node.channels()]
        except Exception:
            return []

    def _list_channels(self):
        out = []
        try:
            items = self.node.channels()
        except Exception:
            items = []
        for c in items:
            try:
                name = str(c.name)
                h = c.hash
                hash_text = "%02X" % int(h) if h is not None else ""
            except Exception:
                continue
            out.append({
                "name": name,
                "hash": hash_text,
                "kind": "hashtag" if name.startswith("#") else "private",
            })
        return out

    def _contact_dict(self, contact):
        pubkey = bytes(contact.pubkey)
        out = {
            "pubkey": pubkey.hex().upper(),
            "name": str(contact.name or ""),
            "type": int(getattr(contact, "type", 0) or 0),
            "flags": int(getattr(contact, "flags", 0) or 0),
            "last_seen": int(getattr(contact, "last_seen", 0) or 0),
            "last_advert": int(getattr(contact, "last_advert", 0) or 0),
            "latitude": round(float(getattr(contact, "latitude", 0) or 0) / 1000000.0, 6),
            "longitude": round(float(getattr(contact, "longitude", 0) or 0) / 1000000.0, 6),
            "path": "",
        }
        try:
            raw_path = bytes(getattr(contact, "out_path", b"") or b"")
            path_len = getattr(contact, "out_path_len", 0xFF)
            hash_size = 1
            try:
                from mcmpy._model import decode_path_len

                decoded = decode_path_len(path_len)
                if decoded is not None:
                    hash_size = decoded[0]
            except Exception:
                pass
            out["path"] = mesh.format_path(raw_path, hash_size) if raw_path else ""
        except Exception:
            pass
        return out

    def _list_contacts(self):
        try:
            contacts = self.node.contacts()
        except Exception:
            contacts = []
        return [self._contact_dict(c) for c in contacts]

    # -- events ------------------------------------------------------------

    def _emit_event(self, kind, data):
        if not allowed_event(kind, data, self.state["settings"]):
            return None
        self.event_seq += 1
        event = {
            "seq": self.event_seq,
            "type": kind,
            "time": _iso(_now_epoch()),
            "data": data,
        }
        _ring_append(self.events, event, MAX_EVENTS)
        self._queue_webhooks(event)
        return event

    def events_after(self, since, limit=64):
        try:
            since = int(since or 0)
        except Exception:
            since = 0
        try:
            limit = int(limit or 64)
        except Exception:
            limit = 64
        if limit < 1:
            limit = 1
        if limit > 256:
            limit = 256
        out = []
        for event in self.events:
            if int(event.get("seq", 0)) > since:
                out.append(event)
                if len(out) >= limit:
                    break
        return out

    def events_batch(self, since=0, limit=64):
        try:
            since = int(since or 0)
        except Exception:
            since = 0
        try:
            limit = int(limit or 64)
        except Exception:
            limit = 64
        if limit < 1:
            limit = 1
        if limit > 256:
            limit = 256
        events = self.events_after(since, limit)
        gap = False
        if since > 0 and self.events:
            oldest = int(self.events[0].get("seq", 0))
            if oldest > since + 1:
                gap = True
        next_seq = int(events[-1]["seq"]) if events else since
        if not events and since == 0 and self.event_seq:
            next_seq = self.event_seq
        return {
            "generation": self.generation,
            "events": events,
            "next": next_seq,
            "gap": gap,
            "dropped": self.event_dropped,
        }

    def record_message(self, msg):
        kind = getattr(msg, "kind", "")
        if kind not in ("channel", "contact"):
            return None
        settings = self.state["settings"]
        if kind == "channel":
            channel_name = str(getattr(msg, "channel_name", "") or "")
            if channel_name not in settings["expose_channels"]:
                return None
            message_kind = "channel"
        else:
            if not settings["allow_dms"]:
                return None
            message_kind = "dm"
        pubkey = b""
        try:
            pubkey = bytes(getattr(msg, "pubkey", b"") or b"")
        except Exception:
            pass
        path = ""
        try:
            path = msg.path_text()
        except Exception:
            try:
                path = mesh.format_path(
                    bytes(getattr(msg, "path", b"") or b""),
                    getattr(msg, "path_hash_size", 1) or 1,
                )
            except Exception:
                path = ""
        raw = b""
        try:
            raw = bytes(getattr(msg, "raw", b"") or b"")
        except Exception:
            pass
        if raw:
            try:
                import hashlib

                message_id = bytes(hashlib.sha256(raw).digest()).hex()[:24]
            except Exception:
                message_id = "m" + _random_hex(8)
        else:
            message_id = "m" + _random_hex(8)
        now = _now_epoch()
        data = {
            "message_id": message_id,
            "kind": message_kind,
            "channel": str(getattr(msg, "channel_name", "") or "") if message_kind == "channel" else "",
            "sender": str(getattr(msg, "sender", "") or ""),
            "text": str(getattr(msg, "text", "") or ""),
            "pubkey": pubkey.hex().upper() if pubkey else "",
            "contact": str(getattr(msg, "contact_name", "") or ""),
            "hops": int(getattr(msg, "hops", 0) or 0),
            "path": path,
            "path_hash_size": int(getattr(msg, "path_hash_size", 1) or 1),
            "snr": float(getattr(msg, "snr", 0.0) or 0.0),
            "rssi": int(getattr(msg, "rssi", 0) or 0),
            "route": "flood" if bool(getattr(msg, "is_flood", True)) else "direct",
            "sender_timestamp": int(getattr(msg, "timestamp", 0) or 0),
            "epoch": now,
            "time": _iso(now),
            "origin": "mesh",
        }
        return self._emit_event("message", data)

    def record_advert(self, adv):
        try:
            pubkey = bytes(adv.get("pubkey") or b"")
        except Exception:
            pubkey = b""
        if not pubkey:
            return None
        has_location = bool(adv.get("has_location"))
        lat = int(adv.get("lat") or 0)
        lon = int(adv.get("lon") or 0)
        data = {
            "pubkey": pubkey.hex().upper(),
            "name": str(adv.get("name") or ""),
            "adv_type": int(adv.get("adv_type") or 0),
            "verified": bool(adv.get("verified", True)),
            "has_location": has_location,
            "latitude": round(lat / 1000000.0, 6) if has_location else None,
            "longitude": round(lon / 1000000.0, 6) if has_location else None,
            "feature1": int(adv.get("feature1") or 0),
            "feature2": int(adv.get("feature2") or 0),
            "sender_timestamp": int(adv.get("timestamp") or 0),
            "epoch": _now_epoch(),
            "origin": "mesh",
        }
        return self._emit_event("advert", data)

    # -- API tokens and pairing -------------------------------------------

    def _persist(self):
        try:
            _save_state(self.state_path, self.state)
        except Exception as exc:
            self._log("state", exc)

    def _prune_pair_codes(self):
        now = _now_epoch()
        kept = []
        for item in self._pair_codes:
            if int(item.get("expires", 0)) > now:
                kept.append(item)
        self._pair_codes = kept

    def create_pairing_code(self, data):
        self._prune_pair_codes()
        if len(self._pair_codes) >= MAX_PAIR_CODES:
            raise ValueError("too many active pairing codes")
        name = _clean_text(data.get("name") or "Home Assistant", "name", 64)
        scopes = _normalize_scopes(data.get("scopes", list(SCOPES)))
        code = _random_hex(4).upper()
        while any(item.get("code") == code for item in self._pair_codes):
            code = _random_hex(4).upper()
        now = _now_epoch()
        expires = now + PAIR_CODE_TTL_S
        self._pair_codes.append({
            "code": code,
            "name": name,
            "scopes": scopes,
            "expires": expires,
        })
        return {
            "ok": True,
            "code": code,
            "name": name,
            "scopes": scopes,
            "expires": expires,
            "expires_in_s": PAIR_CODE_TTL_S,
        }

    def pair(self, data):
        now = _now_epoch()
        if now < self._pair_blocked_until:
            seconds = (self._pair_blocked_until - now + 999) // 1000
            raise _AuthError("too many pairing attempts; retry in %d seconds" % seconds)
        self._prune_pair_codes()
        if not isinstance(data, dict):
            raise ValueError("pairing request must be an object")
        code = str(data.get("code") or "").strip().upper()
        if not code:
            raise ValueError("pairing code is required")
        found = None
        for item in self._pair_codes:
            if _const_eq(str(item.get("code", "")), code):
                found = item
                break
        if found is None:
            self._pair_failures += 1
            if self._pair_failures >= 5:
                self._pair_failures = 0
                self._pair_blocked_until = now + 60
                raise _AuthError("too many pairing attempts; retry in 60 seconds")
            raise _AuthError("invalid or expired pairing code")
        self._pair_failures = 0
        self._pair_blocked_until = 0
        self._pair_codes.remove(found)
        name = str(found.get("name") or "Paired client")
        client = data.get("client")
        if isinstance(client, str) and client.strip() and not data.get("name"):
            name = _clean_text(client, "client", 64)
        scopes = _normalize_scopes(found.get("scopes") or list(SCOPES))
        created = self._create_token(name, scopes)
        return created

    def _create_token(self, name, scopes):
        if len(self.state["tokens"]) >= MAX_TOKENS:
            raise ValueError("at most %d API tokens are supported" % MAX_TOKENS)
        raw = "mcb_" + _random_hex(24)
        token_id = _next_id("t", self.state["tokens"])
        record = {
            "id": token_id,
            "name": name,
            "token_hash": _sha256_hex(raw.encode()),
            "scopes": list(scopes),
            "created": _now_epoch(),
            "last_used": 0,
        }
        self.state["tokens"].append(record)
        self._persist()
        out = _public_token(record)
        out["token"] = raw
        out["ok"] = True
        return out

    def create_token(self, data):
        name = _clean_text(data.get("name") or "API client", "name", 64)
        scopes = _normalize_scopes(data.get("scopes", list(SCOPES)))
        out = self._create_token(name, scopes)
        out["secret_once"] = out["token"]
        return out

    def revoke_token(self, token_id):
        for i, tok in enumerate(self.state["tokens"]):
            if tok["id"] == token_id:
                del self.state["tokens"][i]
                self._persist()
                return {"ok": True}
        raise KeyError("token not found")

    def _authenticate_bearer(self, headers):
        token = self._header(headers, "authorization")
        if not token or not token.lower().startswith("bearer "):
            raise _AuthError("bearer token required")
        token = token[7:].strip()
        if not token:
            raise _AuthError("bearer token required")
        digest = _sha256_hex(token.encode())
        match = None
        for tok in self.state["tokens"]:
            if _const_eq(str(tok.get("token_hash", "")), digest):
                match = tok
                break
        if match is None:
            raise _AuthError("invalid API token")
        match["last_used"] = _now_epoch()
        return match

    def _require_scope(self, headers, scope):
        tok = self._authenticate_bearer(headers)
        if scope and scope not in tok.get("scopes", []):
            raise _Forbidden("token lacks the %s scope" % scope)
        return tok

    def _authorized_bearer(self, headers):
        try:
            self._require_scope(headers, "read")
            return True
        except Exception:
            return False

    # -- settings and preferences -----------------------------------------

    def update_settings(self, data):
        settings = dict(self.state["settings"])
        if "name" in data:
            name = _clean_name(data.get("name"), "name")
            settings["name"] = name
        if "channels" in data or "expose_channels" in data:
            raw = data.get("channels", data.get("expose_channels"))
            settings["expose_channels"] = self._validate_exposed_channels(raw)
        if "allow_dms" in data:
            value = data.get("allow_dms")
            if not isinstance(value, bool):
                raise ValueError("allow_dms must be a boolean")
            settings["allow_dms"] = value
        old_name = self.state["settings"]["name"]
        self.state["settings"] = settings
        if settings["name"] != old_name:
            try:
                self.node.name(settings["name"])
                self._save_node()
            except Exception as exc:
                raise ValueError("could not rename node: %s" % (exc,))
        self._persist()
        return {"ok": True, "settings": self._public_settings()}

    def _validate_exposed_channels(self, raw):
        if not isinstance(raw, list):
            raise ValueError("channels must be a list of channel names")
        existing = self._channel_names()
        out = []
        for name in raw:
            if not isinstance(name, str):
                raise ValueError("channel names must be strings")
            if name not in existing:
                raise ValueError("unknown channel: %s" % (name,))
            if name not in out:
                out.append(name)
        if len(out) > 255:
            raise ValueError("too many exposed channels")
        return out

    def _public_settings(self):
        return {
            "name": self.state["settings"]["name"],
            "expose_channels": list(self.state["settings"]["expose_channels"]),
            "allow_dms": bool(self.state["settings"]["allow_dms"]),
        }

    def get_preferences(self):
        return {
            "channels": list(self.state["settings"]["expose_channels"]),
            "allow_dms": bool(self.state["settings"]["allow_dms"]),
        }

    def set_preferences(self, data):
        if not isinstance(data, dict):
            raise ValueError("preferences must be an object")
        if "channels" not in data and "allow_dms" not in data:
            raise ValueError("channels or allow_dms is required")
        settings = dict(self.state["settings"])
        if "channels" in data:
            settings["expose_channels"] = self._validate_exposed_channels(data.get("channels"))
        if "allow_dms" in data:
            value = data.get("allow_dms")
            if not isinstance(value, bool):
                raise ValueError("allow_dms must be a boolean")
            settings["allow_dms"] = value
        self.state["settings"] = settings
        self._persist()
        return self.get_preferences()

    # -- channels ----------------------------------------------------------

    def add_channel(self, data):
        name = _clean_channel_name(data.get("name", ""))
        existing = self._channel_names()
        if name in existing:
            raise _Conflict("channel %r already exists" % (name,))
        psk_value = data.get("psk", data.get("psk_hex"))
        if name.startswith("#"):
            if len(name) < 2:
                raise ValueError("hashtag channels start with '#' and need a name")
            if psk_value:
                raise ValueError("hashtag channels derive their key from the name")
            try:
                self.node.add_channel(name)
            except Exception as exc:
                raise ValueError("could not add channel: %s" % (exc,))
        else:
            if not psk_value:
                raise ValueError("private channels require a psk")
            psk = _hex_bytes(psk_value, "channel key")
            if len(psk) not in (16, 32):
                raise ValueError("channel key must be 16 or 32 bytes (32 or 64 hex characters)")
            try:
                self.node.add_channel(name, psk=psk)
            except Exception as exc:
                raise ValueError("could not add channel: %s" % (exc,))
        self._save_node()
        channel = self._find_channel(name)
        self._emit_event("channel", {"action": "added", "channel": channel})
        return {"ok": True, "channel": channel, "channels": self._list_channels()}

    def _find_channel(self, name):
        for item in self._list_channels():
            if item["name"] == name:
                return item
        return None

    def remove_channel(self, name):
        name = _clean_channel_name(name)
        if name not in self._channel_names():
            raise KeyError("channel not found")
        try:
            self.node.remove_channel(name)
        except Exception as exc:
            raise ValueError("could not remove channel: %s" % (exc,))
        self._save_node()
        if name in self.state["settings"]["expose_channels"]:
            self.state["settings"]["expose_channels"].remove(name)
            self._persist()
        self._emit_event("channel", {"action": "removed", "channel": {"name": name}})
        return {"ok": True, "channels": self._list_channels()}

    # -- contacts ----------------------------------------------------------

    def add_contact(self, data):
        name = _clean_name(data.get("name", ""), "name")
        pubkey_hex = str(data.get("pubkey", "")).strip()
        pubkey = _hex_bytes(pubkey_hex, "pubkey", length=32)
        contact_type = _int_value(data, "type", 1, 0, 255)
        try:
            if self.node.contact(pubkey) is not None:
                raise _Conflict("contact already exists")
            self.node.add_contact(name, pubkey, type=contact_type)
        except _Conflict:
            raise
        except Exception as exc:
            raise ValueError("could not add contact: %s" % (exc,))
        self._save_node()
        contact = self._find_contact(pubkey_hex)
        self._emit_event("contact", {"action": "added", "contact": contact})
        return {"ok": True, "contact": contact, "contacts": self._list_contacts()}

    def _find_contact(self, ref):
        if not ref:
            return None
        ref_text = str(ref)
        try:
            raw = bytes.fromhex(ref_text)
        except Exception:
            raw = None
        for item in self._list_contacts():
            if raw is not None and item["pubkey"].upper() == raw.hex().upper():
                return item
            if item["pubkey"].upper() == ref_text.upper() or item["name"] == ref_text:
                return item
        return None

    def remove_contact(self, ref):
        contact = self._find_contact(ref)
        if contact is None:
            raise KeyError("contact not found")
        try:
            removed = self.node.remove_contact(bytes.fromhex(contact["pubkey"]))
        except Exception as exc:
            raise ValueError("could not remove contact: %s" % (exc,))
        if not removed:
            raise KeyError("contact not found")
        self._save_node()
        self._emit_event("contact", {
            "action": "removed",
            "contact": {"pubkey": contact["pubkey"], "name": contact["name"]},
        })
        return {"ok": True, "contacts": self._list_contacts()}

    # -- messages ----------------------------------------------------------

    def send_message(self, data, token=None):
        if not isinstance(data, dict):
            raise ValueError("message request must be an object")
        kind = data.get("kind")
        if kind not in ("channel", "dm"):
            raise ValueError("kind must be channel or dm")
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text must not be empty")
        if "\x00" in text:
            raise ValueError("text contains a NUL character")
        if _utf8_len(text) > MAX_SENT_TEXT_BYTES:
            raise ValueError("text is too long (max %d bytes)" % MAX_SENT_TEXT_BYTES)
        idem = data.get("idempotency_key")
        if idem is not None:
            if not isinstance(idem, str) or not idem or len(idem) > 128:
                raise ValueError("idempotency_key must be 1..128 characters")
            for key, saved in self._sent_cache:
                if key == idem:
                    out = dict(saved)
                    out["duplicate"] = True
                    return out
        if kind == "channel":
            channel = data.get("channel")
            if not isinstance(channel, str) or channel not in self._channel_names():
                raise KeyError("channel not found")
            sender_name = data.get("sender_name")
            if sender_name is None or sender_name == "":
                try:
                    sender_name = self.node.name()
                except Exception:
                    sender_name = "Bridge"
            if not isinstance(sender_name, str):
                raise ValueError("sender_name must be a string")
            sender_name = _clean_name(sender_name, "sender_name")
            prefix_len = _utf8_len(sender_name) + 2
            if _utf8_len(text) + prefix_len > MAX_SENT_TEXT_BYTES:
                raise ValueError("text is too long for the channel sender prefix")
            target = channel
            try:
                result = self.node.send_channel_message(
                    channel, text, sender_name=sender_name
                )
            except Exception as exc:
                raise ValueError("send failed: %s" % (exc,))
        else:
            contact_ref = data.get("contact")
            if not isinstance(contact_ref, str) or not contact_ref.strip():
                raise ValueError("contact is required for dm")
            contact = self._find_contact(contact_ref)
            if contact is None:
                raise KeyError("contact not found")
            if _utf8_len(text) > MAX_SENT_TEXT_BYTES:
                raise ValueError("text is too long (max %d bytes)" % MAX_SENT_TEXT_BYTES)
            target = contact["pubkey"]
            sender_name = ""
            try:
                result = self.node.send_dm(bytes.fromhex(contact["pubkey"]), text)
            except Exception as exc:
                raise ValueError("send failed: %s" % (exc,))
        success = bool(getattr(result, "success", result))
        message_id = "m" + _random_hex(8)
        out = {
            "ok": True,
            "message_id": message_id,
            "kind": kind,
            "target": target,
            "accepted": success,
            "duplicate": False,
        }
        if idem is not None:
            self._sent_cache.append((idem, dict(out)))
            while len(self._sent_cache) > MAX_IDEMPOTENCY:
                self._sent_cache.pop(0)
        event_data = {
            "message_id": message_id,
            "kind": kind,
            "channel": target if kind == "channel" else "",
            "sender": sender_name if kind == "channel" else "",
            "text": text,
            "contact": target if kind == "dm" else "",
            "accepted": success,
            "origin": "api",
            "epoch": _now_epoch(),
        }
        if token is not None:
            event_data["token_id"] = token.get("id", "")
        self._emit_event("message_sent", event_data)
        return out

    # -- webhooks ----------------------------------------------------------

    def _list_webhooks(self):
        out = []
        for hook in self.state["webhooks"]:
            rt = self._webhook_runtime.get(hook["id"]) or self._new_runtime()
            self._webhook_runtime[hook["id"]] = rt
            out.append(_public_webhook(hook, rt))
        return out

    def _validate_webhook(self, data, existing=None):
        hook = {
            "id": existing["id"] if existing else _next_id("w", self.state["webhooks"]),
            "name": existing["name"] if existing else "Webhook",
            "url": existing["url"] if existing else "",
            "events": list(existing["events"]) if existing else ["message"],
            "enabled": existing["enabled"] if existing else True,
            "secret": existing["secret"] if existing else "",
            "verify_tls": existing["verify_tls"] if existing else True,
            "created": existing["created"] if existing else _now_epoch(),
        }
        if "name" in data:
            hook["name"] = _clean_text(data.get("name"), "name", 64)
        if "url" in data:
            url = data.get("url")
            if not isinstance(url, str) or not url.strip():
                raise ValueError("url is required")
            url = url.strip()
            if len(url) > 512:
                raise ValueError("url is too long")
            _split_url(url)
            hook["url"] = url
        elif not existing:
            raise ValueError("url is required")
        if "events" in data:
            raw = data.get("events")
            if not isinstance(raw, list) or not raw:
                raise ValueError("events must be a non-empty list")
            events = []
            for event in raw:
                if event != "*" and event not in EVENT_TYPES:
                    raise ValueError("unknown event type: %s" % (event,))
                if event not in events:
                    events.append(event)
            hook["events"] = events
        for key in ("enabled", "verify_tls"):
            if key in data:
                value = _bool_value(data, key)
                hook[key] = bool(value)
        if "secret" in data:
            secret = data.get("secret")
            if secret is None:
                secret = ""
            if not isinstance(secret, str):
                raise ValueError("secret must be a string")
            if len(secret) > 128:
                raise ValueError("secret is too long")
            if secret and len(secret) < 8:
                raise ValueError("secret must be at least 8 characters")
            hook["secret"] = secret
        generated = False
        if not existing and not hook["secret"]:
            hook["secret"] = _random_hex(16)
            generated = True
        return hook, generated

    def create_webhook(self, data):
        if len(self.state["webhooks"]) >= MAX_WEBHOOKS:
            raise ValueError("at most %d webhooks are supported" % MAX_WEBHOOKS)
        hook, generated = self._validate_webhook(data)
        self.state["webhooks"].append(hook)
        self._webhook_runtime[hook["id"]] = self._new_runtime()
        self._persist()
        out = {"ok": True, "webhook": _public_webhook(hook, self._webhook_runtime[hook["id"]])}
        if generated:
            out["secret_once"] = hook["secret"]
            out["webhook"]["secret_set"] = True
        return out

    def update_webhook(self, hook_id, data):
        for i, existing in enumerate(self.state["webhooks"]):
            if existing["id"] == hook_id:
                hook, _ = self._validate_webhook(data, existing)
                self.state["webhooks"][i] = hook
                self._persist()
                rt = self._webhook_runtime.setdefault(hook_id, self._new_runtime())
                return {"ok": True, "webhook": _public_webhook(hook, rt)}
        raise KeyError("webhook not found")

    def delete_webhook(self, hook_id):
        for i, hook in enumerate(self.state["webhooks"]):
            if hook["id"] == hook_id:
                del self.state["webhooks"][i]
                self._webhook_runtime.pop(hook_id, None)
                self._persist()
                return {"ok": True}
        raise KeyError("webhook not found")

    def _webhook_matches(self, hook, event):
        if not hook.get("enabled") or not hook.get("url"):
            return False
        events = hook.get("events") or []
        return "*" in events or event.get("type") in events

    def _queue_webhooks(self, event):
        if not self.state["webhooks"]:
            return
        body = None
        for hook in list(self.state["webhooks"]):
            if not self._webhook_matches(hook, event):
                continue
            rt = self._webhook_runtime.setdefault(hook["id"], self._new_runtime())
            if len(self._webhook_queue) >= MAX_WEBHOOK_QUEUE:
                self._webhook_drops += 1
                rt["dropped"] = rt.get("dropped", 0) + 1
                continue
            if body is None:
                body = self._webhook_body(event)
            self._webhook_queue.append({
                "webhook_id": hook["id"],
                "event": event,
                "body": body,
                "attempts": 0,
                "next_at": _mono_ms(),
            })
            rt["queued"] = int(rt.get("queued", 0)) + 1

    def _webhook_body(self, event):
        doc = {
            "id": "%s:%d" % (self.generation, int(event.get("seq", 0))),
            "type": event.get("type", ""),
            "time": event.get("time", ""),
            "device": {
                "pubkey": bytes(self.node.pubkey).hex().upper(),
                "name": self.node.name(),
            },
            "data": event.get("data", {}),
        }
        return json.dumps(doc).encode()

    def _find_webhook(self, hook_id):
        for hook in self.state["webhooks"]:
            if hook["id"] == hook_id:
                return hook
        return None

    async def flush_webhooks(self):
        """Attempt one ready webhook delivery. Retries failed deliveries."""
        if asyncio is None:
            return False
        now = _mono_ms()
        index = None
        for i, item in enumerate(self._webhook_queue):
            if int(item.get("next_at", 0)) <= now:
                index = i
                break
        if index is None:
            return False
        item = self._webhook_queue.pop(index)
        hook = self._find_webhook(item["webhook_id"])
        if hook is None or not hook.get("enabled"):
            return True
        rt = self._webhook_runtime.setdefault(hook["id"], self._new_runtime())
        body = item["body"]
        timestamp = str(int(item["event"].get("seq", 0)))
        headers = {
            "X-mcmpy-Event": str(item["event"].get("type", "")),
            "X-mcmpy-Timestamp": timestamp,
        }
        secret = hook.get("secret") or ""
        if secret:
            sig = _hmac_sha256(secret.encode(), timestamp.encode() + b"." + body).hex()
            headers["X-mcmpy-Signature"] = "sha256=" + sig
        attempts = int(item.get("attempts", 0)) + 1
        try:
            status = await self.post_json(
                hook["url"], body, headers, bool(hook.get("verify_tls", True)), WEBHOOK_TIMEOUT_MS
            )
            if 200 <= int(status) < 300:
                rt["delivered"] = int(rt.get("delivered", 0)) + 1
                rt["last_delivery"] = _now_epoch()
                rt["last_error"] = ""
                if "queued" in rt and rt["queued"] > 0:
                    rt["queued"] -= 1
                self._record_delivery(hook["id"], "delivered", int(status), "")
                return True
            raise OSError("HTTP status %s" % (status,))
        except Exception as exc:
            error = _clean_error(exc, secret)
            rt["last_error"] = error
            if attempts < MAX_WEBHOOK_ATTEMPTS:
                item["attempts"] = attempts
                item["next_at"] = _mono_ms() + min(30, 2 ** (attempts - 1)) * 1000
                self._webhook_queue.append(item)
            else:
                rt["failed"] = int(rt.get("failed", 0)) + 1
                if "queued" in rt and rt["queued"] > 0:
                    rt["queued"] -= 1
                self._record_delivery(hook["id"], "failed", 0, error)
            return False

    def _record_delivery(self, hook_id, status, http_status, error):
        self._webhook_log.append({
            "webhook": hook_id,
            "status": status,
            "http_status": http_status,
            "error": error,
            "time": _now_epoch(),
        })
        while len(self._webhook_log) > 24:
            self._webhook_log.pop(0)

    # -- web session auth --------------------------------------------------

    def _header(self, headers, name):
        if not headers:
            return ""
        lower = name.lower()
        if lower in headers:
            return headers[lower]
        for key in headers:
            if str(key).lower() == lower:
                return headers[key]
        return ""

    def _token_from(self, headers):
        return http.cookie(headers or {}, auth.cookie_name) or self._header(
            headers, SESSION_HEADER
        )

    def _authorized(self, headers):
        if not auth.required():
            return True
        token = self._token_from(headers)
        return bool(token and auth.verify_session(token))

    def session_status(self, headers=None):
        required = auth.required()
        status = auth.status()
        status.update({
            "ok": True,
            "authenticated": (not required) or self._authorized(headers),
        })
        return status

    def session_login(self, data):
        if not auth.required():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = _now_epoch()
        if now < self._auth_blocked_until:
            raise _AuthError(
                "Too many attempts. Try again in %d seconds."
                % ((self._auth_blocked_until - now + 999) // 1000)
            )
        supplied = data.get("password") if isinstance(data, dict) else None
        if not auth.verify_password(supplied):
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = now + 30
                raise _AuthError("Too many attempts. Try again in 30 seconds.")
            raise _AuthError("Incorrect password")
        self._auth_failures = 0
        self._auth_blocked_until = 0
        return {
            "ok": True,
            "token": auth.issue_session(),
            "expires_in_s": auth.session_ttl_s,
        }

    def session_logout(self, headers=None):
        return {"ok": True}

    def _session_headers(self, token):
        if not token:
            return {}
        return {
            "Set-Cookie": http.set_cookie_header(
                auth.cookie_name, token, max_age=auth.session_ttl_s
            )
        }

    # -- snapshots ---------------------------------------------------------

    def _device_info(self):
        try:
            pubkey = bytes(self.node.pubkey).hex().upper()
        except Exception:
            pubkey = ""
        return {
            "pubkey": pubkey,
            "name": self.node.name() if hasattr(self.node, "name") else "",
            "role": "companion",
            "repeat": False,
            "headless": True,
        }

    def _diagnostics(self):
        values = _radio_values()
        return {
            "board": _model_name(),
            "board_name": _board_name(),
            "firmware": _firmware_version(),
            "api_version": getattr(mesh, "API_VERSION", 0),
            "uptime_s": _uptime_s(),
            "battery_mv": _battery_mv(),
            "heap_free": _memory_free(),
            "clock": {
                "epoch": _now_epoch(),
                "synced": self._clock_valid(),
            },
            "wifi": _wifi_info(),
            "radio": dict(values, text=_radio_text(values)),
            "noise_floor_dbm": _noise_floor(),
        }

    def status(self, token=None):
        preferences = self.get_preferences()
        contacts = self._list_contacts()
        channels = self._list_channels()
        data = {
            "api_version": API_VERSION,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
                "port": self.port,
            },
            "event_generation": self.generation,
            "device": {
                "board": _model_name(),
                "board_name": _board_name(),
                "firmware": _firmware_version(),
                "api_version": getattr(mesh, "API_VERSION", 0),
                "model": _model_name(),
            },
            "node": dict(self._device_info(), contacts=len(contacts), channels=len(channels)),
            "time": {
                "epoch": _now_epoch(),
                "iso": _iso(_now_epoch()),
                "clock_synced": self._clock_valid(),
            },
            "diagnostics": {
                "uptime_s": _uptime_s(),
                "battery_mv": _battery_mv(),
                "heap_free": _memory_free(),
                "wifi": _wifi_info(),
                "radio": self._diagnostics()["radio"],
                "noise_floor_dbm": _noise_floor(),
            },
            "preferences": preferences,
            "capabilities": [
                "send_message",
                "manage_contacts",
                "manage_channels",
                "events",
                "sse",
                "webhooks",
                "openapi",
            ],
            "openapi": "/api/v1/openapi.json",
        }
        if token is not None:
            data["token"] = _public_token(token)
            data["scopes"] = list(token.get("scopes", []))
        return data

    def snapshot(self):
        settings = self._public_settings()
        recent = []
        for event in reversed(self.events[-MAX_EVENT_ACTIVITY:]):
            data = event.get("data") or {}
            item = {
                "seq": event.get("seq"),
                "type": event.get("type"),
                "time": event.get("time"),
                "summary": "",
            }
            if event.get("type") == "message":
                item["summary"] = "%s %s: %s" % (
                    data.get("kind", ""),
                    data.get("channel") or data.get("sender") or "",
                    data.get("text", ""),
                )[:160]
            elif event.get("type") == "message_sent":
                item["summary"] = "sent %s %s" % (
                    data.get("kind", ""), data.get("channel") or data.get("contact") or ""
                )
            elif event.get("type") == "advert":
                item["summary"] = "advert %s" % (data.get("name") or data.get("pubkey", "")[:12],)
            elif event.get("type") == "contact":
                item["summary"] = "contact %s %s" % (
                    data.get("action", ""), (data.get("contact") or {}).get("name", "")
                )
            elif event.get("type") == "channel":
                item["summary"] = "channel %s %s" % (
                    data.get("action", ""), (data.get("channel") or {}).get("name", "")
                )
            recent.append(item)
        values = _radio_values()
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
                "port": self.port,
            },
            "identity": self._device_info(),
            "settings": settings,
            "channels": self._list_channels(),
            "contacts": self._list_contacts(),
            "tokens": [_public_token(t) for t in self.state["tokens"]],
            "pairing": {
                "active_codes": len(self._pair_codes),
                "ttl_s": PAIR_CODE_TTL_S,
                "max": MAX_PAIR_CODES,
            },
            "webhooks": self._list_webhooks(),
            "webhook_log": list(self._webhook_log),
            "events": recent,
            "event_generation": self.generation,
            "event_seq": self.event_seq,
            "events_retained": len(self.events),
            "events_dropped": self.event_dropped,
            "device": self._diagnostics(),
            "radio": dict(values, text=_radio_text(values)),
            "openapi": "/api/v1/openapi.json",
            "limits": {
                "max_tokens": MAX_TOKENS,
                "max_webhooks": MAX_WEBHOOKS,
                "max_events": MAX_EVENTS,
                "max_body": MAX_BODY,
                "pair_code_ttl_s": PAIR_CODE_TTL_S,
                "scopes": list(SCOPES),
                "event_types": list(EVENT_TYPES),
            },
            "webui_auth": auth.required(),
        }

    def apply_radio(self, data):
        cfg = radio.config()
        freq_khz = http.want_int(data, "freq_khz", min=150000, max=2500000)
        freq_mhz = http.want_float(data, "freq_mhz", min=150.0, max=2500.0)
        if freq_mhz is not None:
            freq_khz = int(round(freq_mhz * 1000))
        if freq_khz is not None:
            cfg.freq_khz.set(freq_khz)
        for key, field, lo, hi in (
            ("bw_hz", cfg.bw_hz, 7000, 500000),
            ("sf", cfg.sf, 5, 12),
            ("cr", cfg.cr, 5, 8),
            ("tx_power", cfg.tx_power, -9, 22),
            ("preamble", cfg.preamble, 0, 65535),
        ):
            value = http.want_int(data, key, min=lo, max=hi)
            if value is not None:
                field.set(value)
        return {"ok": True, "radio": _radio_values(), "restart_required": False}

    # -- HTTP dispatch -----------------------------------------------------

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        token = self._token_from(headers or {})
        fresh = auth.refresh_session(token) if token and auth.required() else None
        if not fresh:
            return result
        if len(result) == 4 and "Set-Cookie" in result[3]:
            return result
        extra = self._session_headers(fresh)
        if len(result) == 4:
            merged = dict(result[3])
            merged.update(extra)
            return result[0], result[1], result[2], merged
        return result[0], result[1], result[2], extra

    def _api_dispatch(self, method, path_only, query, body, headers):
        try:
            if method == "POST" and path_only == "/api/v1/pair":
                data = http.parse_json_body(body)
                result = self.pair(data)
                return http.json_response(200, result)
            if method == "GET" and path_only == "/api/v1/openapi.json":
                return http.json_response(200, openapi_doc.build(self.port))
            if path_only == "/api/v1/status":
                if method != "GET":
                    return http.json_response(405, {"error": "method not allowed"})
                token = self._require_scope(headers, "read")
                return http.json_response(200, self.status(token))
            token = self._authenticate_bearer(headers)
            if path_only == "/api/v1/preferences":
                if method == "GET":
                    self._require_scope(headers, "read")
                    return http.json_response(200, self.get_preferences())
                if method == "PUT":
                    self._require_scope(headers, "manage")
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.set_preferences(data))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/v1/channels":
                if method == "GET":
                    self._require_scope(headers, "read")
                    return http.json_response(200, {"channels": self._list_channels()})
                if method == "POST":
                    self._require_scope(headers, "manage")
                    data = http.parse_json_body(body)
                    return http.json_response(201, self.add_channel(data))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only.startswith("/api/v1/channels/"):
                if method == "DELETE":
                    self._require_scope(headers, "manage")
                    name = _unquote(path_only[len("/api/v1/channels/"):])
                    return http.json_response(200, self.remove_channel(name))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/v1/contacts":
                if method == "GET":
                    self._require_scope(headers, "read")
                    return http.json_response(200, {"contacts": self._list_contacts()})
                if method == "POST":
                    self._require_scope(headers, "manage")
                    data = http.parse_json_body(body)
                    return http.json_response(201, self.add_contact(data))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only.startswith("/api/v1/contacts/"):
                if method == "DELETE":
                    self._require_scope(headers, "manage")
                    ref = _unquote(path_only[len("/api/v1/contacts/"):])
                    return http.json_response(200, self.remove_contact(ref))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/v1/messages":
                if method != "POST":
                    return http.json_response(405, {"error": "method not allowed"})
                self._require_scope(headers, "send")
                data = http.parse_json_body(body)
                return http.json_response(200, self.send_message(data, token=token))
            if path_only == "/api/v1/events":
                if method != "GET":
                    return http.json_response(405, {"error": "method not allowed"})
                self._require_scope(headers, "read")
                try:
                    since = int(query.get("since", 0) or 0)
                except Exception:
                    raise ValueError("since must be an integer")
                try:
                    limit = int(query.get("limit", 64) or 64)
                except Exception:
                    raise ValueError("limit must be an integer")
                return http.json_response(200, self.events_batch(since, limit))
            if path_only == "/api/v1/events/stream":
                return http.json_response(405, {"error": "use the SSE stream endpoint"})
            return http.json_response(404, {"error": "not found: " + path_only})
        except _Forbidden as exc:
            return http.json_response(403, {"error": str(exc)})
        except _AuthError as exc:
            return (
                401,
                "application/json",
                json.dumps({"error": str(exc)}).encode(),
                {"WWW-Authenticate": 'Bearer realm="mcmpy"'},
            )
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except _Conflict as exc:
            return http.json_response(409, {"error": str(exc)})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def _dispatch(self, method, path, body=b"", headers=None):
        method = (method or "GET").upper()
        path_only, query = http.split_path(path)
        if path_only.startswith("/api/v1/"):
            return self._api_dispatch(method, path_only, query, body, headers)
        response = self._static.response(method, path_only, headers)
        if response is not None:
            return response
        try:
            if path_only == "/api/session":
                if method == "GET":
                    return http.json_response(200, self.session_status(headers))
                if method == "POST":
                    data = http.parse_json_body(body)
                    result = self.session_login(data)
                    return http.json_response(
                        200, result, headers=self._session_headers(result.get("token"))
                    )
                if method == "DELETE":
                    headers_out = {
                        "Set-Cookie": http.clear_cookie_header(auth.cookie_name)
                    }
                    return http.json_response(
                        200, self.session_logout(headers), headers=headers_out
                    )
                return http.json_response(405, {"error": "method not allowed"})
            if not self._authorized(headers):
                return 401, "application/json", UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                return http.json_response(200, self.snapshot())
            if method == "POST" and path_only == "/api/settings":
                data = http.parse_json_body(body)
                return http.json_response(200, self.update_settings(data))
            if method == "POST" and path_only == "/api/radio":
                data = http.parse_json_body(body)
                return http.json_response(200, self.apply_radio(data))
            if method == "POST" and path_only == "/api/pairing":
                data = http.parse_json_body(body)
                return http.json_response(200, self.create_pairing_code(data))
            if method == "POST" and path_only == "/api/tokens":
                data = http.parse_json_body(body)
                return http.json_response(200, self.create_token(data))
            if path_only.startswith("/api/tokens/"):
                token_id = path_only[len("/api/tokens/"):]
                if method == "DELETE":
                    return http.json_response(200, self.revoke_token(token_id))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/channels":
                if method == "POST":
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.add_channel(data))
                if method == "DELETE":
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.remove_channel(data.get("name", "")))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/contacts":
                if method == "POST":
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.add_contact(data))
                if method == "DELETE":
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.remove_contact(data.get("pubkey", "")))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only == "/api/webhooks":
                if method == "GET":
                    return http.json_response(200, {"webhooks": self._list_webhooks()})
                if method == "POST":
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.create_webhook(data))
                return http.json_response(405, {"error": "method not allowed"})
            if path_only.startswith("/api/webhooks/"):
                hook_id = path_only[len("/api/webhooks/"):]
                if method in ("POST", "PUT"):
                    data = http.parse_json_body(body)
                    return http.json_response(200, self.update_webhook(hook_id, data))
                if method == "DELETE":
                    return http.json_response(200, self.delete_webhook(hook_id))
                return http.json_response(405, {"error": "method not allowed"})
            if method == "POST" and path_only == "/api/manager":
                self.pending_reboot = True
                self.pending_manager = True
                return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except _AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except _Conflict as exc:
            return http.json_response(409, {"error": str(exc)})
        except _Forbidden as exc:
            return http.json_response(403, {"error": str(exc)})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        if to_manager:
            try:
                from mcmpy import _apps

                _apps.request_manager_boot(reset=False)
            except Exception:
                pass
        self.reset_fn()


def allowed_event(kind, data, settings):
    if kind in ("message", "message_sent"):
        if data.get("kind") == "channel":
            return data.get("channel") in settings.get("expose_channels", [])
        if data.get("kind") == "dm":
            return bool(settings.get("allow_dms"))
    return True


def _now_epoch():
    try:
        return int(clock.now_seconds())
    except Exception:
        return 0


def make_bridge(
    state_path=None,
    node=None,
    reset_fn=None,
    port=BRIDGE_PORT,
    asset_dir=None,
    app=None,
    post_fn=None,
    clock_valid_fn=None,
):
    path = state_path or _state_path(app)
    if node is None:
        node = mesh.Companion("bridge", port=None, ble=False)
    return BridgeManager(
        _load_state(path),
        path,
        node,
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
        post_fn=post_fn,
        clock_valid_fn=clock_valid_fn,
    )


# -- HTTP server and app lifecycle ---------------------------------------------


async def handle_client(manager, reader, writer):
    async def _stream(method, path, headers, w):
        path_only, query = http.split_path(path)
        if not (method == "GET" and path_only == "/api/v1/events/stream"):
            return False
        if not manager._authorized_bearer(headers):
            await http.write_response(
                w, 401, "application/json",
                b'{"error":"bearer token required"}',
                headers={"WWW-Authenticate": 'Bearer realm="mcmpy"'},
            )
            return True
        try:
            since = int(query.get("since", 0) or 0)
        except Exception:
            since = 0
        await http.stream_events(w, manager.events_after, since)
        return True

    async def _on_close():
        if manager.pending_reboot:
            try:
                await asyncio.sleep(1)
            except Exception:
                pass
            manager.reboot_now()

    await http.handle_client(
        manager.dispatch,
        reader,
        writer,
        max_body=MAX_BODY,
        stream=_stream,
        on_close=_on_close,
    )


async def start_web(manager):
    if asyncio is None:
        print("mcmpy Bridge: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Bridge: WiFi start failed (%s)" % (exc,))
    handler = lambda r, w: handle_client(manager, r, w)
    if manager.app is not None:
        server = await manager.app.start_server("0.0.0.0", manager.port, handler)
    else:
        server = await asyncio.start_server(handler, "0.0.0.0", manager.port)
    try:
        status = net.wifi_status()
        sta = status.get("sta") or {}
        ap = status.get("ap") or {}
        shown_ip = (
            (sta.get("ip") if sta.get("connected") else "")
            or ap.get("ip")
            or sta.get("ip")
            or "?"
        )
        print(
            "mcmpy Bridge ready: http://%s:%d/ (WiFi %s)"
            % (shown_ip, manager.port, status.get("mode", "off"))
        )
    except Exception:
        print("mcmpy Bridge ready on port %d" % manager.port)
    return server


def setup(app):
    node = app.Companion("bridge", port=None, ble=False)
    manager = make_bridge(asset_dir=app.app_dir, app=app, node=node)

    @app.boot
    async def start_bridge():
        await start_web(manager)
        await manager.start()

    @app.shutdown
    async def stop_bridge():
        await manager.stop()

    return manager
