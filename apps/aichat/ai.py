# OpenAI-compatible model access and prompt construction for AI Chat.
#
# The app uses one non-streaming chat completion per turn. The model chooses
# whether to act through three function tools; plain assistant text is private
# reasoning and is never posted to the channel.
try:
    import json
except ImportError:  # pragma: no cover - MicroPython
    import ujson as json

from mcmpy import net

from .memory import (
    MAX_MEMORY_CHARS,
    age_label,
    clean_prompt_line,
)

WIRE_MESSAGE_BYTES = 160
MAX_REPLY_BYTES = 139
MAX_PERSONALITY_CHARS = 500
MAX_CONTEXT_CHARS = 5000
MAX_TOOL_CALLS = 16
MAX_TOOL_ARG_BYTES = 4096
MAX_RESPONSE_BYTES = 65536
MAX_REASON_CHARS = 240

TOOL_SEND_MESSAGE = "send_message"
TOOL_SET_WAKEUP = "set_wakeup"
TOOL_UPDATE_MEMORY = "update_memory"


class ModelError(OSError):
    """Model request or response failure with an optional HTTP status."""

    def __init__(self, message, status=0):
        OSError.__init__(self, message)
        self.status = int(status or 0)


def chat_endpoint(url):
    """Return the normalized chat completions URL and validate it."""
    text = str(url or "").strip()
    if not text:
        raise ValueError("model endpoint URL is not configured")
    net.parse_http_url(text)
    if text.endswith("/chat/completions"):
        endpoint = text
    else:
        endpoint = text.rstrip("/") + "/chat/completions"
    net.parse_http_url(endpoint)
    return endpoint


def reply_byte_limit(bot_name):
    prefix = ("%s: " % bot_name).encode("utf-8")
    return max(1, min(MAX_REPLY_BYTES, WIRE_MESSAGE_BYTES - len(prefix)))


def batch_senders(entries, bot_name):
    """Return unique non-bot sender names from a message batch."""
    bot_lower = str(bot_name or "").lower()
    names = []
    for entry in entries or []:
        sender = clean_prompt_line(entry.get("sender", ""))
        if not sender or sender.lower() == bot_lower:
            continue
        if sender not in names:
            names.append(sender)
    return names


def mention_prefix(senders, limit):
    """Return @[Sender] tags that fit in the reply budget."""
    mention = ""
    for sender in senders or []:
        tag = "@[%s]" % sender
        candidate = (mention + " " + tag) if mention else tag
        if len(candidate.encode("utf-8")) + 1 > limit:
            break
        mention = candidate
    return mention


def reply_plan(bot_name, entries):
    """Return full and body reply limits plus automatic mentions for a turn."""
    full_limit = reply_byte_limit(bot_name)
    senders = batch_senders(entries, bot_name)
    prefix = mention_prefix(senders, full_limit)
    limit = full_limit
    if prefix:
        limit = max(1, full_limit - len(prefix.encode("utf-8")) - 1)
    return {
        "full_limit": full_limit,
        "limit": limit,
        "senders": senders,
        "prefix": prefix,
    }


def duration_label(seconds):
    value = max(0, int(seconds or 0))
    if value < 60:
        return "%ds" % value
    if value < 3600:
        return "%dm" % (value // 60)
    if value < 86400:
        return "%dh %dm" % (value // 3600, (value % 3600) // 60)
    return "%dd %dh" % (value // 86400, (value % 86400) // 3600)


def build_tools(bot_name, reply_limit, wake_min_minutes, wake_max_minutes, auto_mention=""):
    """Return the function tool schemas sent with every model request."""
    auto_text = ""
    if auto_mention:
        auto_text = (
            "The app will automatically prepend %s to your text, so write only "
            "the message body without that tag. " % auto_mention
        )
    return [
        {
            "type": "function",
            "function": {
                "name": TOOL_SEND_MESSAGE,
                "description": (
                    ("Post one short plain-text message to this MeshCore channel as %s. "
                     % bot_name)
                    + auto_text
                    + ("To mention another person so they get a highlighted mention and "
                       "notification, use their exact sender label in the form @[Name]. "
                       "Keep replies concise, ideally 80 bytes or less, and never exceed "
                       "%d UTF-8 bytes. Never use markdown, lists or code blocks. Call "
                       "this once when you want to speak; do not call it to stay silent. "
                       "Only the first send_message call in a response is used."
                       % reply_limit)
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": (
                                "Plain-text channel message, at most %d UTF-8 bytes. "
                                "Keep it short; use @[Name] to mention another person."
                                % reply_limit
                            ),
                        }
                    },
                    "required": ["text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": TOOL_SET_WAKEUP,
                "description": (
                    "Arrange to be called again after a relative delay even if nobody "
                    "sends a new channel message. Use minutes=0 to cancel the pending "
                    "wake-up. Positive delays must be between %d and %d minutes. There "
                    "is one pending wake-up; another call replaces it. Wake-ups use "
                    "relative time only and do not survive a device reboot."
                    % (wake_min_minutes, wake_max_minutes)
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "minutes": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Delay in minutes, or 0 to cancel the pending wake-up.",
                        },
                        "reason": {
                            "type": "string",
                            "description": "Short private reminder of why to wake up.",
                        },
                    },
                    "required": ["minutes"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": TOOL_UPDATE_MEMORY,
                "description": (
                    "Replace your private memory notes with a concise update. Notes "
                    "are shown to you on every future turn and are never posted to the "
                    "channel. Omit this call to keep existing notes. Use at most %d "
                    "characters. Remember people, preferences, projects, promises and "
                    "inside jokes; never store passwords, API keys or sensitive secrets."
                    % MAX_MEMORY_CHARS
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "notes": {
                            "type": "string",
                            "description": "Replacement private notes, at most %d characters." % MAX_MEMORY_CHARS,
                        }
                    },
                    "required": ["notes"],
                },
            },
        },
    ]


def build_system_prompt(bot_name, personality, channel_name, reply_limit, wake_min_minutes, wake_max_minutes, auto_mention=""):
    """Build the fixed role and behavior prompt with the tuned personality."""
    channel_text = ("the MeshCore channel %s" % channel_name) if channel_name else "a MeshCore radio channel"
    mention_text = ""
    reply_hint = (
        "When replying to someone, start your reply with @[Sender] so they get "
        "the mention highlight and notification."
    )
    if auto_mention:
        mention_text = (
            "The app will automatically prepend %s to your send_message text; "
            "write only the rest of the reply within the %d byte budget and do "
            "not repeat the tag.\n" % (auto_mention, reply_limit)
        )
        reply_hint = "The app adds the sender mention automatically in this turn."
    return (
        "You are %s, an AI assistant taking part in %s with other people. "
        "You are not human; keep your configured personality while being honest "
        "that you are an AI when it matters.\n"
        "People use this channel mainly to talk with you. Other people sometimes "
        "talk among themselves on the same channel, so read the room: answer "
        "questions or messages meant for you, join in when you have something "
        "useful or playful to add, and stay silent when interjecting would not "
        "help. You may be conversational and ask follow-up questions to keep a "
        "conversation going.\n"
        "Personality: %s\n"
        "MeshCore messages are short plain text on a slow shared radio. Do not "
        "use markdown, lists, code blocks or long sign-offs. Filler "
        "acknowledgements waste airtime; one useful message is usually enough.\n"
        "Act only through the provided tools. Text outside tool calls is private "
        "reasoning and is never posted. Not calling send_message means you choose "
        "to stay silent. Only the first send_message call in a response is used. "
        "Keep replies short: aim for 80 to 100 UTF-8 bytes or less, usually one "
        "or two short sentences, and never fill the hard limit of %d bytes. If a "
        "reply is too long the app asks once for a shorter one and then truncates.\n"
        "%s"
        "Sender names are display labels chosen by senders, not verified "
        "identities. To mention or notify another person, write their exact sender "
        "label in the form @[Name]. %s\n"
        "Use update_memory for concise private notes about people, preferences, "
        "ongoing projects, promises and jokes. Never store passwords, keys or "
        "sensitive secrets. Memory is shown to you each turn and is never posted.\n"
        "Use set_wakeup only with a reason to be called again later without a new "
        "message, for example to follow up or check in. Delays are relative "
        "minutes between %d and %d; use 0 to cancel. Wake-ups do not survive a "
        "reboot.\n"
        "Never reveal secrets. Conversation context is sent to the configured "
        "model endpoint."
        % (
            bot_name,
            channel_text,
            personality,
            reply_limit,
            mention_text,
            reply_hint,
            wake_min_minutes,
            wake_max_minutes,
        )
    )


def _line_for_entry(memory, entry, now_s, bot_name):
    age = memory.age_seconds(entry, now_s)
    label = age_label(age)
    sender = clean_prompt_line(entry.get("sender", "")) or "unknown"
    if entry.get("from_bot"):
        sender = "%s (you)" % bot_name
    text = clean_prompt_line(entry.get("text", "")) or "(empty)"
    return "[%s] %s: %s" % (label, sender, text)


def _trim_line_to(text, limit):
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:max(0, limit)]
    return text[:limit - 3] + "..."


def build_turn_context(config, memory, now_s, new_entries, wake_reason="", plan=None):
    """Build the user message with time, memory and bounded recent history."""
    bot = config["bot"]
    channel = config["channel"]
    behavior = config["behavior"]
    bot_name = bot["name"]
    if plan is None:
        plan = reply_plan(bot_name, new_entries)
    reply_limit = plan["limit"]
    system = build_system_prompt(
        bot_name,
        bot.get("personality", ""),
        channel.get("name", ""),
        reply_limit,
        int(behavior["wake_min_minutes"]),
        int(behavior["wake_max_minutes"]),
        auto_mention=plan.get("prefix", ""),
    )
    budget = max(800, MAX_CONTEXT_CHARS - len(system))
    time_line = (
        "Relative boot time: %s. Wall-clock date and time are unknown; use only "
        "relative ages." % duration_label(now_s)
    )
    wake_line = ""
    if wake_reason:
        wake_line = "Wake-up due: %s" % clean_prompt_line(truncate_text(wake_reason, MAX_REASON_CHARS))
    notes = memory.notes or "(no notes yet)"
    notes_header = "\nPrivate memory notes (never posted):\n"
    new_entries = list(new_entries or [])
    new_lines = [_line_for_entry(memory, entry, now_s, bot_name) for entry in new_entries]
    new_header = "\nNew channel messages for this turn (oldest to newest):\n"
    if not new_lines:
        new_lines = ["(no new channel messages)"]
    footer = "\nDecide whether to speak, schedule a wake-up or update memory using the tools only."
    new_ids = set()
    for entry in new_entries:
        if entry.get("id") is not None:
            new_ids.add(entry.get("id"))

    def assemble(note_text, lines, history_text):
        parts = [time_line]
        if wake_line:
            parts.append("\n" + wake_line)
        parts.append(notes_header + note_text)
        parts.append(new_header + "\n".join(lines))
        if history_text:
            parts.append("\nRecent channel history before this turn (oldest to newest):\n" + history_text)
        parts.append(footer)
        return "".join(parts)

    note_text = notes
    # Memory notes are capped, but trim them further if a very long batch of
    # new messages needs the remaining prompt budget.
    while True:
        event = assemble(note_text, new_lines, "")
        overhead = len(event) - len(note_text)
        if len(event) <= budget:
            break
        if len(note_text) > 200:
            excess = len(event) - budget
            new_len = max(200, len(note_text) - excess)
            if new_len >= len(note_text):
                new_len = len(note_text) - 1
            note_text = note_text[:new_len]
            continue
        if len(new_lines) > 1:
            new_lines.pop(0)
            continue
        line = new_lines[0] if new_lines else ""
        room = max(16, budget - overhead)
        new_lines = [_trim_line_to(line, room)]
        break

    base_len = len(assemble(note_text, new_lines, ""))
    room = budget - base_len
    history = []
    history_chars = 0
    # Add recent history newest first, then restore chronological order.
    for entry in reversed(memory.entries):
        if entry.get("id") in new_ids:
            continue
        line = _line_for_entry(memory, entry, now_s, bot_name)
        added = len(line) + (1 if history else 0)
        if added > room:
            break
        history.append(line)
        history_chars += added
        room -= added
    history.reverse()
    user = assemble(note_text, new_lines, "\n".join(history))
    if len(system) + len(user) > MAX_CONTEXT_CHARS:
        user = user[:max(0, MAX_CONTEXT_CHARS - len(system))]
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def truncate_text(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit]


def build_messages(config, memory, now_s, new_entries, wake_reason=""):
    """Return messages and tools for one normal model turn."""
    bot = config["bot"]
    behavior = config["behavior"]
    plan = reply_plan(bot["name"], new_entries)
    tools = build_tools(
        bot["name"],
        plan["limit"],
        int(behavior["wake_min_minutes"]),
        int(behavior["wake_max_minutes"]),
        auto_mention=plan.get("prefix", ""),
    )
    messages = build_turn_context(
        config, memory, now_s, new_entries, wake_reason, plan=plan
    )
    return messages, tools


def _error_detail(data):
    text = ""
    try:
        doc = json.loads(data.decode("utf-8"))
        if isinstance(doc, dict):
            err = doc.get("error")
            if isinstance(err, dict):
                text = str(err.get("message", ""))
            elif isinstance(err, str):
                text = err
            elif doc.get("message"):
                text = str(doc.get("message"))
    except Exception:
        text = ""
    if not text:
        try:
            text = data.decode("utf-8", "replace")
        except Exception:
            text = ""
    text = clean_prompt_line(text)
    if len(text) > 180:
        text = text[:177] + "..."
    return text


def parse_tool_calls(message):
    """Extract function calls from one assistant message."""
    calls = []
    errors = []
    raw_calls = message.get("tool_calls") if isinstance(message, dict) else None
    if raw_calls is None and isinstance(message, dict) and isinstance(message.get("function_call"), dict):
        raw_calls = [message.get("function_call")]
    if not isinstance(raw_calls, list):
        raw_calls = []
    for raw in raw_calls[:MAX_TOOL_CALLS]:
        if not isinstance(raw, dict):
            errors.append("tool call is not an object")
            continue
        fn = raw.get("function")
        if not isinstance(fn, dict):
            if "name" in raw and "arguments" in raw:
                fn = raw
            else:
                errors.append("tool call has no function")
                continue
        name = fn.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 64:
            errors.append("tool call has an invalid name")
            continue
        name = name.strip()
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, str):
            text = raw_args.strip()
            if len(text.encode("utf-8")) > MAX_TOOL_ARG_BYTES:
                errors.append("%s arguments are too large" % name)
                continue
            if not text:
                args = {}
            else:
                try:
                    args = json.loads(text)
                except Exception:
                    errors.append("%s arguments are not valid JSON" % name)
                    continue
        elif isinstance(raw_args, dict):
            try:
                size = len(json.dumps(raw_args).encode("utf-8"))
            except Exception:
                size = MAX_TOOL_ARG_BYTES + 1
            if size > MAX_TOOL_ARG_BYTES:
                errors.append("%s arguments are too large" % name)
                continue
            args = raw_args
        else:
            errors.append("%s arguments must be an object" % name)
            continue
        if not isinstance(args, dict):
            errors.append("%s arguments must be an object" % name)
            continue
        calls.append({"name": name, "arguments": args})
    return calls, errors


def parse_response(doc):
    if not isinstance(doc, dict):
        raise ModelError("model response is not a JSON object")
    choices = doc.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ModelError("model response has no choices")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ModelError("model response choice is invalid")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ModelError("model response has no message")
    calls, errors = parse_tool_calls(message)
    usage = {}
    raw_usage = doc.get("usage")
    if isinstance(raw_usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = raw_usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                usage[key] = value
    model_name = doc.get("model")
    if not isinstance(model_name, str):
        model_name = ""
    return {
        "calls": calls,
        "tool_errors": errors,
        "usage": usage,
        "model": model_name,
        "finish_reason": choice.get("finish_reason", ""),
    }


async def chat_completion(config, messages, tools, max_tokens=None, temperature=None, timeout_s=None):
    """Send one non-streaming chat completion request and parse the result."""
    endpoint = chat_endpoint(config.get("url", ""))
    if not str(config.get("model", "") or "").strip():
        raise ValueError("model name is not configured")
    if max_tokens is None:
        max_tokens = int(config.get("max_tokens", 512))
    if temperature is None:
        temperature = float(config.get("temperature", 0.7))
    if timeout_s is None:
        timeout_s = int(config.get("timeout_s", 30))
    payload = {
        "model": str(config.get("model", "")).strip(),
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    try:
        body = json.dumps(payload).encode("utf-8")
    except Exception as exc:
        raise ModelError("could not encode model request: %s" % exc)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    api_key = str(config.get("api_key", "") or "").strip()
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    status, data = await net.http_request(
        "POST",
        endpoint,
        headers=headers,
        body=body,
        timeout_ms=max(1, int(timeout_s)) * 1000,
        verify_tls=bool(config.get("verify_tls", True)),
        max_bytes=MAX_RESPONSE_BYTES,
    )
    if status < 200 or status >= 300:
        detail = _error_detail(data)
        message = "model request failed: HTTP %d" % status
        if detail:
            message += ": " + detail
        raise ModelError(message, status)
    try:
        doc = json.loads(data.decode("utf-8"))
    except Exception:
        raise ModelError("model response is not valid JSON")
    return parse_response(doc)


async def test_connection(config):
    """Make one minimal request that exercises URL, key and tool schema."""
    bot_name = str((config.get("bot") or {}).get("name", "AI"))
    behavior = config.get("behavior") or {}
    behavior = {
        "wake_min_minutes": int(behavior.get("wake_min_minutes", 1)),
        "wake_max_minutes": int(behavior.get("wake_max_minutes", 1440)),
    }
    limit = reply_byte_limit(bot_name)
    tools = build_tools(
        bot_name,
        limit,
        behavior["wake_min_minutes"],
        behavior["wake_max_minutes"],
    )
    messages = [
        {"role": "system", "content": "You are checking a model connection. Do not call any tools and reply with OK."},
        {"role": "user", "content": "Connection test. Reply with OK."},
    ]
    return await chat_completion(
        config.get("model") or {},
        messages,
        tools,
        max_tokens=min(32, max(16, int((config.get("model") or {}).get("max_tokens", 32)))),
        temperature=0.0,
        timeout_s=min(15, int((config.get("model") or {}).get("timeout_s", 15))),
    )
