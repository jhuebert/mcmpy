# mcmpy Weather app: Open-Meteo forecasts, wx channel commands and NWS alerts.
#
# Owns one headless Companion, a persisted settings document and a bounded
# in-process fetch worker. Network fetches are async and never block the radio
# loop. Forecast and geocode caches, alert dedupe state, the job queue and
# activity are RAM-only. Settings and node identity/channels persist under the
# app config directory. Internet failures are recorded and retried without
# channel spam; stale data is never posted.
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
from mcmpy import auth, clock, filtering as flt, http, net, radio, storage

from . import weather_format as fmt

APP_ID = "weather"
APP_NAME = "Weather"
APP_VERSION = "1.0.0"
WEATHER_PORT = 8700
MAX_BODY = 65536
STATE_VERSION = 1
MIN_VALID_TIME = 1735689600

MAX_CHANNELS = 255
MAX_NAME_BYTES = 31
MAX_LOCATION_QUERY = 80
MAX_ACTIVITY = 32
MAX_JOBS = 8
MAX_GEOCODE_CACHE = 16
MAX_FORECAST_CACHE = 16
MAX_ALERT_SEEN = 128
MAX_SENDER_TIMES = 128

SCHEDULE_INTERVAL_MIN = 300
SCHEDULE_INTERVAL_MAX = 86400
ALERT_INTERVAL_MIN = 120
ALERT_INTERVAL_MAX = 3600
DEFAULT_SCHEDULE_INTERVAL = 3600
DEFAULT_ALERT_INTERVAL = 300
CACHE_TTL_S = 600
GEOCODE_TTL_MS = 86400000
COMMAND_COOLDOWN_S = 20
FETCH_TIMEOUT_MS = 12000
ALERT_BASELINE_DELAY_MS = 3000

WIRE_MESSAGE_BYTES = 160

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"

UNITS = ("metric", "imperial")
SEVERITIES = ("Extreme", "Severe", "Moderate", "Minor", "Unknown")

SESSION_HEADER = "x-mcmpy-session"
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
AUTH_RETRY_MS = 30000
ASSET_DIR = "/weather"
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
    pass


class _Conflict(Exception):
    pass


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
        if code == 0 or (code < 32 and ch not in "\t") or code == 127:
            raise ValueError("%s contains a control character" % label)
    return text


def _clean_name(value, label, max_bytes=MAX_NAME_BYTES):
    text = _clean_text(value, label, max_bytes)
    if _utf8_len(text) > max_bytes:
        raise ValueError("%s is longer than %d bytes" % (label, max_bytes))
    if ":" in text:
        raise ValueError("%s must not contain ':'" % label)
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


def _hex_bytes(value, label, length=None):
    text = str(value or "").strip().replace(" ", "").replace(":", "")
    if not text:
        raise ValueError("%s is required" % label)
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


def _ring_append(items, item, limit):
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _sleep_ms(ms):
    if hasattr(asyncio, "sleep_ms"):
        return asyncio.sleep_ms(ms)
    return asyncio.sleep(ms / 1000.0)


def _mono_ms():
    if hasattr(time, "ticks_ms"):
        return int(time.ticks_ms())
    return int(time.monotonic() * 1000)


def _clock_valid():
    try:
        return int(clock.now_seconds()) >= MIN_VALID_TIME
    except Exception:
        return False


def _now_epoch():
    try:
        return int(clock.now_seconds())
    except Exception:
        return 0


def _url_quote(text):
    out = []
    for byte in str(text).encode("utf-8"):
        ch = chr(byte)
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "-._~":
            out.append(ch)
        else:
            out.append("%%%02X" % byte)
    return "".join(out)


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


def _wifi_info():
    try:
        status = net.wifi_status() or {}
    except Exception:
        status = {}
    return {
        "mode": status.get("mode") or "unavailable",
        "configured_mode": status.get("configured_mode"),
        "fallback": bool(status.get("fallback")),
        "sta": dict(status.get("sta") or {}),
        "ap": dict(status.get("ap") or {}),
    }


def _clean_error(exc):
    text = "%s: %s" % (type(exc).__name__, exc)
    if len(text) > 180:
        text = text[:177] + "..."
    return text


def _default_reset():
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


# -- persistence ---------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/weather/state.json"


def _default_settings():
    return {
        "name": "Weather",
        "sender_name": "Weather",
        "channel": "",
        "location_query": "",
        "units": "metric",
        "commands_enabled": True,
        "error_replies": True,
        "schedule_enabled": False,
        "schedule_interval_s": DEFAULT_SCHEDULE_INTERVAL,
        "quiet_enabled": False,
        "quiet_start": 22,
        "quiet_end": 7,
        "alerts_enabled": False,
        "alerts_channel": "",
        "alert_interval_s": DEFAULT_ALERT_INTERVAL,
        "alert_severities": ["Extreme", "Severe"],
    }


def _default_state():
    return {
        "version": STATE_VERSION,
        "settings": _default_settings(),
    }


def _normalize_severities(raw):
    if not isinstance(raw, list):
        return ["Extreme", "Severe"]
    out = []
    wanted = {s.lower(): s for s in SEVERITIES}
    for item in raw:
        if not isinstance(item, str):
            continue
        canonical = wanted.get(item.strip().lower())
        if canonical and canonical not in out:
            out.append(canonical)
    if not out:
        return ["Extreme", "Severe"]
    return out


def _normalize_settings(doc):
    settings = _default_settings()
    if not isinstance(doc, dict):
        return settings
    for key in ("name", "sender_name"):
        value = doc.get(key)
        if isinstance(value, str) and value.strip():
            try:
                settings[key] = _clean_name(value, key)
            except ValueError:
                pass
    for key in ("channel", "alerts_channel"):
        value = doc.get(key)
        if isinstance(value, str):
            settings[key] = value.strip()[:MAX_NAME_BYTES]
    value = doc.get("location_query")
    if isinstance(value, str):
        settings["location_query"] = value.strip()[:MAX_LOCATION_QUERY]
    if doc.get("units") in UNITS:
        settings["units"] = doc["units"]
    for key in (
        "commands_enabled", "error_replies", "schedule_enabled",
        "quiet_enabled", "alerts_enabled",
    ):
        if isinstance(doc.get(key), bool):
            settings[key] = doc[key]
    settings["schedule_interval_s"] = _normalize_int(
        doc.get("schedule_interval_s"), DEFAULT_SCHEDULE_INTERVAL,
        SCHEDULE_INTERVAL_MIN, SCHEDULE_INTERVAL_MAX,
    )
    settings["alert_interval_s"] = _normalize_int(
        doc.get("alert_interval_s"), DEFAULT_ALERT_INTERVAL,
        ALERT_INTERVAL_MIN, ALERT_INTERVAL_MAX,
    )
    settings["quiet_start"] = _normalize_int(doc.get("quiet_start"), 22, 0, 23)
    settings["quiet_end"] = _normalize_int(doc.get("quiet_end"), 7, 0, 23)
    settings["alert_severities"] = _normalize_severities(doc.get("alert_severities"))
    return settings


def _normalize_int(value, default, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < lo or value > hi:
        return default
    return value


def _normalize_state(doc):
    state = _default_state()
    if isinstance(doc, dict):
        state["settings"] = _normalize_settings(doc.get("settings"))
    return state


def _load_state(path):
    doc = storage.load_json(path, None)
    if not isinstance(doc, dict):
        return _default_state()
    return _normalize_state(doc)


def _save_state(path, state):
    storage.save_json(path, state)


class WeatherManager:
    """Owns weather settings, caches, command jobs, worker and web API."""

    def __init__(
        self,
        state,
        state_path,
        node,
        reset_fn=None,
        port=WEATHER_PORT,
        asset_dir=None,
        app=None,
        get_json=None,
    ):
        self.state = _normalize_state(state)
        self.state_path = state_path
        self.node = node
        self.app = app
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        self.get_json = get_json or net.http_get_json

        try:
            channels = node.channels()
            if len(channels) == 1 and str(channels[0].name) == "Public":
                psks = node.runtime._channel_psks()
                default_psk = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
                if psks.get("Public") == default_psk:
                    node.remove_channel("Public")
            changed = False
            settings = self.state["settings"]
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

        self.jobs = []
        self.activity = []
        self.geocode_cache = {}
        self.forecast_cache = {}
        self.alert_seen = []
        self.alert_initialized = False
        self._last_offset_s = 0
        self._sender_times = {}
        self._status = {
            "state": "idle",
            "last_attempt": 0,
            "last_success": 0,
            "last_error": "",
            "last_weather": "",
            "last_message": "",
            "last_geocode": "",
            "last_alert_check": 0,
            "last_alert_error": "",
            "last_alert_sent": 0,
            "alert_initialized": False,
            "jobs_dropped": 0,
            "worker": "stopped",
        }
        self._running = False
        self._task = None
        self._next_schedule_ms = 0
        self._next_alert_ms = 0
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self._listeners = []
        self.pending_reboot = False
        self.pending_manager = False
        if hasattr(node, "listen"):
            try:
                self._listeners.append(
                    node.listen(flt.Events.MESSAGE, self._on_message_event)
                )
            except Exception:
                pass
        self._reset_timers(initial=True)

    # -- lifecycle ---------------------------------------------------------

    def _create_task(self, coro):
        if self.app is not None:
            return self.app.create_task(coro)
        if asyncio is None:
            return None
        try:
            return asyncio.ensure_future(coro)
        except AttributeError:
            return asyncio.create_task(coro)

    async def start(self):
        if asyncio is None or self._running:
            return
        self._running = True
        self._status["worker"] = "running"
        self._task = self._create_task(self._worker())

    async def stop(self):
        self._running = False
        self._status["worker"] = "stopped"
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

    async def _worker(self):
        while self._running:
            try:
                await self.tick()
            except Exception as exc:
                self._status["last_error"] = _clean_error(exc)
            await _sleep_ms(300)

    def _reset_timers(self, initial=False, schedule_changed=True, alert_changed=True):
        settings = self.state["settings"]
        now = _mono_ms()
        if schedule_changed:
            if (
                settings["schedule_enabled"]
                and settings["channel"]
                and settings["location_query"]
            ):
                self._next_schedule_ms = now + int(settings["schedule_interval_s"]) * 1000
            else:
                self._next_schedule_ms = 0
        if alert_changed:
            if (
                settings["alerts_enabled"]
                and settings["location_query"]
                and self._alert_channel()
            ):
                delay = ALERT_BASELINE_DELAY_MS if initial else int(settings["alert_interval_s"]) * 1000
                self._next_alert_ms = now + delay
            else:
                self._next_alert_ms = 0

    def _clock_valid(self):
        return _clock_valid()

    def _alert_channel(self):
        settings = self.state["settings"]
        return settings["alerts_channel"] or settings["channel"]

    def _has_job(self, kind):
        for job in self.jobs:
            if job.get("kind") == kind:
                return True
        return False

    def _queue_job(self, job):
        if len(self.jobs) >= MAX_JOBS:
            self._status["jobs_dropped"] = int(self._status.get("jobs_dropped", 0)) + 1
            self._record_activity({
                "kind": job.get("kind", "job"),
                "outcome": "queue_full",
                "channel": job.get("channel", ""),
                "query": job.get("query", ""),
            })
            return False
        self.jobs.append(job)
        return True

    async def tick(self):
        now = _mono_ms()
        settings = self.state["settings"]
        if (
            settings["schedule_enabled"]
            and self._next_schedule_ms
            and now >= self._next_schedule_ms
            and settings["channel"]
            and settings["location_query"]
            and not self._has_job("schedule")
        ):
            self._next_schedule_ms = now + int(settings["schedule_interval_s"]) * 1000
            self._queue_job({"kind": "schedule", "manual": False})
        if (
            settings["alerts_enabled"]
            and self._next_alert_ms
            and now >= self._next_alert_ms
            and settings["location_query"]
            and self._alert_channel()
            and not self._has_job("alerts")
        ):
            self._next_alert_ms = now + int(settings["alert_interval_s"]) * 1000
            self._queue_job({"kind": "alerts", "manual": False})
        if self.jobs:
            job = self.jobs.pop(0)
            await self._process_job(job)

    async def process_pending(self):
        while self.jobs:
            await self._process_job(self.jobs.pop(0))

    # -- node helpers ------------------------------------------------------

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
        return {"ok": True, "channels": self._list_channels()}

    def remove_channel(self, name):
        name = _clean_channel_name(name)
        if name not in self._channel_names():
            raise KeyError("channel not found")
        try:
            self.node.remove_channel(name)
        except Exception as exc:
            raise ValueError("could not remove channel: %s" % (exc,))
        self._save_node()
        settings = self.state["settings"]
        changed = False
        if settings["channel"] == name:
            settings["channel"] = ""
            changed = True
        if settings["alerts_channel"] == name:
            settings["alerts_channel"] = ""
            changed = True
        if changed:
            self._persist()
            self._reset_timers()
        return {"ok": True, "channels": self._list_channels()}

    # -- settings and snapshots --------------------------------------------

    def _persist(self):
        try:
            _save_state(self.state_path, self.state)
        except Exception:
            pass

    def _validate_settings(self, data):
        old = self.state["settings"]
        settings = dict(old)
        for key in ("name", "sender_name"):
            if key in data:
                settings[key] = _clean_name(data.get(key), key)
        if "channel" in data:
            value = data.get("channel")
            if not isinstance(value, str):
                raise ValueError("channel must be a string")
            value = value.strip()
            if value and value not in self._channel_names():
                raise ValueError("channel %r does not exist" % (value,))
            settings["channel"] = value
        if "alerts_channel" in data:
            value = data.get("alerts_channel")
            if not isinstance(value, str):
                raise ValueError("alerts_channel must be a string")
            value = value.strip()
            if value and value not in self._channel_names():
                raise ValueError("alerts_channel %r does not exist" % (value,))
            settings["alerts_channel"] = value
        if "location_query" in data:
            value = data.get("location_query")
            if not isinstance(value, str):
                raise ValueError("location_query must be a string")
            value = value.strip()
            if len(value) > MAX_LOCATION_QUERY:
                raise ValueError("location_query is too long (max %d characters)" % MAX_LOCATION_QUERY)
            for ch in value:
                code = ord(ch)
                if code == 0 or code < 32 or code == 127:
                    raise ValueError("location_query contains a control character")
            settings["location_query"] = value
        if "units" in data:
            if data.get("units") not in UNITS:
                raise ValueError("units must be metric or imperial")
            settings["units"] = data["units"]
        for key in (
            "commands_enabled", "error_replies", "schedule_enabled",
            "quiet_enabled", "alerts_enabled",
        ):
            if key in data:
                value = _bool_value(data, key)
                settings[key] = bool(value)
        if "schedule_interval_s" in data:
            settings["schedule_interval_s"] = _int_value(
                data, "schedule_interval_s", settings["schedule_interval_s"],
                SCHEDULE_INTERVAL_MIN, SCHEDULE_INTERVAL_MAX,
            )
        if "alert_interval_s" in data:
            settings["alert_interval_s"] = _int_value(
                data, "alert_interval_s", settings["alert_interval_s"],
                ALERT_INTERVAL_MIN, ALERT_INTERVAL_MAX,
            )
        for key in ("quiet_start", "quiet_end"):
            if key in data:
                settings[key] = _int_value(data, key, settings[key], 0, 23)
        if "alert_severities" in data:
            raw = data.get("alert_severities")
            if not isinstance(raw, list) or not raw:
                raise ValueError("alert_severities must be a non-empty list")
            canonical = []
            wanted = {s.lower(): s for s in SEVERITIES}
            for item in raw:
                if not isinstance(item, str):
                    raise ValueError("alert_severities contains an unknown severity")
                match = wanted.get(item.strip().lower())
                if match is None:
                    raise ValueError("alert_severities contains an unknown severity")
                if match not in canonical:
                    canonical.append(match)
            settings["alert_severities"] = canonical
        if settings["schedule_enabled"] and not settings["channel"]:
            raise ValueError("schedule channel is required when scheduling is enabled")
        if settings["schedule_enabled"] and not settings["location_query"]:
            raise ValueError("location is required when scheduling is enabled")
        if settings["alerts_enabled"] and not settings["location_query"]:
            raise ValueError("location is required when alerts are enabled")
        if settings["alerts_enabled"] and not (settings["alerts_channel"] or settings["channel"]):
            raise ValueError("alerts channel or schedule channel is required when alerts are enabled")
        return settings

    def update_settings(self, data):
        old = self.state["settings"]
        settings = self._validate_settings(data)
        self.state["settings"] = settings
        if settings["name"] != old["name"]:
            try:
                self.node.name(settings["name"])
                self._save_node()
            except Exception as exc:
                raise ValueError("could not rename node: %s" % (exc,))
        reset_alerts = (
            settings["location_query"] != old["location_query"]
            or settings["alert_severities"] != old["alert_severities"]
            or settings["alerts_channel"] != old["alerts_channel"]
            or settings["channel"] != old["channel"]
            or (settings["alerts_enabled"] and not old["alerts_enabled"])
        )
        if reset_alerts:
            self.alert_initialized = False
            self.alert_seen = []
            self._status["alert_initialized"] = False
        schedule_changed = (
            settings["schedule_enabled"] != old["schedule_enabled"]
            or settings["schedule_interval_s"] != old["schedule_interval_s"]
            or settings["channel"] != old["channel"]
            or settings["location_query"] != old["location_query"]
        )
        alert_changed = (
            settings["alerts_enabled"] != old["alerts_enabled"]
            or settings["alert_interval_s"] != old["alert_interval_s"]
            or settings["alerts_channel"] != old["alerts_channel"]
            or settings["channel"] != old["channel"]
            or settings["location_query"] != old["location_query"]
        )
        self._persist()
        self._reset_timers(
            initial=reset_alerts,
            schedule_changed=schedule_changed,
            alert_changed=alert_changed,
        )
        return {"ok": True, "settings": self._public_settings()}

    def _public_settings(self):
        return dict(self.state["settings"])

    def queue_post_now(self):
        settings = self.state["settings"]
        if not settings["location_query"]:
            raise ValueError("set a location first")
        if not settings["channel"]:
            raise ValueError("set a channel first")
        if not self._channel_exists(settings["channel"]):
            raise ValueError("configured channel no longer exists")
        if not self._queue_job({"kind": "schedule", "manual": True}):
            raise ValueError("weather queue is full")
        return {"ok": True, "queued": True}

    def queue_alert_check(self):
        settings = self.state["settings"]
        if not settings["alerts_enabled"]:
            raise ValueError("alerts are disabled")
        if not settings["location_query"]:
            raise ValueError("set a location first")
        if not self._alert_channel():
            raise ValueError("set an alerts channel first")
        if not self._queue_job({"kind": "alerts", "manual": True}):
            raise ValueError("weather queue is full")
        return {"ok": True, "queued": True}

    def _channel_exists(self, name):
        return name in self._channel_names()

    # -- activity and status -----------------------------------------------

    def _record_activity(self, entry):
        item = dict(entry)
        item["epoch"] = _now_epoch()
        _ring_append(self.activity, item, MAX_ACTIVITY)
        return item

    def _ms_until(self, target):
        if not target:
            return None
        remaining = int(target) - _mono_ms()
        if remaining < 0:
            return 0
        return (remaining + 999) // 1000

    def _public_status(self):
        out = dict(self._status)
        out["next_schedule_in_s"] = self._ms_until(self._next_schedule_ms)
        out["next_alert_in_s"] = self._ms_until(self._next_alert_ms)
        out["pending_jobs"] = len(self.jobs)
        out["geocode_cache"] = len(self.geocode_cache)
        out["forecast_cache"] = len(self.forecast_cache)
        out["clock_synced"] = _clock_valid()
        return out

    # -- message handling --------------------------------------------------

    def _on_message_event(self, ctx):
        try:
            self.handle_message(ctx.source)
        except Exception as exc:
            self._status["last_error"] = _clean_error(exc)

    def handle_message(self, msg):
        if getattr(msg, "kind", "") != "channel":
            return None
        settings = self.state["settings"]
        if not settings["commands_enabled"]:
            return None
        sender = str(getattr(msg, "sender", "") or "").strip()
        if not sender or sender == settings["sender_name"]:
            return None
        try:
            if sender == self.node.name():
                return None
        except Exception:
            pass
        text = str(getattr(msg, "text", "") or "").strip()
        if not text:
            return None
        lower = text.lower()
        if not (lower == "wx" or lower.startswith("wx ")):
            return None
        channel = str(getattr(msg, "channel_name", "") or "")
        if not channel:
            return None
        query = text[2:].strip()
        if query.lower() in ("help", "?"):
            query = ""
        elif not query:
            query = settings["location_query"]
        if query:
            if len(query) > MAX_LOCATION_QUERY:
                return None
            for ch in query:
                code = ord(ch)
                if code == 0 or code < 32 or code == 127:
                    return None
            job = {
                "kind": "command",
                "query": query,
                "channel": channel,
                "sender": sender,
                "error_replies": bool(settings["error_replies"]),
            }
        else:
            job = {
                "kind": "help",
                "channel": channel,
                "sender": sender,
            }
        now = _now_epoch()
        last = self._sender_times.get(sender)
        if last is not None and now >= last and now - last < COMMAND_COOLDOWN_S:
            self._record_activity({
                "kind": "command",
                "outcome": "cooldown",
                "channel": channel,
                "sender": sender,
                "query": query,
            })
            return None
        if len(self._sender_times) >= MAX_SENDER_TIMES:
            self._sender_times = {}
        self._sender_times[sender] = now
        self._queue_job(job)
        return job

    # -- fetch helpers -----------------------------------------------------

    async def _fetch_json(self, url, headers=None):
        doc = await self.get_json(
            url,
            headers=headers,
            timeout_ms=FETCH_TIMEOUT_MS,
            verify_tls=True,
        )
        if not isinstance(doc, dict):
            raise ValueError("response is not a JSON object")
        return doc

    async def _geocode(self, query):
        key = str(query).strip().lower()
        if not key:
            raise ValueError("location is required")
        cached = self.geocode_cache.get(key)
        now = _mono_ms()
        if cached is not None and _elapsed(now, cached.get("at", 0)) < GEOCODE_TTL_MS:
            return cached["geo"]
        url = "%s?name=%s&count=1&language=en&format=json" % (
            GEOCODE_URL,
            _url_quote(query),
        )
        doc = await self._fetch_json(url)
        geo = fmt.parse_geocode(doc)
        if len(self.geocode_cache) >= MAX_GEOCODE_CACHE:
            self.geocode_cache = {}
        self.geocode_cache[key] = {"geo": geo, "at": now}
        self._status["last_geocode"] = geo["label"]
        return geo

    async def _forecast(self, geo, units):
        key = "%.4f,%.4f|%s" % (geo["latitude"], geo["longitude"], units)
        now = _mono_ms()
        cached = self.forecast_cache.get(key)
        if cached is not None and _elapsed(now, cached.get("at", 0)) < CACHE_TTL_S * 1000:
            return cached["doc"]
        url = (
            "%s?latitude=%.4f&longitude=%.4f"
            "&current=temperature_2m,weather_code,precipitation_probability,wind_speed_10m"
            "&daily=weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max&timezone=auto&forecast_days=3"
            % (FORECAST_URL, geo["latitude"], geo["longitude"])
        )
        if units == "imperial":
            url += "&temperature_unit=fahrenheit&wind_speed_unit=mph&precipitation_unit=inch"
        doc = await self._fetch_json(url)
        if len(self.forecast_cache) >= MAX_FORECAST_CACHE:
            self.forecast_cache = {}
        self.forecast_cache[key] = {"doc": doc, "at": now}
        try:
            offset = doc.get("utc_offset_seconds")
            if isinstance(offset, (int, float)) and not isinstance(offset, bool):
                self._last_offset_s = int(offset)
        except Exception:
            pass
        return doc

    def _max_body_bytes(self, sender_name):
        prefix = ("%s: " % sender_name).encode("utf-8")
        room = WIRE_MESSAGE_BYTES - len(prefix)
        if room < 24:
            raise ValueError("sender name leaves too little room for a weather message")
        return room

    def _format_forecast(self, geo, doc, settings):
        room = self._max_body_bytes(settings["sender_name"])
        return fmt.render_forecast(geo["label"], doc, settings["units"], room)

    def _send(self, channel, text, sender_name=None):
        settings = self.state["settings"]
        sender = sender_name or settings["sender_name"]
        if not channel or not self._channel_exists(channel):
            return False
        try:
            room = self._max_body_bytes(sender)
            body = fmt.fit_bytes(text, room)
            if not body:
                return False
            result = self.node.send_channel_message(channel, body, sender_name=sender)
            return bool(getattr(result, "success", result))
        except Exception:
            return False

    def _in_quiet_hours(self, settings, offset_s=None):
        if not settings["quiet_enabled"]:
            return False
        start = int(settings["quiet_start"])
        end = int(settings["quiet_end"])
        if start == end:
            return False
        offset = self._last_offset_s if offset_s is None else offset_s
        hour = ((_now_epoch() + int(offset)) % 86400) // 3600
        if start < end:
            return start <= hour < end
        return hour >= start or hour < end

    # -- job processing ----------------------------------------------------

    async def _process_job(self, job):
        kind = job.get("kind")
        if kind == "help":
            await self._run_help_job(job)
        elif kind == "command":
            await self._run_command_job(job)
        elif kind == "schedule":
            await self._run_schedule_job(job)
        elif kind == "alerts":
            await self._run_alerts_job(job)

    async def _run_help_job(self, job):
        channel = job.get("channel", "")
        text = "Send wx city or zip for current weather"
        settings = self.state["settings"]
        sent = self._send(channel, text, settings["sender_name"])
        self._record_activity({
            "kind": "command",
            "outcome": "help" if sent else "error",
            "channel": channel,
            "sender": job.get("sender", ""),
            "text": text if sent else "",
        })

    async def _run_command_job(self, job):
        settings = self.state["settings"]
        channel = job.get("channel", "")
        query = job.get("query", "")
        sender = job.get("sender", "")
        if not self._clock_valid():
            await self._command_failed(job, ValueError("clock is not synchronised"))
            return
        self._status["state"] = "fetching"
        self._status["last_attempt"] = _now_epoch()
        try:
            geo = await self._geocode(query)
            doc = await self._forecast(geo, settings["units"])
            text = self._format_forecast(geo, doc, settings)
            if not self._send(channel, text):
                raise ValueError("could not send to channel")
            self._status["state"] = "ok"
            self._status["last_success"] = _now_epoch()
            self._status["last_error"] = ""
            self._status["last_weather"] = geo["label"]
            self._status["last_message"] = text
            self._record_activity({
                "kind": "command",
                "outcome": "sent",
                "channel": channel,
                "sender": sender,
                "query": query,
                "text": text,
            })
        except Exception as exc:
            await self._command_failed(job, exc)

    async def _command_failed(self, job, exc):
        error = _clean_error(exc)
        self._status["state"] = "error"
        self._status["last_attempt"] = _now_epoch()
        self._status["last_error"] = error
        channel = job.get("channel", "")
        sender = job.get("sender", "")
        sent = False
        if job.get("error_replies", True):
            sent = self._send(
                channel, "Weather unavailable", self.state["settings"]["sender_name"]
            )
        self._record_activity({
            "kind": "command",
            "outcome": "error",
            "channel": channel,
            "sender": sender,
            "query": job.get("query", ""),
            "text": "Weather unavailable" if sent else "",
            "error": error,
        })

    async def _run_schedule_job(self, job):
        settings = self.state["settings"]
        channel = settings["channel"]
        query = settings["location_query"]
        manual = bool(job.get("manual"))
        if not channel or not query:
            self._record_activity({
                "kind": "schedule", "outcome": "skipped", "channel": channel,
                "error": "channel or location not configured",
            })
            return
        if not self._clock_valid():
            self._status["state"] = "error"
            self._status["last_error"] = "clock is not synchronised"
            self._record_activity({
                "kind": "schedule", "outcome": "error", "channel": channel,
                "query": query, "error": self._status["last_error"],
            })
            return
        self._status["state"] = "fetching"
        self._status["last_attempt"] = _now_epoch()
        try:
            geo = await self._geocode(query)
            doc = await self._forecast(geo, settings["units"])
            offset = doc.get("utc_offset_seconds")
            if not isinstance(offset, (int, float)) or isinstance(offset, bool):
                offset = None
            if not manual and self._in_quiet_hours(settings, offset):
                self._record_activity({
                    "kind": "schedule",
                    "outcome": "quiet_hours",
                    "channel": channel,
                    "query": query,
                })
                return
            text = self._format_forecast(geo, doc, settings)
            if not self._send(channel, text):
                raise ValueError("could not send to channel")
            self._status["state"] = "ok"
            self._status["last_success"] = _now_epoch()
            self._status["last_error"] = ""
            self._status["last_weather"] = geo["label"]
            self._status["last_message"] = text
            self._record_activity({
                "kind": "schedule",
                "outcome": "sent",
                "channel": channel,
                "query": query,
                "text": text,
                "manual": manual,
            })
        except Exception as exc:
            error = _clean_error(exc)
            self._status["state"] = "error"
            self._status["last_error"] = error
            self._record_activity({
                "kind": "schedule",
                "outcome": "error",
                "channel": channel,
                "query": query,
                "error": error,
                "manual": manual,
            })

    async def _run_alerts_job(self, job):
        settings = self.state["settings"]
        channel = self._alert_channel()
        query = settings["location_query"]
        if not settings["alerts_enabled"] and not job.get("manual"):
            return
        if not channel or not query:
            self._record_activity({
                "kind": "alerts", "outcome": "skipped", "channel": channel,
                "error": "channel or location not configured",
            })
            return
        if not self._clock_valid():
            self._status["last_alert_error"] = "clock is not synchronised"
            self._record_activity({
                "kind": "alerts", "outcome": "error", "channel": channel,
                "query": query, "error": self._status["last_alert_error"],
            })
            return
        try:
            geo = await self._geocode(query)
            url = "%s?point=%.4f,%.4f" % (
                NWS_ALERTS_URL, geo["latitude"], geo["longitude"]
            )
            doc = await self._fetch_json(
                url,
                headers={
                    "User-Agent": "mcmpy-weather/1.0",
                    "Accept": "application/geo+json",
                },
            )
            alerts = fmt.filter_alerts(doc, settings["alert_severities"])
            self._status["last_alert_check"] = _now_epoch()
            self._status["last_alert_error"] = ""
            if not self.alert_initialized:
                for alert in alerts:
                    self._remember_alert(alert["id"])
                self.alert_initialized = True
                self._status["alert_initialized"] = True
                self._record_activity({
                    "kind": "alerts",
                    "outcome": "baseline",
                    "channel": channel,
                    "query": query,
                    "active": len(alerts),
                })
                return
            new_alerts = [a for a in alerts if a["id"] not in self.alert_seen]
            sent = 0
            sender_name = settings["sender_name"]
            for alert in new_alerts:
                text = fmt.render_alert(alert, self._max_body_bytes(sender_name))
                if not self._send(channel, text, sender_name):
                    raise ValueError("could not send alert to channel")
                self._remember_alert(alert["id"])
                sent += 1
                self._status["last_alert_sent"] = _now_epoch()
                self._record_activity({
                    "kind": "alerts",
                    "outcome": "sent",
                    "channel": channel,
                    "query": query,
                    "text": text,
                    "severity": alert["severity"],
                    "event": alert["event"],
                })
            if not new_alerts:
                self._record_activity({
                    "kind": "alerts",
                    "outcome": "none",
                    "channel": channel,
                    "query": query,
                    "active": len(alerts),
                })
        except Exception as exc:
            error = _clean_error(exc)
            self._status["last_alert_error"] = error
            self._record_activity({
                "kind": "alerts",
                "outcome": "error",
                "channel": channel,
                "query": query,
                "error": error,
            })

    def _remember_alert(self, alert_id):
        if alert_id in self.alert_seen:
            return
        self.alert_seen.append(alert_id)
        while len(self.alert_seen) > MAX_ALERT_SEEN:
            self.alert_seen.pop(0)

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

    def _identity(self):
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

    def snapshot(self):
        values = _radio_values()
        settings = self._public_settings()
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
                "port": self.port,
            },
            "identity": self._identity(),
            "settings": settings,
            "channels": self._list_channels(),
            "status": self._public_status(),
            "activity": list(self.activity),
            "radio": dict(values, text=_radio_text(values)),
            "network": _wifi_info(),
            "limits": {
                "max_channels": MAX_CHANNELS,
                "schedule_interval_min_s": SCHEDULE_INTERVAL_MIN,
                "schedule_interval_max_s": SCHEDULE_INTERVAL_MAX,
                "alert_interval_min_s": ALERT_INTERVAL_MIN,
                "alert_interval_max_s": ALERT_INTERVAL_MAX,
                "units": list(UNITS),
                "severities": list(SEVERITIES),
                "wire_message_bytes": WIRE_MESSAGE_BYTES,
                "max_jobs": MAX_JOBS,
                "max_activity": MAX_ACTIVITY,
                "command_cooldown_s": COMMAND_COOLDOWN_S,
            },
            "auth": self.session_status(),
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

    def _dispatch(self, method, path, body=b"", headers=None):
        method = (method or "GET").upper()
        path_only, query = http.split_path(path)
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
            if method == "POST" and path_only == "/api/channels":
                data = http.parse_json_body(body)
                return http.json_response(200, self.add_channel(data))
            if method == "POST" and path_only == "/api/channels/remove":
                data = http.parse_json_body(body)
                return http.json_response(200, self.remove_channel(data.get("name", "")))
            if method == "POST" and path_only == "/api/post-now":
                return http.json_response(200, self.queue_post_now())
            if method == "POST" and path_only == "/api/alerts/check":
                return http.json_response(200, self.queue_alert_check())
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


def _elapsed(now, earlier):
    if hasattr(time, "ticks_diff"):
        try:
            return int(time.ticks_diff(now, earlier))
        except Exception:
            pass
    return int(now - earlier)


def make_weather(
    state_path=None,
    node=None,
    reset_fn=None,
    port=WEATHER_PORT,
    asset_dir=None,
    app=None,
    get_json=None,
):
    path = state_path or _state_path(app)
    if node is None:
        node = mesh.Companion("weather", port=None, ble=False)
    return WeatherManager(
        _load_state(path),
        path,
        node,
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
        get_json=get_json,
    )


# -- HTTP server and app lifecycle ---------------------------------------------


async def handle_client(manager, reader, writer):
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
        on_close=_on_close,
    )


async def start_web(manager):
    if asyncio is None:
        print("mcmpy Weather: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Weather: WiFi start failed (%s)" % (exc,))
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
            "mcmpy Weather ready: http://%s:%d/ (WiFi %s)"
            % (shown_ip, manager.port, status.get("mode", "off"))
        )
    except Exception:
        print("mcmpy Weather ready on port %d" % manager.port)
    return server


def setup(app):
    node = app.Companion("weather", port=None, ble=False)
    manager = make_weather(asset_dir=app.app_dir, app=app, node=node)

    @app.boot
    async def start_weather():
        await start_web(manager)
        await manager.start()

    @app.shutdown
    async def stop_weather():
        await manager.stop()

    return manager
