# mcmpy Trail app: shared party wagon game over a MeshCore channel.
#
# The channel is the public story and spectator feed. A bounded party roster
# participates through short channel commands; active seats rotate at round
# boundaries when more players are queued. Game progress and roster persist
# under the app config directory. Round timers, pending actions and activity
# are RAM-only.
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
from mcmpy import auth, clock, filtering as flt, http, net, radio, storage

APP_ID = "trail"
APP_NAME = "Trail"
APP_VERSION = "1.0.0"
TRAIL_PORT = 8800
MAX_BODY = 65536
STATE_VERSION = 1
MIN_VALID_TIME = 1735689600

MAX_CHANNELS = 255
MAX_NAME_BYTES = 31
MAX_PARTY = 24
MAX_SEATS = 12
MIN_ROUND_INTERVAL_S = 30
MAX_ROUND_INTERVAL_S = 86400
DEFAULT_ROUND_INTERVAL_S = 300
DEFAULT_SEATS = 4
MAX_ACTIVITY = 32
WIRE_MESSAGE_BYTES = 160

COMMANDS = ("join", "leave", "go", "rest", "hunt", "forage", "status", "help")
ACTIONS = ("go", "rest", "hunt", "forage")
_STATUS_COOLDOWN_S = 20
_HELP_COOLDOWN_S = 30

TARGET_DISTANCE = 120
START_FOOD = 40
START_AMMO = 20
START_MEDICINE = 2
START_HEALTH = 5
MAX_HEALTH = 5

SESSION_HEADER = "x-mcmpy-session"
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
ASSET_DIR = "/trail"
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


def _now_epoch():
    try:
        return int(clock.now_seconds())
    except Exception:
        return 0


def _fit_bytes(text, max_bytes):
    text = str(text or "")
    max_bytes = int(max_bytes or 0)
    if max_bytes <= 0:
        return ""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    out = []
    used = 0
    for ch in text:
        need = len(ch.encode("utf-8"))
        if used + need > max_bytes - 3:
            break
        out.append(ch)
        used += need
    if not out:
        return ""
    return "".join(out) + "..."


def _radio_values():
    cfg = radio.config()
    out = {}
    for key, default in (
        ("freq_khz", 0), ("bw_hz", 0), ("sf", 0), ("cr", 0),
        ("tx_power", 0), ("preamble", 0),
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


def _default_reset():
    try:
        import machine

        machine.reset()
        return
    except Exception:
        pass
    raise SystemExit(0)


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/trail/state.json"


def _default_settings():
    return {
        "name": "Trail",
        "sender_name": "Trail",
        "channel": "",
        "seats": DEFAULT_SEATS,
        "round_interval_s": DEFAULT_ROUND_INTERVAL_S,
    }


def _default_game():
    return {
        "phase": "idle",
        "day": 1,
        "distance": 0,
        "target_distance": TARGET_DISTANCE,
        "food": START_FOOD,
        "ammo": START_AMMO,
        "medicine": START_MEDICINE,
        "health": START_HEALTH,
        "health_max": MAX_HEALTH,
        "party": [],
        "rng_state": 123456789,
    }


def _default_state():
    return {
        "version": STATE_VERSION,
        "settings": _default_settings(),
        "game": _default_game(),
    }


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
    value = doc.get("channel")
    if isinstance(value, str):
        settings["channel"] = value.strip()[:MAX_NAME_BYTES]
    settings["seats"] = _normalize_int(doc.get("seats"), DEFAULT_SEATS, 1, MAX_SEATS)
    settings["round_interval_s"] = _normalize_int(
        doc.get("round_interval_s"), DEFAULT_ROUND_INTERVAL_S,
        MIN_ROUND_INTERVAL_S, MAX_ROUND_INTERVAL_S,
    )
    return settings


def _normalize_game(doc):
    game = _default_game()
    if not isinstance(doc, dict):
        return game
    if doc.get("phase") in ("idle", "running", "finished"):
        game["phase"] = doc["phase"]
    for key, lo, hi in (
        ("day", 1, 100000),
        ("distance", 0, 100000),
        ("target_distance", 1, 100000),
        ("food", 0, 100000),
        ("ammo", 0, 100000),
        ("medicine", 0, 100000),
        ("health", 0, 100),
        ("health_max", 1, 100),
        ("rng_state", 0, 0x7FFFFFFF),
    ):
        value = doc.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and lo <= value <= hi:
            game[key] = value
    if game["health_max"] < game["health"]:
        game["health"] = game["health_max"]
    party = []
    raw_party = doc.get("party")
    if isinstance(raw_party, list):
        seen = {}
        for item in raw_party:
            if not isinstance(item, str):
                continue
            try:
                name = _clean_name(item, "player name")
            except ValueError:
                continue
            key = name.lower()
            if key not in seen:
                seen[key] = True
                party.append(name)
            if len(party) >= MAX_PARTY:
                break
    game["party"] = party
    if not party and game["phase"] == "running":
        game["phase"] = "idle"
    return game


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
        state["game"] = _normalize_game(doc.get("game"))
    return state


def _load_state(path):
    doc = storage.load_json(path, None)
    if not isinstance(doc, dict):
        return _default_state()
    return _normalize_state(doc)


def _save_state(path, state):
    storage.save_json(path, state)


class TrailManager:
    """Owns game state, round worker, channel commands and web API."""

    def __init__(
        self,
        state,
        state_path,
        node,
        reset_fn=None,
        port=TRAIL_PORT,
        asset_dir=None,
        app=None,
    ):
        self.state = _normalize_state(state)
        self.state_path = state_path
        self.node = node
        self.app = app
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.asset_dir = asset_dir or ASSET_DIR
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)

        try:
            channels = node.channels()
            if len(channels) == 1 and str(channels[0].name) == "Public":
                psks = node.runtime._channel_psks()
                default_psk = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
                if psks.get("Public") == default_psk:
                    node.remove_channel("Public")
            settings = self.state["settings"]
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

        self.actions = {}
        self.activity = []
        self._activity_seq = 0
        self._status = {
            "worker": "stopped",
            "last_round_at": 0,
            "last_round_text": "",
            "rounds": 0,
        }
        self._next_round_ms = 0
        self._running = False
        self._task = None
        self._last_help_ms = 0
        self._last_status_ms = {}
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
        self._reset_round_timer(initial=True)

    # -- lifecycle and timers ---------------------------------------------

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
                self.tick_game()
            except Exception as exc:
                self._status["last_error"] = "%s: %s" % (type(exc).__name__, exc)
            await _sleep_ms(500)

    def _interval_ms(self):
        return int(self.state["settings"]["round_interval_s"]) * 1000

    def _reset_round_timer(self, initial=False, reset=False):
        game = self.state["game"]
        now = _mono_ms()
        if game["phase"] == "running" and game["party"]:
            if reset or not self._next_round_ms:
                self._next_round_ms = now + self._interval_ms()
        else:
            self._next_round_ms = 0

    def tick_game(self, now_ms=None, now_s=None):
        game = self.state["game"]
        if game["phase"] != "running" or not game["party"]:
            return None
        if now_ms is None:
            now_ms = _mono_ms()
        if now_s is None:
            now_s = _now_epoch()
        if not self._next_round_ms:
            self._next_round_ms = now_ms + self._interval_ms()
            return None
        if now_ms - self._next_round_ms < 0:
            return None
        self._next_round_ms = now_ms + self._interval_ms()
        return self.resolve_round(now_s)

    # -- game state helpers ------------------------------------------------

    def _settings(self):
        return self.state["settings"]

    def _game(self):
        return self.state["game"]

    def _seats(self):
        return int(self._settings()["seats"])

    def active_players(self):
        game = self._game()
        return list(game["party"][: self._seats()])

    def waiting_players(self):
        game = self._game()
        return list(game["party"][self._seats():])

    def _active_key(self, sender):
        key = str(sender or "").strip().lower()
        for name in self.active_players():
            if name.lower() == key:
                return name
        return None

    def _party_key(self, sender):
        key = str(sender or "").strip().lower()
        for name in self._game()["party"]:
            if name.lower() == key:
                return name
        return None

    def _persist(self):
        try:
            _save_state(self.state_path, self.state)
        except Exception:
            pass

    def _rand(self, bound):
        state = int(self._game().get("rng_state", 123456789)) & 0x7FFFFFFF
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        self._game()["rng_state"] = state
        return state % max(1, int(bound))

    # -- node channel helpers ----------------------------------------------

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
        settings = self._settings()
        if settings["channel"] == name:
            settings["channel"] = ""
            self._persist()
            self._reset_round_timer(reset=True)
        return {"ok": True, "channels": self._list_channels()}

    # -- settings and game reset -------------------------------------------

    def update_settings(self, data):
        old = self._settings()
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
        if "seats" in data:
            settings["seats"] = _int_value(data, "seats", settings["seats"], 1, MAX_SEATS)
        if "round_interval_s" in data:
            settings["round_interval_s"] = _int_value(
                data, "round_interval_s", settings["round_interval_s"],
                MIN_ROUND_INTERVAL_S, MAX_ROUND_INTERVAL_S,
            )
        self.state["settings"] = settings
        if settings["name"] != old["name"]:
            try:
                self.node.name(settings["name"])
                self._save_node()
            except Exception as exc:
                raise ValueError("could not rename node: %s" % (exc,))
        changed_timer = (
            settings["round_interval_s"] != old["round_interval_s"]
            or settings["seats"] != old["seats"]
        )
        self._persist()
        if changed_timer:
            self._reset_round_timer(reset=True)
        return {"ok": True, "settings": self._public_settings()}

    def _public_settings(self):
        return dict(self._settings())

    def reset_game(self, seed=None):
        game = self._game()
        party = list(game.get("party", []))
        fresh = _default_game()
        fresh["party"] = party
        if party:
            fresh["phase"] = "running"
        if seed is None:
            try:
                seed = int.from_bytes(os.urandom(4), "little") & 0x7FFFFFFF
            except Exception:
                seed = (int(clock.now_ms()) ^ int(_now_epoch())) & 0x7FFFFFFF
        fresh["rng_state"] = int(seed) & 0x7FFFFFFF
        self.state["game"] = fresh
        self.actions = {}
        self._status["last_round_text"] = ""
        self._status["last_round_at"] = 0
        self._status["rounds"] = 0
        self._persist()
        self._reset_round_timer(reset=True)
        self._emit_activity({
            "kind": "game",
            "outcome": "reset",
            "text": "A new journey begins.",
        })
        return {"ok": True, "state": self.snapshot()}

    # -- activity and messages ---------------------------------------------

    def _emit_activity(self, entry):
        self._activity_seq += 1
        item = dict(entry)
        item["seq"] = self._activity_seq
        item["time"] = _now_epoch()
        if "route" not in item:
            item["route"] = item.get("kind", "game")
        _ring_append(self.activity, item, MAX_ACTIVITY)
        return item

    def _on_message_event(self, ctx):
        try:
            self.handle_message(ctx.source)
        except Exception as exc:
            self._status["last_error"] = "%s: %s" % (type(exc).__name__, exc)

    def _send(self, channel, text, sender_name=None):
        if not channel or channel not in self._channel_names():
            return False
        sender = sender_name or self._settings()["sender_name"]
        prefix_len = _utf8_len(sender) + 2
        room = WIRE_MESSAGE_BYTES - prefix_len
        if room < 1:
            return False
        body = _fit_bytes(text, room)
        if not body:
            return False
        try:
            result = self.node.send_channel_message(channel, body, sender_name=sender)
            return bool(getattr(result, "success", result))
        except Exception:
            return False

    def _notice(self, text, outcome="notice", sender=""):
        channel = self._settings()["channel"]
        sent = self._send(channel, text)
        self._emit_activity({
            "kind": "notice",
            "outcome": outcome if sent else "error",
            "sender": sender,
            "channel": channel,
            "text": text if sent else "",
        })
        return sent

    def handle_message(self, msg):
        if getattr(msg, "kind", "") != "channel":
            return None
        settings = self._settings()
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
        parts = text.split()
        if len(parts) != 1:
            return None
        command = parts[0].lower()
        if command not in COMMANDS:
            return None
        if not sender or _utf8_len(sender) > MAX_NAME_BYTES:
            return None
        result = {
            "sender": sender,
            "command": command,
            "channel": settings["channel"],
        }
        if command == "join":
            self._command_join(sender, result)
        elif command == "leave":
            self._command_leave(sender, result)
        elif command == "help":
            self._command_help(sender, result)
        elif command == "status":
            self._command_status(sender, result)
        else:
            self._command_action(sender, command, result)
        return result

    def _command_join(self, sender, result):
        game = self._game()
        existing = self._party_key(sender)
        if existing is not None:
            result["outcome"] = "already_joined"
            return
        if game["phase"] == "finished":
            result["outcome"] = "finished"
            self._notice("Journey finished. The operator can start a new one.", "finished", sender)
            return
        if len(game["party"]) >= MAX_PARTY:
            result["outcome"] = "full"
            self._notice("The wagon party is full.", "full", sender)
            return
        game["party"].append(sender)
        if len(game["party"]) == 1:
            game["phase"] = "running"
            self._persist()
            self._reset_round_timer(reset=True)
            self._notice("%s starts the journey. Commands: join, go, rest, hunt, forage, status." % sender, "joined", sender)
        else:
            self._persist()
            if len(game["party"]) <= self._seats():
                self._notice("%s joined the wagon." % sender, "joined", sender)
            else:
                self._notice("%s queued for a seat." % sender, "waiting", sender)
        result["outcome"] = "joined"
        self._emit_activity({
            "kind": "command", "outcome": "joined", "sender": sender,
            "channel": self._settings()["channel"],
        })

    def _command_leave(self, sender, result):
        game = self._game()
        name = self._party_key(sender)
        if name is None:
            result["outcome"] = "not_joined"
            return
        game["party"].remove(name)
        self.actions.pop(name.lower(), None)
        if not game["party"]:
            if game["phase"] == "running":
                game["phase"] = "idle"
            self._next_round_ms = 0
        self._persist()
        result["outcome"] = "left"
        self._notice("%s left the wagon." % name, "left", sender)
        self._emit_activity({
            "kind": "command", "outcome": "left", "sender": sender,
            "channel": self._settings()["channel"],
        })

    def _command_help(self, sender, result):
        now = _mono_ms()
        result["outcome"] = "help"
        if self._last_help_ms and now - self._last_help_ms < _HELP_COOLDOWN_S * 1000:
            return
        self._last_help_ms = now
        sent = self._send(
            self._settings()["channel"],
            "Commands: join, leave, go, rest, hunt, forage, status. Active players act once per round.",
        )
        self._emit_activity({
            "kind": "command", "outcome": "help" if sent else "error",
            "sender": sender, "channel": self._settings()["channel"],
        })

    def _command_status(self, sender, result):
        now = _mono_ms()
        result["outcome"] = "status"
        last = self._last_status_ms.get(sender.lower())
        if last is not None and now - last < _STATUS_COOLDOWN_S * 1000:
            return
        self._last_status_ms[sender.lower()] = now
        text = self._status_text()
        sent = self._send(self._settings()["channel"], text)
        self._emit_activity({
            "kind": "command", "outcome": "status" if sent else "error",
            "sender": sender, "channel": self._settings()["channel"], "text": text,
        })

    def _command_action(self, sender, command, result):
        game = self._game()
        if game["phase"] != "running":
            result["outcome"] = "inactive"
            return
        name = self._active_key(sender)
        if name is None:
            result["outcome"] = "spectator"
            self._emit_activity({
                "kind": "command", "outcome": "spectator", "sender": sender,
                "channel": self._settings()["channel"],
            })
            return
        key = name.lower()
        if key in self.actions:
            result["outcome"] = "duplicate"
            return
        if command not in ACTIONS:
            return
        self.actions[key] = command
        result["outcome"] = "accepted"
        result["action"] = command
        self._emit_activity({
            "kind": "command", "outcome": "accepted", "sender": name,
            "channel": self._settings()["channel"], "action": command,
        })

    def _status_text(self):
        game = self._game()
        return _fit_bytes(
            "Day %d: %d/%d mi, food %d, ammo %d, med %d, health %d/%d."
            % (
                game["day"], game["distance"], game["target_distance"],
                game["food"], game["ammo"], game["medicine"],
                game["health"], game["health_max"],
            ),
            140,
        )

    # -- round resolution --------------------------------------------------

    def resolve_round(self, now_s=None):
        game = self._game()
        if game["phase"] != "running" or not game["party"]:
            return None
        active = self.active_players()
        actions = {}
        for name in active:
            action = self.actions.get(name.lower())
            actions[name] = action if action in ACTIONS else "wait"
        game["day"] += 1
        food_used = max(1, len(active))
        game["food"] = max(0, game["food"] - food_used)
        health = int(game["health"])
        starved = game["food"] <= 0
        travel = 0
        notes = []
        for name in active:
            action = actions[name]
            if action == "go":
                travel += 8 + self._rand(4)
            elif action == "hunt":
                if game["ammo"] > 0:
                    game["ammo"] -= 1
                    gained = 4 + self._rand(6)
                    game["food"] = min(999, game["food"] + gained)
                    notes.append("%s hunted +%d food" % (name, gained))
                else:
                    notes.append("%s had no ammo" % name)
            elif action == "forage":
                gained = 1 + self._rand(4)
                game["food"] = min(999, game["food"] + gained)
                notes.append("%s foraged +%d food" % (name, gained))
            elif action == "rest":
                health = min(int(game["health_max"]), health + 1)
                notes.append("%s rested" % name)
        hazard_text = ""
        if travel > 0 and self._rand(100) < 25:
            hazard = self._rand(5)
            if hazard == 0:
                game["food"] = max(0, game["food"] - 3)
                hazard_text = "Storm cost 3 food."
            elif hazard == 1:
                health -= 1
                hazard_text = "Wheel broke; -1 health."
            elif hazard == 2:
                game["food"] = min(999, game["food"] + 4)
                hazard_text = "Found berries +4 food."
            elif hazard == 3:
                game["medicine"] = int(game["medicine"]) + 1
                hazard_text = "Trader gave 1 medicine."
            else:
                hazard_text = "Smooth trail."
        if travel > 0:
            game["distance"] = min(int(game["target_distance"]), int(game["distance"]) + travel)
        if starved:
            health -= 1
        game["health"] = max(0, min(int(game["health_max"]), health))
        finished = None
        if game["health"] <= 0:
            game["phase"] = "finished"
            finished = "failed"
        elif game["distance"] >= game["target_distance"]:
            game["phase"] = "finished"
            finished = "victory"
        action_text = ", ".join(
            "%s %s" % (name, actions[name]) for name in active
        )
        parts = []
        if finished == "victory":
            parts.append("Destination reached on day %d!" % game["day"])
        elif finished == "failed":
            parts.append("The party did not make it on day %d." % game["day"])
        else:
            parts.append("Day %d: %d/%d mi" % (game["day"], game["distance"], game["target_distance"]))
        parts.append("food %d, health %d/%d" % (game["food"], game["health"], game["health_max"]))
        if action_text:
            parts.append(action_text)
        if starved:
            parts.append("Food ran out; -1 health.")
        if hazard_text:
            parts.append(hazard_text)
        if notes:
            parts.append("; ".join(notes))
        sender = self._settings()["sender_name"]
        room = WIRE_MESSAGE_BYTES - _utf8_len(sender) - 2
        text = _fit_bytes(". ".join(parts) + ".", room)
        sent = self._send(self._settings()["channel"], text, sender)
        self._status["last_round_at"] = now_s if now_s is not None else _now_epoch()
        self._status["last_round_text"] = text
        self._status["rounds"] = int(self._status.get("rounds", 0)) + 1
        self._emit_activity({
            "kind": "round",
            "outcome": finished or ("sent" if sent else "error"),
            "channel": self._settings()["channel"],
            "text": text if sent else "",
            "day": game["day"],
            "distance": game["distance"],
            "active": active,
            "actions": actions,
        })
        self.actions = {}
        if game["phase"] == "running" and len(game["party"]) > self._seats():
            party = list(game["party"])
            game["party"] = party[1:] + party[:1]
        self._persist()
        if game["phase"] == "finished":
            self._next_round_ms = 0
        return {
            "text": text,
            "sent": sent,
            "finished": finished,
            "active": active,
            "actions": actions,
            "game": self._public_game(),
        }

    # -- web session and snapshots ----------------------------------------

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

    def _public_game(self):
        game = dict(self._game())
        game["party"] = list(game.get("party", []))
        return game

    def _ms_until_next(self):
        if not self._next_round_ms:
            return None
        remaining = int(self._next_round_ms) - _mono_ms()
        if remaining <= 0:
            return 0
        return (remaining + 999) // 1000

    def snapshot(self):
        values = _radio_values()
        game = self._public_game()
        active = self.active_players()
        waiting = self.waiting_players()
        status = dict(self._status)
        status["next_round_in_s"] = self._ms_until_next()
        status["active_players"] = active
        status["waiting_players"] = waiting
        status["pending_actions"] = list(self.actions.values())
        status["clock_synced"] = _now_epoch() >= MIN_VALID_TIME
        return {
            "ok": True,
            "app": {
                "id": APP_ID, "name": APP_NAME,
                "version": APP_VERSION, "port": self.port,
            },
            "identity": self._identity(),
            "settings": self._public_settings(),
            "channels": self._list_channels(),
            "game": game,
            "status": status,
            "activity": list(self.activity),
            "radio": dict(values, text=_radio_text(values)),
            "network": _wifi_info(),
            "limits": {
                "max_channels": MAX_CHANNELS,
                "max_party": MAX_PARTY,
                "max_seats": MAX_SEATS,
                "min_round_interval_s": MIN_ROUND_INTERVAL_S,
                "max_round_interval_s": MAX_ROUND_INTERVAL_S,
                "wire_message_bytes": WIRE_MESSAGE_BYTES,
                "commands": list(COMMANDS),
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
            if method == "POST" and path_only == "/api/game/new":
                return http.json_response(200, self.reset_game())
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


def make_trail(
    state_path=None,
    node=None,
    reset_fn=None,
    port=TRAIL_PORT,
    asset_dir=None,
    app=None,
):
    path = state_path or _state_path(app)
    if node is None:
        node = mesh.Companion("trail", port=None, ble=False)
    return TrailManager(
        _load_state(path),
        path,
        node,
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        app=app,
    )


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
        print("mcmpy Trail: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Trail: WiFi start failed (%s)" % (exc,))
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
            "mcmpy Trail ready: http://%s:%d/ (WiFi %s)"
            % (shown_ip, manager.port, status.get("mode", "off"))
        )
    except Exception:
        print("mcmpy Trail ready on port %d" % manager.port)
    return server


def setup(app):
    node = app.Companion("trail", port=None, ble=False)
    manager = make_trail(asset_dir=app.app_dir, app=app, node=node)

    @app.boot
    async def start_trail():
        await start_web(manager)
        await manager.start()

    @app.shutdown
    async def stop_trail():
        await manager.stop()

    return manager
