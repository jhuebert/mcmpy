# Direct-message BBS app built as a Companion node with an operator web console.
# Install as the "bbs" app from manager mode (app.json + this main.py).
#
# The command surface follows Supply Drop BBS over MeshCore direct messages:
# accounts and validation, rooms, paged reading and writing, private Mail,
# profiles, blocking, moderation and sysop administration. State and message
# logs are bounded JSON files under the app config directory. The web console
# on BBS_PORT uses the shared manager password and SSO cookie; Mail contents
# stay hidden from the browser and API.
import hashlib
import os

try:
    import asyncio
except ImportError:  # pragma: no cover - minimal ports without asyncio
    asyncio = None

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

import mcmpy as mesh
from mcmpy import auth, clock, filtering as flt, http, net, storage

APP_ID = "bbs"
APP_NAME = "BBS"
APP_VERSION = "2.1.0"
BBS_PORT = 8300
MAX_BODY = 65536
MAX_ACTIVITY = 64
MAX_EVENTS = 96
SESSION_HEADER = "x-mcmpy-session"
UNAUTHORIZED_BODY = b'{"error":"Sign in required","auth":"required"}'
ASSET_DIR = "/apps/bbs"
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

# Bounded storage and protocol limits.
MAX_USERS = 32
MAX_ROOMS = 12
MAX_ROOM_MESSAGES = 24
MAX_MAIL_MESSAGES = 64
MAX_BODY_BYTES = 512
MAX_BLOCKS = 8
MAX_SESSIONS = 16
MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_DISPLAY_NAME = 32
MAX_ROOM_NAME = 24
MAX_ROOM_DESC = 80
MAX_CHUNK_BYTES = 156
REPLY_PACE_MS = 5000
DEDUP_MS = 10000
SESSION_IDLE_MS = 24 * 3600 * 1000
CRED_TTL_S = 14 * 86400
MAX_CONTACTS = 255

LEVEL_UNVALIDATED = 0
LEVEL_USER = 10
LEVEL_AIDE = 50
LEVEL_SYSOP = 100
_LEVEL_ORDER = (LEVEL_UNVALIDATED, LEVEL_USER, LEVEL_AIDE, LEVEL_SYSOP)

ROOM_LOBBY = 1
ROOM_MAIL = 2
ROOM_AIDES = 3
ROOM_SYSOP = 4
ROOM_SYSTEM = 5
SYSTEM_USER = "bbs"
PAGE_SIZE = 5
MAX_SCAN = 10

WELCOME_MESSAGE = (
    "Welcome to BBS!\n"
    "Type 'register <username>' to create an account\n"
    "or 'login <username>' if you already have one.\n"
    "Type 'H' for a list of commands."
)
PENDING_MESSAGE = (
    "Your account is pending validation by an aide.\n"
    "Type H for help, WHOAMI to see your status, or Q to log out."
)
CANCELLED_DRAFT = "Cancelled. Nothing was sent."
LOGGED_OUT_TAIL = "You have been logged out."

HELP_ANON = (
    "REGISTER <user> <password>  create an account\n"
    "LOGIN <user> <password>     log in\n"
    "(omit password to be prompted)\n"
    "H  help   Q  quit"
)
HELP_LOGGED_IN = (
    "K  list rooms\n"
    "C  change room\n"
    "N  new messages\n"
    "E  enter message\n"
    "G  next unread\n"
    "M  go to Mail\n"
    "W  who's online\n"
    "Q  log out\n"
    "H all - help topics"
)
HELP_OVERVIEW = (
    "Help topics:\n"
    "H MAIL  H READ  H POST  H USERS\n"
    "H NAV  H ACCT\n"
    "H <command> for one command"
)
HELP_TOPICS = {
    "mail": (
        "Mail (private messages):\n"
        "M    go to Mail\n"
        "E    write (prompts)\n"
        "E @user msg  send inline\n"
        "N    read new\n"
        "F/R  older/newer\n"
        "S    scan\n"
        "D <#> delete"
    ),
    "read": (
        "Reading:\n"
        "N    read new messages\n"
        "F    forward (oldest first)\n"
        "R    reverse (newest first)\n"
        "F/R <#>  start at message #\n"
        "S    scan headers\n"
        ".FF  skip past unread"
    ),
    "post": (
        "Posting:\n"
        "D <#>  delete\n"
        "E      enter message (prompts)\n"
        "E msg  draft a post (. sends, C cancels)\n"
        "E @user msg  draft a DM inline"
    ),
    "users": (
        "Users:\n"
        "U         list active\n"
        "U banned  list banned\n"
        "U all     list all\n"
        "WHOIS <u> details"
    ),
    "users_aide": (
        "Users:\n"
        "U         list active\n"
        "U banned  list banned\n"
        "U all     list all\n"
        "SEARCH <q> find\n"
        "WHOIS <u> details"
    ),
    "nav": (
        "Navigation:\n"
        "C    change room\n"
        "G    unread here, else next room\n"
        "K    list known rooms\n"
        "M    go to Mail"
    ),
    "acct": (
        "Account:\n"
        "B      block / unblock a user\n"
        "PASSWD change your password\n"
        "PROFILE edit your display name\n"
        "Q      log out\n"
        "W      who's online\n"
        "H USERS - Users"
    ),
    "aide": (
        "Aide:\n"
        "PENDING  pending users\n"
        "V <u>   validate user\n"
        "BAN <u>  ban a user\n"
        "TIMEOUT <u> <d> suspend\n"
        ".ER     edit current room\n"
        ".EU <u> edit user\n"
        "H USERS - Users"
    ),
    "sysop": (
        "Sysop:\n"
        ".AIDE/.SYSOP/.USER <u>\n"
        ".C .DR .DU .PW rooms/users\n"
        "UNBAN <u> lift a ban\n"
        "OPENACCESS skip verify\n"
        "CLOSEACCESS require verify\n"
        "GUESTROOM <name>|OFF"
    ),
}
HELP_READING_MODE = (
    "Reading mode:\n"
    "F  next message\n"
    "R  previous message\n"
    "F/R <#>  jump to message\n"
    "E  reply (E <text> drafts)\n"
    "D  delete message\n"
    "H  this help  X  exit"
)
HELP_COMMANDS = {
    "h": "H [topic]  help; H all lists topics",
    "help": "H [topic]  help; H all lists topics",
    "?": "H [topic]  help; H all lists topics",
    "register": "REGISTER <user> [password]  create an account",
    "login": "LOGIN <user> [password]  log in",
    "k": "K  list rooms",
    "c": "C <room name or number>  change room",
    "g": "G  read unread here, else next room with unread",
    "m": "M  go to Mail",
    "n": "N  read new messages (5 at a time)",
    "f": "F [id]  read forward from oldest or message #id",
    "r": "R [id]  read reverse from newest or message #id",
    "s": "S  scan message headers",
    ".ff": ".FF  fast-forward past unread (mark read)",
    "e": "E [text]  write a message; . sends, C cancels",
    "d": "D <id>  delete message #id",
    "q": "Q  log out",
    "logout": "Q  log out",
    "w": "W  who's online",
    "whoami": "WHOAMI  show your account and current room",
    "whois": "WHOIS <user>  show account details",
    "profile": "PROFILE  edit your display name",
    "passwd": "PASSWD  change your password",
    "b": "B [+-]<user>  block or unblock a user",
    "u": "U [active|banned|all]  list accounts",
    "search": "SEARCH <query>  find accounts (Aide+)",
    "pending": "PENDING  list pending registrations",
    "v": "V <user>  validate a pending user",
    "ban": "BAN <user>  ban a user (Aide+)",
    "timeout": "TIMEOUT <user> <days>  suspend for 1-5 days",
    "unban": "UNBAN <user>  lift a ban (Sysop)",
    ".c": ".C <name>  create a room (Sysop)",
    ".dr": ".DR <name>  delete a custom room (Sysop)",
    ".er": ".ER  edit current room",
    ".eu": ".EU <user>  edit user",
    ".du": ".DU <user>  delete user (Sysop)",
    ".pw": ".PW <user>  reset to temporary password (Sysop)",
    ".aide": ".AIDE <user>  make a user an Aide (Sysop)",
    ".sysop": ".SYSOP <user>  make a user a Sysop (Sysop)",
    ".user": ".USER <user>  demote to User (Sysop)",
    "openaccess": "OPENACCESS  drop verification for new users (Sysop)",
    "closeaccess": "CLOSEACCESS  require verification (Sysop)",
    "guestroom": "GUESTROOM <name>|OFF  set guest room (Sysop)",
    "cancel": "CANCEL  abort the current workflow",
    "stop": "CANCEL  abort the current workflow",
    "x": "X  exit reading mode",
}

_LEVEL_NAMES = {
    LEVEL_UNVALIDATED: "unvalidated",
    LEVEL_USER: "user",
    LEVEL_AIDE: "aide",
    LEVEL_SYSOP: "sysop",
}
_LEVEL_SHORT = {
    LEVEL_UNVALIDATED: "unval",
    LEVEL_USER: "user",
    LEVEL_AIDE: "aide",
    LEVEL_SYSOP: "sysop",
}
_LEVEL_INPUT = {
    "unvalidated": LEVEL_UNVALIDATED,
    "unval": LEVEL_UNVALIDATED,
    "user": LEVEL_USER,
    "aide": LEVEL_AIDE,
    "sysop": LEVEL_SYSOP,
}


def _trim_line(text):
    if not text:
        return ""
    return text.strip(" \t\r\n\0")


def _strip_leading_noise(text):
    if not text:
        return ""
    return text.lstrip(" \t\r\n\0")


def _split_keyword(text):
    for i in range(len(text)):
        ch = text[i]
        if ch in " \t\r\n":
            return text[:i], text[i:].lstrip(" \t\r\n")
    return text, ""


def _is_cancel_line(text):
    return text.lower() in ("cancel", "stop")


def _parse_int(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return int(text, 10)
    except Exception:
        return None


def _byte_len(text):
    return len(text.encode("utf-8"))


def _take_bytes(text, max_bytes):
    used = 0
    out = []
    for ch in text:
        n = len(ch.encode("utf-8")) if ord(ch) > 127 else 1
        if used + n > max_bytes:
            break
        out.append(ch)
        used += n
    return "".join(out)


def _clip_bytes(text, max_bytes):
    if _byte_len(text) <= max_bytes:
        return text
    if max_bytes <= 3:
        return _take_bytes(text, max_bytes)
    return _take_bytes(text, max_bytes - 3) + "..."


def _chunk_text(text, limit=MAX_CHUNK_BYTES):
    if not text:
        return []
    chunks = []
    rest = text
    while rest:
        if _byte_len(rest) <= limit:
            chunks.append(rest)
            break
        used = 0
        cut = 0
        for ch in rest:
            n = len(ch.encode("utf-8")) if ord(ch) > 127 else 1
            if used + n > limit:
                break
            used += n
            cut += 1
        if cut <= 0:
            cut = 1
        piece = rest[:cut]
        nl = piece.rfind("\n")
        sp = piece.rfind(" ")
        if nl > 0 and nl >= cut - 40:
            piece = rest[:nl]
            rest = rest[nl + 1:]
        elif sp > 0 and sp >= cut - 30:
            piece = rest[:sp]
            rest = rest[sp + 1:]
        else:
            rest = rest[cut:]
        if piece:
            chunks.append(piece)
    return chunks


def _level_name(level):
    return _LEVEL_NAMES.get(int(level), "user")


def _level_short(level):
    return _LEVEL_SHORT.get(int(level), "user")


def _date_text(epoch):
    try:
        return clock.iso(int(epoch))[:10]
    except Exception:
        return "unknown"


def _normalize_username(raw):
    text = (raw or "").strip()
    if text.startswith("@"):
        text = text[1:]
    if not text:
        return ""
    return text.lower()


def _valid_username_syntax(name):
    if not name or len(name) > 32:
        return False
    for ch in name:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "-" or ch == "_"):
            return False
    return True


def _validate_new_username(raw):
    text = (raw or "").strip()
    if text.startswith("@"):
        text = text[1:]
    name = text.lower()
    if not name:
        return None, "Username can't be empty."
    if len(name) < 3:
        return None, "Username must be at least 3 characters."
    if len(name) > 32:
        return None, "Username must be at most 32 characters."
    for ch in name:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "-" or ch == "_"):
            return None, "Username may only contain letters, digits, - and _."
    if name[0] in "-_" or name[-1] in "-_":
        return None, "Username can't start or end with - or _."
    if name in (SYSTEM_USER, "system"):
        return None, "Username '%s' is reserved." % name
    return name, None


def _visible_text(text):
    return " ".join(str(text).replace("\r", "").split("\n"))


def _password_hash(password, salt):
    h = hashlib.sha256((salt + ":" + password).encode("utf-8")).digest()
    key = salt.encode("utf-8")
    for _ in range(32):
        h = hashlib.sha256(h + key).digest()
    return h.hex()


def _rand_hex(nbytes):
    try:
        raw = os.urandom(nbytes)
    except Exception:
        raw = hashlib.sha256(
            ("%d:%d" % (clock.now_ms(), clock.now_seconds())).encode("utf-8")
        ).digest()[:nbytes]
    return raw.hex()


class _AuthError(Exception):
    """Sign-in or session failure that maps to HTTP 401."""


class _Forbidden(Exception):
    """Permission or invariant failure that maps to HTTP 403."""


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
    for cand in (ASSET_DIR, here, "/apps/bbs", "apps/bbs"):
        if not cand:
            continue
        base = cand.rstrip("/")
        if storage.exists(base + "/index.html") or storage.exists(base + "/index.html.gz"):
            return base
    return ASSET_DIR


def _ring_append(items, item, limit):
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _session_state_label(session):
    wf = session.workflow
    if wf is None:
        return "Ready"
    if wf == "reading":
        return "Reading"
    if wf in ("compose_to", "compose_body", "compose_confirm"):
        return "Writing"
    if wf in (
        "reg_pass", "reg_confirm", "login_pass",
        "force_pw_new", "force_pw_confirm",
        "pw_old", "pw_new", "pw_confirm",
    ):
        return "Sign-in"
    if wf == "profile":
        return "Profile"
    if wf == "edit_room":
        return "Room editor"
    if wf == "edit_user":
        return "User editor"
    return "Prompt"


def _format_message(msg, is_mail):
    content = _visible_text(msg["body"])
    if is_mail:
        return "#%d [DM->%s] %s: %s" % (
            int(msg["id"]), msg["to"], msg["sender"], content
        )
    return "#%d %s: %s" % (int(msg["id"]), msg["sender"], content)


def _draft_preview(recipient, body):
    suffix = "\nType . to send, C to cancel"
    prefix = ("To %s: " % recipient) if recipient else ""
    room = 150 - _byte_len(prefix) - _byte_len(suffix)
    if room < 8:
        room = 8
    clipped = _clip_bytes(body, room)
    preview = prefix + clipped + suffix
    if _byte_len(preview) <= MAX_CHUNK_BYTES:
        return preview
    # Extremely long recipient names still must leave the instructions intact.
    return _clip_bytes(prefix + clipped, MAX_CHUNK_BYTES - _byte_len(suffix)) + suffix


def _builtin_rooms():
    return [
        {
            "id": ROOM_LOBBY,
            "name": "Lobby",
            "description": "Public gathering place",
            "read_only": False,
            "min_level": LEVEL_UNVALIDATED,
            "read_order": "oldest",
        },
        {
            "id": ROOM_MAIL,
            "name": "Mail",
            "description": "Private messages",
            "read_only": False,
            "min_level": LEVEL_USER,
            "read_order": "oldest",
        },
        {
            "id": ROOM_AIDES,
            "name": "Aides",
            "description": "Aide coordination room",
            "read_only": False,
            "min_level": LEVEL_AIDE,
            "read_order": "oldest",
        },
        {
            "id": ROOM_SYSOP,
            "name": "Sysop",
            "description": "Sysop coordination and system management",
            "read_only": False,
            "min_level": LEVEL_SYSOP,
            "read_order": "oldest",
        },
        {
            "id": ROOM_SYSTEM,
            "name": "System",
            "description": "System announcements",
            "read_only": True,
            "min_level": LEVEL_SYSOP,
            "read_order": "oldest",
        },
    ]


def _default_state():
    return {
        "v": 1,
        "next_user": 1,
        "next_room": 6,
        "next_msg": 1,
        "policy": {"require_verify": True, "guest_room": ""},
        "rooms": _builtin_rooms(),
        "users": [],
        "creds": {},
    }


class _Session:
    __slots__ = (
        "pubkey", "hex", "user_id", "workflow", "wdata", "room_id", "cursor",
        "last_raw", "last_raw_ms", "last_confirm", "rooms_next", "rooms_active",
        "parts", "part_i", "part_retry", "pending_ack", "due_ms",
        "last_seen_ms", "greeted", "notified_mail", "ended",
    )

    def __init__(self, pubkey):
        self.pubkey = pubkey
        self.hex = pubkey.hex()
        self.user_id = None
        self.workflow = None
        self.wdata = None
        self.room_id = ROOM_LOBBY
        self.cursor = None
        self.last_raw = None
        self.last_raw_ms = 0
        self.last_confirm = None
        self.rooms_next = None
        self.rooms_active = False
        self.parts = None
        self.part_i = 0
        self.part_retry = 0
        self.pending_ack = 0
        self.due_ms = 0
        self.last_seen_ms = 0
        self.greeted = False
        self.notified_mail = 0
        self.ended = False


class _Bbs:
    def __init__(
        self,
        node,
        app,
        data_dir,
        port=BBS_PORT,
        asset_dir=None,
        reset_fn=None,
        version=APP_VERSION,
    ):
        self.node = node
        self.app = app
        self.port = int(port)
        self.version = version
        self.reset_fn = reset_fn or _default_reset
        if asset_dir is None and app is not None:
            asset_dir = getattr(app, "app_dir", None)
        self.asset_dir = asset_dir or _default_asset_dir()
        self._static = http.StaticFiles(self.asset_dir, STATIC_FILES)
        if not data_dir.endswith("/"):
            data_dir += "/"
        self.data_dir = data_dir
        self.state_path = data_dir + "state.json"
        self.msg_dir = data_dir + "msgs"
        self.state = self._load_state()
        self.sessions = {}
        self.activity = []
        self._activity_seq = 0
        self._event_seq = 0
        self.events = []
        self._auth_failures = 0
        self._auth_blocked_until = 0
        self.pending_reboot = False
        self.pending_manager = False
        self._setup_contacts()
        node.listen(
            flt.Events.MESSAGE,
            self._on_dm,
            when=flt.ValueMatch(flt.Field.MESSAGE_KIND, flt.Operator.IS, "contact"),
        )
        node.listen(flt.Events.ADVERT, self._on_advert)
        node.listen(flt.Events.ACK, self._on_ack)
        every = app.every if app is not None else mesh.every
        every(1, self._drain)

    # -- time and storage -------------------------------------------------

    def _now(self):
        return int(clock.now_seconds())

    def _now_ms(self):
        return int(clock.now_ms())

    def _load_state(self):
        doc = storage.load_json(self.state_path, None)
        if not isinstance(doc, dict) or doc.get("v") != 1:
            return _default_state()
        state = doc
        policy = state.get("policy")
        if not isinstance(policy, dict):
            policy = {}
            state["policy"] = policy
        policy["require_verify"] = bool(policy.get("require_verify", True))
        policy["guest_room"] = str(policy.get("guest_room", "") or "")

        rooms = []
        raw_rooms = state.get("rooms")
        if not isinstance(raw_rooms, list):
            raw_rooms = []
        seen_rooms = {}
        for item in raw_rooms:
            if not isinstance(item, dict):
                continue
            try:
                rid = int(item.get("id", 0))
                name = str(item.get("name", "")).strip()
            except Exception:
                continue
            if rid <= 0 or not name or rid in seen_rooms:
                continue
            try:
                min_level = int(item.get("min_level", LEVEL_USER))
            except Exception:
                min_level = LEVEL_USER
            room = {
                "id": rid,
                "name": name,
                "description": str(item.get("description", "")),
                "read_only": bool(item.get("read_only", False)),
                "min_level": min_level,
                "read_order": "newest" if item.get("read_order") == "newest" else "oldest",
            }
            seen_rooms[rid] = room
            rooms.append(room)
        for room in _builtin_rooms():
            if room["id"] not in seen_rooms:
                rooms.append(room)
                seen_rooms[room["id"]] = room
        rooms.sort(key=lambda r: r["id"])
        if len(rooms) > MAX_ROOMS:
            rooms = rooms[:MAX_ROOMS]
        state["rooms"] = rooms

        users = []
        raw_users = state.get("users")
        if not isinstance(raw_users, list):
            raw_users = []
        for item in raw_users:
            if not isinstance(item, dict):
                continue
            try:
                uid = int(item.get("id", 0))
                name = str(item.get("name", "")).lower()
            except Exception:
                continue
            if uid <= 0 or not name:
                continue
            try:
                level = int(item.get("level", LEVEL_UNVALIDATED))
            except Exception:
                level = LEVEL_UNVALIDATED
            if level not in _LEVEL_NAMES:
                level = LEVEL_UNVALIDATED
            status = str(item.get("status", "active"))
            if status not in ("active", "banned", "timeout"):
                status = "active"
            blocks = item.get("blocks")
            if not isinstance(blocks, dict):
                blocks = {}
            reads = item.get("reads")
            if not isinstance(reads, dict):
                reads = {}
            users.append(
                {
                    "id": uid,
                    "name": name,
                    "pw": str(item.get("pw", "")),
                    "salt": str(item.get("salt", "")),
                    "level": level,
                    "status": status,
                    "until": int(item.get("until", 0) or 0),
                    "display": str(item.get("display", "")),
                    "joined": int(item.get("joined", 0) or 0),
                    "last_login": int(item.get("last_login", 0) or 0),
                    "must_change": bool(item.get("must_change", False)),
                    "blocks": blocks,
                    "reads": reads,
                }
            )
        if len(users) > MAX_USERS:
            users = users[:MAX_USERS]
        state["users"] = users

        creds = state.get("creds")
        if not isinstance(creds, dict):
            creds = {}
            state["creds"] = creds

        max_uid = 0
        for user in users:
            if user["id"] > max_uid:
                max_uid = user["id"]
        max_rid = 0
        for room in rooms:
            if room["id"] > max_rid:
                max_rid = room["id"]
        try:
            next_user = int(state.get("next_user", 1))
        except Exception:
            next_user = 1
        try:
            next_room = int(state.get("next_room", 6))
        except Exception:
            next_room = 6
        try:
            next_msg = int(state.get("next_msg", 1))
        except Exception:
            next_msg = 1
        if next_user <= max_uid:
            next_user = max_uid + 1
        if next_room <= max_rid:
            next_room = max_rid + 1
        if next_msg < 1:
            next_msg = 1
        state["next_user"] = next_user
        state["next_room"] = next_room
        state["next_msg"] = next_msg
        state["v"] = 1
        return state

    def _save_state(self):
        storage.save_json(self.state_path, self.state)
        self._emit_event("state", {"scope": "state"})

    def _msg_path(self, room_id):
        return self.msg_dir + "/%d.json" % int(room_id)

    def _load_msgs(self, room_id):
        data = storage.load_json(self._msg_path(room_id), None)
        if not isinstance(data, list):
            return []
        out = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                mid = int(item.get("id", 0))
                sender = str(item.get("sender", ""))
                to = str(item.get("to", ""))
                body = str(item.get("body", ""))
                ts = int(item.get("time", 0) or 0)
            except Exception:
                continue
            if mid <= 0 or not sender:
                continue
            out.append({"id": mid, "sender": sender, "to": to, "body": body, "time": ts})
        return out

    def _save_msgs(self, room_id, msgs):
        storage.save_json(self._msg_path(room_id), msgs)
        self._emit_event("state", {"scope": "messages"})

    def _drop_msg_file(self, room_id):
        try:
            os.remove(self._msg_path(room_id))
        except Exception:
            pass

    # -- contact onboarding -----------------------------------------------

    def _setup_contacts(self):
        try:
            cfg = self.node.config()
        except Exception:
            return
        try:
            manual = int(cfg.manual_add_contacts.get())
            wanted_manual = manual | 1
            current = int(cfg.autoadd_config.get())
            # Enable chat advert auto-add only; leave non-type bits alone.
            wanted_cfg = (current & ~0x1E) | 0x02
            if wanted_manual != manual:
                cfg.manual_add_contacts.set(wanted_manual)
                self.node.runtime.manual_add_contacts = wanted_manual
            if wanted_cfg != current:
                cfg.autoadd_config.set(wanted_cfg)
                self.node.runtime.autoadd_config = wanted_cfg
        except Exception:
            pass

    def _on_advert(self, ctx):
        adv = ctx.source
        if not isinstance(adv, dict):
            return
        if not adv.get("verified") or int(adv.get("adv_type", 0) or 0) != 1:
            return
        pubkey = bytes(adv.get("pubkey") or b"")
        name = adv.get("name") or ""
        if len(pubkey) != 32 or not name:
            return
        if self.node.contact_find(pubkey) is not None:
            return
        protected = self.state.get("creds", {})
        contacts = self.node.contacts()
        while len(contacts) >= MAX_CONTACTS:
            victim = None
            for contact in contacts:
                if contact.pubkey.hex() in protected:
                    continue
                if victim is None or contact.last_seen < victim.last_seen:
                    victim = contact
            if victim is None:
                return
            self.node.remove_contact(victim.pubkey)
            contacts = self.node.contacts()
        try:
            lat = int(adv.get("lat", 0) or 0) if adv.get("has_location") else 0
            lon = int(adv.get("lon", 0) or 0) if adv.get("has_location") else 0
            self.node.add_contact(
                str(name),
                pubkey,
                type=1,
                flags=0,
                last_seen=self._now(),
                latitude=lat,
                longitude=lon,
                last_advert=int(adv.get("timestamp", 0) or 0),
            )
        except Exception:
            pass

    # -- state lookups ----------------------------------------------------

    def _expire_timeouts(self):
        now = self._now()
        changed = False
        for user in self.state["users"]:
            if user["status"] == "timeout" and int(user.get("until", 0)) <= now:
                user["status"] = "active"
                user["until"] = 0
                changed = True
        if changed:
            self._save_state()

    def _user_by_id(self, uid):
        for user in self.state["users"]:
            if user["id"] == uid:
                return user
        return None

    def _user_by_name(self, raw):
        name = _normalize_username(raw)
        if not name:
            return None
        for user in self.state["users"]:
            if user["name"] == name:
                return user
        return None

    def _effective_level(self, user):
        level = int(user.get("level", LEVEL_UNVALIDATED))
        if level < LEVEL_USER and not self.state["policy"].get("require_verify", True):
            return LEVEL_USER
        return level

    def _room(self, room_id):
        for room in self.state["rooms"]:
            if room["id"] == room_id:
                return room
        return None

    def _room_by_name(self, name):
        query = (name or "").strip().lower()
        if not query:
            return None
        for room in self.state["rooms"]:
            if room["name"].lower() == query:
                return room
        return None

    def _rooms_sorted(self):
        return sorted(self.state["rooms"], key=lambda r: r["id"])

    def _guest_room(self):
        name = self.state["policy"].get("guest_room", "")
        if not name:
            return None
        return self._room_by_name(name)

    def _guest_room_id(self):
        room = self._guest_room()
        return room["id"] if room is not None else None

    def _accessible_rooms(self, level):
        rooms = self._rooms_sorted()
        if level < LEVEL_USER:
            gid = self._guest_room_id()
            if gid is None:
                return []
            return [r for r in rooms if r["id"] == gid]
        return [r for r in rooms if int(r["min_level"]) <= level]

    def _initial_room_for(self, user):
        if self._effective_level(user) < LEVEL_USER:
            gid = self._guest_room_id()
            if gid is not None:
                return gid
            return ROOM_LOBBY
        return ROOM_LOBBY

    def _current_room(self, session):
        room = self._room(session.room_id)
        if room is None:
            room = self._room(ROOM_LOBBY)
            if room is None:
                room = self._builtin_room_dict(ROOM_LOBBY)
            session.room_id = room["id"]
        return room

    def _builtin_room_dict(self, room_id):
        for room in _builtin_rooms():
            if room["id"] == room_id:
                return room
        return None

    def _pointer(self, user, room_id):
        try:
            return int(user["reads"].get(str(room_id), 0))
        except Exception:
            return 0

    def _mark_read(self, user, room_id, msg_id):
        key = str(room_id)
        old = self._pointer(user, room_id)
        if msg_id > old:
            user["reads"][key] = int(msg_id)
            self._save_state()

    def _blocked_map(self, user):
        blocks = user.get("blocks")
        if not isinstance(blocks, dict):
            blocks = {}
            user["blocks"] = blocks
        return blocks

    def _mail_visible(self, user, msg):
        name = user["name"]
        return msg["sender"] == name or msg["to"] == name

    def _unread_count(self, user, room_id):
        msgs = self._load_msgs(room_id)
        pointer = self._pointer(user, room_id)
        if room_id == ROOM_MAIL:
            name = user["name"]
            count = 0
            for msg in msgs:
                if msg["id"] > pointer and msg["to"] == name:
                    count += 1
            return count
        count = 0
        for msg in msgs:
            if msg["id"] > pointer:
                count += 1
        return count

    def _mail_note(self, count):
        if count <= 0:
            return None
        if count == 1:
            return "You have 1 unread message. Reply 'M' to read."
        return "You have %d unread messages. Reply 'M' to read." % count

    def _post_message(self, room_id, sender, body, to=""):
        msgs = self._load_msgs(room_id)
        mid = int(self.state["next_msg"])
        self.state["next_msg"] = mid + 1
        msg = {
            "id": mid,
            "sender": sender,
            "to": to,
            "body": body,
            "time": self._now() & 0xFFFFFFFF,
        }
        msgs.append(msg)
        cap = MAX_MAIL_MESSAGES if room_id == ROOM_MAIL else MAX_ROOM_MESSAGES
        if len(msgs) > cap:
            msgs = msgs[-cap:]
        self._save_state()
        self._save_msgs(room_id, msgs)
        return mid

    def _system_mail(self, to_name, body):
        self._post_message(ROOM_MAIL, SYSTEM_USER, body, to=to_name)

    # -- sessions and outbox ----------------------------------------------

    def _get_session(self, pubkey):
        key = pubkey.hex()
        session = self.sessions.get(key)
        if session is not None:
            session.last_seen_ms = self._now_ms()
            return session
        if len(self.sessions) >= MAX_SESSIONS:
            victim_key = None
            victim_ms = None
            for skey, item in self.sessions.items():
                if victim_key is None or item.last_seen_ms < victim_ms:
                    victim_key = skey
                    victim_ms = item.last_seen_ms
            if victim_key is not None:
                try:
                    del self.sessions[victim_key]
                except KeyError:
                    pass
        session = _Session(pubkey)
        session.last_seen_ms = self._now_ms()
        self.sessions[key] = session
        return session

    def _reset_session(self, session, fresh=False):
        session.user_id = None
        session.workflow = None
        session.wdata = None
        session.room_id = ROOM_LOBBY
        session.cursor = None
        session.last_confirm = None
        session.rooms_next = None
        session.rooms_active = False
        session.notified_mail = 0
        session.ended = bool(fresh)
        if fresh:
            session.greeted = False

    def _try_autologin(self, session):
        creds = self.state["creds"]
        entry = creds.get(session.hex)
        if not isinstance(entry, dict):
            return None
        now = self._now()
        try:
            uid = int(entry.get("user", 0))
            last = int(entry.get("last", 0))
        except Exception:
            try:
                del creds[session.hex]
            except KeyError:
                pass
            self._save_state()
            return None
        if now > last and now - last > CRED_TTL_S:
            try:
                del creds[session.hex]
            except KeyError:
                pass
            self._save_state()
            return None
        user = self._user_by_id(uid)
        if user is None or user["status"] != "active":
            try:
                del creds[session.hex]
            except KeyError:
                pass
            self._save_state()
            return None
        session.user_id = user["id"]
        session.room_id = self._initial_room_for(user)
        session.workflow = None
        session.wdata = None
        session.cursor = None
        user["last_login"] = now
        entry["last"] = now
        self._save_state()
        self._record_activity("auth", "User '%s' logged in" % user["name"])
        return user["name"]

    def _session_user(self, session):
        if session.user_id is None:
            return None, None
        user = self._user_by_id(session.user_id)
        if user is None:
            self._drop_cred(session.hex)
            self._reset_session(session, fresh=True)
            return None, "Error: Your account no longer exists. " + LOGGED_OUT_TAIL
        if user["status"] == "banned":
            self._drop_cred(session.hex)
            self._reset_session(session, fresh=True)
            return None, "Error: Your account has been banned. " + LOGGED_OUT_TAIL
        if user["status"] == "timeout":
            now = self._now()
            days = max(1, (int(user["until"]) - now + 86399) // 86400)
            self._drop_cred(session.hex)
            self._reset_session(session, fresh=True)
            return None, (
                "Error: Your account has been suspended for %d more day(s). %s"
                % (days, LOGGED_OUT_TAIL)
            )
        entry = self.state["creds"].get(session.hex)
        if isinstance(entry, dict):
            now = self._now()
            try:
                last = int(entry.get("last", 0))
            except Exception:
                last = 0
            if now - last >= 3600 or now < last:
                entry["last"] = now
                self._save_state()
        return user, None

    def _drop_cred(self, pubkey_hex):
        creds = self.state["creds"]
        if pubkey_hex in creds:
            try:
                del creds[pubkey_hex]
            except KeyError:
                pass
            self._save_state()

    def _auth(self, session):
        user, err = self._session_user(session)
        if err:
            return None, 0, err
        if user is None:
            return None, 0, "Error: Not logged in. Use 'login <username>' or 'register <username>'."
        return user, self._effective_level(user), None

    def _require_user(self, session):
        user, level, err = self._auth(session)
        if err:
            return None, 0, err
        if level < LEVEL_USER:
            return None, 0, PENDING_MESSAGE
        return user, level, None

    def _auth_or_guest(self, session):
        user, level, err = self._auth(session)
        if err:
            return None, 0, err
        if level < LEVEL_USER and self._guest_room() is None:
            return None, 0, PENDING_MESSAGE
        return user, level, None

    def _deliver(self, session, parts):
        chunks = []
        for part in parts:
            for chunk in _chunk_text(part):
                chunks.append(chunk)
        if not chunks:
            return
        session.parts = chunks
        session.part_i = 0
        session.part_retry = 0
        session.pending_ack = 0
        session.due_ms = 0
        self._pump(session)

    def _pump(self, session):
        if not session.parts or session.part_i >= len(session.parts):
            session.parts = None
            session.part_i = 0
            session.pending_ack = 0
            return
        if self.node.contact_find(session.pubkey) is None:
            session.parts = None
            session.part_i = 0
            session.pending_ack = 0
            return
        text = session.parts[session.part_i]
        try:
            result = self.node.send_message(session.pubkey, text, track_ack=False)
        except Exception:
            result = None
        if result is not None and result.success:
            session.part_i += 1
            session.part_retry = 0
            session.pending_ack = result.ack or 0
            session.due_ms = self._now_ms() + REPLY_PACE_MS
            if session.part_i >= len(session.parts):
                session.parts = None
                session.part_i = 0
                session.pending_ack = 0
        else:
            session.part_retry += 1
            if session.part_retry > 30:
                session.part_i += 1
                session.part_retry = 0
            session.due_ms = self._now_ms() + 1000
            if session.part_i >= len(session.parts):
                session.parts = None
                session.part_i = 0
                session.pending_ack = 0

    def _on_ack(self, ctx):
        info = ctx.source
        if not isinstance(info, dict):
            return
        ack = int(info.get("ack", 0) or 0)
        if not ack:
            return
        peer = bytes(info.get("peer") or b"")
        for session in list(self.sessions.values()):
            if session.pending_ack != ack:
                continue
            if peer and peer != session.pubkey:
                continue
            session.pending_ack = 0
            session.due_ms = self._now_ms()
            self._pump(session)
            return

    def _drain(self):
        now_ms = self._now_ms()
        for key in list(self.sessions.keys()):
            session = self.sessions.get(key)
            if session is None:
                continue
            if session.parts and session.due_ms <= now_ms:
                self._pump(session)
            if (
                not session.parts
                and now_ms - session.last_seen_ms > SESSION_IDLE_MS
            ):
                try:
                    del self.sessions[key]
                except KeyError:
                    pass

    def _clear_rooms(self, session):
        session.rooms_next = None
        session.rooms_active = False

    # -- inbound message path ---------------------------------------------

    def _on_dm(self, ctx):
        msg = ctx.source
        pubkey = bytes(msg.pubkey or b"")
        if len(pubkey) != 32:
            return
        self._expire_timeouts()
        session = self._get_session(pubkey)
        session.ended = False
        raw = _trim_line(msg.text or "")
        now_ms = self._now_ms()

        if session.user_id is not None:
            _, err = self._session_user(session)
            if err:
                self._deliver(session, [err])
                session.last_raw = raw
                session.last_raw_ms = now_ms
                return

        greeting = ""
        if not session.greeted:
            auto_name = self._try_autologin(session)
            if auto_name:
                greeting = (
                    WELCOME_MESSAGE
                    + "\nWelcome back, %s! Type 'H' for commands." % auto_name
                )
            else:
                greeting = WELCOME_MESSAGE
            session.greeted = True

        if (
            session.last_raw is not None
            and raw == session.last_raw
            and now_ms - session.last_raw_ms < DEDUP_MS
            and raw.lower() not in (".", "c")
            and session.workflow is None
            and not session.rooms_active
        ):
            return

        reply = self._process(session, raw)
        parts = self._to_parts(reply)

        mail_count = 0
        if session.user_id is not None:
            user = self._user_by_id(session.user_id)
            if user is not None:
                mail_count = self._unread_count(user, ROOM_MAIL)
        if mail_count > 0:
            if session.notified_mail != mail_count:
                note = self._mail_note(mail_count)
                if note:
                    if greeting:
                        greeting = greeting + "\n" + note
                    elif parts:
                        parts[0] = note + "\n" + parts[0]
                    else:
                        parts = [note]
                session.notified_mail = mail_count
        else:
            session.notified_mail = 0

        if greeting:
            if parts:
                parts[0] = greeting + "\n" + parts[0]
            else:
                parts = [greeting]
        if parts:
            self._deliver(session, parts)

        if session.workflow is not None or session.rooms_active:
            session.last_raw = None
        else:
            session.last_raw = raw
            session.last_raw_ms = now_ms

    def _to_parts(self, reply):
        if reply is None:
            return []
        if isinstance(reply, list):
            return list(reply)
        return [str(reply)]

    def _process(self, session, raw):
        if _is_cancel_line(raw):
            return self._cmd_cancel(session)
        if session.workflow == "reading":
            return self._handle_reading_input(session, raw)
        if session.workflow is not None:
            return self._handle_workflow(session, raw)
        if session.rooms_active:
            low = raw.lower()
            if low == "x":
                self._clear_rooms(session)
                return "Cancelled."
            if _parse_int(raw) is not None:
                self._clear_rooms(session)
                return self._cmd_change_room(session, raw)
        word, _rest = _split_keyword(_strip_leading_noise(raw))
        if word.lower() == "k":
            return self._cmd_list_rooms(session)
        self._clear_rooms(session)
        return self._dispatch_command(session, raw)

    def _unknown(self, session):
        if session.user_id is None:
            return HELP_ANON
        return "Unknown command. Type H for help."

    def _dispatch_command(self, session, raw, word=None, rest=None):
        text = _strip_leading_noise(raw)
        if not text:
            return self._unknown(session)
        if word is None:
            word, rest = _split_keyword(text)
        keyword = word.lower()
        bare_c = keyword == "c" and not rest
        if text != "." and not bare_c:
            session.last_confirm = None

        if text == ".":
            if session.last_confirm is not None:
                return session.last_confirm
            return "Error: Nothing to confirm. Type 'H'."

        if keyword in ("h", "help", "?"):
            return self._cmd_help(session, rest if rest else None)
        if keyword == "register":
            if not rest:
                return self._cmd_help(session, "register")
            rword, rpass = _split_keyword(rest)
            if not rword:
                return self._cmd_help(session, "register")
            return self._cmd_register(session, rword, rpass if rpass else None)
        if keyword == "login":
            if not rest:
                return self._cmd_help(session, "login")
            lword, lpass = _split_keyword(rest)
            if not lword or not _valid_username_syntax(_normalize_username(lword)):
                return self._cmd_help(session, "login")
            return self._cmd_login(session, lword, lpass if lpass else None)
        if keyword in ("q", "logout", "quit", "exit", "bye"):
            return self._cmd_logout(session)
        if keyword == "whoami":
            return self._cmd_whoami(session)
        if keyword == "whois":
            if not rest:
                return self._unknown(session)
            return self._cmd_whois(session, rest)
        if keyword == "w":
            return self._cmd_who_online(session)
        if keyword == "profile":
            return self._cmd_profile(session)
        if keyword == "passwd":
            return self._cmd_passwd(session)
        if keyword == "k":
            return self._cmd_list_rooms(session)
        if keyword == "c":
            return self._cmd_change_room(session, rest)
        if keyword == "m":
            return self._cmd_mail(session)
        if keyword == "g":
            return self._cmd_go_next_unread(session)
        if keyword == "n":
            return self._cmd_read_new(session)
        if keyword == "f":
            if not rest:
                return self._cmd_forward(session, None)
            mid = _parse_int(rest)
            if mid is None:
                return self._unknown(session)
            return self._cmd_forward(session, mid)
        if keyword == "r":
            if not rest:
                return self._cmd_reverse(session, None)
            mid = _parse_int(rest)
            if mid is None:
                return self._unknown(session)
            return self._cmd_reverse(session, mid)
        if keyword == "s":
            if rest:
                return self._unknown(session)
            return self._cmd_scan(session)
        if keyword == ".ff":
            return self._cmd_fast_forward(session)
        if keyword == "e":
            return self._cmd_enter_message(session, rest if rest else None)
        if keyword == "d":
            mid = _parse_int(rest)
            if mid is None:
                return self._unknown(session)
            return self._cmd_delete(session, mid)
        if keyword == "b":
            if not rest:
                return self._unknown(session)
            return self._cmd_block(session, rest)
        if keyword in ("u", "users"):
            return self._cmd_users(session, rest)
        if keyword == "search":
            return self._cmd_search(session, rest)
        if keyword in ("pending",):
            return self._cmd_pending(session)
        if keyword == "v":
            if not rest:
                return self._unknown(session)
            return self._cmd_validate(session, rest)
        if keyword == "ban":
            if not rest:
                return self._unknown(session)
            return self._cmd_ban(session, rest)
        if keyword == "unban":
            if not rest:
                return self._unknown(session)
            return self._cmd_unban(session, rest)
        if keyword == "timeout":
            return self._cmd_timeout(session, rest)
        if keyword == ".c":
            if not rest:
                return self._unknown(session)
            return self._cmd_create_room(session, rest)
        if keyword == ".dr":
            if not rest:
                return self._unknown(session)
            return self._cmd_delete_room(session, rest)
        if keyword == ".er":
            return self._cmd_edit_room(session)
        if keyword == ".eu":
            if not rest:
                return self._unknown(session)
            return self._cmd_edit_user(session, rest)
        if keyword == ".du":
            if not rest:
                return self._unknown(session)
            return self._cmd_delete_user(session, rest)
        if keyword == ".pw":
            if not rest:
                return self._unknown(session)
            return self._cmd_pw_reset(session, rest)
        if keyword == ".aide":
            if not rest:
                return self._unknown(session)
            return self._cmd_set_level(session, rest, LEVEL_AIDE)
        if keyword == ".sysop":
            if not rest:
                return self._unknown(session)
            return self._cmd_set_level(session, rest, LEVEL_SYSOP)
        if keyword == ".user":
            if not rest:
                return self._unknown(session)
            return self._cmd_set_level(session, rest, LEVEL_USER)
        if keyword == "openaccess":
            return self._cmd_open_access(session)
        if keyword == "closeaccess":
            return self._cmd_close_access(session)
        if keyword == "guestroom":
            return self._cmd_guest_room(session, rest)
        return self._unknown(session)

    # -- help -------------------------------------------------------------

    def _cmd_help(self, session, topic):
        user = None
        level = 0
        logged_in = False
        if session.user_id is not None:
            user, err = self._session_user(session)
            if user is not None:
                logged_in = True
                level = self._effective_level(user)
        if not topic:
            return HELP_LOGGED_IN if logged_in else HELP_ANON
        raw_topic = topic.strip()
        key = raw_topic.lower()
        if key == "all":
            if not logged_in:
                return HELP_ANON
            out = HELP_OVERVIEW
            if level >= LEVEL_AIDE:
                out += "\nH AIDE - Moderation"
            if level >= LEVEL_SYSOP:
                out += "\nH SYSOP - Admin"
            return out
        if key in ("aide",):
            if not logged_in or level < LEVEL_AIDE:
                return "Aide access required."
            return HELP_TOPICS["aide"]
        if key in ("sysop",):
            if not logged_in or level < LEVEL_SYSOP:
                return "Sysop access required."
            return HELP_TOPICS["sysop"]
        if key in ("read", "reading"):
            key = "read"
        elif key in ("p", "post", "posting"):
            key = "post"
        elif key in ("nav", "navigation"):
            key = "nav"
        elif key in ("a", "acct", "account"):
            key = "acct"
        if key in ("mail", "read", "post", "nav", "acct", "users"):
            if not logged_in:
                return HELP_ANON
            if key == "users" and level >= LEVEL_AIDE:
                return HELP_TOPICS["users_aide"]
            return HELP_TOPICS[key]
        if key in HELP_COMMANDS:
            if key in (".c", ".dr", ".er", ".eu", ".du", ".pw", ".aide", ".sysop", ".user",
                       "openaccess", "closeaccess", "guestroom", "unban", "pending",
                       "v", "ban", "timeout", "search"):
                if not logged_in:
                    return HELP_ANON
            return HELP_COMMANDS[key]
        if logged_in:
            return "Unknown help topic. Type H all."
        return HELP_ANON

    # -- account creation and login --------------------------------------

    def _create_user(self, username, password):
        if len(self.state["users"]) >= MAX_USERS:
            return None, "Error: This BBS is full (max %d accounts)." % MAX_USERS
        is_first = len(self.state["users"]) == 0
        level = LEVEL_SYSOP if is_first else LEVEL_UNVALIDATED
        now = self._now()
        salt = _rand_hex(8)
        uid = int(self.state["next_user"])
        self.state["next_user"] = uid + 1
        user = {
            "id": uid,
            "name": username,
            "pw": _password_hash(password, salt),
            "salt": salt,
            "level": level,
            "status": "active",
            "until": 0,
            "display": "",
            "joined": now,
            "last_login": 0,
            "must_change": False,
            "blocks": {},
            "reads": {},
        }
        self.state["users"].append(user)
        self._save_state()
        self._record_activity("account", "Account registered: %s" % username)
        return user, None

    def _finalize_login(self, session, user):
        now = self._now()
        session.user_id = user["id"]
        session.room_id = self._initial_room_for(user)
        session.workflow = None
        session.wdata = None
        session.cursor = None
        session.last_confirm = None
        session.rooms_next = None
        session.rooms_active = False
        user["last_login"] = now
        self.state["creds"][session.hex] = {"user": user["id"], "last": now}
        self._save_state()
        self._record_activity("auth", "User '%s' logged in" % user["name"])
        reply = "Welcome, %s. Type 'H' for commands." % user["name"]
        unread = self._unread_count(user, ROOM_MAIL)
        if unread > 0:
            note = self._mail_note(unread)
            if note:
                reply += "\n" + note
            session.notified_mail = unread
        else:
            session.notified_mail = 0
        return reply

    def _cmd_register(self, session, raw_username, password):
        if session.user_id is not None:
            return "Error: Already logged in. Use 'logout' first."
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        username, err = _validate_new_username(raw_username)
        if err:
            return "Error: " + err
        if self._user_by_name(username) is not None:
            return (
                "Error: '%s' is taken. Try: login %s <password>" % (username, username)
            )
        if len(self.state["users"]) >= MAX_USERS:
            return "Error: This BBS is full (max %d accounts)." % MAX_USERS
        if password is not None:
            if len(password) < MIN_PASSWORD:
                return "Error: Password must be at least %d characters." % MIN_PASSWORD
            if len(password) > MAX_PASSWORD:
                return "Error: Password is too long (max %d characters)." % MAX_PASSWORD
            return self._create_user_and_login(session, username, password)
        session.workflow = "reg_pass"
        session.wdata = {"username": username}
        return "Registering '%s'. Choose a password (min %d characters):" % (
            username, MIN_PASSWORD
        )

    def _create_user_and_login(self, session, username, password):
        if self._user_by_name(username) is not None:
            session.workflow = None
            session.wdata = None
            return "Error: '%s' was just taken. Try: register <different_username>" % username
        user, err = self._create_user(username, password)
        if err:
            session.workflow = None
            session.wdata = None
            return err
        session.workflow = None
        session.wdata = None
        is_first = user["level"] == LEVEL_SYSOP
        if not is_first:
            sysops = []
            for item in self.state["users"]:
                if item["level"] == LEVEL_SYSOP and item["status"] == "active":
                    sysops.append(item)
            for admin in sysops:
                self._system_mail(
                    admin["name"],
                    "New user registered: %s\nV %s to verify, B %s to ban."
                    % (user["name"], user["name"], user["name"]),
                )
        return self._finalize_login(session, user)

    def _verify_password(self, user, password):
        try:
            return _password_hash(password, user["salt"]) == user["pw"]
        except Exception:
            return False

    def _set_password(self, user, password):
        salt = _rand_hex(8)
        user["salt"] = salt
        user["pw"] = _password_hash(password, salt)

    def _after_password(self, session, user, from_prompt):
        if user["status"] == "banned":
            if from_prompt:
                session.workflow = None
                session.wdata = None
            return "Error: Login failed."
        if user["status"] == "timeout":
            now = self._now()
            if int(user["until"]) <= now:
                user["status"] = "active"
                user["until"] = 0
                self._save_state()
            else:
                days = max(1, (int(user["until"]) - now + 86399) // 86400)
                if from_prompt:
                    session.workflow = None
                    session.wdata = None
                return "Error: You have been suspended for %d more day(s)." % days
        if user.get("must_change"):
            session.workflow = "force_pw_new"
            session.wdata = {"username": user["name"]}
            return (
                "Your password was reset by an operator. "
                "Choose a new password (min %d characters):" % MIN_PASSWORD
            )
        return self._finalize_login(session, user)

    def _cmd_login(self, session, raw_username, password):
        if session.user_id is not None:
            return "Error: Already logged in. Use 'logout' first."
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        name = _normalize_username(raw_username)
        if not _valid_username_syntax(name):
            return self._cmd_help(session, "login")
        user = self._user_by_name(name)
        if user is None:
            return "Error: Login failed."
        if password is not None:
            if not self._verify_password(user, password):
                return "Error: Login failed."
            return self._after_password(session, user, False)
        session.workflow = "login_pass"
        session.wdata = {"username": user["name"], "attempts": 0}
        return "Enter the password for '%s':" % user["name"]

    def _cmd_logout(self, session):
        name = None
        if session.user_id is not None:
            user = self._user_by_id(session.user_id)
            if user is not None:
                name = user["name"]
        self._drop_cred(session.hex)
        self._reset_session(session, fresh=True)
        if name:
            self._record_activity("auth", "User '%s' logged out" % name)
        return "Goodbye. Your session has ended."

    def _cmd_cancel(self, session):
        had = (
            session.workflow is not None
            or session.rooms_active
            or session.last_confirm is not None
        )
        session.workflow = None
        session.wdata = None
        session.cursor = None
        self._clear_rooms(session)
        session.last_confirm = None
        if not had:
            return "No active workflow."
        return "Cancelled."

    def _cmd_whoami(self, session):
        user, err = self._session_user(session)
        if err:
            return err
        if user is None:
            return "Not logged in."
        room = self._current_room(session)
        return "Logged in as %s (%s). Current room: %s" % (
            user["name"], _level_name(self._effective_level(user)), room["name"]
        )

    def _cmd_profile(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        session.workflow = "profile"
        session.wdata = None
        return "Enter your new display name (- to clear, CANCEL to abort):"

    def _cmd_passwd(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        session.workflow = "pw_old"
        session.wdata = {"attempts": 0}
        return "Current password:"

    # -- workflow continuations -------------------------------------------

    def _handle_workflow(self, session, raw):
        wf = session.workflow
        data = session.wdata or {}

        if wf in ("reg_pass", "reg_confirm", "login_pass"):
            word, rest = _split_keyword(_strip_leading_noise(raw))
            key = word.lower()
            if key in ("register", "login"):
                session.workflow = None
                session.wdata = None
                return self._dispatch_command(session, raw, word, rest)

        if wf == "reg_pass":
            username = data.get("username", "")
            password = raw
            if len(password) < MIN_PASSWORD:
                return (
                    "Password for '%s' must be at least %d characters. Try again:"
                    % (username, MIN_PASSWORD)
                )
            if len(password) > MAX_PASSWORD:
                return "Password is too long (max %d characters). Try again:" % MAX_PASSWORD
            session.workflow = "reg_confirm"
            session.wdata = {"username": username, "password": password}
            return "Confirm the password for '%s':" % username

        if wf == "reg_confirm":
            username = data.get("username", "")
            password = data.get("password", "")
            if raw != password:
                session.workflow = "reg_pass"
                session.wdata = {"username": username}
                return "Passwords didn't match. Choose a password for '%s':" % username
            return self._create_user_and_login(session, username, password)

        if wf == "login_pass":
            username = data.get("username", "")
            attempts = int(data.get("attempts", 0))
            user = self._user_by_name(username)
            if user is None:
                session.workflow = None
                session.wdata = None
                return "Error: Account no longer exists."
            if self._verify_password(user, raw):
                return self._after_password(session, user, True)
            attempts += 1
            if attempts >= 3:
                session.workflow = None
                session.wdata = None
                return (
                    "Error: Too many failed attempts. "
                    "Type 'login <username>' to try again."
                )
            session.wdata = {"username": username, "attempts": attempts}
            return "Incorrect password (%d attempt(s) remaining). Try again:" % (3 - attempts)

        if wf == "force_pw_new":
            if len(raw) < MIN_PASSWORD:
                return "Too short (min %d characters). Choose a new password:" % MIN_PASSWORD
            if len(raw) > MAX_PASSWORD:
                return (
                    "Password is too long (max %d characters). Choose a new password:"
                    % MAX_PASSWORD
                )
            session.workflow = "force_pw_confirm"
            session.wdata = {"username": data.get("username", ""), "password": raw}
            return "Confirm new password:"

        if wf == "force_pw_confirm":
            password = data.get("password", "")
            if raw != password:
                session.workflow = "force_pw_new"
                session.wdata = {"username": data.get("username", "")}
                return "Passwords don't match. Choose a new password:"
            user = self._user_by_name(data.get("username", ""))
            if user is None:
                session.workflow = None
                session.wdata = None
                return "Error: Account no longer exists."
            self._set_password(user, password)
            user["must_change"] = False
            self._save_state()
            return self._finalize_login(session, user)

        if wf == "compose_to":
            trimmed = raw.strip()
            name = _normalize_username(trimmed)
            if not _valid_username_syntax(name):
                return "Invalid username. Enter recipient username:"
            target = self._user_by_name(name)
            if target is None:
                return "User '%s' not found. Enter recipient username:" % trimmed
            session.workflow = "compose_body"
            session.wdata = {"room_id": ROOM_MAIL, "recipient": target["name"]}
            return "Enter your message:"

        if wf == "compose_body":
            room_id = int(data.get("room_id", ROOM_LOBBY))
            recipient = data.get("recipient")
            return self._stage_draft(session, room_id, recipient, raw)

        if wf == "compose_confirm":
            trimmed = raw.strip()
            if trimmed.lower() == "c":
                session.workflow = None
                session.wdata = None
                session.last_confirm = CANCELLED_DRAFT
                return CANCELLED_DRAFT
            room_id = int(data.get("room_id", ROOM_LOBBY))
            recipient = data.get("recipient")
            body = data.get("body", "")
            if trimmed != ".":
                return _draft_preview(recipient, body)
            return self._confirm_draft(session, room_id, recipient, body)

        if wf == "profile":
            user, err = self._session_user(session)
            if err:
                session.workflow = None
                session.wdata = None
                return err
            if user is None:
                session.workflow = None
                session.wdata = None
                return "Error: Not logged in."
            trimmed = raw.strip()
            if trimmed == "-":
                user["display"] = ""
                self._save_state()
                session.workflow = None
                return "Display name updated."
            if trimmed == "":
                session.workflow = None
                return "No change made."
            reason = self._display_name_error(trimmed)
            if reason:
                return "Invalid display name: %s. Try again (- to clear):" % reason
            user["display"] = trimmed
            self._save_state()
            session.workflow = None
            return "Display name updated."

        if wf == "pw_old":
            user, err = self._session_user(session)
            if err:
                session.workflow = None
                return err
            if user is None:
                session.workflow = None
                return "Error: Not logged in."
            attempts = int(data.get("attempts", 0))
            if self._verify_password(user, raw):
                session.workflow = "pw_new"
                session.wdata = None
                return "New password (min %d characters):" % MIN_PASSWORD
            attempts += 1
            if attempts >= 3:
                session.workflow = None
                session.wdata = None
                return "Error: Too many failed attempts. Password not changed."
            session.wdata = {"attempts": attempts}
            return "Incorrect password. Current password:"

        if wf == "pw_new":
            if len(raw) < MIN_PASSWORD:
                return "Too short (min %d characters). New password:" % MIN_PASSWORD
            if len(raw) > MAX_PASSWORD:
                return "Password is too long (max %d characters). New password:" % MAX_PASSWORD
            session.workflow = "pw_confirm"
            session.wdata = {"password": raw}
            return "Confirm new password:"

        if wf == "pw_confirm":
            password = data.get("password", "")
            if raw != password:
                session.workflow = "pw_new"
                session.wdata = None
                return "Passwords don't match. New password:"
            user, err = self._session_user(session)
            if err:
                session.workflow = None
                return err
            if user is None:
                session.workflow = None
                return "Error: Not logged in."
            self._set_password(user, raw)
            user["must_change"] = False
            self._save_state()
            session.workflow = None
            session.wdata = None
            return "Password changed successfully."

        if wf == "edit_room":
            return self._workflow_edit_room(session, raw)

        if wf == "edit_user":
            return self._workflow_edit_user(session, raw)

        session.workflow = None
        session.wdata = None
        return "Error: No active workflow. Type 'H'."

    def _display_name_error(self, name):
        if len(name) > MAX_DISPLAY_NAME or _byte_len(name) > MAX_DISPLAY_NAME * 4:
            return "too long (max %d characters)" % MAX_DISPLAY_NAME
        for ch in name:
            code = ord(ch)
            if code < 32 or code == 127 or ch in "\r\n":
                return "control characters are not allowed"
        return None

    # -- reading, navigation and posting ----------------------------------

    def _cmd_list_rooms(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        session.last_confirm = None
        rooms = self._accessible_rooms(level)
        if not rooms:
            return "No accessible rooms."
        current = session.room_id
        lines = []
        for room in rooms:
            unread = self._unread_count(user, room["id"])
            marker = "*" if unread > 0 else " "
            here = " [here]" if room["id"] == current else ""
            count = (" (%d new)" % unread) if unread > 0 else ""
            lines.append("%d. %s %s%s%s" % (room["id"], marker, room["name"], count, here))
        start = 0
        if session.rooms_active and session.rooms_next is not None:
            start = int(session.rooms_next)
        if start < 0 or start >= len(lines):
            start = 0
        page = []
        used = 0
        idx = start
        next_start = None
        while idx < len(lines):
            line = lines[idx]
            cost = _byte_len(line) + 1
            if page and used + cost > 70:
                next_start = idx
                break
            page.append(line)
            used += cost
            idx += 1
        session.rooms_next = next_start
        session.rooms_active = True
        trailer = "\n(more - press K again for next page)" if next_start is not None else ""
        return (
            "Rooms:\n" + "\n".join(page) + trailer
            + "\nEnter # to join, X to cancel"
        )

    def _enter_room(self, session, user, level, room):
        if level < int(room["min_level"]):
            return "Error: You don't have permission to enter '%s'." % room["name"]
        if level < LEVEL_USER and room["id"] != self._guest_room_id():
            return "You must be verified to access that room."
        session.room_id = room["id"]
        session.cursor = None
        session.workflow = None
        session.wdata = None
        session.last_confirm = None
        unread = self._unread_count(user, room["id"])
        if unread > 0:
            return "Now in: %s (%d new). Type N to read." % (room["name"], unread)
        return "Now in: %s (no new messages)." % room["name"]

    def _cmd_change_room(self, session, target):
        target = (target or "").strip()
        if not target:
            if session.last_confirm is not None:
                return session.last_confirm
            return "Usage: C <room name or number>"
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = None
        rid = _parse_int(target)
        if rid is not None:
            room = self._room(rid)
        else:
            room = self._room_by_name(target)
        if room is None:
            return "Error: Room '%s' not found." % target
        return self._enter_room(session, user, level, room)

    def _cmd_mail(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._room(ROOM_MAIL)
        if room is None:
            return "Error: Room 'Mail' not found."
        return self._enter_room(session, user, level, room)

    def _guest_read_error(self, session, level, room):
        if level < LEVEL_USER and room["id"] != self._guest_room_id():
            return "You can only read messages in the guest room."
        return None

    def _read_new_result(self, session, user, room):
        room_id = room["id"]
        name = room["name"]
        msgs = self._load_msgs(room_id)
        pointer = self._pointer(user, room_id)
        blocked = self._blocked_map(user)
        is_mail = room_id == ROOM_MAIL
        uname = user["name"]

        if is_mail:
            raw = []
            for msg in msgs:
                if msg["id"] > pointer and self._mail_visible(user, msg):
                    raw.append(msg)
            if not raw:
                return None
            page = raw[:PAGE_SIZE]
            visible = [m for m in page if m["sender"] not in blocked]
            self._mark_read(user, room_id, page[-1]["id"])
            if not visible:
                return None
            header = "[%s - new messages]" % name
            parts = [header + "\n" + _format_message(visible[0], True)]
            for msg in visible[1:]:
                parts.append(_format_message(msg, True))
            if len(raw) > PAGE_SIZE:
                parts.append(
                    "(more - type N again or F %d to continue)" % raw[PAGE_SIZE]["id"]
                )
            return parts

        unread = []
        for msg in msgs:
            if msg["id"] > pointer:
                unread.append(msg)
        if not unread:
            return None

        if room.get("read_order") == "newest":
            newest_raw = unread[-1]
            visible = [m for m in unread if m["sender"] not in blocked]
            newest = list(reversed(visible))
            page = newest[:PAGE_SIZE]
            self._mark_read(user, room_id, newest_raw["id"])
            if not page:
                return None
            header = "[%s - new messages]" % name
            parts = [header + "\n" + _format_message(page[0], False)]
            for msg in page[1:]:
                parts.append(_format_message(msg, False))
            if len(newest) > PAGE_SIZE:
                parts.append(
                    "(older: R %d to continue)" % newest[PAGE_SIZE]["id"]
                )
            return parts

        page = unread[:PAGE_SIZE]
        visible = [m for m in page if m["sender"] not in blocked]
        self._mark_read(user, room_id, page[-1]["id"])
        if not visible:
            return None
        header = "[%s - new messages]" % name
        parts = [header + "\n" + _format_message(visible[0], False)]
        for msg in visible[1:]:
            parts.append(_format_message(msg, False))
        if len(unread) > PAGE_SIZE:
            parts.append(
                "(more - type N again or F %d to continue)" % unread[PAGE_SIZE]["id"]
            )
        return parts

    def _cmd_read_new(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        result = self._read_new_result(session, user, room)
        if result is None:
            return "No new messages in %s." % room["name"]
        return result

    def _cmd_go_next_unread(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        rooms = self._accessible_rooms(level)
        if not rooms:
            return "No unread messages in any room."
        current = session.room_id
        current_room = None
        for room in rooms:
            if room["id"] == current:
                current_room = room
                break
        if current_room is not None and self._unread_count(user, current) > 0:
            result = self._read_new_result(session, user, current_room)
            if result is not None:
                return result
        start = 0
        for idx in range(len(rooms)):
            if rooms[idx]["id"] == current:
                start = idx + 1
                break
        moved = False
        for idx in range(len(rooms)):
            room = rooms[(start + idx) % len(rooms)]
            if room["id"] == current:
                continue
            if self._unread_count(user, room["id"]) <= 0:
                continue
            session.room_id = room["id"]
            moved = True
            result = self._read_new_result(session, user, room)
            if result is not None:
                return result
        if moved and current_room is not None:
            session.room_id = current
        return "No unread messages in any room."

    def _visible_msgs(self, user, room_id, msgs):
        blocked = self._blocked_map(user)
        out = []
        for msg in msgs:
            if room_id == ROOM_MAIL and not self._mail_visible(user, msg):
                continue
            if msg["sender"] in blocked:
                continue
            out.append(msg)
        return out

    def _next_visible(self, room_id, user, msgs, after_id):
        visible = self._visible_msgs(user, room_id, msgs)
        for msg in visible:
            if msg["id"] > after_id:
                return msg
        return None

    def _prev_visible(self, room_id, user, msgs, before_id):
        visible = self._visible_msgs(user, room_id, msgs)
        found = None
        for msg in visible:
            if before_id is None or msg["id"] < before_id:
                found = msg
            else:
                break
        return found

    def _reading_message_text(self, room_id, user, msgs, msg):
        visible = self._visible_msgs(user, room_id, msgs)
        prev_exists = False
        next_exists = False
        for item in visible:
            if item["id"] < msg["id"]:
                prev_exists = True
            elif item["id"] > msg["id"]:
                next_exists = True
                break
        nav = []
        if prev_exists:
            nav.append("R - Previous")
        if next_exists:
            nav.append("F - Next")
        nav.append("E - Reply")
        return _format_message(msg, room_id == ROOM_MAIL) + "\n" + "  ".join(nav)

    def _reading_intro(self, session, user, room):
        msgs = self._visible_msgs(user, room["id"], self._load_msgs(room["id"]))
        session.workflow = "reading"
        session.cursor = None
        return "[%s - Reading]\n%d message(s)\nF - Forward  R - Backward  H - Help  X - Exit" % (
            room["name"], len(msgs)
        )

    def _cmd_forward(self, session, start_id):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        msgs = self._load_msgs(room["id"])
        if start_id is None and session.workflow != "reading":
            return self._reading_intro(session, user, room)
        if start_id is not None:
            after_id = start_id - 1
        else:
            after_id = session.cursor if session.cursor is not None else 0
        msg = self._next_visible(room["id"], user, msgs, after_id)
        if msg is None:
            session.workflow = "reading"
            return "No more messages in %s.\nR - Backward  H - Help  X - Exit" % room["name"]
        self._mark_read(user, room["id"], msg["id"])
        session.cursor = msg["id"]
        session.workflow = "reading"
        session.wdata = None
        return self._reading_message_text(room["id"], user, msgs, msg)

    def _cmd_reverse(self, session, start_id):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        msgs = self._load_msgs(room["id"])
        if start_id is None and session.workflow != "reading" and session.cursor is None:
            return self._reading_intro(session, user, room)
        notice = None
        if start_id is None:
            msg = self._prev_visible(room["id"], user, msgs, session.cursor)
        else:
            visible = self._visible_msgs(user, room["id"], msgs)
            msg = None
            for item in visible:
                if item["id"] == start_id:
                    msg = item
                    break
            if msg is None:
                msg = self._prev_visible(room["id"], user, msgs, start_id)
                if msg is not None:
                    notice = "#%d is not available; showing #%d." % (start_id, msg["id"])
        if msg is None:
            session.workflow = "reading"
            missing = ("#%d is not available.\n" % start_id) if start_id is not None else ""
            return (
                missing + "No previous messages in %s.\nF - Forward  H - Help  X - Exit"
                % room["name"]
            )
        if start_id is None:
            self._mark_read(user, room["id"], msg["id"])
        session.cursor = msg["id"]
        session.workflow = "reading"
        session.wdata = None
        text = self._reading_message_text(room["id"], user, msgs, msg)
        if notice:
            return notice + "\n" + text
        return text

    def _handle_reading_input(self, session, raw):
        raw = raw.strip()
        word, rest = _split_keyword(raw)
        key = word.upper()
        if key == "F" and not rest:
            return self._cmd_forward(session, None)
        if key == "R" and not rest:
            return self._cmd_reverse(session, None)
        if key == "F" and rest:
            mid = _parse_int(rest)
            if mid is not None:
                return self._cmd_forward(session, mid)
        if key == "R" and rest:
            mid = _parse_int(rest)
            if mid is not None:
                return self._cmd_reverse(session, mid)
        if key == "E":
            return self._reply_from_reading(session, rest if rest else None)
        if key == "H" or key == "?":
            if not rest:
                return HELP_READING_MODE
        if key == "D":
            delete_id = None
            if rest:
                delete_id = _parse_int(rest)
            else:
                delete_id = session.cursor
            if delete_id is not None:
                current = session.cursor
                resp = self._cmd_delete(session, delete_id)
                if current == delete_id:
                    session.workflow = None
                    session.cursor = None
                return resp
        session.workflow = None
        session.wdata = None
        session.cursor = None
        return "Exited reading mode. Type H for help."

    def _cmd_scan(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        msgs = self._visible_msgs(user, room["id"], self._load_msgs(room["id"]))
        if not msgs:
            return "No messages in %s." % room["name"]
        lines = ["[%s - scan]" % room["name"]]
        for msg in msgs[:MAX_SCAN]:
            flat = _visible_text(msg["body"])
            snippet = flat[:40]
            more = "..." if len(flat) > 40 else ""
            lines.append("#%d %s: %s%s" % (msg["id"], msg["sender"], snippet, more))
        if len(msgs) > MAX_SCAN:
            lines.append("(more - type F <id> to read from a message)")
        return "\n".join(lines)

    def _cmd_fast_forward(self, session):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        unread = self._unread_count(user, room["id"])
        msgs = self._load_msgs(room["id"])
        latest = None
        if room["id"] == ROOM_MAIL:
            name = user["name"]
            for msg in msgs:
                if msg["to"] == name:
                    latest = msg["id"]
        else:
            if msgs:
                latest = msgs[-1]["id"]
        if latest is None:
            return "No messages in this room."
        self._mark_read(user, room["id"], latest)
        return "Skipped to latest message (%d unread skipped)." % unread

    def _cmd_enter_message(self, session, inline_body):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        if level < LEVEL_USER and room["id"] != self._guest_room_id():
            return "You can only post messages in the guest room."
        if level < LEVEL_USER and room["id"] == ROOM_MAIL:
            return "You must be verified to send mail."
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        if room.get("read_only") and level < LEVEL_AIDE:
            return "Error: '%s' is read-only." % room["name"]

        if inline_body:
            raw = inline_body.strip()
            if raw:
                if room["id"] == ROOM_MAIL:
                    first, rest = _split_keyword(raw)
                    rcpt_raw = first[1:] if first.startswith("@") else first
                    rcpt_name = _normalize_username(rcpt_raw)
                    if _valid_username_syntax(rcpt_name):
                        target = self._user_by_name(rcpt_name)
                        if target is None:
                            return "Error: User '%s' not found." % rcpt_name
                        body = rest.strip()
                        if not body:
                            session.workflow = "compose_body"
                            session.wdata = {
                                "room_id": ROOM_MAIL,
                                "recipient": target["name"],
                            }
                            return "Enter message for %s:" % target["name"]
                        return self._stage_draft(
                            session, ROOM_MAIL, target["name"], body
                        )
                    session.workflow = "compose_to"
                    session.wdata = {"room_id": ROOM_MAIL}
                    return "Enter recipient username:"
                return self._stage_draft(session, room["id"], None, raw)

        if room["id"] == ROOM_MAIL:
            session.workflow = "compose_to"
            session.wdata = {"room_id": ROOM_MAIL}
            return "Enter recipient username:"
        session.workflow = "compose_body"
        session.wdata = {"room_id": room["id"], "recipient": None}
        return "Enter your message for %s:" % room["name"]

    def _stage_draft(self, session, room_id, recipient, body):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        body = (body or "").strip()
        if not body:
            session.workflow = "compose_body"
            session.wdata = {"room_id": room_id, "recipient": recipient}
            return "Message cannot be empty. Enter your message:"
        if _byte_len(body) > MAX_BODY_BYTES:
            return "Message not sent: body is too long (max %d bytes)." % MAX_BODY_BYTES
        if room_id == ROOM_MAIL and not recipient:
            return "Error: No recipient for this message. Use E @user text."
        room = self._room(room_id)
        if room is None:
            return "Error: Room not found."
        if room.get("read_only") and level < LEVEL_AIDE:
            return "Error: '%s' is read-only." % room["name"]
        if room_id == ROOM_MAIL:
            if level < LEVEL_USER:
                return "You must be verified to send mail."
            target = self._user_by_name(recipient)
            if target is None:
                return "Error: User '%s' not found." % recipient
            recipient = target["name"]
        session.workflow = "compose_confirm"
        session.wdata = {"room_id": room_id, "recipient": recipient, "body": body}
        return _draft_preview(recipient, body)

    def _confirm_draft(self, session, room_id, recipient, body):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        if room_id == ROOM_MAIL and not recipient:
            session.workflow = None
            session.wdata = None
            return "Error: No recipient for this message. Use E @user text."
        room = self._room(room_id)
        if room is None:
            session.workflow = None
            session.wdata = None
            return "Error: Room not found."
        if room.get("read_only") and level < LEVEL_AIDE:
            session.workflow = None
            session.wdata = None
            return "Error: '%s' is read-only." % room["name"]
        if room_id == ROOM_MAIL:
            if level < LEVEL_USER:
                session.workflow = None
                session.wdata = None
                return "You must be verified to send mail."
            target = self._user_by_name(recipient)
            if target is None:
                session.workflow = None
                session.wdata = None
                return "Error: User '%s' not found." % recipient
            recipient = target["name"]
        session.workflow = None
        session.wdata = None
        self._post_message(room_id, user["name"], body, to=recipient or "")
        if room_id == ROOM_MAIL:
            confirmation = "Mail sent to %s." % recipient
            self._record_activity("mail", "Private Mail sent")
        else:
            confirmation = "Message posted."
            self._record_activity(
                "message", "%s posted in %s" % (user["name"], room["name"])
            )
        session.last_confirm = confirmation
        return confirmation

    def _reply_from_reading(self, session, body):
        user, level, err = self._auth_or_guest(session)
        if err:
            return err
        room = self._current_room(session)
        bad = self._guest_read_error(session, level, room)
        if bad:
            return bad
        recipient = None
        if room["id"] == ROOM_MAIL:
            if level < LEVEL_USER:
                return "You must be verified to send mail."
            current = session.cursor
            msg = None
            for item in self._load_msgs(ROOM_MAIL):
                if item["id"] == current and self._mail_visible(user, item):
                    msg = item
                    break
            if msg is None:
                return "Error: No message to reply to. Use E @user text."
            if msg["sender"] == user["name"]:
                recipient = msg["to"]
            else:
                recipient = msg["sender"]
        session.cursor = None
        if body:
            return self._stage_draft(session, room["id"], recipient, body)
        session.workflow = "compose_body"
        session.wdata = {"room_id": room["id"], "recipient": recipient}
        if recipient:
            return "Reply to %s:" % recipient
        return "Post to %s:" % room["name"]

    def _cmd_delete(self, session, msg_id):
        user, level, err = self._require_user(session)
        if err:
            return err
        room = self._current_room(session)
        try:
            self.remove_message(
                room["id"], msg_id, actor_name=user["name"], actor_level=level
            )
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return "Message #%d deleted." % msg_id

    # -- users, moderation and profile ------------------------------------

    def _cmd_block(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        text = raw.strip()
        force = None
        if text.startswith("+"):
            force = True
            text = text[1:].strip()
        elif text.startswith("-"):
            force = False
            text = text[1:].strip()
        name = _normalize_username(text)
        if not _valid_username_syntax(name):
            return self._unknown(session)
        target = self._user_by_name(name)
        blocks = self._blocked_map(user)
        currently = name in blocks
        if target is None and not currently:
            return "Error: User not found."
        if target is not None and target["id"] == user["id"]:
            return "Error: You cannot block yourself."
        if force is True:
            if currently:
                return "'%s' is already blocked." % name
            return self._block_user(user, name)
        if force is False:
            if not currently:
                return "'%s' is not currently blocked." % name
            return self._unblock_and_report(user, name)
        if currently:
            return self._unblock_and_report(user, name)
        return self._block_user(user, name)

    def _block_user(self, user, name):
        blocks = self._blocked_map(user)
        if len(blocks) >= MAX_BLOCKS:
            return "Error: Block list is full (max %d)." % MAX_BLOCKS
        blocks[name] = int(self.state["next_msg"]) - 1
        self._save_state()
        return "'%s' is now blocked." % name

    def _unblock_and_report(self, user, name):
        blocks = self._blocked_map(user)
        start = int(blocks.get(name, 0) or 0)
        count = 0
        oldest = None
        for room in self.state["rooms"]:
            rid = room["id"]
            pointer = self._pointer(user, rid)
            if pointer <= 0:
                continue
            msgs = self._load_msgs(rid)
            for msg in msgs:
                if msg["sender"] != name:
                    continue
                if msg["id"] <= start or msg["id"] > pointer:
                    continue
                if rid == ROOM_MAIL and not self._mail_visible(user, msg):
                    continue
                count += 1
                if oldest is None or msg["id"] < oldest:
                    oldest = msg["id"]
        try:
            del blocks[name]
        except KeyError:
            pass
        self._save_state()
        msg = "'%s' is no longer blocked." % name
        if count > 0 and oldest is not None:
            msg += " %d earlier %s of theirs stayed hidden - F %d to read from the oldest." % (
                count, "message" if count == 1 else "messages", oldest
            )
        return msg

    def _cmd_whois(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        if target is None:
            return "Error: User not found."
        status = target["status"]
        if status == "timeout":
            status = "suspended"
        lines = [
            "User: %s" % target["name"],
            "Level: %s  Status: %s" % (_level_name(target["level"]), status),
        ]
        if target.get("display"):
            lines.append("Name: %s" % target["display"])
        if target.get("joined"):
            lines.append("Joined: %s" % _date_text(target["joined"]))
        if target.get("last_login"):
            lines.append("Last login: %s" % _date_text(target["last_login"]))
        sessions = 0
        for item in self.sessions.values():
            if item.user_id == target["id"]:
                sessions += 1
        if sessions > 0:
            lines.append(
                "Online (%d session%s)" % (sessions, "" if sessions == 1 else "s")
            )
        return "\n".join(lines)

    def _cmd_who_online(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        names = []
        anon = 0
        for item in self.sessions.values():
            if item.ended:
                continue
            if item.user_id is None:
                anon += 1
                continue
            u = self._user_by_id(item.user_id)
            if u is None or u["status"] != "active":
                continue
            names.append("%s [%s]" % (u["name"], _level_name(self._effective_level(u))))
        names.sort()
        lines = ["Online (%d user%s):" % (len(names), "" if len(names) == 1 else "s")]
        lines.extend(names)
        if anon:
            lines.append("(+%d unauthenticated)" % anon)
        return "\n".join(lines)

    def _cmd_users(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        self._expire_timeouts()
        filt = (raw or "").strip().lower()
        if not filt:
            filt = "active"
        if filt == "active":
            label = "active"
            users = [u for u in self.state["users"] if u["status"] == "active"]
        elif filt == "banned":
            label = "banned"
            users = [u for u in self.state["users"] if u["status"] in ("banned", "timeout")]
        elif filt == "deleted":
            if level < LEVEL_SYSOP:
                return "Error: Sysop access required for that filter."
            return "No deleted users found."
        elif filt == "all":
            if level < LEVEL_SYSOP:
                return "Error: Sysop access required for that filter."
            label = "all"
            users = list(self.state["users"])
        else:
            return "Error: Unknown filter '%s'. Use: active, banned, all (sysop)." % filt
        users.sort(key=lambda u: u["name"])
        if not users:
            if label == "all":
                return "No users found."
            return "No %s users found." % label
        lines = ["Users (%s, %d):" % (label, len(users))]
        for item in users:
            lines.append(" %s [%s]" % (item["name"], _level_short(item["level"])))
        return "\n".join(lines)

    def _cmd_search(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_AIDE:
            return "Error: Aide access required."
        query = (raw or "").strip().lower()
        if not query:
            return "Error: Usage: SEARCH <username>"
        matches = []
        for item in self.state["users"]:
            if query in item["name"]:
                matches.append(item)
        matches.sort(key=lambda u: u["name"])
        if not matches:
            return "No users matching '%s'." % query
        lines = ["Search '%s' (%d):" % (query, len(matches))]
        for item in matches:
            status = "suspended" if item["status"] == "timeout" else item["status"]
            lines.append(" %s [%s] %s" % (item["name"], _level_short(item["level"]), status))
        return "\n".join(lines)

    def _cmd_pending(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_AIDE:
            return "Error: Aide access required."
        self._expire_timeouts()
        pending = []
        for item in self.state["users"]:
            if item["status"] == "active" and item["level"] == LEVEL_UNVALIDATED:
                pending.append(item)
        pending.sort(key=lambda u: u["name"])
        if not pending:
            return "No accounts pending validation."
        lines = ["Pending validation (%d):" % len(pending)]
        for item in pending:
            lines.append("  %s (joined %s)" % (item["name"], _date_text(item["joined"])))
        lines.append("Use V <username> to validate, B <username> to ban.")
        return "\n".join(lines)

    def _cmd_validate(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        try:
            return self._op_validate_user(level, target)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    def _evict_user_sessions(self, user_id):
        for item in self.sessions.values():
            if item.user_id == user_id:
                self._reset_session(item, fresh=True)

    def _drop_user_creds(self, user_id):
        creds = self.state["creds"]
        for key in list(creds.keys()):
            entry = creds.get(key)
            if isinstance(entry, dict) and int(entry.get("user", 0)) == user_id:
                try:
                    del creds[key]
                except KeyError:
                    pass

    def _cmd_ban(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        try:
            return self._op_ban_user(user, level, target)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    def _cmd_timeout(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_AIDE:
            return "Error: Aide access required."
        name_raw, days_raw = _split_keyword(raw or "")
        days = _parse_int(days_raw)
        if not name_raw or days is None or days < 1 or days > 5:
            return "Error: Usage: TIMEOUT <user> <days> (1-5)."
        target = self._user_by_name(name_raw)
        try:
            return self._op_timeout_user(user, level, target, days)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    def _cmd_unban(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        try:
            return self._op_unban_user(level, target)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    def _cmd_set_level(self, session, raw, new_level):
        actor, actor_level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        try:
            return self._op_set_level(actor, actor_level, target, new_level)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    def _cmd_pw_reset(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_SYSOP:
            return "Error: Sysop access required."
        target = self._user_by_name(raw)
        if target is None:
            return "Error: User '%s' not found." % (raw or "").strip()
        try:
            temp = self._op_reset_password(level, target)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return (
            "Temporary password for '%s': %s\n"
            "They must change it at next login. Share it securely, it is visible on-air."
            % (target["name"], temp)
        )

    def _cmd_delete_user(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        target = self._user_by_name(raw)
        try:
            return self._op_delete_user(user, level, target)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)

    # -- rooms and access policy ------------------------------------------

    def _room_name_error(self, name, ignore_id=None):
        if not name:
            return "Room name can't be empty."
        if len(name) > MAX_ROOM_NAME or _byte_len(name) > MAX_ROOM_NAME * 4:
            return "Room name is too long (max %d characters)." % MAX_ROOM_NAME
        for ch in name:
            code = ord(ch)
            if code < 32 or code == 127:
                return "Room name can't contain control characters."
        existing = self._room_by_name(name)
        if existing is not None and existing["id"] != ignore_id:
            return "Room '%s' already exists." % name
        return None

    def _create_room_record(self, name, description="", read_only=False,
                            min_level=LEVEL_USER, read_order="oldest"):
        rid = int(self.state["next_room"])
        self.state["next_room"] = rid + 1
        room = {
            "id": rid,
            "name": name,
            "description": description,
            "read_only": read_only,
            "min_level": min_level,
            "read_order": read_order,
        }
        self.state["rooms"].append(room)
        return room

    def _cmd_create_room(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        try:
            room = self._op_create_room(level, (raw or "").strip())
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return "Room '%s' created (id=%d)." % (room["name"], room["id"])

    def _cmd_delete_room(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        room = self._room_by_name(raw)
        if room is None:
            return "Error: Room '%s' not found." % (raw or "").strip()
        try:
            rname = self._op_delete_room(level, room)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return "Room '%s' deleted." % rname

    def _cmd_edit_room(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_AIDE:
            return "Error: Aide access required."
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        room = self._current_room(session)
        steps = []
        if room["id"] > ROOM_SYSTEM:
            steps.append("name")
        steps.append("desc")
        steps.append("readonly")
        if room["id"] > ROOM_SYSTEM:
            steps.append("min")
        if room["id"] != ROOM_MAIL:
            steps.append("order")
        session.workflow = "edit_room"
        session.wdata = {
            "room_id": room["id"],
            "steps": steps,
            "index": 0,
            "changes": {},
        }
        return self._edit_room_prompt(room, steps[0])

    def _edit_room_prompt(self, room, step, prefix=None):
        if step == "name":
            text = "Room name ('-' to keep):"
        elif step == "desc":
            text = "Room description ('-' to keep, 'clear' to clear):"
        elif step == "readonly":
            text = "Read-only room? yes/no ('-' to keep):"
        elif step == "min":
            text = "Minimum level? unvalidated/user/aide/sysop ('-' to keep):"
        else:
            text = "Read order? oldest/newest ('-' to keep):"
        if prefix:
            return prefix + " " + text
        return text

    def _workflow_edit_room(self, session, raw):
        data = session.wdata or {}
        room = self._room(int(data.get("room_id", 0)))
        if room is None:
            session.workflow = None
            session.wdata = None
            return "Error: Room not found."
        steps = data.get("steps") or []
        idx = int(data.get("index", 0))
        if idx >= len(steps):
            session.workflow = None
            session.wdata = None
            return "Error: No active workflow."
        step = steps[idx]
        trimmed = raw.strip()
        low = trimmed.lower()
        keep = trimmed == "-"
        changes = data.get("changes") or {}
        error = None
        if step == "name":
            if not keep:
                reason = self._room_name_error(trimmed, ignore_id=room["id"])
                if reason:
                    error = "Invalid room name: %s" % reason
                else:
                    changes["name"] = trimmed
        elif step == "desc":
            if not keep:
                if low == "clear":
                    changes["description"] = ""
                elif len(trimmed) > MAX_ROOM_DESC or _byte_len(trimmed) > MAX_ROOM_DESC * 4:
                    error = "Description is too long (max %d characters)." % MAX_ROOM_DESC
                else:
                    changes["description"] = trimmed
        elif step == "readonly":
            if not keep:
                if low in ("yes", "y", "true", "on", "1"):
                    changes["read_only"] = True
                elif low in ("no", "n", "false", "off", "0"):
                    changes["read_only"] = False
                else:
                    error = "Enter yes or no."
        elif step == "min":
            if not keep:
                if low in _LEVEL_INPUT:
                    changes["min_level"] = _LEVEL_INPUT[low]
                else:
                    error = "Enter unvalidated, user, aide or sysop."
        elif step == "order":
            if not keep:
                if low in ("oldest", "old"):
                    changes["read_order"] = "oldest"
                elif low in ("newest", "new"):
                    changes["read_order"] = "newest"
                else:
                    error = "Enter oldest or newest."
        if error:
            return self._edit_room_prompt(room, step, error)
        idx += 1
        data["changes"] = changes
        data["index"] = idx
        session.wdata = data
        if idx < len(steps):
            return self._edit_room_prompt(room, steps[idx])
        self._apply_room_changes(room, changes)
        session.workflow = None
        session.wdata = None
        return "Room '%s' updated." % room["name"]

    def _cmd_edit_user(self, session, raw):
        actor, actor_level, err = self._require_user(session)
        if err:
            return err
        if actor_level < LEVEL_AIDE:
            return "Error: Aide access required."
        if session.workflow is not None:
            return "Error: A workflow is already in progress. Type 'cancel' first."
        target = self._user_by_name(raw)
        if target is None:
            return "Error: User not found."
        if target["id"] == actor["id"]:
            return "Error: Use PROFILE to change your own account."
        if target["level"] >= actor_level:
            return "Error: Cannot edit '%s' - equal or higher permission tier." % target["name"]
        session.workflow = "edit_user"
        session.wdata = {
            "user_id": target["id"],
            "steps": ["display", "level"],
            "index": 0,
            "changes": {},
        }
        return (
            "Editing user '%s'. New display name ('-' to keep, 'clear' to clear):"
            % target["name"]
        )

    def _workflow_edit_user(self, session, raw):
        actor, actor_level, err = self._require_user(session)
        if err:
            session.workflow = None
            session.wdata = None
            return err
        data = session.wdata or {}
        target = self._user_by_id(int(data.get("user_id", 0)))
        if target is None:
            session.workflow = None
            session.wdata = None
            return "Error: User not found."
        steps = data.get("steps") or []
        idx = int(data.get("index", 0))
        if idx >= len(steps):
            session.workflow = None
            session.wdata = None
            return "Error: No active workflow."
        step = steps[idx]
        trimmed = raw.strip()
        low = trimmed.lower()
        keep = trimmed == "-"
        changes = data.get("changes") or {}
        error = None
        if step == "display":
            if not keep:
                if low == "clear":
                    changes["display"] = ""
                else:
                    reason = self._display_name_error(trimmed)
                    if reason:
                        error = "Invalid display name: %s" % reason
                    else:
                        changes["display"] = trimmed
        elif step == "level":
            if not keep:
                if low not in _LEVEL_INPUT:
                    error = "Enter unvalidated, user, aide or sysop."
                else:
                    new_level = _LEVEL_INPUT[low]
                    if new_level == LEVEL_SYSOP and actor_level < LEVEL_SYSOP:
                        error = "Only a Sysop can promote to Sysop."
                    elif target["status"] != "active":
                        status = "suspended" if target["status"] == "timeout" else target["status"]
                        error = "Account is %s; re-activate it before changing its level." % status
                    elif target["level"] == LEVEL_UNVALIDATED and new_level != LEVEL_UNVALIDATED:
                        error = "'%s' isn't validated yet - use V %s first." % (
                            target["name"], target["name"]
                        )
                    elif target["level"] >= actor_level:
                        error = "Cannot edit equal or higher permission tier."
                    else:
                        changes["level"] = new_level
        if error:
            if step == "display":
                return "Invalid display name. New display name ('-' to keep, 'clear' to clear):"
            return (
                "Invalid level (%s). Permission level? "
                "unvalidated/user/aide/sysop ('-' to keep):" % error
            )
        idx += 1
        data["changes"] = changes
        data["index"] = idx
        session.wdata = data
        if idx < len(steps):
            return "Permission level? unvalidated/user/aide/sysop ('-' to keep):"
        self._apply_user_changes(target, changes)
        session.workflow = None
        session.wdata = None
        return "User '%s' updated." % target["name"]

    def _cmd_open_access(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        try:
            self._op_update_policy(level, require_verify=False)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return "Open access enabled. New registrations no longer require verification."

    def _cmd_close_access(self, session):
        user, level, err = self._require_user(session)
        if err:
            return err
        try:
            self._op_update_policy(level, require_verify=True)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        return "Verification requirement restored. New accounts must be validated."

    def _cmd_guest_room(self, session, raw):
        user, level, err = self._require_user(session)
        if err:
            return err
        if level < LEVEL_SYSOP:
            return "Error: Sysop access required."
        name = (raw or "").strip()
        if not name:
            return "Error: Usage: GUESTROOM <name>|OFF."
        try:
            result = self._op_update_policy(level, guest_room=name)
        except (ValueError, _Forbidden) as exc:
            return "Error: " + str(exc)
        room = result.get("guest_room")
        if room is None:
            return "Guest room disabled."
        return "Guest room set to '%s'." % room["name"]

    # -- shared state operations -------------------------------------------

    def _emit_event(self, kind, data):
        self._event_seq += 1
        event = {"seq": self._event_seq, "type": kind, "data": data}
        _ring_append(self.events, event, MAX_EVENTS)
        return event

    def events_after(self, since, limit=64):
        since = int(since or 0)
        out = []
        for event in self.events:
            if int(event.get("seq", 0)) <= since:
                continue
            out.append(event)
            if limit and len(out) >= limit:
                break
        return out

    def _record_activity(self, kind, text):
        self._activity_seq += 1
        entry = {
            "seq": self._activity_seq,
            "time": self._now(),
            "kind": kind,
            "text": text,
        }
        _ring_append(self.activity, entry, MAX_ACTIVITY)
        self._emit_event("activity", {"entry": entry})
        return entry

    def _require_actor_level(self, actor_level, minimum, message):
        if int(actor_level) < minimum:
            raise _Forbidden(message)

    def _active_sysop_count(self):
        count = 0
        for item in self.state["users"]:
            if item["status"] == "active" and item["level"] == LEVEL_SYSOP:
                count += 1
        return count

    def _guard_last_sysop(self, target, action):
        if (
            target["level"] != LEVEL_SYSOP
            or target["status"] != "active"
            or self._active_sysop_count() > 1
        ):
            return
        if action == "demote":
            raise ValueError("Can't demote the last Sysop - promote another Sysop first.")
        if action == "ban":
            raise ValueError("Can't ban the last active Sysop - promote another Sysop first.")
        if action == "suspend":
            raise ValueError("Can't suspend the last active Sysop - promote another Sysop first.")
        raise ValueError("Can't delete the last active Sysop - promote another Sysop first.")

    def _op_validate_user(self, actor_level, target):
        self._require_actor_level(actor_level, LEVEL_AIDE, "Aide access required.")
        if target is None:
            raise ValueError("User not found.")
        if target["level"] != LEVEL_UNVALIDATED:
            raise ValueError(
                "'%s' is already %s - not pending validation."
                % (target["name"], _level_name(target["level"]))
            )
        target["level"] = LEVEL_USER
        self._save_state()
        self._system_mail(
            target["name"],
            "Your account has been validated. You now have full access. Type 'H'.",
        )
        self._record_activity("account", "User '%s' validated" % target["name"])
        return "'%s' validated. Account is now active." % target["name"]

    def _op_ban_user(self, actor, actor_level, target):
        self._require_actor_level(actor_level, LEVEL_AIDE, "Aide access required.")
        if target is None:
            raise ValueError("User not found.")
        if target["status"] == "banned":
            raise ValueError("'%s' is already banned." % target["name"])
        if target["status"] == "timeout":
            raise ValueError("'%s' is already suspended." % target["name"])
        if actor is not None and target["level"] >= actor_level:
            raise _Forbidden(
                "Cannot ban '%s' - equal or higher permission tier." % target["name"]
            )
        self._guard_last_sysop(target, "ban")
        target["status"] = "banned"
        target["until"] = 0
        self._drop_user_creds(target["id"])
        self._save_state()
        self._evict_user_sessions(target["id"])
        self._record_activity("moderation", "User '%s' banned" % target["name"])
        return "'%s' has been banned." % target["name"]

    def _op_timeout_user(self, actor, actor_level, target, days, label=None):
        self._require_actor_level(actor_level, LEVEL_AIDE, "Aide access required.")
        if days < 1 or days > 5:
            raise ValueError("Usage: TIMEOUT <user> <days> (1-5).")
        if target is None:
            raise ValueError("User not found.")
        if target["status"] == "banned":
            raise ValueError("'%s' is already banned - UNBAN first." % target["name"])
        if target["status"] == "timeout":
            raise ValueError("'%s' is already suspended." % target["name"])
        if actor is not None and target["level"] >= actor_level:
            raise _Forbidden(
                "Cannot suspend '%s' - equal or higher permission tier." % target["name"]
            )
        self._guard_last_sysop(target, "suspend")
        target["status"] = "timeout"
        target["until"] = self._now() + days * 86400
        self._drop_user_creds(target["id"])
        self._save_state()
        self._evict_user_sessions(target["id"])
        self._record_activity(
            "moderation", "User '%s' suspended for %d day(s)" % (target["name"], days)
        )
        return "'%s' has been suspended for %d day(s)." % (target["name"], days)

    def _op_unban_user(self, actor_level, target):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if target is None:
            raise ValueError("User not found.")
        if target["status"] == "active":
            raise ValueError("'%s' is not currently banned." % target["name"])
        target["status"] = "active"
        target["until"] = 0
        self._save_state()
        self._record_activity("moderation", "User '%s' reactivated" % target["name"])
        return "'%s' has been unbanned." % target["name"]

    def _check_level_change(self, actor, actor_level, target, new_level):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if target is None:
            raise ValueError("User not found.")
        if actor is not None and target["id"] == actor["id"]:
            raise ValueError("You can't change your own level.")
        if target["status"] != "active":
            status = "suspended" if target["status"] == "timeout" else target["status"]
            raise ValueError(
                "'%s' is %s - re-activate the account before changing its level."
                % (target["name"], status)
            )
        if target["level"] == LEVEL_UNVALIDATED and new_level != LEVEL_UNVALIDATED:
            raise ValueError(
                "'%s' isn't validated yet - use V %s first."
                % (target["name"], target["name"])
            )
        if new_level not in _LEVEL_ORDER:
            raise ValueError("Invalid permission level.")
        if target["level"] == new_level:
            raise ValueError(
                "'%s' is already %s." % (target["name"], _level_name(new_level))
            )
        if target["level"] == LEVEL_SYSOP and new_level < LEVEL_SYSOP:
            self._guard_last_sysop(target, "demote")

    def _apply_level_change(self, target, new_level):
        target["level"] = new_level
        self._save_state()
        self._record_activity(
            "account", "User '%s' is now %s" % (target["name"], _level_name(new_level))
        )

    def _op_set_level(self, actor, actor_level, target, new_level):
        self._check_level_change(actor, actor_level, target, new_level)
        self._apply_level_change(target, new_level)
        return "'%s' is now %s." % (target["name"], _level_name(new_level))

    def _op_reset_password(self, actor_level, target):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if target is None:
            raise ValueError("User not found.")
        temp = _rand_hex(5).upper()
        self._set_password(target, temp)
        target["must_change"] = True
        self._save_state()
        self._record_activity(
            "account", "Temporary password reset for '%s'" % target["name"]
        )
        return temp

    def _op_delete_user(self, actor, actor_level, target):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if target is None:
            raise ValueError("User not found.")
        if actor is not None and (
            target["id"] == actor["id"] or target["level"] >= actor_level
        ):
            raise _Forbidden(
                "Cannot delete '%s' - equal or higher permission tier." % target["name"]
            )
        self._guard_last_sysop(target, "delete")
        target_id = target["id"]
        target_name = target["name"]
        new_users = []
        for item in self.state["users"]:
            if item["id"] != target_id:
                new_users.append(item)
        self.state["users"] = new_users
        self._drop_user_creds(target_id)
        self._save_state()
        self._evict_user_sessions(target_id)
        self._record_activity("account", "User '%s' deleted" % target_name)
        return "'%s' has been deleted." % target_name

    def _op_update_user(self, actor, actor_level, target, data):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if target is None:
            raise ValueError("User not found.")
        has_display = "display_name" in data
        has_level = "level" in data
        if not has_display and not has_level:
            raise ValueError("No account changes supplied.")
        display = None
        new_level = None
        if has_display:
            raw = data.get("display_name")
            if not isinstance(raw, str):
                raise ValueError("display_name must be a string")
            text = raw.strip()
            if text.lower() == "clear":
                text = ""
            if text:
                reason = self._display_name_error(text)
                if reason:
                    raise ValueError("Invalid display name: %s." % reason)
            display = text
        if has_level:
            new_level = data.get("level")
            if isinstance(new_level, bool) or not isinstance(new_level, int):
                raise ValueError("level must be an integer")
            self._check_level_change(actor, actor_level, target, new_level)
        if has_display:
            target["display"] = display
        if has_level:
            target["level"] = new_level
        self._save_state()
        self._record_activity("account", "User '%s' updated" % target["name"])
        return "'%s' updated." % target["name"]

    def _apply_user_changes(self, target, changes):
        for key, value in changes.items():
            target[key] = value
        self._save_state()
        self._record_activity("account", "User '%s' updated" % target["name"])

    def _room_desc_error(self, text):
        if len(text) > MAX_ROOM_DESC or _byte_len(text) > MAX_ROOM_DESC * 4:
            return "Description is too long (max %d characters)." % MAX_ROOM_DESC
        for ch in text:
            code = ord(ch)
            if code < 32 or code == 127:
                return "Description can't contain control characters."
        return None

    def _apply_room_changes(self, room, changes):
        old_name = room["name"]
        for key, value in changes.items():
            room[key] = value
        if "name" in changes:
            guest = self.state["policy"].get("guest_room", "")
            if guest and guest.lower() == old_name.lower():
                self.state["policy"]["guest_room"] = room["name"]
        self._save_state()
        self._record_activity("room", "Room '%s' updated" % room["name"])
        return room

    def _op_create_room(
        self,
        actor_level,
        name,
        description="",
        read_only=False,
        min_level=LEVEL_USER,
        read_order="oldest",
    ):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if not isinstance(name, str):
            raise ValueError("Room name must be a string.")
        name = name.strip()
        reason = self._room_name_error(name)
        if reason:
            raise ValueError(reason)
        if len(self.state["rooms"]) >= MAX_ROOMS:
            raise ValueError("Room limit reached (max %d)." % MAX_ROOMS)
        if not isinstance(description, str):
            raise ValueError("Description must be a string.")
        description = description.strip()
        reason = self._room_desc_error(description)
        if reason:
            raise ValueError(reason)
        if not isinstance(read_only, bool):
            raise ValueError("read_only must be a boolean")
        if min_level not in _LEVEL_ORDER:
            raise ValueError("Invalid permission level.")
        if read_order not in ("oldest", "newest"):
            raise ValueError("Read order must be oldest or newest.")
        room = self._create_room_record(
            name,
            description=description,
            read_only=read_only,
            min_level=min_level,
            read_order=read_order,
        )
        self._save_state()
        self._record_activity("room", "Room '%s' created" % room["name"])
        return room

    def _op_update_room(self, actor_level, room, data):
        self._require_actor_level(actor_level, LEVEL_AIDE, "Aide access required.")
        if room is None:
            raise ValueError("Room not found.")
        changes = {}
        if "name" in data:
            if room["id"] <= ROOM_SYSTEM:
                raise ValueError("Built-in room names cannot be changed.")
            raw = data.get("name")
            if not isinstance(raw, str):
                raise ValueError("Room name must be a string.")
            name = raw.strip()
            reason = self._room_name_error(name, ignore_id=room["id"])
            if reason:
                raise ValueError("Invalid room name: %s" % reason)
            if name != room["name"]:
                changes["name"] = name
        if "description" in data:
            raw = data.get("description")
            if not isinstance(raw, str):
                raise ValueError("Description must be a string.")
            description = raw.strip()
            reason = self._room_desc_error(description)
            if reason:
                raise ValueError(reason)
            if description != room["description"]:
                changes["description"] = description
        if "read_only" in data:
            value = data.get("read_only")
            if not isinstance(value, bool):
                raise ValueError("read_only must be a boolean")
            if value != room["read_only"]:
                changes["read_only"] = value
        if "min_level" in data:
            if room["id"] <= ROOM_SYSTEM:
                raise ValueError("Built-in room permission levels cannot be changed.")
            value = data.get("min_level")
            if isinstance(value, bool) or not isinstance(value, int) or value not in _LEVEL_ORDER:
                raise ValueError("Invalid permission level.")
            if value != room["min_level"]:
                changes["min_level"] = value
        if "read_order" in data:
            if room["id"] == ROOM_MAIL:
                raise ValueError("Mail has no read order setting.")
            value = data.get("read_order")
            if value not in ("oldest", "newest"):
                raise ValueError("Read order must be oldest or newest.")
            if value != room["read_order"]:
                changes["read_order"] = value
        if not changes:
            raise ValueError("No room changes supplied.")
        return self._apply_room_changes(room, changes)

    def _op_delete_room(self, actor_level, room):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if room is None:
            raise ValueError("Room not found.")
        if room["id"] <= ROOM_SYSTEM:
            raise ValueError("Cannot delete system room '%s'." % room["name"])
        rid = room["id"]
        rname = room["name"]
        rooms = []
        for item in self.state["rooms"]:
            if item["id"] != rid:
                rooms.append(item)
        self.state["rooms"] = rooms
        for user in self.state["users"]:
            try:
                del user["reads"][str(rid)]
            except KeyError:
                pass
        if self.state["policy"].get("guest_room", "").lower() == rname.lower():
            self.state["policy"]["guest_room"] = ""
        for item in self.sessions.values():
            if item.room_id == rid:
                item.room_id = ROOM_LOBBY
                item.workflow = None
                item.wdata = None
                item.cursor = None
        self._save_state()
        self._drop_msg_file(rid)
        self._record_activity("room", "Room '%s' deleted" % rname)
        return rname

    def _op_update_policy(self, actor_level, require_verify=None, guest_room=None):
        self._require_actor_level(actor_level, LEVEL_SYSOP, "Sysop access required.")
        if require_verify is not None and not isinstance(require_verify, bool):
            raise ValueError("require_verify must be a boolean")
        if guest_room is not None and not isinstance(guest_room, str):
            raise ValueError("guest_room must be a string")
        guest_action = None
        guest_room_obj = None
        guest_name = ""
        if guest_room is not None:
            guest_name = guest_room.strip()
            if not guest_name or guest_name.lower() == "off":
                guest_action = "off"
            else:
                existing = self._room_by_name(guest_name)
                if existing is not None:
                    guest_action = "existing"
                    guest_room_obj = existing
                else:
                    reason = self._room_name_error(guest_name)
                    if reason:
                        raise ValueError(reason)
                    if len(self.state["rooms"]) >= MAX_ROOMS:
                        raise ValueError("Room limit reached (max %d)." % MAX_ROOMS)
                    guest_action = "create"
        if require_verify is not None:
            self.state["policy"]["require_verify"] = require_verify
        if guest_action == "off":
            self.state["policy"]["guest_room"] = ""
            guest_room_obj = None
        elif guest_action == "existing":
            self.state["policy"]["guest_room"] = guest_room_obj["name"]
        elif guest_action == "create":
            guest_room_obj = self._create_room_record(
                guest_name,
                description="Guest room",
                read_only=False,
                min_level=LEVEL_UNVALIDATED,
                read_order="oldest",
            )
            self.state["policy"]["guest_room"] = guest_room_obj["name"]
        if guest_action is not None:
            unvalidated = self._unvalidated_ids()
            for item in self.sessions.values():
                if item.user_id is not None and item.user_id in unvalidated:
                    if guest_action == "off":
                        item.room_id = ROOM_LOBBY
                    else:
                        item.room_id = guest_room_obj["id"]
        self._save_state()
        if require_verify is not None:
            if require_verify:
                self._record_activity("policy", "Verification requirement enabled")
            else:
                self._record_activity("policy", "Open access enabled")
        if guest_action == "off":
            self._record_activity("policy", "Guest room disabled")
        elif guest_action in ("existing", "create"):
            self._record_activity(
                "policy", "Guest room set to '%s'" % guest_room_obj["name"]
            )
        return {
            "require_verify": bool(self.state["policy"].get("require_verify", True)),
            "guest_room": guest_room_obj,
        }

    def remove_message(self, room_id, msg_id, actor_name=None, actor_level=LEVEL_SYSOP, allow_any=False):
        room = self._room(room_id)
        if room is None:
            raise ValueError("Room not found.")
        if allow_any and room_id == ROOM_MAIL:
            raise _Forbidden("Mail contents are hidden from the web console.")
        msgs = self._load_msgs(room_id)
        found = None
        for msg in msgs:
            if msg["id"] == msg_id:
                found = msg
                break
        if found is None:
            raise ValueError("Message #%d not found." % msg_id)
        can_delete = (
            allow_any
            or actor_level >= LEVEL_AIDE
            or found["sender"] == actor_name
            or (room_id == ROOM_MAIL and found["to"] == actor_name)
        )
        if not can_delete:
            raise _Forbidden("You can only delete your own messages.")
        msgs.remove(found)
        self._save_msgs(room_id, msgs)
        if room_id == ROOM_MAIL:
            self._record_activity("mail", "Private Mail deleted")
        else:
            self._record_activity(
                "message",
                "Message #%d deleted from %s" % (int(msg_id), room["name"]),
            )
        return found

    def _unvalidated_ids(self):
        ids = []
        for item in self.state["users"]:
            if item["level"] == LEVEL_UNVALIDATED:
                ids.append(item["id"])
        return ids

    # -- shared web authentication -----------------------------------------

    def _header(self, headers, name):
        return str(http._header(headers, name) or "")

    def _token_from(self, headers):
        return http.cookie(headers or {}, auth.cookie_name) or self._header(
            headers, SESSION_HEADER
        )

    def password_set(self):
        return auth.required()

    def _authorized(self, headers):
        if not self.password_set():
            return True
        token = self._token_from(headers)
        return bool(token and auth.verify_session(token))

    def session_status(self, headers=None):
        required = self.password_set()
        status = auth.status()
        status.update(
            {
                "ok": True,
                "authenticated": (not required) or self._authorized(headers),
            }
        )
        return status

    def session_login(self, data):
        if not self.password_set():
            return {"ok": True, "token": None, "expires_in_s": 0}
        now = int(clock.now_seconds())
        if now < self._auth_blocked_until:
            seconds = max(1, self._auth_blocked_until - now)
            raise _AuthError("Too many attempts. Try again in %d seconds." % seconds)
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
            "token": auth.issue_session(now),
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

    # -- snapshots and console views --------------------------------------

    def _network_snapshot(self):
        try:
            status = net.wifi_status()
        except Exception:
            return {
                "mode": "unavailable",
                "sta": {},
                "ap": {},
                "configured_mode": "sta_ap",
                "fallback": False,
            }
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

    def _room_summary(self, room):
        rid = int(room["id"])
        return {
            "id": rid,
            "name": room["name"],
            "description": room.get("description", ""),
            "read_only": bool(room.get("read_only")),
            "min_level": int(room.get("min_level", LEVEL_USER)),
            "level_name": _level_name(room.get("min_level", LEVEL_USER)),
            "read_order": room.get("read_order", "oldest"),
            "builtin": rid <= ROOM_SYSTEM,
            "is_mail": rid == ROOM_MAIL,
            "message_count": len(self._load_msgs(rid)),
            "message_limit": (
                MAX_MAIL_MESSAGES if rid == ROOM_MAIL else MAX_ROOM_MESSAGES
            ),
        }

    def _session_summaries(self):
        now_ms = self._now_ms()
        out = []
        for session in self.sessions.values():
            if session.ended:
                continue
            user = None
            if session.user_id is not None:
                user = self._user_by_id(session.user_id)
            room = self._room(session.room_id)
            if room is None:
                room = self._builtin_room_dict(ROOM_LOBBY)
            queued = 0
            if session.parts:
                queued = max(0, len(session.parts) - session.part_i)
            entry = {
                "user": user["name"] if user is not None else None,
                "display": user.get("display", "") if user is not None else "",
                "level": (
                    self._effective_level(user)
                    if user is not None
                    else LEVEL_UNVALIDATED
                ),
                "level_name": (
                    _level_name(self._effective_level(user))
                    if user is not None
                    else "anonymous"
                ),
                "anonymous": user is None,
                "status": user["status"] if user is not None else "guest",
                "room_id": room["id"],
                "room": room["name"],
                "state": _session_state_label(session),
                "idle_ms": max(0, now_ms - int(session.last_seen_ms)),
                "queued": queued,
            }
            out.append(entry)
        out.sort(key=lambda item: (1 if item["anonymous"] else 0, item["user"] or "", item["room"]))
        return out

    def _safe_user(self, user, online_by_user, now):
        status = user["status"]
        until = int(user.get("until", 0) or 0)
        remaining_days = 0
        if status == "timeout" and until:
            remaining_days = max(1, (until - now + 86399) // 86400)
        return {
            "id": int(user["id"]),
            "name": user["name"],
            "display": user.get("display", ""),
            "level": int(user["level"]),
            "level_name": _level_name(user["level"]),
            "status": status,
            "until": until if status == "timeout" else 0,
            "remaining_days": remaining_days,
            "joined": int(user.get("joined", 0) or 0),
            "last_login": int(user.get("last_login", 0) or 0),
            "must_change": bool(user.get("must_change")),
            "blocks": sorted(self._blocked_map(user).keys()),
            "online": int(online_by_user.get(int(user["id"]), 0)),
        }

    def _stats_snapshot(self):
        users = self.state["users"]
        rooms = self.state["rooms"]
        active = 0
        pending = 0
        banned = 0
        suspended = 0
        for user in users:
            if user["status"] == "active":
                active += 1
                if user["level"] == LEVEL_UNVALIDATED:
                    pending += 1
            elif user["status"] == "banned":
                banned += 1
            elif user["status"] == "timeout":
                suspended += 1
        public_messages = 0
        mail_messages = 0
        for room in rooms:
            count = len(self._load_msgs(room["id"]))
            if room["id"] == ROOM_MAIL:
                mail_messages = count
            else:
                public_messages += count
        sessions = self._session_summaries()
        online_accounts = 0
        anonymous_sessions = 0
        for item in sessions:
            if item["anonymous"]:
                anonymous_sessions += 1
            else:
                online_accounts += 1
        return {
            "users": len(users),
            "active": active,
            "pending": pending,
            "banned": banned,
            "suspended": suspended,
            "rooms": len(rooms),
            "public_messages": public_messages,
            "mail_messages": mail_messages,
            "sessions": len(sessions),
            "online_accounts": online_accounts,
            "anonymous_sessions": anonymous_sessions,
        }

    def snapshot(self):
        self._expire_timeouts()
        now = self._now()
        sessions = self._session_summaries()
        for user in self.state["users"]:
            self._blocked_map(user)
        online_counts = {}
        for session in self.sessions.values():
            if session.ended or session.user_id is None:
                continue
            uid = int(session.user_id)
            online_counts[uid] = online_counts.get(uid, 0) + 1
        users = [self._safe_user(user, online_counts, now) for user in self.state["users"]]
        users.sort(key=lambda item: item["name"])
        rooms = [self._room_summary(room) for room in self._rooms_sorted()]
        try:
            contacts = len(self.node.contacts())
        except Exception:
            contacts = 0
        pubkey = bytes(self.node.pubkey).hex().upper()
        return {
            "ok": True,
            "app": {
                "id": APP_ID,
                "name": APP_NAME,
                "version": self.version,
                "port": self.port,
            },
            "node": {
                "name": self.node.name(),
                "pubkey": pubkey,
                "contacts": contacts,
                "headless": True,
                "advertises": False,
                "auto_add_chat": True,
                "max_contacts": MAX_CONTACTS,
            },
            "policy": {
                "require_verify": bool(
                    self.state["policy"].get("require_verify", True)
                ),
                "guest_room": self.state["policy"].get("guest_room", ""),
            },
            "open_access": not self.password_set(),
            "password_set": self.password_set(),
            "manager_managed_auth": True,
            "stats": self._stats_snapshot(),
            "rooms": rooms,
            "users": users,
            "sessions": sessions,
            "activity": [dict(item) for item in self.activity],
            "event_seq": self._event_seq,
            "limits": {
                "max_users": MAX_USERS,
                "max_rooms": MAX_ROOMS,
                "max_room_messages": MAX_ROOM_MESSAGES,
                "max_mail_messages": MAX_MAIL_MESSAGES,
                "max_body_bytes": MAX_BODY_BYTES,
                "max_blocks": MAX_BLOCKS,
                "max_sessions": MAX_SESSIONS,
                "max_display_name": MAX_DISPLAY_NAME,
                "max_room_name": MAX_ROOM_NAME,
                "max_room_desc": MAX_ROOM_DESC,
                "min_password": MIN_PASSWORD,
                "max_password": MAX_PASSWORD,
                "levels": [
                    {"value": LEVEL_UNVALIDATED, "name": "unvalidated"},
                    {"value": LEVEL_USER, "name": "user"},
                    {"value": LEVEL_AIDE, "name": "aide"},
                    {"value": LEVEL_SYSOP, "name": "sysop"},
                ],
                "credential_ttl_days": CRED_TTL_S // 86400,
                "session_idle_hours": SESSION_IDLE_MS // (3600 * 1000),
                "max_activity": MAX_ACTIVITY,
            },
            "network": self._network_snapshot(),
        }

    def room_messages(self, room_id):
        room = self._room(room_id)
        if room is None:
            raise KeyError("Room not found.")
        if room_id == ROOM_MAIL:
            raise _Forbidden("Mail contents are hidden from the web console.")
        messages = []
        for item in self._load_msgs(room_id):
            messages.append(
                {
                    "id": int(item["id"]),
                    "sender": item["sender"],
                    "to": item.get("to", ""),
                    "body": item.get("body", ""),
                    "time": int(item.get("time", 0) or 0),
                }
            )
        return {
            "ok": True,
            "room": self._room_summary(room),
            "messages": messages,
        }

    def activity_list(self):
        return {
            "ok": True,
            "activity": [dict(item) for item in self.activity],
            "event_seq": self._event_seq,
            "stats": self._stats_snapshot(),
        }

    def clear_activity(self):
        del self.activity[:]
        self._emit_event("activity_cleared", {})
        return {"ok": True, "state": self.snapshot()}

    def send_manual_advert(self):
        result = self.node.send_advert(flood=True)
        success = bool(getattr(result, "success", True))
        if success:
            self._record_activity("advert", "Manual chat advert sent")
        return {"ok": True, "success": success, "state": self.snapshot()}

    # -- HTTP dispatch -----------------------------------------------------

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
            if method == "GET" and path_only == "/api/activity":
                return http.json_response(200, self.activity_list())
            if method == "DELETE" and path_only == "/api/activity":
                return http.json_response(200, self.clear_activity())
            if method == "GET" and path_only == "/api/events":
                since = int(query.get("since", 0) or 0)
                payload = "".join(
                    http.sse_event(event) for event in self.events_after(since, 128)
                )
                return 200, "text/event-stream", payload.encode()
            if path_only.startswith("/api/rooms/") and method == "GET" and path_only.endswith("/messages"):
                rest = path_only[len("/api/rooms/") : -len("/messages")]
                rid = _parse_int(rest)
                if rid is None or "/" in rest:
                    raise KeyError("Room not found.")
                return http.json_response(200, self.room_messages(rid))
            if path_only.startswith("/api/"):
                data = (
                    http.parse_json_body(body)
                    if method in ("POST", "PUT", "PATCH")
                    else {}
                )
                return self._dispatch_api(method, path_only, data)
            return http.json_response(404, {"error": "not found: " + path_only})
        except KeyError as exc:
            return http.json_response(404, {"error": str(exc).strip("'") or "not found"})
        except _AuthError as exc:
            return http.json_response(401, {"error": str(exc), "auth": "required"})
        except _Forbidden as exc:
            return http.json_response(403, {"error": str(exc)})
        except ValueError as exc:
            return http.json_response(400, {"error": str(exc)})
        except Exception as exc:
            try:
                print("mcmpy BBS http error: %s" % exc)
            except Exception:
                pass
            return http.json_response(500, {"error": "internal error"})

    def dispatch(self, method, path, body=b"", headers=None):
        result = self._dispatch(method, path, body, headers)
        token = self._token_from(headers or {})
        fresh = auth.refresh_session(token) if token and self.password_set() else None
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

    def _find_user_or_404(self, uid):
        user = self._user_by_id(uid)
        if user is None:
            raise KeyError("User not found.")
        return user

    def _find_room_or_404(self, rid):
        room = self._room(rid)
        if room is None:
            raise KeyError("Room not found.")
        return room

    def _dispatch_api(self, method, path, data):
        if path == "/api/rooms":
            if method != "POST":
                return http.json_response(405, {"error": "method not allowed"})
            room = self._op_create_room(
                LEVEL_SYSOP,
                http.want_str(data, "name", required=True, max_len=MAX_ROOM_NAME),
                description=http.want_str(
                    data, "description", default="", max_len=MAX_ROOM_DESC
                ),
                read_only=http.want_bool(data, "read_only", default=False),
                min_level=http.want_int(
                    data, "min_level", default=LEVEL_USER, min=0, max=LEVEL_SYSOP
                ),
                read_order=http.want_str(data, "read_order", default="oldest"),
            )
            return http.json_response(
                200,
                {
                    "ok": True,
                    "room": self._room_summary(room),
                    "state": self.snapshot(),
                },
            )
        if path.startswith("/api/rooms/"):
            rest = path[len("/api/rooms/") :]
            parts = rest.split("/")
            rid = _parse_int(parts[0]) if parts else None
            if rid is None:
                raise KeyError("Room not found.")
            room = self._find_room_or_404(rid)
            if len(parts) == 1:
                if method == "PUT":
                    self._op_update_room(LEVEL_SYSOP, room, data)
                    return http.json_response(
                        200,
                        {
                            "ok": True,
                            "room": self._room_summary(room),
                            "state": self.snapshot(),
                        },
                    )
                if method == "DELETE":
                    name = self._op_delete_room(LEVEL_SYSOP, room)
                    return http.json_response(
                        200, {"ok": True, "deleted": name, "state": self.snapshot()}
                    )
                return http.json_response(405, {"error": "method not allowed"})
            if len(parts) == 2 and parts[1] == "messages":
                if method != "GET":
                    return http.json_response(405, {"error": "method not allowed"})
                return http.json_response(200, self.room_messages(rid))
            if len(parts) == 3 and parts[1] == "messages":
                mid = _parse_int(parts[2])
                if mid is None:
                    raise KeyError("Message not found.")
                if method != "DELETE":
                    return http.json_response(405, {"error": "method not allowed"})
                self.remove_message(rid, mid, allow_any=True)
                return http.json_response(
                    200, {"ok": True, "state": self.snapshot()}
                )
            return http.json_response(404, {"error": "not found: " + path})
        if path.startswith("/api/users/"):
            rest = path[len("/api/users/") :]
            parts = rest.split("/")
            uid = _parse_int(parts[0]) if parts else None
            if uid is None:
                raise KeyError("User not found.")
            user = self._find_user_or_404(uid)
            if len(parts) == 1:
                if method == "PUT":
                    self._op_update_user(None, LEVEL_SYSOP, user, data)
                    return http.json_response(
                        200, {"ok": True, "state": self.snapshot()}
                    )
                if method == "DELETE":
                    self._op_delete_user(None, LEVEL_SYSOP, user)
                    return http.json_response(
                        200, {"ok": True, "state": self.snapshot()}
                    )
                return http.json_response(405, {"error": "method not allowed"})
            if len(parts) == 2 and method == "POST":
                action = parts[1]
                if action == "validate":
                    message = self._op_validate_user(LEVEL_SYSOP, user)
                elif action == "ban":
                    message = self._op_ban_user(None, LEVEL_SYSOP, user)
                elif action == "unban":
                    message = self._op_unban_user(LEVEL_SYSOP, user)
                elif action == "timeout":
                    days = http.want_int(data, "days", required=True, min=1, max=5)
                    message = self._op_timeout_user(
                        None, LEVEL_SYSOP, user, days
                    )
                elif action == "password-reset":
                    temp = self._op_reset_password(LEVEL_SYSOP, user)
                    return http.json_response(
                        200,
                        {
                            "ok": True,
                            "temp_password": temp,
                            "state": self.snapshot(),
                        },
                    )
                else:
                    return http.json_response(404, {"error": "not found: " + path})
                return http.json_response(
                    200, {"ok": True, "message": message, "state": self.snapshot()}
                )
            return http.json_response(404, {"error": "not found: " + path})
        if path == "/api/policy" and method == "POST":
            if "require_verify" not in data and "guest_room" not in data:
                raise ValueError("No policy changes supplied.")
            require_verify = (
                http.want_bool(data, "require_verify")
                if "require_verify" in data
                else None
            )
            guest_room = (
                http.want_str(data, "guest_room", max_len=64)
                if "guest_room" in data
                else None
            )
            self._op_update_policy(
                LEVEL_SYSOP, require_verify=require_verify, guest_room=guest_room
            )
            return http.json_response(200, {"ok": True, "state": self.snapshot()})
        if path == "/api/advert" and method == "POST":
            return http.json_response(200, self.send_manual_advert())
        if path == "/api/security":
            return http.json_response(
                400, {"error": "the shared web password is managed in manager mode"}
            )
        if path == "/api/manager" and method == "POST":
            self.pending_reboot = True
            self.pending_manager = True
            return http.json_response(200, {"ok": True, "reboot": True, "manager": True})
        return http.json_response(404, {"error": "not found: " + path})

    # -- reboot ------------------------------------------------------------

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




def make_bbs(
    data_dir=None,
    app=None,
    port=BBS_PORT,
    asset_dir=None,
    reset_fn=None,
    version=APP_VERSION,
):
    node = app.Companion("bbs") if app is not None else mesh.Companion("bbs")
    if data_dir is None:
        if app is not None:
            data_dir = app.config_dir()
        else:
            data_dir = "/config/apps/bbs/"
    manager = _Bbs(
        node,
        app,
        data_dir,
        port=port,
        asset_dir=asset_dir,
        reset_fn=reset_fn,
        version=version,
    )
    node._bbs = manager
    return node


# -- HTTP server ---------------------------------------------------------------


async def handle_client(manager, reader, writer):
    async def _stream(method, path, headers, w):
        path_only, query = http.split_path(path)
        if method == "GET" and path_only == "/api/events":
            if not manager._authorized(headers):
                await http.write_response(
                    writer, 401, "application/json", UNAUTHORIZED_BODY
                )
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
        print("mcmpy BBS: asyncio unavailable on this port")
        return None
    try:
        await net.ensure_started(timeout_ms=20000)
    except Exception as exc:
        print("mcmpy BBS: WiFi start failed (%s)" % (exc,))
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
            "mcmpy BBS ready: http://%s:%d/ (WiFi %s)"
            % (shown_ip, manager.port, status.get("mode", "off"))
        )
    except Exception:
        print("mcmpy BBS ready on port %d" % manager.port)
    return server


def setup(app):
    node = make_bbs(
        app=app,
        asset_dir=app.app_dir,
        version=getattr(app, "version", APP_VERSION),
    )
    manager = node._bbs

    @app.boot
    async def start_bbs():
        await start_web(manager)

    return manager
