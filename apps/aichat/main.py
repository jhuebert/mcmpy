# mcmpy AI Chat app: a headless Companion that talks through an AI model.
#
# One shared headless Companion owns the radio identity and exactly one
# configured channel. It never advertises, exposes no BLE or TCP companion
# endpoint, ignores direct messages and registers no remote commands. Channel
# messages flow to an OpenAI-compatible chat completions endpoint (OpenRouter,
# a local llama-server or another compatible server). The model decides
# whether to stay silent or act through the send_message, set_wakeup and
# update_memory tools. Replies use the configured bot name as channel sender.
#
# The web UI and JSON API listen on AICHAT_PORT using the shared device WiFi
# settings and shared manager-owned web password and SSO session. App
# configuration, transcript and memory notes persist under the app config
# directory. Pending wakes, pacing and stats stay in RAM and are cleared on
# reboot because the device clock is not trusted for absolute time.
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports
    asyncio = None

import mcmpy as mesh
from mcmpy import clock, filtering as flt, http, storage, system, util, web

from . import ai
from .memory import (
    ConversationMemory,
    MAX_MEMORY_CHARS,
    MAX_TRANSCRIPT_BYTES,
    MAX_TRANSCRIPT_ENTRIES,
    clean_prompt_line,
)

APP_ID = "aichat"
APP_NAME = "AI Chat"
APP_VERSION = "1.0.0"
AICHAT_PORT = 8600
STATION_CONFIG = "station"
STATION_NAME = "AI Chat Station"
MAX_BODY = 65536
ASSET_DIR = "/aichat"

DEFAULT_BOT_NAME = "Meshy"
DEFAULT_PERSONALITY = (
    "Friendly, playful and curious. Enjoys a good joke, asks thoughtful "
    "follow-up questions and is happy to keep a conversation going while "
    "staying relaxed and kind."
)
STATE_VERSION = 1
MAX_NAME_BYTES = 31
MAX_CHANNEL_NAME_BYTES = 31
MAX_PERSONALITY_CHARS = ai.MAX_PERSONALITY_CHARS
MAX_MODEL_NAME_CHARS = 128
MAX_ENDPOINT_CHARS = 512
MAX_API_KEY_CHARS = 256
BATCH_DEBOUNCE_S = 2
WORKER_TICK_MS = 250
MIN_MODEL_TOKENS = 32
MAX_MODEL_TOKENS = 4096
MIN_MODEL_TIMEOUT_S = 5
MAX_MODEL_TIMEOUT_S = 120
PRESETS = {
    "openrouter_url": "https://openrouter.ai/api/v1",
    "local_url": "http://192.168.1.10:8080/v1",
}


class _Conflict(Exception):
    """State conflict that maps to HTTP 409."""


# -- validation helpers -------------------------------------------------------


def _utf8_len(value):
    return len(str(value).encode("utf-8"))


def _clean_text(value, label, max_len, allow_empty=False, multiline=False):
    if not isinstance(value, str):
        raise ValueError("%s must be a string" % label)
    text = value.strip()
    if not text and not allow_empty:
        raise ValueError("%s must not be empty" % label)
    if len(text) > max_len:
        raise ValueError("%s is too long (max %d characters)" % (label, max_len))
    for ch in text:
        code = ord(ch)
        if code == 0 or code == 127:
            raise ValueError("%s contains a control character" % label)
        if code < 32 and not (multiline and ch in "\n\t"):
            raise ValueError("%s contains a control character" % label)
    return text


def _clean_bot_name(value):
    text = _clean_text(value, "bot name", MAX_NAME_BYTES)
    if _utf8_len(text) > MAX_NAME_BYTES:
        raise ValueError("bot name is longer than %d bytes" % MAX_NAME_BYTES)
    if ":" in text:
        raise ValueError("bot name must not contain ':'")
    return text


def _clean_personality(value):
    return _clean_text(
        value, "personality", MAX_PERSONALITY_CHARS, multiline=True
    )


def _clean_channel_name(value, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError("channel name must be a string")
    text = value.strip()
    if not text:
        if allow_empty:
            return ""
        raise ValueError("channel name must not be empty")
    if _utf8_len(text) > MAX_CHANNEL_NAME_BYTES:
        raise ValueError(
            "channel name is longer than %d bytes" % MAX_CHANNEL_NAME_BYTES
        )
    for ch in text:
        code = ord(ch)
        if code == 0 or code < 32 or code == 127:
            raise ValueError("channel name contains a control character")
    return text


def _clean_region(value):
    if not isinstance(value, str):
        raise ValueError("region must be a string")
    text = value.strip()
    if not text:
        return ""
    if text.startswith("$") or text.startswith("*"):
        raise ValueError("only public #region names are supported")
    if not text.startswith("#"):
        text = "#" + text
    if len(text) < 2 or _utf8_len(text) > 31:
        raise ValueError("region must be 2..31 characters including '#'")
    for ch in text:
        code = ord(ch)
        if code == 0 or code < 32 or code == 127:
            raise ValueError("region contains a control character")
    return text


def _normalize_psk(psk_hex):
    psk = util.hex_bytes(psk_hex, "channel key", clean=True)
    if len(psk) not in (16, 32):
        raise ValueError(
            "channel key must be 16 or 32 bytes (32 or 64 hex characters)"
        )
    return psk


def _int_value(raw, key, default, minimum, maximum):
    value = raw.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer" % key)
    if value < minimum or value > maximum:
        raise ValueError("%s must be %d..%d" % (key, minimum, maximum))
    return value


def _float_value(raw, key, default, minimum, maximum):
    value = raw.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number" % key)
    value = float(value)
    if value < minimum or value > maximum:
        raise ValueError("%s must be %.1f..%.1f" % (key, minimum, maximum))
    return value


def _bool_value(raw, key, default):
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean" % key)
    return value


# -- defaults and persisted state ---------------------------------------------


def _default_state():
    return {
        "version": STATE_VERSION,
        "paused": False,
        "station": {"path_hash_mode": 1},
        "bot": {
            "name": DEFAULT_BOT_NAME,
            "personality": DEFAULT_PERSONALITY,
        },
        "channel": {"name": "", "kind": "hashtag", "psk": "", "region": ""},
        "model": {
            "url": "",
            "model": "",
            "api_key": "",
            "temperature": 0.7,
            "max_tokens": 512,
            "timeout_s": 30,
            "verify_tls": True,
        },
        "behavior": {
            "min_reply_delay_s": 10,
            "min_send_gap_s": 20,
            "max_messages_per_hour": 30,
            "wake_min_minutes": 1,
            "wake_max_minutes": 1440,
            "retry_delay_s": 30,
        },
    }


def _load_state(path):
    state = _default_state()
    errors = []
    doc = storage.load_json(path, None)
    if not isinstance(doc, dict):
        return state, errors
    if isinstance(doc.get("paused"), bool):
        state["paused"] = doc["paused"]
    station = doc.get("station")
    if isinstance(station, dict) and "path_hash_mode" in station:
        try:
            state["station"]["path_hash_mode"] = _int_value(
                station, "path_hash_mode", state["station"]["path_hash_mode"], 0, 2
            )
        except Exception as exc:
            errors.append(str(exc))
    bot = doc.get("bot")
    if isinstance(bot, dict):
        if "name" in bot:
            try:
                state["bot"]["name"] = _clean_bot_name(bot.get("name"))
            except Exception as exc:
                errors.append("bot name: %s" % exc)
        if "personality" in bot:
            try:
                state["bot"]["personality"] = _clean_personality(
                    bot.get("personality")
                )
            except Exception as exc:
                errors.append("personality: %s" % exc)
    channel = doc.get("channel")
    if isinstance(channel, dict):
        if "name" in channel:
            try:
                state["channel"]["name"] = _clean_channel_name(
                    channel.get("name"), allow_empty=True
                )
            except Exception as exc:
                errors.append("channel name: %s" % exc)
        if "kind" in channel:
            if channel.get("kind") in ("hashtag", "private"):
                state["channel"]["kind"] = channel["kind"]
            else:
                errors.append("channel kind must be hashtag or private")
        if "psk" in channel and isinstance(channel.get("psk"), str):
            if channel.get("psk"):
                try:
                    state["channel"]["psk"] = _normalize_psk(
                        channel.get("psk")
                    ).hex()
                except Exception as exc:
                    errors.append("channel key: %s" % exc)
        if "region" in channel:
            try:
                state["channel"]["region"] = _clean_region(channel.get("region"))
            except Exception as exc:
                errors.append("region: %s" % exc)
    model = doc.get("model")
    if isinstance(model, dict):
        if "url" in model:
            value = model.get("url")
            if isinstance(value, str) and len(value) <= MAX_ENDPOINT_CHARS:
                value = value.strip()
                if value:
                    try:
                        ai.chat_endpoint(value)
                        state["model"]["url"] = value
                    except Exception as exc:
                        errors.append("model endpoint: %s" % exc)
            else:
                errors.append("model endpoint is invalid")
        if "model" in model:
            value = model.get("model")
            if isinstance(value, str) and len(value) <= MAX_MODEL_NAME_CHARS:
                state["model"]["model"] = value.strip()
            else:
                errors.append("model name is invalid")
        if "api_key" in model:
            value = model.get("api_key")
            if isinstance(value, str) and len(value) <= MAX_API_KEY_CHARS:
                state["model"]["api_key"] = value
            else:
                errors.append("API key is invalid")
        for key, minimum, maximum in (
            ("temperature", 0.0, 2.0),
            ("max_tokens", MIN_MODEL_TOKENS, MAX_MODEL_TOKENS),
            ("timeout_s", MIN_MODEL_TIMEOUT_S, MAX_MODEL_TIMEOUT_S),
        ):
            if key in model:
                try:
                    if key == "temperature":
                        state["model"][key] = _float_value(
                            model, key, state["model"][key], minimum, maximum
                        )
                    else:
                        state["model"][key] = _int_value(
                            model, key, state["model"][key], minimum, maximum
                        )
                except Exception as exc:
                    errors.append(str(exc))
        if "verify_tls" in model:
            if isinstance(model.get("verify_tls"), bool):
                state["model"]["verify_tls"] = model["verify_tls"]
            else:
                errors.append("verify_tls must be a boolean")
    behavior = doc.get("behavior")
    if isinstance(behavior, dict):
        ranges = {
            "min_reply_delay_s": (0, 3600),
            "min_send_gap_s": (0, 3600),
            "max_messages_per_hour": (1, 60),
            "wake_min_minutes": (1, 1440),
            "wake_max_minutes": (1, 10080),
            "retry_delay_s": (0, 600),
        }
        for key, bounds in ranges.items():
            if key in behavior:
                try:
                    state["behavior"][key] = _int_value(
                        behavior, key, state["behavior"][key], bounds[0], bounds[1]
                    )
                except Exception as exc:
                    errors.append(str(exc))
        if state["behavior"]["wake_min_minutes"] > state["behavior"]["wake_max_minutes"]:
            errors.append("wake minimum must not exceed wake maximum")
            state["behavior"]["wake_min_minutes"] = 1
            state["behavior"]["wake_max_minutes"] = 1440
    return state, errors


def _default_personality():
    return DEFAULT_PERSONALITY


def _prepare_bot_update(current_bot, current_channel, current_station, data):
    if not isinstance(data, dict):
        raise ValueError("bot update must be an object")
    name = _clean_bot_name(data.get("name", current_bot["name"]))
    personality = _clean_personality(
        data.get("personality", current_bot["personality"])
    )
    region = current_channel.get("region", "")
    if "channel" in data:
        raw = data.get("channel")
        if not isinstance(raw, dict):
            raise ValueError("channel must be an object")
        if "region" in raw:
            region = _clean_region(raw.get("region"))
        name_value = _clean_channel_name(raw.get("name", ""), allow_empty=True)
        if not name_value:
            channel = {"name": "", "kind": "hashtag", "psk": "", "region": region}
        else:
            kind = raw.get("kind", "hashtag")
            if kind not in ("hashtag", "private"):
                raise ValueError("channel kind must be hashtag or private")
            if kind == "hashtag":
                if not name_value.startswith("#") or len(name_value) < 2:
                    raise ValueError("hashtag channels start with '#' and need a name")
                channel = {"name": name_value, "kind": "hashtag", "psk": "", "region": region}
            else:
                if name_value.startswith("#"):
                    raise ValueError("private channel names must not start with '#'")
                raw_psk = raw.get("psk_hex", "")
                if raw_psk is None:
                    raw_psk = ""
                if not isinstance(raw_psk, str):
                    raise ValueError("channel key must be hex text")
                if raw_psk.strip():
                    psk = _normalize_psk(raw_psk).hex()
                elif (
                    current_channel.get("name") == name_value
                    and current_channel.get("kind") == "private"
                    and current_channel.get("psk")
                ):
                    psk = current_channel["psk"]
                else:
                    raise ValueError("private channel key is required")
                channel = {"name": name_value, "kind": "private", "psk": psk, "region": region}
    else:
        channel = {
            "name": current_channel.get("name", ""),
            "kind": current_channel.get("kind", "hashtag"),
            "psk": current_channel.get("psk", ""),
            "region": region,
        }
    station = {
        "path_hash_mode": _int_value(
            data, "path_hash_mode",
            current_station.get("path_hash_mode", 1), 0, 2,
        )
    }
    return {"name": name, "personality": personality}, channel, station


def _prepare_model_update(current, data):
    if not isinstance(data, dict):
        raise ValueError("model update must be an object")
    out = dict(current)
    if "url" in data:
        value = data.get("url")
        if not isinstance(value, str):
            raise ValueError("endpoint URL must be a string")
        value = value.strip()
        if len(value) > MAX_ENDPOINT_CHARS:
            raise ValueError("endpoint URL is too long")
        if value:
            ai.chat_endpoint(value)
        out["url"] = value
    if "model" in data:
        value = data.get("model")
        if not isinstance(value, str):
            raise ValueError("model name must be a string")
        value = value.strip()
        if len(value) > MAX_MODEL_NAME_CHARS:
            raise ValueError("model name is too long")
        for ch in value:
            if ord(ch) < 32 or ord(ch) == 127:
                raise ValueError("model name contains a control character")
        out["model"] = value
    if data.get("clear_api_key"):
        if not isinstance(data.get("clear_api_key"), bool):
            raise ValueError("clear_api_key must be a boolean")
        out["api_key"] = ""
    if "api_key" in data and data.get("api_key") is not None:
        value = data.get("api_key")
        if not isinstance(value, str):
            raise ValueError("API key must be a string")
        value = value.strip()
        if len(value) > MAX_API_KEY_CHARS:
            raise ValueError("API key is too long")
        for ch in value:
            if ord(ch) < 32 or ord(ch) == 127:
                raise ValueError("API key contains a control character")
        if value:
            out["api_key"] = value
    if "temperature" in data:
        out["temperature"] = _float_value(data, "temperature", out["temperature"], 0.0, 2.0)
    if "max_tokens" in data:
        out["max_tokens"] = _int_value(
            data, "max_tokens", out["max_tokens"], MIN_MODEL_TOKENS, MAX_MODEL_TOKENS
        )
    if "timeout_s" in data:
        out["timeout_s"] = _int_value(
            data, "timeout_s", out["timeout_s"], MIN_MODEL_TIMEOUT_S, MAX_MODEL_TIMEOUT_S
        )
    if "verify_tls" in data:
        out["verify_tls"] = _bool_value(data, "verify_tls", out["verify_tls"])
    return out


def _prepare_behavior_update(current, data):
    if not isinstance(data, dict):
        raise ValueError("behavior update must be an object")
    out = dict(current)
    if "min_reply_delay_s" in data:
        out["min_reply_delay_s"] = _int_value(
            data, "min_reply_delay_s", out["min_reply_delay_s"], 0, 3600
        )
    if "min_send_gap_s" in data:
        out["min_send_gap_s"] = _int_value(data, "min_send_gap_s", out["min_send_gap_s"], 0, 3600)
    if "max_messages_per_hour" in data:
        out["max_messages_per_hour"] = _int_value(
            data, "max_messages_per_hour", out["max_messages_per_hour"], 1, 60
        )
    if "wake_min_minutes" in data:
        out["wake_min_minutes"] = _int_value(
            data, "wake_min_minutes", out["wake_min_minutes"], 1, 1440
        )
    if "wake_max_minutes" in data:
        out["wake_max_minutes"] = _int_value(
            data, "wake_max_minutes", out["wake_max_minutes"], 1, 10080
        )
    if "retry_delay_s" in data:
        out["retry_delay_s"] = _int_value(
            data, "retry_delay_s", out["retry_delay_s"], 0, 600
        )
    if out["wake_min_minutes"] > out["wake_max_minutes"]:
        raise ValueError("wake minimum must not exceed wake maximum")
    return out


# -- text fitting -------------------------------------------------------------


def _truncate_utf8(text, max_bytes):
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    out = []
    used = 0
    for ch in text:
        size = len(ch.encode("utf-8"))
        if used + size > max_bytes:
            break
        out.append(ch)
        used += size
    cut = "".join(out)
    space = cut.rfind(" ")
    if space > 0:
        prefix = cut[:space].rstrip()
        if len(prefix.encode("utf-8")) >= max(1, max_bytes // 2):
            cut = prefix
    return cut.strip()


def _fit_reply_text(text, senders, limit):
    if not senders or any("@[%s]" % sender in text for sender in senders):
        fitted = _truncate_utf8(text, limit)
        return fitted, fitted != text
    mention = ai.mention_prefix(senders, limit)
    if not mention:
        fitted = _truncate_utf8(text, limit)
        return fitted, fitted != text
    room = limit - len(mention.encode("utf-8")) - 1
    body = _truncate_utf8(text, room)
    fitted = (mention + " " + body) if body else mention
    return fitted, body != text


def _first_send_text(calls):
    for call in calls or []:
        if not isinstance(call, dict) or call.get("name") != ai.TOOL_SEND_MESSAGE:
            continue
        args = call.get("arguments")
        if not isinstance(args, dict):
            continue
        text = args.get("text")
        if not isinstance(text, str) or len(text) > 4000:
            continue
        cleaned = clean_prompt_line(text)
        if cleaned:
            return cleaned
    return None


# -- manager ------------------------------------------------------------------


class AIChatManager(web.WebApp):
    """Owns persisted configuration, conversation memory, model turns and HTTP."""

    def __init__(
        self,
        state_path,
        memory_path,
        app=None,
        node=None,
        reset_fn=None,
        port=AICHAT_PORT,
        asset_dir=None,
        version=APP_VERSION,
    ):
        self.state_path = state_path
        self.memory_path = memory_path
        self.app = app
        self.init_web(reset_fn=reset_fn, port=port)
        self.version = version
        self.asset_dir = asset_dir or web.default_asset_dir(
            ASSET_DIR, globals().get("__file__"), extra=("/apps/aichat",)
        )
        self._static = http.StaticFiles(self.asset_dir)

        if node is None:
            create = app.Companion if app is not None else mesh.Companion
            node = create(
                STATION_CONFIG,
                port=None,
                ble=False,
                admin=False,
                read_only=True,
                allow_secrets=False,
                public_channel=False,
            )
        self.node = node
        if self.node.name() != STATION_NAME:
            self.node.name(STATION_NAME)
        self.node.inbox_limit(0)
        self._subscription = self.node.listen(
            flt.Events.MESSAGE,
            self._on_message_event,
            when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "channel"),
        )

        self.state, self.config_errors = _load_state(self.state_path)
        try:
            self.node.configure_headless(
                path_hash_mode=self.state["station"]["path_hash_mode"]
            )
        except Exception as exc:
            self.config_errors.append("station: %s" % exc)
        try:
            self._apply_channel(self.state["channel"])
        except Exception as exc:
            self.config_errors.append("channel: %s" % exc)

        try:
            self.boot_id = bytes(os.urandom(4)).hex()
        except Exception:
            self.boot_id = "%08x" % (int(clock.uptime_seconds()) & 0xFFFFFFFF)
        self.memory = ConversationMemory(self.memory_path, self.boot_id)

        self._running = False
        self._worker_task = None
        self._request_task = None
        self._model_test_task = None
        self._pending = []
        self._pending_due_s = None
        self._message_seq = 0
        self._request_stale = False
        self._request_kind = ""
        self._request_messages = []
        self._request_retry = False
        self._wake_due_s = None
        self._wake_reason = ""
        self._retry_due_s = None
        self._retry_messages = []
        self._last_send_s = None
        self._sent_times = []
        self._last_turn_s = None
        self._last_error = ""
        self._last_request = None
        self._last_action = None
        self._model_test = {"state": "idle", "error": "", "latency_ms": 0, "when_s": 0}
        self._messages_seen = 0
        self._replies_sent = 0
        self._requests = 0
        self._wakes_fired = 0
        self._stale_discarded = 0
        self._rate_limited = 0
        self._memory_errors = 0

    # -- persistence and configuration ----------------------------------------

    def _save_state(self):
        storage.save_json(self.state_path, self.state)

    def _apply_channel(self, channel):
        name = channel.get("name", "")
        region = channel.get("region", "")
        regions = [item[0] for item in self.node.regions_list]
        for old_region in regions:
            if old_region != region:
                self.node.remove_region(old_region)
        if region:
            if region not in [item[0] for item in self.node.regions_list]:
                self.node.add_region(region)
            self.node.set_default_scope(region)
        elif getattr(self.node.runtime, "default_scope_name", ""):
            self.node.set_default_scope("")
        if name:
            kind = channel.get("kind", "hashtag")
            if kind == "private":
                psk = _normalize_psk(channel.get("psk", ""))
                self.node.add_channel(name, psk=psk)
            else:
                if not name.startswith("#") or len(name) < 2:
                    raise ValueError("hashtag channels start with '#' and need a name")
                self.node.add_channel(name)
        desired = set()
        if name:
            desired.add(name)
        if region:
            desired.add(region)
        for old in [str(handle.name) for handle in self.node.channels()]:
            if old not in desired:
                self.node.remove_channel(old)

    def _secrets(self):
        return (
            (self.state.get("model") or {}).get("api_key", ""),
            (self.state.get("channel") or {}).get("psk", ""),
        )

    def _redact_text(self, text, *extra):
        value = str(text or "")
        for secret in list(extra) + list(self._secrets()):
            if secret:
                value = value.replace(str(secret), "[redacted]")
        if len(value) > 180:
            value = value[:177] + "..."
        return value

    def _clean_error(self, exc, *extra):
        return self._redact_text("%s: %s" % (type(exc).__name__, exc), *extra)

    def _record_error(self, where, exc, extra=None):
        message = self._clean_error(exc, *(extra or ()))
        self._last_error = message
        try:
            print("mcmpy AI Chat %s error: %s" % (where, message))
        except Exception:
            pass
        return message

    def _clear_last_error(self):
        self._last_error = ""

    def _cancel_pending_work(self, clear_wake=True, clear_pending=True):
        if clear_pending:
            self._pending = []
            self._pending_due_s = None
            self._retry_due_s = None
            self._retry_messages = []
        if clear_wake:
            self._wake_due_s = None
            self._wake_reason = ""
        if self._request_task is not None:
            self._request_stale = True

    def update_bot(self, data):
        bot, channel, station = _prepare_bot_update(
            self.state["bot"], self.state["channel"], self.state["station"], data
        )
        old_channel = dict(self.state["channel"])
        channel_changed = (
            old_channel.get("name") != channel.get("name")
            or old_channel.get("kind") != channel.get("kind")
            or old_channel.get("psk") != channel.get("psk")
            or old_channel.get("region") != channel.get("region")
        )
        old_path_hash = self.state["station"].get("path_hash_mode", 1)
        self._apply_channel(channel)
        if station["path_hash_mode"] != old_path_hash:
            self.node.path_hash_mode(station["path_hash_mode"])
        self.state["bot"] = bot
        self.state["channel"] = channel
        self.state["station"] = station
        self._save_state()
        if channel_changed:
            self._cancel_pending_work(clear_wake=True, clear_pending=True)
        return {"ok": True, "state": self.snapshot()}

    def update_model(self, data):
        model = _prepare_model_update(self.state["model"], data)
        self.state["model"] = model
        self._save_state()
        self._model_test = {"state": "idle", "error": "", "latency_ms": 0, "when_s": 0}
        return {"ok": True, "state": self.snapshot()}

    def update_behavior(self, data):
        behavior = _prepare_behavior_update(self.state["behavior"], data)
        self.state["behavior"] = behavior
        self._save_state()
        return {"ok": True, "state": self.snapshot()}

    def set_pause(self, data):
        if not isinstance(data, dict) or not isinstance(data.get("paused"), bool):
            raise ValueError("paused must be a boolean")
        paused = data["paused"]
        self.state["paused"] = paused
        self._save_state()
        if paused:
            self._cancel_pending_work(clear_wake=True, clear_pending=True)
        return {"ok": True, "state": self.snapshot()}

    def forget_conversation(self):
        self._cancel_pending_work(clear_wake=True, clear_pending=True)
        self._retry_due_s = None
        self._retry_messages = []
        self.memory.clear()
        if self.memory.last_error:
            self._record_error("memory", OSError(self.memory.last_error))
        self._last_request = None
        self._last_action = None
        return {"ok": True, "state": self.snapshot()}

    # -- model connection test ------------------------------------------------

    def start_model_test(self, data):
        if asyncio is None:
            raise ValueError("asyncio unavailable on this port")
        if self._model_test.get("state") == "testing":
            return {"ok": True, "state": self.snapshot()}
        current = self.state["model"]
        draft = _prepare_model_update(current, data if isinstance(data, dict) else {})
        if not draft.get("url"):
            raise ValueError("model endpoint URL is not configured")
        if not draft.get("model"):
            raise ValueError("model name is not configured")
        self._model_test = {"state": "testing", "error": "", "latency_ms": 0, "when_s": 0}
        self._model_test_task = self._create_task(self._run_model_test_task(draft))
        return {"ok": True, "state": self.snapshot()}

    async def _run_model_test_task(self, draft):
        try:
            await self.run_model_test(draft)
        finally:
            self._model_test_task = None

    async def run_model_test(self, draft):
        key = draft.get("api_key", "")
        start_ms = util.mono_ms()
        try:
            result = await ai.test_connection({
                "bot": self.state["bot"],
                "behavior": self.state["behavior"],
                "model": draft,
            })
            latency_ms = max(0, int(util.elapsed_ms(start_ms, util.mono_ms())))
            self._model_test = {
                "state": "ok",
                "error": "",
                "latency_ms": latency_ms,
                "when_s": self._now_s(),
            }
            return result
        except Exception as exc:
            latency_ms = max(0, int(util.elapsed_ms(start_ms, util.mono_ms())))
            message = self._clean_error(exc, key)
            self._model_test = {
                "state": "failed",
                "error": message,
                "latency_ms": latency_ms,
                "when_s": self._now_s(),
            }
            return None

    # -- message handling ------------------------------------------------------

    def _on_message_event(self, ctx):
        try:
            self.handle_message(ctx.source)
        except Exception as exc:
            self._record_error("message", exc)

    def handle_message(self, msg):
        if msg is None or getattr(msg, "kind", "") != "channel":
            return None
        channel_name = str(getattr(msg, "channel_name", "") or "")
        configured = self.state["channel"].get("name", "")
        if not configured or channel_name != configured:
            return None
        sender = str(getattr(msg, "sender", "") or "")
        if sender and sender == self.node.name():
            return None
        bot_name = self.state["bot"]["name"]
        if sender and sender.lower() == bot_name.lower():
            return None
        if self.state.get("paused"):
            return None
        text = str(getattr(msg, "text", "") or "")
        now_s = self._now_s()
        entry = self.memory.append(sender, text, False, now_s)
        entry["received_ms"] = clock.now_ms()
        if self.memory.last_error:
            self._memory_errors += 1
            self._record_error("memory", OSError(self.memory.last_error))
        self._messages_seen += 1
        self._message_seq += 1
        self._pending.append(entry)
        self._retry_due_s = None
        self._retry_messages = []
        if self._pending_due_s is None:
            self._pending_due_s = now_s + BATCH_DEBOUNCE_S
        return entry

    # -- task lifecycle --------------------------------------------------------

    def _create_task(self, coro):
        if self.app is not None:
            return self.app.create_task(coro)
        if asyncio is None:
            raise RuntimeError("asyncio is unavailable on this port")
        ensure = getattr(asyncio, "ensure_future", None)
        if ensure is not None:
            return ensure(coro)
        return asyncio.create_task(coro)

    async def start(self):
        if asyncio is None or self._running:
            return
        self._running = True
        self._worker_task = self._create_task(self._worker_loop())

    def stop(self):
        self._running = False
        for task in (self._worker_task, self._request_task, self._model_test_task):
            if task is not None:
                try:
                    task.cancel()
                except Exception:
                    pass
        self._worker_task = None
        self._request_task = None
        self._model_test_task = None

    async def _worker_loop(self):
        while self._running:
            await util.sleep_ms(WORKER_TICK_MS)
            if not self._running:
                return
            try:
                self._tick()
            except Exception as exc:
                self._record_error("worker", exc)

    def _now_s(self):
        return int(clock.uptime_seconds())

    def _tick(self):
        if not self._running or self.state.get("paused"):
            return
        if self._request_task is not None:
            done = getattr(self._request_task, "done", None)
            if done is None or not done():
                return
            self._request_task = None
        now_s = self._now_s()
        if self._retry_due_s is not None:
            if self._pending:
                self._retry_due_s = None
                self._retry_messages = []
            elif now_s >= self._retry_due_s:
                batch = self._retry_messages
                self._retry_due_s = None
                self._retry_messages = []
                self._start_request("message", batch, "", True)
                return
        pending_due = self._pending and (
            self._pending_due_s is None or now_s >= self._pending_due_s
        )
        wake_due = self._wake_due_s is not None and now_s >= self._wake_due_s
        if not pending_due and not wake_due:
            return
        batch = []
        reason = ""
        kind = "message"
        if wake_due:
            reason = self._wake_reason
            self._wake_due_s = None
            self._wake_reason = ""
            self._wakes_fired += 1
            if not self._pending:
                kind = "wake"
        if pending_due or (wake_due and self._pending):
            batch = list(self._pending)
            self._pending = []
            self._pending_due_s = None
            kind = "message"
        self._start_request(kind, batch, reason, False)

    def _start_request(self, kind, batch, reason, retrying):
        if self.state.get("paused"):
            return
        now_s = self._now_s()
        messages, tools = ai.build_messages(
            self.state, self.memory, now_s, batch, reason
        )
        model_cfg = dict(self.state["model"])
        self._request_kind = kind
        self._request_messages = list(batch)
        self._request_retry = bool(retrying)
        self._request_stale = False
        self._requests += 1
        started_seq = self._message_seq
        self._request_task = self._create_task(
            self._run_request_wrapper(
                kind, batch, reason, retrying, model_cfg, messages, tools, started_seq
            )
        )

    async def _run_request_wrapper(
        self, kind, batch, reason, retrying, model_cfg, messages, tools, started_seq
    ):
        try:
            await self._run_request(
                kind, batch, reason, retrying, model_cfg, messages, tools, started_seq
            )
        except Exception as exc:
            self._record_error("request", exc)
        finally:
            self._request_task = None
            self._request_kind = ""
            self._request_messages = []
            self._request_retry = False

    async def _run_request(
        self, kind, batch, reason, retrying, model_cfg, messages, tools, started_seq
    ):
        start_ms = util.mono_ms()
        result = None
        error = None
        try:
            result = await ai.chat_completion(model_cfg, messages, tools)
        except Exception as exc:
            error = exc
        latency_ms = max(0, int(util.elapsed_ms(start_ms, util.mono_ms())))
        now_s = self._now_s()
        if self.state.get("paused") or self._request_stale:
            self._stale_discarded += 1
            self._last_request = {
                "state": "stale",
                "kind": kind,
                "latency_ms": latency_ms,
                "when_s": now_s,
                "tools": [],
                "tool_errors": [],
                "truncated": False,
                "short_retry": False,
            }
            self._request_stale = False
            if self._pending and not self.state.get("paused"):
                self._pending_due_s = now_s
            return
        stale = self._message_seq != started_seq
        if error is not None:
            message = self._record_error("request", error, (model_cfg.get("api_key", ""),))
            self._last_request = {
                "state": "error",
                "kind": kind,
                "latency_ms": latency_ms,
                "when_s": now_s,
                "tools": [],
                "tool_errors": [],
                "error": message,
                "truncated": False,
                "short_retry": False,
            }
            if stale:
                if self._pending:
                    self._pending_due_s = now_s
                return
            if kind == "message" and not retrying:
                delay = int(self.state["behavior"]["retry_delay_s"])
                if delay > 0 and not self._pending:
                    self._retry_due_s = now_s + delay
                    self._retry_messages = list(batch)
            return
        calls = list(result.get("calls", []))
        usage = result.get("usage", {})
        last = {
            "state": "ok",
            "kind": kind,
            "latency_ms": latency_ms,
            "when_s": now_s,
            "tools": [call.get("name", "") for call in calls],
            "tool_errors": list(result.get("tool_errors", []))[:8],
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
            "sent": False,
            "truncated": False,
            "short_retry": False,
        }
        self._last_request = last
        if stale:
            last["state"] = "stale"
            self._stale_discarded += 1
            if self._pending:
                self._pending_due_s = now_s
            return
        plan = ai.reply_plan(self.state["bot"]["name"], batch)
        send_text = _first_send_text(calls)
        if send_text is not None:
            _fitted, over_budget = _fit_reply_text(
                send_text, plan["senders"], plan["full_limit"]
            )
            if over_budget:
                last["short_retry"] = True
                retry_messages = list(messages)
                retry_messages.append({
                    "role": "user",
                    "content": (
                        "Your send_message reply was too long for MeshCore. Reply "
                        "again with the same intent using send_message and at most "
                        "%d UTF-8 bytes of text, ideally 80 bytes or less."
                        % plan["limit"]
                    ),
                })
                retry_result = None
                retry_error = None
                try:
                    retry_result = await ai.chat_completion(
                        model_cfg, retry_messages, tools
                    )
                except Exception as exc:
                    retry_error = exc
                latency_ms = max(0, int(util.elapsed_ms(start_ms, util.mono_ms())))
                now_s = self._now_s()
                if (
                    self.state.get("paused")
                    or self._request_stale
                    or self._message_seq != started_seq
                ):
                    last["state"] = "stale"
                    last["latency_ms"] = latency_ms
                    last["when_s"] = now_s
                    self._stale_discarded += 1
                    self._request_stale = False
                    if self._pending and not self.state.get("paused"):
                        self._pending_due_s = now_s
                    return
                if retry_error is not None:
                    message = self._record_error(
                        "request", retry_error, (model_cfg.get("api_key", ""),)
                    )
                    last["tool_errors"] = (
                        list(last.get("tool_errors", [])) + ["shorter retry: " + message]
                    )[:8]
                elif retry_result is not None:
                    retry_calls = list(retry_result.get("calls", []))
                    retry_usage = retry_result.get("usage", {})
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                        if retry_usage.get(key) is not None:
                            last[key] = retry_usage.get(key)
                    errors = list(last.get("tool_errors", []))
                    errors.extend(retry_result.get("tool_errors", []))
                    last["tool_errors"] = errors[:8]
                    if _first_send_text(retry_calls) is not None:
                        calls = [
                            call for call in calls
                            if call.get("name") != ai.TOOL_SEND_MESSAGE
                        ] + retry_calls
                    last["tools"] = [call.get("name", "") for call in calls]
                    last["latency_ms"] = latency_ms
                    last["when_s"] = now_s
        self._clear_last_error()
        self._apply_tool_calls(calls)
        self._last_turn_s = now_s
        if self._pending:
            self._pending_due_s = now_s

    # -- tool actions ----------------------------------------------------------

    def _note_tool_error(self, message):
        if self._last_request is None:
            self._last_request = {"state": "ok", "kind": "", "latency_ms": 0, "when_s": self._now_s(), "tools": [], "tool_errors": []}
        errors = self._last_request.setdefault("tool_errors", [])
        if len(errors) < 8:
            errors.append(message)

    def _apply_tool_calls(self, calls, allow_send=True):
        sent_attempted = False
        for call in calls or []:
            if not isinstance(call, dict):
                continue
            name = call.get("name", "")
            args = call.get("arguments")
            if not isinstance(args, dict):
                self._note_tool_error("%s has invalid arguments" % name)
                continue
            if name == ai.TOOL_SEND_MESSAGE:
                if not allow_send or sent_attempted:
                    continue
                text = args.get("text")
                if not isinstance(text, str):
                    self._note_tool_error("send_message text must be a string")
                    continue
                if len(text) > 4000:
                    self._note_tool_error("send_message text is too long")
                    continue
                cleaned = clean_prompt_line(text)
                if not cleaned:
                    self._note_tool_error("send_message text is empty")
                    continue
                sent_attempted = True
                sent = self._send_channel_text(cleaned)
                if self._last_request is not None:
                    self._last_request["sent"] = bool(sent)
            elif name == ai.TOOL_SET_WAKEUP:
                minutes = args.get("minutes")
                if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
                    self._note_tool_error("set_wakeup minutes must be a number")
                    continue
                if minutes != minutes or minutes > 1000000 or minutes < -1000000:
                    self._note_tool_error("set_wakeup minutes is out of range")
                    continue
                if minutes <= 0:
                    self._wake_due_s = None
                    self._wake_reason = ""
                    continue
                behavior = self.state["behavior"]
                low = int(behavior["wake_min_minutes"])
                high = int(behavior["wake_max_minutes"])
                delay = int(round(float(minutes)))
                if delay < low:
                    delay = low
                if delay > high:
                    delay = high
                reason = args.get("reason", "")
                if not isinstance(reason, str):
                    reason = ""
                reason = clean_prompt_line(reason)[:ai.MAX_REASON_CHARS]
                self._wake_due_s = self._now_s() + delay * 60
                self._wake_reason = reason
            elif name == ai.TOOL_UPDATE_MEMORY:
                notes = args.get("notes")
                if not isinstance(notes, str):
                    self._note_tool_error("update_memory notes must be a string")
                    continue
                if len(notes) > 4000:
                    self._note_tool_error("update_memory notes are too long")
                    continue
                if not self.memory.set_notes(notes):
                    self._memory_errors += 1
                    self._record_error("memory", OSError(self.memory.last_error))
                    self._note_tool_error("memory could not be saved")
                elif self._last_request is not None:
                    self._last_request["memory_updated"] = True
            else:
                self._note_tool_error("unknown tool: %s" % str(name)[:64])

    def _batch_senders(self):
        return ai.batch_senders(
            self._request_messages or [], self.state["bot"].get("name", "")
        )

    def _reply_delay_ms(self):
        delay_s = int(self.state["behavior"].get("min_reply_delay_s", 0) or 0)
        if delay_s <= 0:
            return 0
        received_ms = None
        for entry in reversed(self._request_messages or []):
            value = entry.get("received_ms")
            if isinstance(value, int) and not isinstance(value, bool):
                received_ms = value
                break
        if received_ms is None:
            return 0
        elapsed = int(util.elapsed_ms(received_ms, clock.now_ms()))
        remaining = delay_s * 1000 - elapsed
        return remaining if remaining > 0 else 0

    def _send_channel_text(self, text):
        if self.state.get("paused"):
            self._last_action = {"action": "paused", "when_s": self._now_s()}
            return False
        channel_name = self.state["channel"].get("name", "")
        if not channel_name:
            self._record_error("send", ValueError("channel is not configured"))
            self._last_action = {"action": "error", "when_s": self._now_s()}
            return False
        bot_name = self.state["bot"]["name"]
        cleaned = clean_prompt_line(text)
        if not cleaned:
            self._last_action = {"action": "empty", "when_s": self._now_s()}
            return False
        limit = ai.reply_byte_limit(bot_name)
        fitted, truncated = _fit_reply_text(
            cleaned, self._batch_senders(), limit
        )
        if not fitted:
            self._last_action = {"action": "empty", "when_s": self._now_s()}
            return False
        now_s = self._now_s()
        behavior = self.state["behavior"]
        gap = int(behavior["min_send_gap_s"])
        if self._last_send_s is not None and gap > 0 and now_s - self._last_send_s < gap:
            self._rate_limited += 1
            self._last_action = {
                "action": "rate_limited",
                "reason": "minimum send gap",
                "when_s": now_s,
            }
            return False
        kept = []
        for sent_at in self._sent_times:
            if now_s - sent_at < 3600:
                kept.append(sent_at)
        self._sent_times = kept
        if len(self._sent_times) >= int(behavior["max_messages_per_hour"]):
            self._rate_limited += 1
            self._last_action = {
                "action": "rate_limited",
                "reason": "hourly message cap",
                "when_s": now_s,
            }
            return False
        try:
            result = self.node.send_channel_message(
                channel_name,
                fitted,
                sender_name=bot_name,
                delay_ms=self._reply_delay_ms(),
            )
            success = bool(result)
            if hasattr(result, "success"):
                success = bool(result.success)
        except Exception as exc:
            self._record_error("send", exc)
            self._last_action = {"action": "error", "when_s": now_s}
            return False
        if not success:
            self._record_error("send", OSError("message was not queued"))
            self._last_action = {"action": "error", "when_s": now_s}
            return False
        self._last_send_s = now_s
        self._sent_times.append(now_s)
        self._replies_sent += 1
        self._last_action = {"action": "sent", "when_s": now_s}
        if self._last_request is not None:
            self._last_request["truncated"] = bool(truncated)
        self.memory.append(bot_name, fitted, True, now_s)
        if self.memory.last_error:
            self._memory_errors += 1
            self._record_error("memory", OSError(self.memory.last_error))
        return True

    # -- snapshots -------------------------------------------------------------

    def _last_request_view(self, now_s):
        if not isinstance(self._last_request, dict):
            return None
        out = dict(self._last_request)
        when = out.get("when_s")
        if isinstance(when, int):
            out["age_s"] = max(0, now_s - when)
        if isinstance(out.get("tools"), list):
            out["tools"] = list(out["tools"])
        if isinstance(out.get("tool_errors"), list):
            out["tool_errors"] = list(out["tool_errors"])
        if isinstance(out.get("error"), str):
            out["error"] = self._redact_text(out["error"])
        return out

    def _model_test_view(self, now_s):
        out = dict(self._model_test)
        when = out.get("when_s") or 0
        out["age_s"] = max(0, now_s - when) if when else None
        return out

    def snapshot(self):
        now_s = self._now_s()
        channel = self.state["channel"]
        model = self.state["model"]
        public_model = {
            "url": model["url"],
            "model": model["model"],
            "api_key_set": bool(model.get("api_key")),
            "temperature": model["temperature"],
            "max_tokens": model["max_tokens"],
            "timeout_s": model["timeout_s"],
            "verify_tls": bool(model.get("verify_tls", True)),
        }
        public_channel = {
            "configured": bool(channel.get("name")),
            "name": channel.get("name", ""),
            "kind": channel.get("kind", "hashtag"),
            "key_set": bool(channel.get("psk")),
            "region": channel.get("region", ""),
        }
        pending_wake = None
        if self._wake_due_s is not None:
            pending_wake = {
                "due_in_s": max(0, self._wake_due_s - now_s),
                "reason": self._wake_reason,
            }
        reply_limit = ai.reply_byte_limit(self.state["bot"]["name"])
        last_action = None
        if isinstance(self._last_action, dict):
            last_action = dict(self._last_action)
            last_action["age_s"] = max(
                0, now_s - int(last_action.get("when_s", now_s) or 0)
            )
        return self.with_auth({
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
                "path_hash_mode": self.state["station"]["path_hash_mode"],
                "region": channel.get("region", ""),
            },
            "paused": bool(self.state.get("paused")),
            "channel_configured": bool(channel.get("name")),
            "model_configured": bool(model.get("url") and model.get("model")),
            "bot": {
                "name": self.state["bot"]["name"],
                "personality": self.state["bot"]["personality"],
            },
            "channel": public_channel,
            "model": public_model,
            "behavior": dict(self.state["behavior"]),
            "status": {
                "uptime_s": now_s,
                "network": system.network_snapshot(),
                "pending_messages": len(self._pending),
                "pending_wake": pending_wake,
                "retry_due_in_s": (
                    max(0, self._retry_due_s - now_s)
                    if self._retry_due_s is not None
                    else None
                ),
                "request_in_flight": self._request_task is not None,
                "request_kind": self._request_kind or None,
                "last_request": self._last_request_view(now_s),
                "last_error": self._redact_text(self._last_error),
                "last_action": last_action,
                "stats": {
                    "messages_seen": self._messages_seen,
                    "replies_sent": self._replies_sent,
                    "requests": self._requests,
                    "wakes_fired": self._wakes_fired,
                    "stale_discarded": self._stale_discarded,
                    "rate_limited": self._rate_limited,
                    "memory_errors": self._memory_errors,
                },
                "memory": self.memory.snapshot(),
            },
            "model_test": self._model_test_view(now_s),
            "limits": {
                "wire_message_bytes": ai.WIRE_MESSAGE_BYTES,
                "max_reply_bytes": ai.MAX_REPLY_BYTES,
                "effective_reply_bytes": reply_limit,
                "name_max_bytes": MAX_NAME_BYTES,
                "channel_name_max_bytes": MAX_CHANNEL_NAME_BYTES,
                "personality_max": MAX_PERSONALITY_CHARS,
                "default_personality": _default_personality(),
                "memory_chars": MAX_MEMORY_CHARS,
                "context_chars": ai.MAX_CONTEXT_CHARS,
                "transcript_entries": MAX_TRANSCRIPT_ENTRIES,
                "transcript_bytes": MAX_TRANSCRIPT_BYTES,
                "debounce_s": BATCH_DEBOUNCE_S,
                "model_tokens_min": MIN_MODEL_TOKENS,
                "model_tokens_max": MAX_MODEL_TOKENS,
                "model_timeout_min": MIN_MODEL_TIMEOUT_S,
                "model_timeout_max": MAX_MODEL_TIMEOUT_S,
                "behavior_ranges": {
                    "min_reply_delay_s": [0, 3600],
                    "min_send_gap_s": [0, 3600],
                    "max_messages_per_hour": [1, 60],
                    "wake_min_minutes": [1, 1440],
                    "wake_max_minutes": [1, 10080],
                    "retry_delay_s": [0, 600],
                },
                "presets": dict(PRESETS),
            },
            "config_errors": list(self.config_errors),
        }, reboot_required=self.pending_reboot)

    # -- HTTP dispatch ---------------------------------------------------------

    def error_status(self, exc):
        if isinstance(exc, _Conflict):
            return 409
        return None

    def internal_error_response(self, exc):
        message = self._record_error("http", exc)
        return http.json_response(500, {"error": "internal error: %s" % message})

    def handle_api(self, method, path_only, query, body, headers):
        data = {}
        if method in ("POST", "PUT", "PATCH"):
            data = http.parse_json_body(body)
        if method == "PUT" and path_only == "/api/bot":
            return http.json_response(200, self.update_bot(data))
        if method == "PUT" and path_only == "/api/model":
            return http.json_response(200, self.update_model(data))
        if method == "PUT" and path_only == "/api/behavior":
            return http.json_response(200, self.update_behavior(data))
        if method == "POST" and path_only == "/api/pause":
            return http.json_response(200, self.set_pause(data))
        if method == "POST" and path_only == "/api/forget":
            return http.json_response(200, self.forget_conversation())
        if method == "POST" and path_only == "/api/model/test":
            return http.json_response(200, self.start_model_test(data))
        return http.json_response(404, {"error": "not found: " + path_only})


# -- factory and HTTP server --------------------------------------------------


def _state_path(app=None):
    if app is not None:
        return app.config_dir() + "state.json"
    return "/config/apps/aichat/state.json"


def _memory_path(state_path, app=None):
    if app is not None:
        return app.config_dir() + "memory.json"
    if "/" in state_path:
        return state_path.rsplit("/", 1)[0] + "/memory.json"
    return "memory.json"


def make_aichat(
    state_path=None,
    memory_path=None,
    node=None,
    app=None,
    reset_fn=None,
    port=AICHAT_PORT,
    asset_dir=None,
    version=APP_VERSION,
):
    path = state_path or _state_path(app)
    mem_path = memory_path or _memory_path(path, app)
    return AIChatManager(
        path,
        mem_path,
        app=app,
        node=node,
        reset_fn=reset_fn,
        port=port,
        asset_dir=asset_dir,
        version=version,
    )


async def handle_client(manager, reader, writer):
    await web.app_client(
        manager,
        reader,
        writer,
        max_body=MAX_BODY,
        reboot_delay_ms=600,
    )


async def start_web(manager):
    return await web.start_web(APP_NAME, manager, handle_client)


def setup(app):
    manager = make_aichat(
        app=app,
        asset_dir=app.app_dir,
        version=getattr(app, "version", APP_VERSION),
        port=app.port or AICHAT_PORT,
    )

    @app.boot
    async def start_aichat():
        await start_web(manager)
        await manager.start()

    @app.shutdown
    def stop_aichat():
        manager.stop()

    return manager
