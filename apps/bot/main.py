# mcmpy Bots app: named channel bots on one local Companion.
#
# Every bot is a local responder persona with its own channels, ordered rules,
# reply templates and pacing. One shared headless Companion owns the radio
# identity and channel keys: it never advertises, exposes BLE or TCP, answers
# direct messages or runs remote commands. Matching bots answer independently
# with their own channel sender name.
#
# The web UI and JSON API listen on BOT_PORT using the shared device WiFi
# settings. Bots, rules, pacing, the global pause and an optional access
# password persist under the app config directory. Activity, cooldowns and
# pacing state are RAM-only.
import hashlib
import os
import re

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

import mcmpy as mesh
from mcmpy import clock, filtering as flt, http, net, storage

APP_ID = "bot"
APP_NAME = "Bots"
APP_VERSION = "1.0.0"
HOSTNAME = "mcmpy-bots"
BOT_PORT = 8090
STATION_CONFIG = "station"
STATION_NAME = "Bots Station"
MAX_BODY = 65536

MAX_BOTS = 8
MAX_RULES_PER_BOT = 24
MAX_RULES_TOTAL = 96
MAX_SENDER_NAMES = 8
MAX_CHANNELS = 8  # C kernel fixed channel pool
MAX_NAME_BYTES = 31
MAX_REGEX_LEN = 200
MAX_REPLY_TEMPLATE = 400
MAX_SAMPLE_TEXT = 160
MAX_ACTIVITY = 32
MAX_EVENTS = 96
MAX_PASSWORD_LEN = 128
MIN_PASSWORD_LEN = 8
MAX_SESSIONS = 12
MIN_INTERVAL_MAX_S = 86400
WIRE_MESSAGE_BYTES = 160  # MeshCore channel text payload including sender prefix
SESSION_TTL_MS = 12 * 60 * 60 * 1000
AUTH_RETRY_MS = 30000

STATE_VERSION = 1
SESSION_HEADER = "x-mcmpy-session"
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'

ASSET_DIR = "/bots"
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

REPLY_TOKENS = (
    {"token": "match", "label": "Matched text", "hint": "The whole regex match"},
    {"token": "sender", "label": "Sender", "hint": "Channel sender name"},
    {"token": "channel", "label": "Channel", "hint": "Channel name"},
    {"token": "message", "label": "Message", "hint": "Message body after sender"},
    {"token": "hops", "label": "Hops", "hint": "Path hop count"},
    {"token": "path", "label": "Path", "hint": "Path hash tokens"},
    {"token": "snr", "label": "SNR", "hint": "Signal-to-noise ratio"},
    {"token": "rssi", "label": "RSSI", "hint": "Received signal strength"},
    {"token": "route", "label": "Route", "hint": "flood or direct"},
)

_FACT_TOKENS = ("sender", "channel", "message", "hops", "path", "snr", "rssi", "route")
_ROUTE_NAMES = ("any", "flood", "direct")
_SENDER_MODES = ("any", "only")
_NO_MATCH = object()


class _AuthError(Exception):
    """Sign-in or session failure that maps to HTTP 401."""


class _Conflict(Exception):
    """State conflict that maps to HTTP 409."""


# -- small validation helpers -------------------------------------------------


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
    for ch in text:
        if ord(ch) < 32 or ord(ch) == 127:
            raise ValueError("%s must not contain control characters" % label)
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


def _bool_value(raw, key, default=True):
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean" % key)
    return value


def _int_value(raw, key, default, minimum, maximum):
    value = raw.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % key)
    if value < minimum or value > maximum:
        raise ValueError("%s must be %d..%d" % (key, minimum, maximum))
    return value


def _optional_int(raw, key, minimum, maximum):
    value = raw.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer or blank" % key)
    if value < minimum or value > maximum:
        raise ValueError("%s must be %d..%d" % (key, minimum, maximum))
    return value


def _optional_float(raw, key, minimum, maximum):
    value = raw.get(key)
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number or blank" % key)
    value = float(value)
    if value != value or value < minimum or value > maximum:
        raise ValueError("%s must be %s..%s" % (key, minimum, maximum))
    return round(value, 2)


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


def _ring_append(items, item, limit):
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _default_reset():
    try:
        import machine

        machine.reset()
    except Exception:
        pass


def _default_asset_dir():
    here = ""
    try:
        here = os.path.dirname(__file__)
    except Exception:
        here = ""
    for cand in (ASSET_DIR, here, "/apps/bot", "."):
        if not cand:
            continue
        base = cand.rstrip("/")
        if storage.exists(base + "/index.html") or storage.exists(base + "/index.html.gz"):
            return base
    return ASSET_DIR


# -- regex and reply template compilation -------------------------------------


def _regex_group_count(pattern):
    """Count capturing groups without relying on compiled .groups (MicroPython lacks it)."""
    count = 0
    i = 0
    n = len(pattern)
    in_class = False
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            i += 1
            continue
        if ch == "(":
            if i + 1 < n and pattern[i + 1] == "?":
                if pattern[i : i + 4] == "(?P<":
                    count += 1
            else:
                count += 1
        i += 1
    return count


def _compile_regex(pattern):
    try:
        compiled = re.compile(pattern)
    except Exception as exc:
        raise ValueError("invalid regex: %s" % (exc,))
    groups = getattr(compiled, "groups", None)
    if groups is None:
        groups = _regex_group_count(pattern)
    return compiled, int(groups)


def _parse_template(text, group_count):
    if not isinstance(text, str):
        raise ValueError("reply must be a string")
    if not text.strip():
        raise ValueError("reply must not be empty")
    if len(text) > MAX_REPLY_TEMPLATE:
        raise ValueError("reply template is too long (max %d characters)" % MAX_REPLY_TEMPLATE)
    if "\x00" in text:
        raise ValueError("reply contains a NUL character")
    parts = []
    literal = []
    i = 0
    n = len(text)

    def flush():
        if literal:
            parts.append(("lit", "".join(literal)))
            del literal[:]

    while i < n:
        ch = text[i]
        if ch == "{":
            if i + 1 < n and text[i + 1] == "{":
                literal.append("{")
                i += 2
                continue
            end = text.find("}", i + 1)
            if end < 0:
                raise ValueError("reply has an unclosed '{'")
            flush()
            token = text[i + 1 : end]
            if token in _FACT_TOKENS:
                parts.append(("fact", token))
            elif token == "match":
                parts.append(("match", ""))
            elif token.isdigit():
                try:
                    group = int(token)
                except Exception:
                    raise ValueError("invalid capture token {%s}" % token)
                if group < 1:
                    raise ValueError("capture tokens start at {1}; use {match} for the whole match")
                if group > 9:
                    raise ValueError("at most 9 capture groups are supported")
                if group > group_count:
                    raise ValueError(
                        "reply references capture {%d}, but the regex has %d group(s)"
                        % (group, group_count)
                    )
                parts.append(("group", group))
            else:
                raise ValueError("unknown reply token {%s}" % token)
            i = end + 1
            continue
        if ch == "}":
            if i + 1 < n and text[i + 1] == "}":
                literal.append("}")
                i += 2
                continue
            raise ValueError("reply has an unmatched '}'")
        literal.append(ch)
        i += 1
    flush()
    if not parts:
        raise ValueError("reply must not be empty")
    return tuple(parts)


def _fit_bytes_limit(bot_name):
    prefix = ("%s: " % bot_name).encode("utf-8")
    return max(1, WIRE_MESSAGE_BYTES - len(prefix))


def _message_view_from_msg(msg):
    is_flood = bool(getattr(msg, "is_flood", True))
    path = ""
    try:
        path = msg.path_text()
    except Exception:
        try:
            path = mesh.format_path(
                getattr(msg, "path", b""), getattr(msg, "path_hash_size", 1) or 1
            )
        except Exception:
            path = ""
    return {
        "channel": str(getattr(msg, "channel_name", "") or ""),
        "sender": str(getattr(msg, "sender", "") or ""),
        "text": str(getattr(msg, "text", "") or ""),
        "hops": int(getattr(msg, "hops", 0) or 0),
        "path": path,
        "snr": float(getattr(msg, "snr", 0.0) or 0.0),
        "rssi": int(getattr(msg, "rssi", 0) or 0),
        "route": "flood" if is_flood else "direct",
    }


def _render_template(parts, view, match):
    pieces = []
    for kind, value in parts:
        if kind == "lit":
            pieces.append(value)
            continue
        if kind == "match":
            try:
                text = match.group(0)
            except Exception:
                text = None
            if text is None:
                return None, "matched text is unavailable"
            pieces.append(str(text))
            continue
        if kind == "group":
            try:
                text = match.group(value)
            except Exception:
                text = None
            if text is None:
                return None, "capture {%d} did not match" % value
            pieces.append(str(text))
            continue
        if value == "sender":
            pieces.append(str(view.get("sender", "")))
        elif value == "channel":
            pieces.append(str(view.get("channel", "")))
        elif value == "message":
            pieces.append(str(view.get("text", "")))
        elif value == "hops":
            pieces.append(str(int(view.get("hops", 0))))
        elif value == "path":
            path = view.get("path", "")
            if not path:
                return None, "packet path is unavailable"
            pieces.append(str(path))
        elif value == "snr":
            pieces.append("%.1f" % float(view.get("snr", 0.0)))
        elif value == "rssi":
            pieces.append(str(int(view.get("rssi", 0))))
        elif value == "route":
            pieces.append(str(view.get("route", "flood")))
        else:
            return None, "unknown reply token {%s}" % value
    return "".join(pieces), None


# -- bot validation and compilation -------------------------------------------


def _normalize_rule(raw, index, channels):
    if not isinstance(raw, dict):
        raise ValueError("rule %d must be an object" % (index + 1))
    rule_id = raw.get("id")
    if rule_id is not None and not isinstance(rule_id, str):
        raise ValueError("rule %d id must be a string" % (index + 1))
    rule_id = str(rule_id or "").strip()
    if rule_id and (
        len(rule_id) > 24
        or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in rule_id)
    ):
        raise ValueError("rule %d id must be 1..24 letters, digits, '-' or '_'" % (index + 1))
    name = _clean_text(raw.get("name", ""), "rule name", 40, allow_empty=True)
    enabled = _bool_value(raw, "enabled", True)
    rule_channel = raw.get("channel", "") or ""
    if not isinstance(rule_channel, str):
        raise ValueError("rule channel must be a string")
    rule_channel = rule_channel.strip()
    if rule_channel and rule_channel not in channels:
        raise ValueError("rule channel %r is not in this bot's channels" % rule_channel)
    regex_text = raw.get("regex", "")
    if not isinstance(regex_text, str):
        raise ValueError("rule regex must be a string")
    if not regex_text.strip():
        raise ValueError("rule regex must not be empty")
    if len(regex_text) > MAX_REGEX_LEN:
        raise ValueError("rule regex is too long (max %d characters)" % MAX_REGEX_LEN)
    if "\x00" in regex_text:
        raise ValueError("rule regex contains a NUL character")
    regex_obj, groups = _compile_regex(regex_text)
    sender_mode = raw.get("sender_mode", "any") or "any"
    if not isinstance(sender_mode, str) or sender_mode not in _SENDER_MODES:
        raise ValueError("rule sender_mode must be 'any' or 'only'")
    raw_senders = raw.get("senders", [])
    if not isinstance(raw_senders, list):
        raise ValueError("rule senders must be a list")
    senders = []
    seen_senders = {}
    if sender_mode == "only":
        for item in raw_senders:
            sender = _clean_name(item, "sender name")
            if sender not in seen_senders:
                seen_senders[sender] = True
                senders.append(sender)
        if not senders:
            raise ValueError("sender filter needs at least one exact sender name")
        if len(senders) > MAX_SENDER_NAMES:
            raise ValueError("at most %d sender names are supported per rule" % MAX_SENDER_NAMES)
    route = raw.get("route", "any") or "any"
    if not isinstance(route, str) or route not in _ROUTE_NAMES:
        raise ValueError("rule route must be any, flood or direct")
    min_hops = _optional_int(raw, "min_hops", 0, 63)
    max_hops = _optional_int(raw, "max_hops", 0, 63)
    if min_hops is not None and max_hops is not None and min_hops > max_hops:
        raise ValueError("rule minimum hops must not exceed maximum hops")
    min_snr = _optional_float(raw, "min_snr", -40.0, 40.0)
    max_snr = _optional_float(raw, "max_snr", -40.0, 40.0)
    if min_snr is not None and max_snr is not None and min_snr > max_snr:
        raise ValueError("rule minimum SNR must not exceed maximum SNR")
    reply_src = raw.get("reply", "")
    if not isinstance(reply_src, str):
        raise ValueError("rule reply must be a string")
    parts = _parse_template(reply_src, groups)
    plain = {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "channel": rule_channel,
        "regex": regex_text,
        "sender_mode": sender_mode,
        "senders": senders,
        "route": route,
        "min_hops": min_hops,
        "max_hops": max_hops,
        "min_snr": min_snr,
        "max_snr": max_snr,
        "reply": reply_src,
    }
    compiled = {
        "id": rule_id,
        "name": name,
        "enabled": enabled,
        "channel": rule_channel,
        "regex": regex_text,
        "regex_obj": regex_obj,
        "groups": groups,
        "sender_mode": sender_mode,
        "senders": senders,
        "route": route,
        "min_hops": min_hops,
        "max_hops": max_hops,
        "min_snr": min_snr,
        "max_snr": max_snr,
        "parts": parts,
    }
    return plain, compiled


def _validate_bot(raw, bot_id, available_channels, existing_names):
    if not isinstance(raw, dict):
        raise ValueError("bot must be a JSON object")
    name = _clean_name(raw.get("name", ""), "bot name")
    lowered = name.lower()
    if lowered in existing_names:
        raise ValueError("bot name %r is already in use" % (name,))
    enabled = _bool_value(raw, "enabled", True)
    raw_channels = raw.get("channels", [])
    if not isinstance(raw_channels, list):
        raise ValueError("bot channels must be a list")
    channels = []
    seen = {}
    for item in raw_channels:
        ch = _clean_channel_name(item)
        if ch not in available_channels:
            raise ValueError("channel %r does not exist" % ch)
        if ch not in seen:
            seen[ch] = True
            channels.append(ch)
    if not channels:
        raise ValueError("select at least one channel for this bot")
    min_interval = _int_value(raw, "min_interval_s", 0, 0, MIN_INTERVAL_MAX_S)
    raw_rules = raw.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError("bot rules must be a list")
    if not raw_rules:
        raise ValueError("add at least one rule for this bot")
    if len(raw_rules) > MAX_RULES_PER_BOT:
        raise ValueError("a bot supports at most %d rules" % MAX_RULES_PER_BOT)
    used_ids = {}
    next_rule = 1
    plain_rules = []
    compiled_rules = []
    for idx, item in enumerate(raw_rules):
        try:
            plain, compiled = _normalize_rule(item, idx, channels)
        except ValueError as exc:
            raise ValueError("Rule %d: %s" % (idx + 1, exc))
        rule_id = plain["id"]
        if rule_id and rule_id in used_ids:
            raise ValueError("Rule %d: duplicate rule id %r" % (idx + 1, rule_id))
        if not rule_id:
            while ("r%d" % next_rule) in used_ids:
                next_rule += 1
            rule_id = "r%d" % next_rule
            next_rule += 1
            plain["id"] = rule_id
            compiled["id"] = rule_id
        used_ids[rule_id] = True
        plain_rules.append(plain)
        compiled_rules.append(compiled)
    plain_bot = {
        "id": bot_id,
        "name": name,
        "enabled": enabled,
        "channels": channels,
        "min_interval_s": min_interval,
        "rules": plain_rules,
    }
    compiled_bot = {
        "id": bot_id,
        "name": name,
        "enabled": enabled,
        "channels": channels,
        "min_interval_s": min_interval,
        "limit_bytes": _fit_bytes_limit(name),
        "rules": compiled_rules,
    }
    return plain_bot, compiled_bot


def _valid_bot_id(value):
    if not isinstance(value, str) or not value or len(value) > 16:
        return False
    return all(ch in "abcdefghijklmnopqrstuvwxyz0123456789" for ch in value)


def _supported_channels(node):
    return [str(c.name) for c in node.channels()]


# -- message matching ---------------------------------------------------------


def _match_rule(rule, view):
    if rule["channel"] and rule["channel"] != view["channel"]:
        return None
    if rule["sender_mode"] == "only" and view["sender"] not in rule["senders"]:
        return None
    if rule["route"] != "any" and rule["route"] != view["route"]:
        return None
    hops = int(view["hops"])
    if rule["min_hops"] is not None and hops < rule["min_hops"]:
        return None
    if rule["max_hops"] is not None and hops > rule["max_hops"]:
        return None
    snr = float(view["snr"])
    if rule["min_snr"] is not None and snr < rule["min_snr"]:
        return None
    if rule["max_snr"] is not None and snr > rule["max_snr"]:
        return None
    try:
        return rule["regex_obj"].search(view["text"])
    except Exception:
        return None


def _match_bot(bot, view):
    if not bot["enabled"]:
        return None, None
    if view["channel"] not in bot["channels"]:
        return None, None
    for rule in bot["rules"]:
        if not rule["enabled"]:
            continue
        matched = _match_rule(rule, view)
        if matched is not None:
            return rule, matched
    return None, None


def _render_rule(bot, rule, match, view):
    reply, error = _render_template(rule["parts"], view, match)
    if error is not None:
        return {
            "reply": None,
            "bytes": None,
            "limit": bot["limit_bytes"],
            "status": "source_unavailable",
            "error": error,
        }
    size = _utf8_len(reply)
    if size > bot["limit_bytes"]:
        return {
            "reply": reply,
            "bytes": size,
            "limit": bot["limit_bytes"],
            "status": "too_long",
            "error": "reply is %d bytes; %d is the limit with this bot name" % (size, bot["limit_bytes"]),
        }
    return {
        "reply": reply,
        "bytes": size,
        "limit": bot["limit_bytes"],
        "status": None,
        "error": "",
    }


def _rule_label(rule):
    return rule["name"] or rule["id"]


# -- manager ------------------------------------------------------------------


class BotsManager:
    """Owns persisted bot configuration, matching, activity and HTTP dispatch."""

    def __init__(
        self,
        state_path,
        app=None,
        reset_fn=None,
        port=BOT_PORT,
        asset_dir=None,
        version=APP_VERSION,
    ):
        self.state_path = state_path
        self.app = app
        self.reset_fn = reset_fn or _default_reset
        self.port = int(port)
        self.version = version
        self.asset_dir = asset_dir or _default_asset_dir()
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)

        create = app.Companion if app is not None else mesh.Companion
        self.node = create(
            STATION_CONFIG,
            port=None,
            ble=False,
            admin=False,
            read_only=True,
            allow_secrets=False,
        )
        if self.node.name() != STATION_NAME:
            self.node.name(STATION_NAME)
        # Companion auto-creates MeshCore's public channel on a fresh node. A
        # headless Bots station starts with no channels, so remove that default
        # to free all kernel channel slots for hashtag and private channels.
        channels = self.node.channels()
        if len(channels) == 1 and str(channels[0].name) == "Public":
            psks = self.node.runtime._channel_psks()
            default_psk = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")
            if psks.get("Public") == default_psk:
                self.node.remove_channel("Public")
        # Listeners observe without retaining a companion inbox copy.
        self.node.inbox_limit(0)
        self._subscription = self.node.listen(
            flt.Events.MESSAGE,
            self._on_message_event,
            when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "channel"),
        )

        self.state = _default_state()
        self._compiled = {}
        self.config_errors = []
        self._load_state()

        self.activity = []
        self._activity_seq = 0
        self._event_seq = 0
        self.events = []
        self._last_reply_ms = {}
        self._last_reply_at = {}
        self._observed = 0
        self._replies_sent = 0
        self._sessions = {}
        self._auth_failures = 0
        self._auth_blocked_until = 0
        try:
            self.boot_id = bytes(os.urandom(4)).hex()
        except Exception:
            self.boot_id = "%08x" % (int(clock.now_ms()) & 0xFFFFFFFF)
        self.pending_reboot = False
        self.pending_manager = False

    # -- persistence -----------------------------------------------------------

    def _load_state(self):
        doc = storage.load_json(self.state_path, None)
        defaults = _default_state()
        errors = []
        if not isinstance(doc, dict):
            doc = {}
        state = dict(defaults)
        if isinstance(doc.get("paused"), bool):
            state["paused"] = doc["paused"]
        pw = doc.get("password")
        if isinstance(pw, dict):
            salt = str(pw.get("salt", ""))
            hashed = str(pw.get("hash", ""))
            if _is_hex_len(salt, 32) and _is_hex_len(hashed, 64):
                state["password"] = {"salt": salt, "hash": hashed}
        try:
            next_id = int(doc.get("next_bot_id", 1))
        except Exception:
            next_id = 1
        if next_id < 1:
            next_id = 1
        state["next_bot_id"] = next_id

        channels = _supported_channels(self.node)
        compiled = {}
        bots = []
        used_ids = {}
        used_names = {}
        for idx, raw_bot in enumerate(doc.get("bots", []) if isinstance(doc.get("bots"), list) else []):
            try:
                if not isinstance(raw_bot, dict):
                    raise ValueError("entry is not an object")
                bot_id = raw_bot.get("id")
                if not _valid_bot_id(bot_id) or bot_id in used_ids:
                    while ("b%d" % next_id) in used_ids:
                        next_id += 1
                    bot_id = "b%d" % next_id
                    next_id += 1
                plain, compiled_bot = _validate_bot(
                    raw_bot, bot_id, channels, used_names
                )
                if len(bots) >= MAX_BOTS:
                    raise ValueError("more than %d bots configured" % MAX_BOTS)
                used_ids[bot_id] = True
                used_names[plain["name"].lower()] = True
                bots.append(plain)
                compiled[bot_id] = compiled_bot
            except Exception as exc:
                errors.append("Bot %d: %s" % (idx + 1, exc))
        state["bots"] = bots
        state["next_bot_id"] = next_id
        self.state = state
        self._compiled = compiled
        self.config_errors = errors[-8:]

    def _save_candidate(self, new_state, new_compiled):
        storage.save_json(self.state_path, new_state)
        self.state = new_state
        self._compiled = new_compiled
        self._emit_event("config", {})

    def _copy_state(self):
        doc = dict(self.state)
        doc["bots"] = list(self.state.get("bots", []))
        doc["password"] = dict(self.state.get("password") or {"salt": "", "hash": ""})
        return doc

    # -- passwords and sessions ------------------------------------------------

    def _password_hash(self, password, salt_hex):
        raw = b"mcmpy-bots:" + bytes.fromhex(salt_hex) + password.encode("utf-8")
        return hashlib.sha256(raw).digest().hex()

    def password_set(self):
        pw = self.state.get("password") or {}
        return bool(pw.get("salt") and pw.get("hash"))

    def _check_password(self, supplied):
        pw = self.state.get("password") or {}
        if not pw.get("salt") or not pw.get("hash"):
            return True
        computed = self._password_hash(supplied, pw["salt"])
        return _const_eq(computed, pw["hash"])

    def _header(self, headers, name):
        return str(http._header(headers, name) or "")

    def _prune_sessions(self, now):
        for token in list(self._sessions.keys()):
            if self._sessions[token] <= now:
                del self._sessions[token]

    def _new_session(self):
        now = int(clock.now_ms())
        self._prune_sessions(now)
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = None
            for token, expiry in self._sessions.items():
                if oldest is None or expiry < self._sessions[oldest]:
                    oldest = token
            if oldest is None:
                break
            del self._sessions[oldest]
        try:
            token = bytes(os.urandom(18)).hex()
        except Exception:
            token = "%s%08x" % (self.boot_id, now)
        self._sessions[token] = now + SESSION_TTL_MS
        return token

    def _invalidate_sessions(self):
        self._sessions = {}

    def _authorized(self, headers):
        if not self.password_set():
            return True
        token = self._header(headers, SESSION_HEADER)
        if not token:
            return False
        now = int(clock.now_ms())
        expiry = self._sessions.get(token)
        if expiry is None or expiry <= now:
            if expiry is not None:
                del self._sessions[token]
            return False
        self._sessions[token] = now + SESSION_TTL_MS
        return True

    def session_status(self, headers=None):
        required = self.password_set()
        return {
            "ok": True,
            "auth_required": required,
            "authenticated": (not required) or self._authorized(headers),
            "open_access": not required,
            "expires_in_s": SESSION_TTL_MS // 1000 if required else 0,
        }

    def session_login(self, data):
        if not self.password_set():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(clock.now_ms())
        if now < self._auth_blocked_until:
            seconds = (self._auth_blocked_until - now + 999) // 1000
            raise _AuthError("Too many attempts. Try again in %d seconds." % seconds)
        supplied = data.get("password") if isinstance(data, dict) else None
        if not isinstance(supplied, str) or not self._check_password(supplied):
            self._auth_failures += 1
            if self._auth_failures >= 5:
                self._auth_failures = 0
                self._auth_blocked_until = now + AUTH_RETRY_MS
                raise _AuthError("Too many attempts. Try again in 30 seconds.")
            raise _AuthError("Incorrect password")
        self._auth_failures = 0
        self._auth_blocked_until = 0
        return {
            "ok": True,
            "token": self._new_session(),
            "expires_in_s": SESSION_TTL_MS // 1000,
        }

    def session_logout(self, headers):
        token = self._header(headers, SESSION_HEADER)
        if token and token in self._sessions:
            del self._sessions[token]
        return {"ok": True}

    def set_password(self, data):
        if "password" not in data:
            raise ValueError("password is required (blank clears it)")
        value = data.get("password")
        if not isinstance(value, str):
            raise ValueError("password must be a string")
        if len(value) > MAX_PASSWORD_LEN:
            raise ValueError("password is too long (max %d characters)" % MAX_PASSWORD_LEN)
        if value and len(value) < MIN_PASSWORD_LEN:
            raise ValueError("password must be at least %d characters, or blank" % MIN_PASSWORD_LEN)
        new_state = self._copy_state()
        if value:
            try:
                salt = bytes(os.urandom(16)).hex()
            except Exception:
                salt = ("%08x%08x%08x%08x" % (
                    int(clock.now_ms()) & 0xFFFFFFFF,
                    int(clock.now_seconds()) & 0xFFFFFFFF,
                    self._activity_seq & 0xFFFFFFFF,
                    self._event_seq & 0xFFFFFFFF,
                ))
            new_state["password"] = {
                "salt": salt,
                "hash": self._password_hash(value, salt),
            }
        else:
            new_state["password"] = {"salt": "", "hash": ""}
        storage.save_json(self.state_path, new_state)
        self.state = new_state
        self._invalidate_sessions()
        self._emit_event("config", {})
        result = {
            "ok": True,
            "password_set": bool(value),
            "open_access": not value,
            "state": self.snapshot(),
        }
        if value:
            result["token"] = self._new_session()
        return result

    # -- events and activity ---------------------------------------------------

    def _emit_event(self, kind, data):
        self._event_seq += 1
        event = {"seq": self._event_seq, "type": kind, "data": data}
        _ring_append(self.events, event, MAX_EVENTS)
        return event

    def events_after(self, since, limit=64):
        since = int(since or 0)
        out = []
        activity_by_seq = {}
        for item in self.activity:
            activity_by_seq[int(item.get("seq", 0))] = item
        for event in self.events:
            if int(event.get("seq", 0)) <= since:
                continue
            if event.get("type") == "activity":
                data = event.get("data") or {}
                if "entry" in data:
                    out.append(event)
                else:
                    entry = activity_by_seq.get(int(data.get("entry_seq", 0)))
                    if entry is None:
                        continue
                    out.append(
                        {
                            "seq": event["seq"],
                            "type": "activity",
                            "data": {"entry": entry, "stats": data.get("stats", {})},
                        }
                    )
            else:
                out.append(event)
            if limit and len(out) >= limit:
                break
        return out

    def _stats(self):
        return {
            "observed": self._observed,
            "replies": self._replies_sent,
        }

    # -- message handling ------------------------------------------------------

    def _on_message_event(self, ctx):
        try:
            self.handle_message(ctx.source)
        except Exception as exc:
            self._record_error("message", exc)

    def _record_error(self, where, exc):
        try:
            print("mcmpy Bots %s error: %s" % (where, exc))
        except Exception:
            pass

    def handle_message(self, msg):
        if msg is None or getattr(msg, "kind", "") != "channel":
            return None
        view = _message_view_from_msg(msg)
        if not view["channel"]:
            return None
        sender = view["sender"]
        if sender == self.node.name():
            return None
        for bot in self._compiled.values():
            if sender and sender.lower() == bot["name"].lower():
                return None
        self._observed += 1
        paused = bool(self.state.get("paused"))
        now_ms = int(clock.now_ms())
        now_s = int(clock.now_seconds())
        outcomes = []
        for bot_id, bot in list(self._compiled.items()):
            if view["channel"] not in bot["channels"]:
                continue
            if not bot["enabled"]:
                continue
            try:
                outcome = self._run_bot(bot, view, msg, paused, now_ms, now_s)
            except Exception as exc:
                outcome = {
                    "bot_id": bot_id,
                    "bot_name": bot["name"],
                    "status": "error",
                    "error": str(exc)[:120],
                }
            outcomes.append(outcome)
        self._activity_seq += 1
        entry = {
            "seq": self._activity_seq,
            "time": now_s,
            "channel": view["channel"],
            "sender": view["sender"],
            "text": view["text"],
            "hops": view["hops"],
            "path": view["path"],
            "snr": round(view["snr"], 1),
            "rssi": view["rssi"],
            "route": view["route"],
            "outcomes": outcomes,
        }
        _ring_append(self.activity, entry, MAX_ACTIVITY)
        # The event ring stores only a pointer and stats, not a second copy of
        # the entry. events_after enriches live notifications from the activity
        # ring so the bounded RAM footprint stays small on MCU builds.
        self._emit_event(
            "activity", {"entry_seq": entry["seq"], "stats": self._stats()}
        )
        return entry

    def _run_bot(self, bot, view, msg, paused, now_ms, now_s):
        base = {"bot_id": bot["id"], "bot_name": bot["name"]}
        rule, match = _match_bot(bot, view)
        if rule is None:
            base["status"] = "no_match"
            return base
        base["rule_id"] = rule["id"]
        base["rule_name"] = _rule_label(rule)
        rendered = _render_rule(bot, rule, match, view)
        base["reply"] = rendered["reply"]
        if rendered["bytes"] is not None:
            base["bytes"] = rendered["bytes"]
            base["limit"] = rendered["limit"]
        if rendered["status"]:
            base["status"] = rendered["status"]
            base["error"] = rendered["error"]
            return base
        if paused:
            base["status"] = "paused"
            return base
        last_ms = self._last_reply_ms.get(bot["id"])
        interval_ms = int(bot["min_interval_s"]) * 1000
        if last_ms is not None and interval_ms > 0 and now_ms - last_ms < interval_ms:
            wait_s = (interval_ms - (now_ms - last_ms) + 999) // 1000
            base["status"] = "pacing"
            base["retry_in_s"] = wait_s
            return base
        self._last_reply_ms[bot["id"]] = now_ms
        try:
            result = msg.reply(rendered["reply"], sender_name=bot["name"])
            success = bool(result)
            if hasattr(result, "success"):
                success = bool(result.success)
        except Exception as exc:
            success = False
            rendered["error"] = str(exc)[:120]
        if success:
            self._replies_sent += 1
            self._last_reply_at[bot["id"]] = now_s
            base["status"] = "replied"
            return base
        base["status"] = "error"
        base["error"] = rendered["error"] or "reply was not queued"
        return base

    # -- channel mutations -----------------------------------------------------

    def _channel_names(self):
        return _supported_channels(self.node)

    def _channel_kind(self, name):
        return "hashtag" if name.startswith("#") else "private"

    def add_channel(self, data):
        kind = data.get("kind", "hashtag")
        if kind not in ("hashtag", "private"):
            raise ValueError("kind must be hashtag or private")
        name = _clean_channel_name(data.get("name", ""))
        if kind == "hashtag":
            if not name.startswith("#") or len(name) < 2:
                raise ValueError("hashtag channels start with '#' and need a name")
            psk = None
        else:
            if name.startswith("#"):
                raise ValueError("private channel names must not start with '#'")
            psk = _hex_bytes(data.get("psk_hex", ""), "channel key")
            if len(psk) not in (16, 32):
                raise ValueError("channel key must be 16 or 32 bytes (32 or 64 hex characters)")
        names = self._channel_names()
        if name in names:
            raise _Conflict("channel %r already exists" % name)
        if len(names) >= MAX_CHANNELS:
            raise ValueError("the node already has %d channels (the device limit)" % MAX_CHANNELS)
        try:
            if psk is None:
                self.node.add_channel(name)
            else:
                self.node.add_channel(name, psk=psk)
        except Exception as exc:
            raise ValueError("could not add channel: %s" % (exc,))
        self._emit_event("config", {})
        return {"ok": True, "state": self.snapshot()}

    def replace_channel_key(self, data):
        name = _clean_channel_name(data.get("name", ""))
        names = self._channel_names()
        if name not in names:
            raise KeyError("channel %r does not exist" % name)
        if name.startswith("#"):
            raise ValueError("hashtag channels derive their key from the name")
        psk = _hex_bytes(data.get("psk_hex", ""), "channel key")
        if len(psk) not in (16, 32):
            raise ValueError("channel key must be 16 or 32 bytes (32 or 64 hex characters)")
        try:
            self.node.add_channel(name, psk=psk)
        except Exception as exc:
            raise ValueError("could not replace channel key: %s" % (exc,))
        self._emit_event("config", {})
        return {"ok": True, "state": self.snapshot()}

    def remove_channel(self, data):
        name = _clean_channel_name(data.get("name", ""))
        names = self._channel_names()
        if name not in names:
            raise KeyError("channel %r does not exist" % name)
        users = [b["name"] for b in self._compiled.values() if name in b["channels"]]
        if users:
            raise _Conflict(
                "channel %r is used by %s; remove it from those bots first"
                % (name, ", ".join(users))
            )
        try:
            self.node.remove_channel(name)
        except Exception as exc:
            raise ValueError("could not remove channel: %s" % (exc,))
        self._emit_event("config", {})
        return {"ok": True, "state": self.snapshot()}

    # -- bot mutations ---------------------------------------------------------

    def create_bot(self, data):
        raw = data.get("bot") if isinstance(data.get("bot"), dict) else data
        if len(self.state.get("bots", [])) >= MAX_BOTS:
            raise ValueError("at most %d bots are supported" % MAX_BOTS)
        total_rules = sum(len(b.get("rules", [])) for b in self.state.get("bots", []))
        raw_rules = raw.get("rules", []) if isinstance(raw, dict) else []
        if isinstance(raw_rules, list) and total_rules + len(raw_rules) > MAX_RULES_TOTAL:
            raise ValueError("at most %d rules are supported across all bots" % MAX_RULES_TOTAL)
        next_id = int(self.state.get("next_bot_id", 1))
        used_ids = {b["id"] for b in self.state.get("bots", [])}
        while ("b%d" % next_id) in used_ids:
            next_id += 1
        bot_id = "b%d" % next_id
        used_names = {b["name"].lower() for b in self.state.get("bots", [])}
        plain, compiled = _validate_bot(
            raw, bot_id, self._channel_names(), used_names
        )
        new_state = self._copy_state()
        new_state["bots"].append(plain)
        new_state["next_bot_id"] = next_id + 1
        new_compiled = dict(self._compiled)
        new_compiled[bot_id] = compiled
        self._save_candidate(new_state, new_compiled)
        return {"ok": True, "id": bot_id, "state": self.snapshot()}

    def _find_bot(self, bot_id):
        for bot in self.state.get("bots", []):
            if bot["id"] == bot_id:
                return bot
        raise KeyError("bot %r does not exist" % bot_id)

    def update_bot(self, bot_id, data):
        self._find_bot(bot_id)
        raw = data.get("bot") if isinstance(data.get("bot"), dict) else data
        used_names = {
            b["name"].lower() for b in self.state.get("bots", []) if b["id"] != bot_id
        }
        total_rules = sum(
            len(b.get("rules", [])) for b in self.state.get("bots", []) if b["id"] != bot_id
        )
        raw_rules = raw.get("rules", []) if isinstance(raw, dict) else []
        if isinstance(raw_rules, list) and total_rules + len(raw_rules) > MAX_RULES_TOTAL:
            raise ValueError("at most %d rules are supported across all bots" % MAX_RULES_TOTAL)
        plain, compiled = _validate_bot(
            raw, bot_id, self._channel_names(), used_names
        )
        bots = []
        for bot in self.state.get("bots", []):
            bots.append(plain if bot["id"] == bot_id else bot)
        new_state = self._copy_state()
        new_state["bots"] = bots
        new_compiled = dict(self._compiled)
        new_compiled[bot_id] = compiled
        self._save_candidate(new_state, new_compiled)
        return {"ok": True, "id": bot_id, "state": self.snapshot()}

    def delete_bot(self, bot_id):
        self._find_bot(bot_id)
        new_state = self._copy_state()
        new_state["bots"] = [b for b in self.state.get("bots", []) if b["id"] != bot_id]
        new_compiled = dict(self._compiled)
        new_compiled.pop(bot_id, None)
        self._last_reply_ms.pop(bot_id, None)
        self._last_reply_at.pop(bot_id, None)
        self._save_candidate(new_state, new_compiled)
        return {"ok": True, "state": self.snapshot()}

    def set_pause(self, data):
        paused = http.want_bool(data, "paused", required=True)
        new_state = self._copy_state()
        new_state["paused"] = bool(paused)
        storage.save_json(self.state_path, new_state)
        self.state = new_state
        self._emit_event("config", {})
        return {"ok": True, "state": self.snapshot()}

    # -- rule testing ----------------------------------------------------------

    def _clean_sample(self, raw):
        if not isinstance(raw, dict):
            raise ValueError("sample must be an object")
        channel = _clean_channel_name(raw.get("channel", ""))
        sender = _clean_name(raw.get("sender", ""), "sample sender")
        text = raw.get("text", "")
        if not isinstance(text, str):
            raise ValueError("sample text must be a string")
        if _utf8_len(text) > MAX_SAMPLE_TEXT:
            raise ValueError("sample text exceeds %d bytes" % MAX_SAMPLE_TEXT)
        if "\x00" in text:
            raise ValueError("sample text contains a NUL character")
        sample_path = raw.get("path", "")
        if not isinstance(sample_path, str):
            raise ValueError("sample path must be a string")
        sample_path = sample_path.strip()
        if len(sample_path) > 191:
            raise ValueError("sample path is too long")
        route = raw.get("route", "flood")
        if route not in ("flood", "direct"):
            raise ValueError("sample route must be flood or direct")
        hops = raw.get("hops", 0)
        if isinstance(hops, bool) or not isinstance(hops, int) or hops < 0 or hops > 63:
            raise ValueError("sample hops must be 0..63")
        snr = raw.get("snr", 0.0)
        if isinstance(snr, bool) or not isinstance(snr, (int, float)) or snr < -40 or snr > 40:
            raise ValueError("sample SNR must be -40..40")
        rssi = raw.get("rssi", -70)
        if isinstance(rssi, bool) or not isinstance(rssi, int) or rssi < -150 or rssi > 20:
            raise ValueError("sample RSSI must be -150..20")
        return {
            "channel": channel,
            "sender": sender,
            "text": text,
            "hops": int(hops),
            "path": sample_path,
            "snr": float(snr),
            "rssi": int(rssi),
            "route": route,
        }

    def test_bot(self, data):
        raw = data.get("bot") if isinstance(data.get("bot"), dict) else data.get("bot", {})
        # A freshly added rule is wholly blank until the user fills it in.
        # Ignore such placeholder rules in preview so other valid rules can
        # still be tried; saving still requires every rule to be complete.
        if isinstance(raw, dict) and isinstance(raw.get("rules"), list):
            useful = []
            for item in raw["rules"]:
                if isinstance(item, dict) and not str(item.get("regex", "")).strip() and not str(item.get("reply", "")).strip():
                    continue
                useful.append(item)
            raw = dict(raw)
            raw["rules"] = useful
        bot_id = raw.get("id", "") if isinstance(raw, dict) else ""
        existing = None
        if _valid_bot_id(bot_id):
            try:
                existing = self._find_bot(bot_id)
            except KeyError:
                existing = None
        used_names = {}
        _plain, compiled = _validate_bot(
            raw, existing["id"] if existing else "test", self._channel_names(), used_names
        )
        view = self._clean_sample(data.get("sample"))
        rule, match = _match_bot(compiled, view)
        if rule is None:
            return {"ok": True, "matched": False, "status": "no_match"}
        rendered = _render_rule(compiled, rule, match, view)
        result = {
            "ok": True,
            "matched": True,
            "rule_id": rule["id"],
            "rule_name": _rule_label(rule),
            "status": rendered["status"] or "would_reply",
            "reply": rendered["reply"],
            "bytes": rendered.get("bytes"),
            "limit": compiled["limit_bytes"],
            "error": rendered["error"],
            "channel": view["channel"],
            "sender": view["sender"],
        }
        captures = []
        for group in range(1, min(9, rule["groups"]) + 1):
            try:
                captures.append(match.group(group))
            except Exception:
                captures.append(None)
        result["captures"] = captures
        return result

    # -- activity --------------------------------------------------------------

    def clear_activity(self):
        del self.activity[:]
        self._emit_event("activity_cleared", {})
        return {"ok": True, "state": self.snapshot()}

    def activity_list(self, query):
        try:
            since = int(query.get("since", 0) or 0)
        except Exception:
            since = 0
        try:
            limit = int(query.get("limit", MAX_ACTIVITY) or MAX_ACTIVITY)
        except Exception:
            limit = MAX_ACTIVITY
        limit = max(1, min(limit, MAX_ACTIVITY))
        items = [item for item in self.activity if int(item.get("seq", 0)) > since]
        return {
            "ok": True,
            "activity": items[-limit:],
            "event_seq": self._event_seq,
            "stats": self._stats(),
        }

    # -- snapshot --------------------------------------------------------------

    def _network_snapshot(self):
        try:
            status = net.wifi_status()
        except Exception:
            return {"mode": "unavailable", "sta": {}, "ap": {}, "configured_mode": "sta_ap", "fallback": False}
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

    def snapshot(self):
        channels = []
        for handle in self.node.channels():
            name = str(handle.name)
            users = [b["id"] for b in self._compiled.values() if name in b["channels"]]
            channels.append(
                {
                    "name": name,
                    "kind": self._channel_kind(name),
                    "hash": "%02X" % (getattr(handle, "hash", 0) & 0xFF),
                    "used_by": users,
                }
            )
        bots = []
        for bot in self.state.get("bots", []):
            plain = dict(bot)
            plain["rules"] = [dict(r) for r in bot.get("rules", [])]
            compiled = self._compiled.get(bot["id"]) or {}
            plain["limit_bytes"] = compiled.get("limit_bytes", _fit_bytes_limit(bot["name"]))
            plain["last_reply_at"] = self._last_reply_at.get(bot["id"])
            plain["last_reply_ms"] = self._last_reply_ms.get(bot["id"])
            bots.append(plain)
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": self.version,
                "port": self.port,
            },
            "station": {
                "name": self.node.name(),
                "pubkey": bytes(self.node.pubkey).hex().upper(),
                "headless": True,
                "advertises": False,
            },
            "channels": channels,
            "bots": bots,
            "paused": bool(self.state.get("paused")),
            "open_access": not self.password_set(),
            "password_set": self.password_set(),
            "event_seq": self._event_seq,
            "activity": list(self.activity),
            "stats": self._stats(),
            "config_errors": list(self.config_errors),
            "limits": {
                "max_bots": MAX_BOTS,
                "max_rules_per_bot": MAX_RULES_PER_BOT,
                "max_rules_total": MAX_RULES_TOTAL,
                "max_channels": MAX_CHANNELS,
                "max_name_bytes": MAX_NAME_BYTES,
                "max_regex_len": MAX_REGEX_LEN,
                "max_reply_template": MAX_REPLY_TEMPLATE,
                "max_sample_text": MAX_SAMPLE_TEXT,
                "max_sender_names": MAX_SENDER_NAMES,
                "max_activity": MAX_ACTIVITY,
                "wire_message_bytes": WIRE_MESSAGE_BYTES,
                "min_password_len": MIN_PASSWORD_LEN,
                "min_interval_max_s": MIN_INTERVAL_MAX_S,
            },
            "reply_tokens": list(REPLY_TOKENS),
            "network": self._network_snapshot(),
        }

    # -- HTTP dispatch ---------------------------------------------------------

    def dispatch(self, method, path, body=b"", headers=None):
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
                    return http.json_response(200, self.session_login(data))
                if method == "DELETE":
                    return http.json_response(200, self.session_logout(headers))
                return http.json_response(405, {"error": "method not allowed"})
            if not self._authorized(headers):
                return 401, "application/json", UNAUTHORIZED_BODY
            if method == "GET" and path_only == "/api/state":
                return http.json_response(200, self.snapshot())
            if method == "GET" and path_only == "/api/activity":
                return http.json_response(200, self.activity_list(query))
            if method == "GET" and path_only == "/api/events":
                since = int(query.get("since", 0) or 0)
                payload = "".join(http.sse_event(e) for e in self.events_after(since, 128))
                return 200, "text/event-stream", payload.encode()
            if method == "DELETE" and path_only == "/api/activity":
                return http.json_response(200, self.clear_activity())
            if path_only.startswith("/api/"):
                data = http.parse_json_body(body) if method in ("POST", "PUT", "PATCH") else {}
                return self._dispatch_api(method, path_only, data)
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
            self._record_error("http", exc)
            return http.json_response(500, {"error": "internal error: %s" % (exc,)})

    def _dispatch_api(self, method, path, data):
        if method == "POST" and path == "/api/bots":
            return http.json_response(200, self.create_bot(data))
        if path.startswith("/api/bots/"):
            rest = path[len("/api/bots/") :]
            parts = rest.split("/")
            bot_id = parts[0]
            if len(parts) == 1:
                if method == "PUT":
                    return http.json_response(200, self.update_bot(bot_id, data))
                if method == "DELETE":
                    return http.json_response(200, self.delete_bot(bot_id))
                return http.json_response(405, {"error": "method not allowed"})
        if method == "POST" and path == "/api/test":
            return http.json_response(200, self.test_bot(data))
        if method == "POST" and path == "/api/channels":
            return http.json_response(200, self.add_channel(data))
        if method == "POST" and path == "/api/channels/replace":
            return http.json_response(200, self.replace_channel_key(data))
        if method == "POST" and path == "/api/channels/remove":
            return http.json_response(200, self.remove_channel(data))
        if method == "POST" and path == "/api/pause":
            return http.json_response(200, self.set_pause(data))
        if method == "POST" and path == "/api/security":
            return http.json_response(200, self.set_password(data))
        if method == "POST" and path == "/api/manager":
            self.pending_reboot = True
            self.pending_manager = True
            return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
        return http.json_response(404, {"error": "not found: " + path})

    # -- reboot ----------------------------------------------------------------

    def reboot_now(self):
        to_manager = self.pending_manager
        self.pending_reboot = False
        self.pending_manager = False
        self._sessions = {}
        if to_manager:
            try:
                from mcmpy import _apps

                _apps.request_manager_boot(reset=False)
            except Exception:
                pass
        self.reset_fn()


def _default_state():
    return {
        "version": STATE_VERSION,
        "paused": False,
        "password": {"salt": "", "hash": ""},
        "next_bot_id": 1,
        "bots": [],
    }


def _is_hex_len(value, length):
    if not isinstance(value, str) or len(value) != length:
        return False
    try:
        bytes.fromhex(value)
    except Exception:
        return False
    return True


def _const_eq(a, b):
    if len(a) != len(b):
        return False
    diff = 0
    for i in range(len(a)):
        diff |= ord(a[i]) ^ ord(b[i])
    return diff == 0


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/bot/state.json"


def make_bots(state_path=None, app=None, reset_fn=None, port=BOT_PORT, asset_dir=None, version=APP_VERSION):
    path = state_path or _state_path(app)
    return BotsManager(path, app=app, reset_fn=reset_fn, port=port, asset_dir=asset_dir, version=version)


# -- HTTP server ---------------------------------------------------------------


async def handle_client(manager, reader, writer):
    async def _stream(method, path, headers, w):
        path_only, query = http.split_path(path)
        if method == "GET" and path_only == "/api/events":
            if not manager._authorized(headers):
                await http.write_response(writer, 401, "application/json", UNAUTHORIZED_BODY)
                return True
            try:
                since = int(query.get("since", 0) or 0)
            except Exception:
                since = 0
            await http.stream_events(w, manager.events_after, since)
            return True
        return False

    async def _on_close():
        if manager.pending_reboot:
            try:
                await asyncio.sleep(0.6)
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
        print("mcmpy Bots: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(hostname=HOSTNAME, timeout_ms=20000)
    except Exception as exc:
        print("mcmpy Bots: WiFi start failed (%s)" % (exc,))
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
        print("mcmpy Bots ready: http://%s:%d/ (WiFi %s)" % (shown_ip, manager.port, status.get("mode", "off")))
    except Exception:
        print("mcmpy Bots ready on port %d" % manager.port)
    return server


def setup(app):
    manager = make_bots(app=app, asset_dir=app.app_dir, version=getattr(app, "version", APP_VERSION))

    @app.boot
    async def start_bots():
        await start_web(manager)

    return manager