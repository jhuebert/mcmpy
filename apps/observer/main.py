# mcmpy Observer app: receive-only MeshCore packet observer with MQTT uplinks.
#
# Captures every radio frame before node filtering, shares a bounded RAM ring
# across up to six independently configured MQTT/WebSocket brokers, and serves
# a local web UI for identity, broker, status and neighbour settings.
# WiFi, TLS trust and the shared web password belong to manager mode.
import os

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover
    import ujson as json

import time

import mcmpy as mesh
from mcmpy import auth, battery, clock, filtering as flt, http, mqtt, net, storage

from . import observer_protocol as proto

APP_ID = "observer"
APP_NAME = "Observer"
APP_VERSION = "1.0.0"
OBSERVER_PORT = 8400
MAX_BODY = 65536
STATE_VERSION = 1
BROKER_SLOTS = 6
PACKET_RING = 64
MAX_ACTIVITY = 24
MIN_VALID_TIME = 1735689600
PING_INTERVAL_MS = 25000
PING_TIMEOUT_MS = 6000
CONNECT_TIMEOUT_MS = 15000
AUTH_RETRY_MS = 30000
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
ASSET_DIR = "/observer"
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


# -- persistence ---------------------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/observer/state.json"


def _default_broker(slot):
    return {
        "slot": int(slot),
        "enabled": False,
        "url": "",
        "auth": "none",
        "username": "",
        "password": "",
        "audience": "",
        "owner": "",
        "email": "",
        "topic": proto.DEFAULT_TOPIC,
        "iata": "",
        "verify_tls": True,
    }


def _default_state():
    return {
        "version": STATE_VERSION,
        "settings": {
            "name": "Observer",
            "origin": "Observer",
            "iata": "",
            "status_interval_s": 60,
            "neighbors_enabled": True,
            "neighbors_interval_s": 900,
        },
        "brokers": [_default_broker(i + 1) for i in range(BROKER_SLOTS)],
    }


def _normalize_broker(doc, slot):
    out = _default_broker(slot)
    if not isinstance(doc, dict):
        return out
    for key in ("enabled", "verify_tls"):
        if isinstance(doc.get(key), bool):
            out[key] = doc[key]
    for key in ("url", "username", "password", "audience", "owner", "email", "iata"):
        if isinstance(doc.get(key), str):
            out[key] = doc[key]
    if doc.get("auth") in ("none", "password", "jwt"):
        out["auth"] = doc["auth"]
    if isinstance(doc.get("topic"), str) and doc["topic"]:
        out["topic"] = doc["topic"]
    return out


def _normalize_state(doc):
    state = _default_state()
    if not isinstance(doc, dict):
        return state
    settings = doc.get("settings")
    if isinstance(settings, dict):
        cur = state["settings"]
        for key in ("origin", "iata"):
            if isinstance(settings.get(key), str):
                cur[key] = settings[key]
        if isinstance(settings.get("name"), str) and settings["name"]:
            cur["name"] = settings["name"]
        if isinstance(settings.get("status_interval_s"), int):
            cur["status_interval_s"] = settings["status_interval_s"]
        if isinstance(settings.get("neighbors_interval_s"), int):
            cur["neighbors_interval_s"] = settings["neighbors_interval_s"]
        if isinstance(settings.get("neighbors_enabled"), bool):
            cur["neighbors_enabled"] = settings["neighbors_enabled"]
    brokers = doc.get("brokers")
    if isinstance(brokers, list):
        for index in range(BROKER_SLOTS):
            item = brokers[index] if index < len(brokers) else None
            state["brokers"][index] = _normalize_broker(item, index + 1)
    return state


def _load_state(path):
    doc = storage.load_json(path, None)
    if not isinstance(doc, dict):
        return _default_state()
    return _normalize_state(doc)


def _save_state(path, state):
    storage.save_json(path, state)


# -- small helpers -------------------------------------------------------------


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
    return int(clock.now_seconds()) >= MIN_VALID_TIME


def _firmware_version():
    return str(getattr(mesh, "VERSION", "") or "0")


def _client_version():
    return "mcmpy/%s" % _firmware_version()


def _model_name():
    try:
        from mcmpy import boards

        profile = boards.embedded_profile()
        if isinstance(profile, dict) and profile.get("id"):
            return str(profile["id"])
    except Exception:
        pass
    return "mcmpy"


def _default_reset():
    try:
        import machine

        machine.reset()
    except Exception:
        pass


def _is_hex_letters(value):
    for ch in value:
        if not ("A" <= ch <= "Z"):
            return False
    return True


def _clean_error(exc, *secrets):
    text = "%s: %s" % (type(exc).__name__, exc)
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), "[redacted]")
    if len(text) > 180:
        text = text[:177] + "..."
    return text


def _public_broker(cfg, runtime):
    out = {
        "slot": cfg["slot"],
        "enabled": cfg["enabled"],
        "url": cfg["url"],
        "auth": cfg["auth"],
        "username": cfg["username"],
        "audience": cfg["audience"],
        "owner": cfg["owner"],
        "email": cfg["email"],
        "topic": cfg["topic"],
        "iata": cfg["iata"],
        "verify_tls": cfg["verify_tls"],
        "password_set": bool(cfg["password"]),
        "runtime": {
            "state": runtime["state"],
            "connected": runtime["connected"],
            "last_error": runtime["last_error"],
            "published": runtime["published"],
            "dropped": runtime["dropped"],
            "skipped": runtime["skipped"],
            "status_published": runtime["status_published"],
            "neighbors_published": runtime["neighbors_published"],
            "last_publish": runtime["last_publish"],
            "check": dict(runtime["check"]),
        },
    }
    return out


class ObserverManager:
    """Owns observer config, capture ring, broker workers and the web API."""

    def __init__(
        self,
        state,
        state_path,
        node,
        reset_fn=None,
        port=OBSERVER_PORT,
        asset_dir=None,
        app=None,
    ):
        self.state = _normalize_state(state)
        self.state_path = state_path
        self.node = node
        self.app = app
        root = state_path.rsplit("/", 1)[0] if "/" in state_path else ""
        self.config_root = (
            app.config_dir() if app is not None else (root + "/" if root else "/")
        )
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)

        settings = self.state["settings"]
        try:
            changed = False
            if node.name() != settings["name"]:
                node.name(settings["name"])
                changed = True
            # The observer role is receive-only even if a restored node config
            # had client repeat enabled from an earlier role.
            if node.repeat():
                node.repeat(False)
                changed = True
            if changed:
                node.save()
        except Exception:
            pass

        self.records = []
        self.seq = 0
        self.captured = 0
        self.captured_rx = 0
        self.captured_tx = 0
        self.queue_drops = 0
        self._running = False
        self._tasks = {}
        self._helpers = []
        self._runtime = [self._new_runtime() for _ in range(BROKER_SLOTS)]
        self._events = []
        for _ in range(BROKER_SLOTS):
            event = None
            if asyncio is not None:
                try:
                    event = asyncio.Event()
                except Exception:
                    event = None
            self._events.append(event)
        self._time_sync = {"state": "idle", "error": "", "last_ok": 0}
        self.pending_reboot = False
        self.pending_manager = False
        self._auth_failures = 0
        self._auth_blocked_until = 0

    def _new_runtime(self):
        return {
            "state": "disabled",
            "connected": False,
            "last_error": "",
            "published": 0,
            "dropped": 0,
            "skipped": 0,
            "status_published": 0,
            "neighbors_published": 0,
            "last_publish": 0,
            "cursor": 0,
            "check": {"state": "idle", "error": "", "when": 0},
        }

    # -- capture -----------------------------------------------------------

    def capture(self, packet, direction):
        self.seq += 1
        self.captured += 1
        if direction == "tx":
            self.captured_tx += 1
        else:
            self.captured_rx += 1
        self.records.append({
            "seq": self.seq,
            "direction": "tx" if direction == "tx" else "rx",
            "packet": packet,
            "epoch": int(clock.now_seconds()),
        })
        while len(self.records) > PACKET_RING:
            self.records.pop(0)
            self.queue_drops += 1
        for event in self._events:
            if event is not None:
                try:
                    event.set()
                except Exception:
                    pass

    # -- task lifecycle ----------------------------------------------------

    def _create_task(self, coro):
        if self.app is not None:
            return self.app.create_task(coro)
        try:
            return asyncio.ensure_future(coro)
        except AttributeError:
            return asyncio.create_task(coro)

    async def start(self):
        if asyncio is None or self._running:
            return
        self._running = True
        for index in range(BROKER_SLOTS):
            self._start_worker(index)

    def _start_worker(self, index):
        cfg = dict(self.state["brokers"][index])
        rt = self._runtime[index]
        if not self._running or not cfg["enabled"]:
            if not cfg["enabled"]:
                rt["state"] = "disabled"
                rt["connected"] = False
            return
        rt["state"] = "waiting_clock" if not _clock_valid() else "connecting"
        rt["connected"] = False
        self._tasks[index] = self._create_task(self._broker_worker(index, cfg))

    async def stop(self):
        self._running = False
        pending = []
        for task in list(self._tasks.values()) + list(self._helpers):
            try:
                task.cancel()
            except Exception:
                pass
            pending.append(task)
        self._tasks = {}
        self._helpers = []
        for task in pending:
            try:
                await task
            except BaseException:
                pass

    def _schedule_restart(self, index):
        if not self._running or asyncio is None:
            return
        self._helpers = [task for task in self._helpers if not task.done()]
        self._helpers.append(self._create_task(self._restart_broker(index)))

    async def _restart_broker(self, index):
        task = self._tasks.pop(index, None)
        if task is not None:
            try:
                task.cancel()
            except Exception:
                pass
            try:
                await task
            except BaseException:
                pass
        if self._running:
            self._start_worker(index)

    # -- broker workers ----------------------------------------------------

    async def _connect_broker(self, cfg, index, suffix=""):
        now = int(clock.now_seconds())
        refresh_at = None
        username = None
        password = None
        if cfg["auth"] == "jwt":
            username, password = proto.jwt_token(
                self.node.sign,
                self.node.pubkey,
                cfg["audience"],
                now,
                _client_version(),
                cfg.get("owner", ""),
                cfg.get("email", ""),
            )
            refresh_at = now + proto.JWT_LIFETIME_S - 300
        elif cfg["auth"] == "password":
            username = cfg.get("username") or None
            password = cfg.get("password") or None
        pub = bytes(self.node.pubkey).hex().upper()
        client_id = "mcmpy-obs-%s-%d%s" % (pub[:12], index + 1, suffix)
        client = mqtt.Client(
            cfg["url"],
            client_id=client_id,
            username=username,
            password=password,
            keepalive=60,
            verify_tls=cfg.get("verify_tls", True),
        )
        await client.connect(timeout_ms=CONNECT_TIMEOUT_MS)
        return client, refresh_at

    def _broker_error(self, cfg):
        secrets = [cfg.get("password")]
        return secrets

    async def _wait_broker_event(self, event, wait_ms):
        if event is None:
            await _sleep_ms(wait_ms)
            return
        wait_for_ms = getattr(asyncio, "wait_for_ms", None)
        if wait_for_ms is not None:
            try:
                await wait_for_ms(event.wait(), wait_ms)
                return
            except Exception:
                return
        wait_for = getattr(asyncio, "wait_for", None)
        if wait_for is not None:
            try:
                await wait_for(event.wait(), wait_ms / 1000.0)
                return
            except Exception:
                return
        await event.wait()

    async def _broker_worker(self, index, cfg):
        rt = self._runtime[index]
        event = self._events[index]
        cursor = self.seq
        rt["cursor"] = cursor
        backoff = 1
        while self._running:
            if not _clock_valid():
                rt["state"] = "waiting_clock"
                rt["connected"] = False
                await _sleep_ms(1000)
                continue
            rt["state"] = "connecting"
            rt["last_error"] = ""
            client = None
            refresh_at = None
            reauth = False
            failed = False
            try:
                client, refresh_at = await self._connect_broker(cfg, index)
                rt["state"] = "connected"
                rt["connected"] = True
                rt["last_error"] = ""
                backoff = 1
                now = _mono_ms()
                last_status = now
                last_neighbors = now
                last_ping = now
                last_status = last_status - int(
                    self.state["settings"]["status_interval_s"]
                ) * 1000
                last_neighbors = last_neighbors - int(
                    self.state["settings"]["neighbors_interval_s"]
                ) * 1000
                while self._running:
                    if event is not None:
                        event.clear()
                    wall = int(clock.now_seconds())
                    if cfg["auth"] == "jwt" and refresh_at is not None and wall >= refresh_at:
                        reauth = True
                        break
                    now = _mono_ms()
                    settings = self.state["settings"]
                    if _elapsed_ms(last_status, now) >= int(settings["status_interval_s"]) * 1000:
                        await self._publish_status(client, cfg, index)
                        last_status = _mono_ms()
                    if settings["neighbors_enabled"] and _elapsed_ms(last_neighbors, now) >= int(
                        settings["neighbors_interval_s"]
                    ) * 1000:
                        await self._publish_neighbors(client, cfg, index)
                        last_neighbors = _mono_ms()
                    cursor = await self._publish_packets(client, cfg, index, cursor)
                    now = _mono_ms()
                    if _elapsed_ms(last_ping, now) >= PING_INTERVAL_MS:
                        await client.ping(timeout_ms=PING_TIMEOUT_MS)
                        last_ping = _mono_ms()
                    now = _mono_ms()
                    settings = self.state["settings"]
                    wait_ms = max(1, PING_INTERVAL_MS - _elapsed_ms(last_ping, now))
                    status_wait = int(settings["status_interval_s"]) * 1000 - _elapsed_ms(
                        last_status, now
                    )
                    if status_wait < wait_ms:
                        wait_ms = status_wait
                    if settings["neighbors_enabled"]:
                        neighbors_wait = int(settings["neighbors_interval_s"]) * 1000 - _elapsed_ms(
                            last_neighbors, now
                        )
                        if neighbors_wait < wait_ms:
                            wait_ms = neighbors_wait
                    if wait_ms < 1:
                        wait_ms = 1
                    await self._wait_broker_event(event, wait_ms)
            except Exception as exc:
                if type(exc).__name__ == "CancelledError":
                    break
                cursor = rt.get("cursor", cursor)
                failed = True
                rt["connected"] = False
                rt["state"] = "backoff"
                rt["last_error"] = _clean_error(exc, *self._broker_error(cfg))
            finally:
                rt["connected"] = False
                if client is not None:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass
            if not self._running:
                break
            if reauth:
                rt["state"] = "connecting"
                continue
            if failed:
                await _sleep_ms(backoff * 1000)
                backoff = min(backoff * 2, 60)
            else:
                break

    def _effective_iata(self, cfg, settings=None):
        settings = settings if settings is not None else self.state["settings"]
        return cfg.get("iata") or settings["iata"]

    def _topic(self, cfg, kind):
        return proto.build_topic(
            cfg.get("topic") or proto.DEFAULT_TOPIC,
            self._effective_iata(cfg),
            bytes(self.node.pubkey).hex().upper(),
            kind,
        )

    async def _publish_status(self, client, cfg, index):
        rt = self._runtime[index]
        settings = self.state["settings"]
        origin = settings["origin"] or self.node.name()
        origin_id = bytes(self.node.pubkey).hex().upper()
        now = int(clock.now_seconds())
        stats = {
            "battery_mv": battery.voltage_mv(),
            "packets_received": self.captured_rx,
            "packets_sent": self.captured_tx,
            "queue_len": len(self.records),
        }
        doc = proto.status_document(
            origin,
            origin_id,
            _model_name(),
            _firmware_version(),
            now,
            clock.uptime_seconds(),
            stats,
        )
        await client.publish_async(
            self._topic(cfg, "status"), json.dumps(doc).encode(), False
        )
        rt["status_published"] += 1
        rt["last_publish"] = now

    async def _publish_neighbors(self, client, cfg, index):
        rt = self._runtime[index]
        settings = self.state["settings"]
        origin = settings["origin"] or self.node.name()
        origin_id = bytes(self.node.pubkey).hex().upper()
        try:
            neighbors = self.node.neighbors()
        except Exception:
            neighbors = []
        doc = proto.neighbors_document(
            origin, origin_id, int(clock.now_seconds()), neighbors
        )
        await client.publish_async(
            self._topic(cfg, "neighbors"), json.dumps(doc).encode(), False
        )
        rt["neighbors_published"] += 1
        rt["last_publish"] = int(clock.now_seconds())

    async def _publish_packets(self, client, cfg, index, cursor):
        rt = self._runtime[index]
        batch = [record for record in self.records if record["seq"] > cursor]
        if not batch:
            return cursor
        if batch[0]["seq"] > cursor + 1:
            rt["skipped"] += batch[0]["seq"] - cursor - 1
            cursor = batch[0]["seq"] - 1
            rt["cursor"] = cursor
        settings = self.state["settings"]
        origin = settings["origin"] or self.node.name()
        origin_id = bytes(self.node.pubkey).hex().upper()
        for record in batch:
            seq = record["seq"]
            try:
                doc = proto.packet_document(
                    record["packet"],
                    record["direction"],
                    origin,
                    origin_id,
                    record["epoch"],
                )
                payload = json.dumps(doc).encode()
            except Exception:
                rt["dropped"] += 1
                cursor = seq
                rt["cursor"] = cursor
                continue
            await client.publish_async(
                self._topic(cfg, "packets"), payload, False
            )
            cursor = seq
            rt["cursor"] = cursor
            rt["published"] += 1
            rt["last_publish"] = int(clock.now_seconds())
        return cursor

    # -- configuration validation -----------------------------------------

    def _validate_settings(self, settings, brokers):
        if not isinstance(settings.get("name"), str) or not settings["name"].strip():
            raise ValueError("name is required")
        settings["name"] = settings["name"].strip()
        if len(settings["name"]) > 31:
            raise ValueError("name too long (max 31)")
        if not isinstance(settings.get("origin"), str) or not settings["origin"].strip():
            raise ValueError("origin is required")
        settings["origin"] = settings["origin"].strip()
        if len(settings["origin"]) > 64:
            raise ValueError("origin too long (max 64)")
        iata = settings.get("iata", "")
        if not isinstance(iata, str):
            raise ValueError("iata must be a string")
        iata = iata.strip().upper()
        if iata and (len(iata) != 3 or not _is_hex_letters(iata)):
            raise ValueError("IATA region must be three letters")
        settings["iata"] = iata
        interval = settings.get("status_interval_s")
        if not isinstance(interval, int) or isinstance(interval, bool) or interval < 10 or interval > 3600:
            raise ValueError("status interval must be between 10 and 3600 seconds")
        interval = settings.get("neighbors_interval_s")
        if not isinstance(interval, int) or isinstance(interval, bool) or interval < 60 or interval > 86400:
            raise ValueError("neighbours interval must be between 60 and 86400 seconds")
        if not isinstance(settings.get("neighbors_enabled"), bool):
            raise ValueError("neighbors_enabled must be a boolean")
        for index, cfg in enumerate(brokers):
            if cfg["enabled"] and "{iata}" in cfg["topic"] and not self._effective_iata(cfg, settings):
                raise ValueError(
                    "set a region or broker %d region before enabling its {iata} topic"
                    % (index + 1)
                )
        return settings

    def update_settings(self, data):
        old = self.state["settings"]
        settings = dict(old)
        for key in ("name", "origin", "iata"):
            value = http.want_str(data, key, max_len=128)
            if value is not None:
                settings[key] = value
        for key in ("status_interval_s", "neighbors_interval_s"):
            value = http.want_int(data, key)
            if value is not None:
                settings[key] = value
        value = http.want_bool(data, "neighbors_enabled")
        if value is not None:
            settings["neighbors_enabled"] = value
        self._validate_settings(settings, self.state["brokers"])
        if settings["name"] != old["name"]:
            self.node.name(settings["name"])
            self.node.save()
        self.state["settings"] = settings
        _save_state(self.state_path, self.state)
        return {"ok": True, "settings": dict(settings)}

    def _validate_broker_url(self, url):
        if not url:
            return
        mqtt.parse_endpoint(url)

    def _validate_broker(self, cfg, enabled_only=False):
        cfg["url"] = (cfg.get("url") or "").strip()
        if len(cfg["url"]) > 512:
            raise ValueError("broker URL too long")
        self._validate_broker_url(cfg["url"])
        if cfg["auth"] not in ("none", "password", "jwt"):
            raise ValueError("auth must be none, password or jwt")
        for key, limit in (
            ("username", 128),
            ("password", 256),
            ("audience", 256),
            ("owner", 128),
            ("email", 256),
        ):
            value = cfg.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError("%s is too long or invalid" % key)
        topic = cfg.get("topic") or proto.DEFAULT_TOPIC
        cfg["topic"] = topic
        if len(topic) > 160:
            raise ValueError("topic template too long")
        if "{type}" not in topic:
            raise ValueError("topic template must include {type}")
        iata = cfg.get("iata") or ""
        iata = iata.strip().upper()
        if iata and (len(iata) != 3 or not _is_hex_letters(iata)):
            raise ValueError("broker region must be three letters")
        cfg["iata"] = iata
        if not isinstance(cfg.get("verify_tls"), bool):
            raise ValueError("verify_tls must be a boolean")
        if cfg["enabled"] or enabled_only:
            if not cfg["url"]:
                raise ValueError("broker URL is required")
            if cfg["auth"] == "password" and not cfg.get("username"):
                raise ValueError("username is required for password authentication")
            if cfg["auth"] == "jwt" and not cfg.get("audience"):
                raise ValueError("JWT audience is required")
            effective_iata = cfg.get("iata") or self.state["settings"]["iata"]
            if "{iata}" in topic and not effective_iata:
                raise ValueError("set a region before enabling a topic using {iata}")
            sample = proto.build_topic(
                topic, effective_iata or "XXX", "0" * 64, "packets"
            )
            if len(sample) > 256:
                raise ValueError("expanded MQTT topic is too long")
        return cfg

    def update_broker(self, slot, data):
        index = int(slot) - 1
        if index < 0 or index >= BROKER_SLOTS:
            raise KeyError("unknown broker")
        cfg = dict(self.state["brokers"][index])
        for key in ("url", "username", "audience", "owner", "email", "iata"):
            if key in data:
                value = http.want_str(data, key, max_len=512)
                if value is None:
                    value = ""
                cfg[key] = value
        if "password" in data:
            cfg["password"] = http.want_str(data, "password", max_len=256) or ""
        if "topic" in data:
            cfg["topic"] = http.want_str(data, "topic", max_len=160) or ""
        if "auth" in data:
            if data.get("auth") not in ("none", "password", "jwt"):
                raise ValueError("auth must be none, password or jwt")
            cfg["auth"] = data["auth"]
        for key in ("enabled", "verify_tls"):
            if key in data:
                value = http.want_bool(data, key)
                if value is not None:
                    cfg[key] = value
        self._validate_broker(cfg)
        self.state["brokers"][index] = cfg
        _save_state(self.state_path, self.state)
        rt = self._runtime[index]
        rt["last_error"] = ""
        rt["check"] = {"state": "idle", "error": "", "when": 0}
        if not cfg["enabled"]:
            rt["state"] = "disabled"
            rt["connected"] = False
        elif self._running:
            rt["state"] = "waiting_clock" if not _clock_valid() else "connecting"
        if self._running:
            self._schedule_restart(index)
        return {"ok": True, "broker": _public_broker(cfg, rt)}

    def delete_broker(self, slot):
        index = int(slot) - 1
        if index < 0 or index >= BROKER_SLOTS:
            raise KeyError("unknown broker")
        cfg = _default_broker(slot)
        self.state["brokers"][index] = cfg
        _save_state(self.state_path, self.state)
        rt = self._runtime[index]
        rt["state"] = "disabled"
        rt["connected"] = False
        rt["last_error"] = ""
        rt["check"] = {"state": "idle", "error": "", "when": 0}
        if self._running:
            self._schedule_restart(index)
        return {"ok": True}

    def check_broker(self, slot):
        index = int(slot) - 1
        if index < 0 or index >= BROKER_SLOTS:
            raise KeyError("unknown broker")
        cfg = dict(self.state["brokers"][index])
        self._validate_broker(cfg, enabled_only=True)
        if not _clock_valid():
            raise ValueError("clock is not synchronised")
        if asyncio is None:
            raise ValueError("asyncio unavailable on this port")
        rt = self._runtime[index]
        rt["check"] = {"state": "checking", "error": "", "when": int(clock.now_seconds())}
        self._helpers = [task for task in self._helpers if not task.done()]
        self._helpers.append(self._create_task(self._run_check(index, cfg)))
        return {"ok": True, "check": dict(rt["check"])}

    async def _run_check(self, index, cfg):
        rt = self._runtime[index]
        client = None
        try:
            client, _refresh = await self._connect_broker(cfg, index, "-check")
            await client.disconnect()
            client = None
            rt["check"] = {
                "state": "ok",
                "error": "",
                "when": int(clock.now_seconds()),
            }
        except Exception as exc:
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            rt["check"] = {
                "state": "failed",
                "error": _clean_error(exc, cfg.get("password")),
                "when": int(clock.now_seconds()),
            }

    def sync_clock(self):
        if asyncio is None:
            raise ValueError("asyncio unavailable on this port")
        if self._time_sync["state"] == "syncing":
            return {"ok": True, "time_sync": dict(self._time_sync)}
        self._time_sync = {"state": "syncing", "error": "", "last_ok": self._time_sync["last_ok"]}
        self._helpers = [task for task in self._helpers if not task.done()]
        self._helpers.append(self._create_task(self._run_time_sync()))
        return {"ok": True, "time_sync": dict(self._time_sync)}

    async def _run_time_sync(self):
        try:
            await net.sync_time()
            self._time_sync = {
                "state": "ok",
                "error": "",
                "last_ok": int(clock.now_seconds()),
            }
        except Exception as exc:
            self._time_sync = {
                "state": "failed",
                "error": _clean_error(exc),
                "last_ok": self._time_sync["last_ok"],
            }

    # -- snapshots ---------------------------------------------------------

    def _activity(self):
        out = []
        for record in reversed(self.records[-MAX_ACTIVITY:]):
            packet = record["packet"]
            try:
                h = bytes(packet.packet_hash).hex().upper()
                ptype = int(packet.payload_type)
                route = proto.route_char(packet.route)
                length = len(packet.raw)
                snr = round(float(packet.snr), 1) if record["direction"] == "rx" else None
                rssi = int(packet.rssi) if record["direction"] == "rx" else None
            except Exception:
                continue
            out.append({
                "seq": record["seq"],
                "direction": record["direction"],
                "hash": h,
                "packet_type": ptype,
                "route": route,
                "len": length,
                "snr": snr,
                "rssi": rssi,
                "epoch": record["epoch"],
                "time": proto.iso_timestamp(record["epoch"]),
            })
        return out

    def snapshot(self):
        settings = dict(self.state["settings"])
        pubkey = bytes(self.node.pubkey).hex().upper()
        try:
            wifi = net.wifi_status()
        except Exception:
            wifi = {}
        now = int(clock.now_seconds())
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": APP_VERSION,
            },
            "identity": {
                "pubkey": pubkey,
                "name": self.node.name(),
                "origin": settings["origin"] or self.node.name(),
                "role": "companion",
                "repeat": False,
            },
            "settings": settings,
            "brokers": [
                _public_broker(self.state["brokers"][i], self._runtime[i])
                for i in range(BROKER_SLOTS)
            ],
            "network": wifi,
            "clock": {
                "synced": now >= MIN_VALID_TIME,
                "epoch": now,
                "iso": proto.iso_timestamp(now),
                "uptime_s": clock.uptime_seconds(),
                "sync": dict(self._time_sync),
            },
            "counts": {
                "captured": self.captured,
                "received": self.captured_rx,
                "transmitted": self.captured_tx,
                "queue_len": len(self.records),
                "queue_capacity": PACKET_RING,
                "queue_drops": self.queue_drops,
            },
            "activity": self._activity(),
            "webui_auth": auth.required(),
            "manager_managed_auth": True,
            "reboot_required": self.pending_reboot,
        }

    # -- auth and HTTP dispatch --------------------------------------------

    def _header(self, headers, name):
        return str(http._header(headers, name) or "")

    def _token_from(self, headers):
        return http.cookie(headers or {}, auth.cookie_name) or self._header(
            headers, "x-mcmpy-session"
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
        now = int(clock.now_seconds())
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
                self._auth_blocked_until = int(clock.now_seconds()) + 30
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
                        200,
                        result,
                        headers=self._session_headers(result.get("token")),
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
            if method == "POST" and path_only == "/api/manager":
                self.pending_reboot = True
                self.pending_manager = True
                return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
            if method == "POST" and path_only == "/api/time/sync":
                return http.json_response(200, self.sync_clock())
            if path_only.startswith("/api/brokers/"):
                rest = path_only[len("/api/brokers/"):]
                parts = rest.split("/")
                try:
                    slot = int(parts[0])
                except Exception:
                    raise KeyError("unknown broker")
                if len(parts) == 1:
                    if method in ("POST", "PUT"):
                        data = http.parse_json_body(body)
                        return http.json_response(200, self.update_broker(slot, data))
                    if method == "DELETE":
                        return http.json_response(200, self.delete_broker(slot))
                    return http.json_response(405, {"error": "method not allowed"})
                if len(parts) == 2 and parts[1] == "check" and method == "POST":
                    return http.json_response(200, self.check_broker(slot))
                return http.json_response(404, {"error": "not found: " + path_only})
            if path_only.startswith("/api/") and method in ("POST", "PUT", "PATCH"):
                data = http.parse_json_body(body)
                if path_only == "/api/settings":
                    return http.json_response(200, self.update_settings(data))
                return http.json_response(404, {"error": "not found: " + path_only})
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except _AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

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

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        if to_manager:
            from mcmpy import _apps

            _apps.request_manager_boot(reset=False)
        self.reset_fn()


def make_observer(
    state_path=None,
    node=None,
    reset_fn=None,
    port=OBSERVER_PORT,
    asset_dir=None,
    app=None,
):
    path = state_path or _state_path(app)
    if node is None:
        node = mesh.Companion("observer", port=None, ble=False)
    return ObserverManager(
        _load_state(path),
        path,
        node,
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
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
        print("mcmpy Observer: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Observer: WiFi start failed (%s)" % (exc,))
    handler = lambda r, w: handle_client(manager, r, w)
    if manager.app is not None:
        server = await manager.app.start_server("0.0.0.0", manager.port, handler)
    else:
        server = await asyncio.start_server(handler, "0.0.0.0", manager.port)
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
        "mcmpy Observer ready: http://%s:%d/ (WiFi %s)"
        % (shown_ip, manager.port, status.get("mode", "off"))
    )
    return server


def setup(app):
    node = app.Companion("observer", port=None, ble=False)
    manager = make_observer(asset_dir=app.app_dir, app=app, node=node)

    app.listen(flt.Events.DEVICE_RX)(lambda ctx: manager.capture(ctx.source, "rx"))
    app.listen(flt.Events.DEVICE_TX)(lambda ctx: manager.capture(ctx.source, "tx"))

    @app.boot
    async def start_observer():
        await start_web(manager)
        await manager.start()

    @app.shutdown
    async def stop_observer():
        await manager.stop()

    return manager
