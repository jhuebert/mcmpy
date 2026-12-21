# Full-featured repeater: jhuebert/MeshCore fork features on mcmpy.
#
# This is an application-level port of the fork simple_repeater feature set
# (repeater-filter branch) built only on the public mcmpy SDK:
#   * packet filter rules with the fork filter CLI (add/insert/replace/list/
#     get/enable/disable/move/del/clear/stats, chan store, advert ratelimit)
#   * SpamGuard-lite scorer and dead-pair backoff (own switches, like the fork)
#   * battery gate with hysteresis/debounce and fleet battery alerts
#   * chat bot on one keyed channel (test/ping/help triggers)
#   * fleet manager: keyed-channel CLI scripts with !id/!tags/!ack/!at/!delay,
#     deferred execution, seen-ring dedup and repeat-confirmed ack replies
#   * mesh clock sync: median-of-adverts consensus plus trusted signers
#   * ham mode: callsign gate, ham channel tags, station-ID advert timer and
#     public/encrypted traffic classification (see note below)
#
# CLI verbs match the fork exactly, over remote admin CLI, local serial
# (run_command) and fleet scripts. State persists as JSON in features.json
# next to the node config (mcmpy storage, atomic writes); counters, learned
# tables and queues are RAM-only, as in the fork. Config files therefore do
# not interchange with fork firmware, which uses its binary /fork_cfg store.
#
# Deliberately not here yet: Radio2 second preset and RXPS duty-cycle levels
# (deferred in mcmpy core), base-firmware OTA (mcmpy apps/firmware update via
# tools/deploy.sh instead), and ham per-packet TX power switching, which needs
# kernel per-packet power support for queued forwards. Ham classification,
# CLI, stats and the ID timer already run; TX uses normal set tx power until
# that core support lands.
#
# Copy to /main.py (or deploy with tools/deploy.sh <board> --main
# examples/repeater_fork.py) on a Repeater node to use it.
import hashlib
import math
import random
import re
import time

try:
    import json
except ImportError:
    import ujson as json

import mcmpy as mesh
from mcmpy import storage as _storage
from mcmpy._config import config_file_path
from mcmpy._model import format_path
from mcmpy.messaging import _channel_secret32

PAYLOAD_REQ = mesh.PAYLOAD_REQ
PAYLOAD_RESPONSE = mesh.PAYLOAD_RESPONSE
PAYLOAD_TXT_MSG = mesh.PAYLOAD_TXT_MSG
PAYLOAD_ACK = mesh.PAYLOAD_ACK
PAYLOAD_ADVERT = mesh.PAYLOAD_ADVERT
PAYLOAD_GRP_TXT = mesh.PAYLOAD_GRP_TXT
PAYLOAD_GRP_DATA = mesh.PAYLOAD_GRP_DATA
PAYLOAD_ANON_REQ = mesh.PAYLOAD_ANON_REQ
PAYLOAD_PATH = mesh.PAYLOAD_PATH
PAYLOAD_TRACE = mesh.PAYLOAD_TRACE
PAYLOAD_MULTIPART = mesh.PAYLOAD_MULTIPART
PAYLOAD_CONTROL = mesh.PAYLOAD_CONTROL
PAYLOAD_RAW_CUSTOM = mesh.PAYLOAD_RAW_CUSTOM
ROUTE_FLOOD = mesh.ROUTE_FLOOD
ROUTE_TRANSPORT_FLOOD = mesh.ROUTE_TRANSPORT_FLOOD



# === packet filter, spam scorer and dead-pair ===

ERR_USAGE = "Err - usage"
ERR_VALUE = "Err - value"
ERR_RANGE = "Err - range"
ERR_NAME = "Err - name"
ERR_PSK = "Err - psk"
ERR_FULL = "Err - full"
ERR_NOT_FOUND = "Err - not found"
ERR_EXISTS = "Err - exists"

MAX_RULES = 32
MAX_CHANNELS = 32
CHAN_NAME_LEN = 16  # storage length incl NUL, names are shorter than this
SENDER_PATTERN_LEN = 31
TEXT_PATTERN_LEN = 63
SRC_MAX = 4
ADVERT_HOURS_MAX = 720
ADVERT_CACHE_MAX = 4096
CLI_REPLY_MAX = 160
LIST_MARKER = 5

PUBLIC_PSK = bytes.fromhex("8b3387e9c5cdea6ac9e5edbaa115cd72")

_TYPE_NAMES = (
    ("advert", PAYLOAD_ADVERT),
    ("txt", PAYLOAD_GRP_TXT),
    ("data", PAYLOAD_GRP_DATA),
    ("req", PAYLOAD_REQ),
    ("response", PAYLOAD_RESPONSE),
    ("msg", PAYLOAD_TXT_MSG),
    ("ack", PAYLOAD_ACK),
    ("anonreq", PAYLOAD_ANON_REQ),
    ("path", PAYLOAD_PATH),
    ("trace", PAYLOAD_TRACE),
    ("multipart", PAYLOAD_MULTIPART),
    ("control", PAYLOAD_CONTROL),
    ("raw", PAYLOAD_RAW_CUSTOM),
)
_TYPE_BY_NAME = dict(_TYPE_NAMES)
_SRC_TYPES = (PAYLOAD_REQ, PAYLOAD_RESPONSE, PAYLOAD_TXT_MSG, PAYLOAD_PATH)
_GROUP_TYPES = (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA)


def split_cli_tokens(text):
    """Split a CLI line on spaces, honoring double quotes (stripped).

    Backslashes pass through untouched, as in the fork CLI. Returns None on
    unbalanced quotes.
    """
    tokens = []
    cur = []
    in_quote = False
    started = False
    for ch in text:
        if ch == '"':
            in_quote = not in_quote
            started = True
        elif ch == " " and not in_quote:
            if started:
                tokens.append("".join(cur))
                cur = []
                started = False
        else:
            cur.append(ch)
            started = True
    if in_quote:
        return None
    if started:
        tokens.append("".join(cur))
    return tokens


try:
    _RE_FLAGS = re.DOTALL
except AttributeError:
    _RE_FLAGS = 0


def _re_compile(pattern):
    if _RE_FLAGS:
        return re.compile(pattern, _RE_FLAGS)
    return re.compile(pattern)


def _parse_class(data, i):
    """Parse a [...] class starting at data[i] == '['. Returns (atom, next_i)."""
    n = len(data)
    j = i + 1
    neg = False
    if j < n and data[j] == 94:  # ^
        neg = True
        j += 1
    members = bytearray()
    ranges = []
    first = True
    while j < n:
        c = data[j]
        if c == 93 and not first:  # ]
            return (5, neg, bytes(members), tuple(ranges)), j + 1
        first = False
        if c == 92 and j + 1 < n:  # escape inside class
            e = data[j + 1]
            if e == 100:  # \d
                members.extend(range(48, 58))
                j += 2
                continue
            if e == 119:  # \w
                members.extend(range(48, 58))
                members.extend(range(65, 91))
                members.extend(range(97, 123))
                members.append(95)
                j += 2
                continue
            if e == 115:  # \s
                members.extend((9, 10, 11, 12, 13, 32))
                j += 2
                continue
            lo = e
            j += 2
        else:
            lo = c
            j += 1
        # range?
        if j < n - 1 and data[j] == 45 and data[j + 1] != 93:  # '-' not before ']'
            hi = data[j + 1]
            if hi == 92 and j + 2 < n:
                hi = data[j + 2]
                j += 3
            else:
                j += 2
            if lo > hi:
                members.append(lo)
            else:
                ranges.append((lo, hi))
        else:
            members.append(lo)
    raise ValueError("unterminated class")


def _class_atom(atom):
    # Flatten ranges into the membership bytes for the re rendering.
    members = bytearray(atom[2])
    for lo, hi in atom[3]:
        members.extend(range(lo, hi + 1))
    return (5, atom[1], bytes(members))


def _split_alternatives(data):
    """Split pattern bytes on unescaped '|' outside character classes."""
    parts = []
    cur = bytearray()
    in_class = False
    i = 0
    while i < len(data):
        c = data[i]
        if c == 92 and i + 1 < len(data):
            cur.append(c)
            cur.append(data[i + 1])
            i += 2
            continue
        if in_class:
            cur.append(c)
            if c == 93:
                in_class = False
            i += 1
            continue
        if c == 91:  # [
            in_class = True
            cur.append(c)
            i += 1
            continue
        if c == 124:  # |
            parts.append(bytes(cur))
            cur = bytearray()
            i += 1
            continue
        cur.append(c)
        i += 1
    parts.append(bytes(cur))
    return parts


def _alt_to_re(anchor_start, anchor_end, tokens):
    """Render one TinyRegex alternative as a bytes ``re`` pattern.

    TinyRegex has no groups or counted repeats and only ``\\d``/``\\w``/``\\s``
    escapes, so literal metacharacters are escaped here and matching is
    delegated to the built-in ``re`` engine (CPython and MicroPython).
    """
    out = bytearray()
    if anchor_start:
        out += b"^"
    for atom, quant in tokens:
        kind = atom[0]
        if kind == 0:  # literal byte
            b = atom[1]
            if b in b".^$*+?()[]{}|\\":
                out += b"\\"
            out.append(b)
        elif kind == 1:  # any byte
            out += b"."
        elif kind == 2:
            out += b"\\d"
        elif kind == 3:
            out += b"\\w"
        elif kind == 4:
            out += b"\\s"
        else:  # character class (5, negated, members)
            out += b"["
            if atom[1]:
                out += b"^"
            for m in atom[2]:
                if m in b"\\]^-":
                    out += b"\\"
                out.append(m)
            out += b"]"
        if quant:
            out += quant.encode()
    if anchor_end:
        out += b"$"
    return bytes(out)


class TinyPattern:
    """Fork TinyRegex pattern validated by the TinyRegex parser, matched via re."""

    __slots__ = ("compiled", "aborted")

    def __init__(self, pattern):
        if isinstance(pattern, str):
            data = pattern.encode("utf-8")
        else:
            data = bytes(pattern)
        parts = _split_alternatives(data)
        if len(parts) > 8:
            raise ValueError("too many alternatives")
        self.compiled = []
        self.aborted = False
        for part in parts:
            if len(part) == 0:
                raise ValueError("empty alternative")
            anchor_start, anchor_end, tokens, never = self._compile(part)
            if never:
                continue
            try:
                self.compiled.append(
                    _re_compile(_alt_to_re(anchor_start, anchor_end, tokens))
                )
            except Exception:
                continue

    @staticmethod
    def _compile(data):
        # Returns (anchor_start, anchor_end, tokens, never).
        anchor_start = False
        anchor_end = False
        never = False
        tokens = []
        i = 0
        n = len(data)
        if i < n and data[i] == 94:  # leading ^
            anchor_start = True
            i += 1
        while i < n:
            c = data[i]
            if c == 36 and i == n - 1:  # trailing $
                anchor_end = True
                i += 1
                break
            if c == 94 or c == 36:  # anchor away from an edge
                never = True
                i += 1
                continue
            if c in (42, 43, 63):  # * + ? with nothing sensible to repeat
                never = True
                i += 1
                continue
            if c == 91:  # [
                try:
                    atom, i = _parse_class(data, i)
                except ValueError:
                    return (anchor_start, anchor_end, tokens, True)
                atom = _class_atom(atom)
            elif c == 92:  # escape
                if i + 1 >= n:
                    atom = (0, 92)
                    i += 1
                else:
                    e = data[i + 1]
                    if e == 100:
                        atom = (2,)
                    elif e == 119:
                        atom = (3,)
                    elif e == 115:
                        atom = (4,)
                    else:
                        atom = (0, e)
                    i += 2
            elif c == 46:  # .
                atom = (1,)
                i += 1
            else:
                atom = (0, c)
                i += 1
            quant = ""
            if i < n and data[i] in (42, 43, 63):
                quant = chr(data[i])
                i += 1
                if i < n and data[i] in (42, 43, 63):
                    # a second quantifier has nothing to repeat (a**)
                    never = True
                    i += 1
            tokens.append((atom, quant))
        return (anchor_start, anchor_end, tokens, never)

    def match(self, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.aborted = False
        for pat in self.compiled:
            try:
                if pat.search(data) is not None:
                    return True
            except Exception:
                continue
        return False


# -- SpamGuard-lite scorer (fork SpamScorer.cpp) -----------------------------

_SPAM_WEIGHTS_Q8 = (205, 1536, 2304, 1280, 1024, 77, 768, 2304, 128, 461, 614)
_SPAM_WARMUP_S = 21600
_SPAM_WARM_NAMES = 128


def _fnv1a32(data):
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def _decay_count(count, last_s, now_s, window_s):
    if count <= 0:
        return 0
    age = now_s - last_s
    if age >= window_s:
        return 0
    if age <= 0:
        return count
    return (count * (window_s - age) + window_s - 1) // window_s


def _spam_fingerprint(text):
    """Returns (fingerprint, is_sentence) per fork lineFingerprint."""
    body = text or ""
    if body.startswith("@["):
        idx = body.find("]")
        if idx > 2:
            body = body[idx + 1:]
    tokens = []
    cur = []
    for ch in body:
        o = ord(ch)
        if 48 <= o <= 57 or 65 <= o <= 90 or 97 <= o <= 122:
            cur.append(chr(o | 32) if 65 <= o <= 90 else ch)
        else:
            if cur:
                tokens.append("".join(cur))
                cur = []
    if cur:
        tokens.append("".join(cur))
    counted = [t for t in tokens if len(t) >= 3 and any("a" <= c <= "z" for c in t)]
    if len(counted) >= 4:
        total = 0
        for t in counted:
            total = (total + _fnv1a32(t.encode())) & 0xFFFFFFFF
        fp = 0x80000000 | (total & 0x7FFFFFFF)
        if (fp & 0x7FFFFFFF) == 0:
            fp |= 1
        return fp, True
    data = bytearray()
    for ch in body:
        o = ord(ch)
        if 48 <= o <= 57:
            data.append(o)
        elif 65 <= o <= 90:
            data.append(o + 32)
        elif 97 <= o <= 122:
            data.append(o)
    fp = _fnv1a32(bytes(data)) & 0x7FFFFFFF
    return (fp or 1), False


def _is_upper_ascii(c):
    return "A" <= c <= "Z"


def _is_lower_ascii(c):
    return "a" <= c <= "z"


def _is_digit_char(c):
    return "0" <= c <= "9"


def _is_letter_char(c):
    return _is_upper_ascii(c) or _is_lower_ascii(c)


def _callsign_shape(s):
    n = len(s)
    if n > 7 or n == 0:
        return False
    letters = [c for c in s if _is_letter_char(c)]
    if letters and not (all(_is_upper_ascii(c) for c in letters) or all(_is_lower_ascii(c) for c in letters)):
        return False
    # prefix: [letter][letter|digit] or [digit][letter], 1..2 chars
    prefixes = []
    if n >= 1 and _is_letter_char(s[0]):
        prefixes.append(1)
        if n >= 2:
            prefixes.append(2)
    if n >= 2 and _is_digit_char(s[0]) and _is_letter_char(s[1]):
        prefixes.append(2)
    for plen in prefixes:
        # 1..2 digits
        for ndig in (1, 2):
            i = plen + ndig
            if i >= n or not all(_is_digit_char(c) for c in s[plen:i]):
                continue
            for nlet in (1, 2, 3, 4):
                j = i + nlet
                if j > n:
                    break
                if not all(_is_letter_char(c) for c in s[i:j]):
                    break
                if j == n:
                    return True
                if j == n - 1 and _is_digit_char(s[j]):
                    return True
    return False


def _word_number_shape(s):
    n = len(s)
    for start in (0, 1):
        if start == 1 and not (n > 1 and _is_upper_ascii(s[0])):
            continue
        i = start
        while i < n and _is_lower_ascii(s[i]):
            i += 1
        if i - start < 2:
            continue
        ndig = 0
        while i < n and _is_digit_char(s[i]):
            i += 1
            ndig += 1
        if 1 <= ndig <= 4 and i == n:
            return True
    return False


def _leet_word(s):
    if not s:
        return False
    table = {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t"}
    mapped = []
    has_digit = False
    for idx, c in enumerate(s):
        if c in table:
            mapped.append(table[c])
            has_digit = True
        elif _is_lower_ascii(c):
            mapped.append(c)
        elif idx == 0 and _is_upper_ascii(c):
            mapped.append(chr(ord(c) + 32))
        else:
            return False
    if not has_digit:
        return False
    vowels = sum(1 for c in mapped if c in "aeiouy")
    if vowels * 4 < len(mapped):
        return False
    run = 0
    for c in mapped:
        if c in "aeiouy":
            run = 0
        else:
            run += 1
            if run > 3:
                return False
    return True


def spam_random_name_score(name):
    data = bytes(b for b in (name or "").encode("utf-8", "ignore") if b < 128)
    s = data.decode("ascii", "ignore").strip(" \t\r\n\v\f")
    if not s:
        return 0
    n = len(s)
    score = 0
    if (
        n == 8
        and all(c.isalnum() for c in s)
        and any(c.isdigit() for c in s)
        and any(c.isalpha() for c in s)
    ):
        score += 2
    if _word_number_shape(s):
        return 1
    if _callsign_shape(s):
        return 1
    if not (6 <= n <= 16 and all(c.isalnum() for c in s)):
        return score
    cap = 6
    has_digit = any(c.isdigit() for c in s)
    has_letter = any(c.isalpha() for c in s)
    has_lower = any(c.islower() for c in s)
    has_upper = any(c.isupper() for c in s)
    if n == 8 and all(c in "0123456789abcdefABCDEF" for c in s) and has_digit and has_letter:
        if all(c.islower() or c.isdigit() for c in s) or all(c.isupper() or c.isdigit() for c in s):
            cap = 2
    if not has_digit and has_letter and not has_lower and has_upper:
        cap = 2
    if _leet_word(s):
        return 1
    if has_letter and has_digit:
        score += 1
    classes = 2 if (has_digit and has_letter) else 1
    # digit/non-digit class transitions
    transitions = 0
    prev_digit = None
    for c in s:
        d = c.isdigit()
        if prev_digit is not None and d != prev_digit:
            transitions += 1
        prev_digit = d
    if transitions >= 3:
        score += 1
    letters = [c for c in s if c.isalpha()]
    if len(letters) >= 4:
        vowels = sum(1 for c in letters if c.lower() in "aeiouy")
        if vowels * 20 < len(letters) * 3:
            score += 1
    run = 0
    best = 0
    for c in s:
        if c.isalpha() and c.lower() not in "aeiouy":
            run += 1
            if run > best:
                best = run
        else:
            run = 0
    if best >= 4:
        score += 1
    if has_upper and not has_lower and len(letters) >= 5:
        score += 1
    else:
        case_transitions = 0
        prev = None
        for c in letters:
            u = c.isupper()
            if prev is not None and u != prev:
                case_transitions += 1
            prev = u
        if case_transitions >= 4:
            score += 1
    return min(score, cap)


class SpamScorer:
    """Dict-based SpamGuard-lite (fork SpamScorer behaviour, bounded tables)."""

    MODE_OFF = 0
    MODE_SHADOW = 1
    MODE_DROP = 2

    def __init__(self):
        self.mode = 0
        self.threshold = 80
        self.scored = 0
        self.flagged = 0
        self.dropped = 0
        self._state = None

    def set_mode(self, mode, now_s=0):
        mode = int(mode)
        if mode == self.MODE_OFF:
            self.mode = self.MODE_OFF
            self._state = None
            return
        if self.mode == self.MODE_OFF:
            self._state = self._new_state(int(now_s))
        self.mode = mode

    def _new_state(self, warm_start_s):
        return {
            "warm_start": int(warm_start_s),
            "warm_done": False,
            "learned": 0,
            "bloom": [bytearray(1024), bytearray(1024)],
            "bloom_cur": 0,
            "bloom_rotate_at": None,
            "senders": {},  # name_hash16 -> entry dict
            "hubs": {},  # hub key -> entry dict
            "lines": {},  # fingerprint -> entry dict
            "convicted": {},  # fingerprint -> expiry_s (insertion ordered)
        }

    def _ensure_state(self, now_s):
        if self._state is None:
            # Boot with a persisted active mode: warm-up runs from uptime 0.
            self._state = self._new_state(0)
        return self._state

    def is_warming(self):
        return self._state is None or not self._state["warm_done"]

    def warm_remaining_s(self, now_s):
        if self._state is None:
            return _SPAM_WARMUP_S
        elapsed = int(now_s) - self._state["warm_start"]
        if elapsed < 0:
            return _SPAM_WARMUP_S
        rem = _SPAM_WARMUP_S - elapsed
        return rem if rem > 0 else 0

    @staticmethod
    def _bloom_bits(h):
        rot = ((h >> 16) | (h << 16)) & 0xFFFF
        step = ((rot * 0x9E3779B1) & 0xFFFFFFFF) | 1
        return tuple((h + k * step) & 8191 for k in range(3))

    def _bloom_rotate(self, st, now_s):
        if st["bloom_rotate_at"] is None:
            st["bloom_rotate_at"] = int(now_s) + 604800
            return
        if now_s >= st["bloom_rotate_at"]:
            periods = (int(now_s) - st["bloom_rotate_at"]) // 604800 + 1
            if periods >= 2:
                st["bloom"][0] = bytearray(1024)
                st["bloom"][1] = bytearray(1024)
                st["bloom_cur"] = 0
            else:
                st["bloom_cur"] ^= 1
                st["bloom"][st["bloom_cur"]] = bytearray(1024)
            st["bloom_rotate_at"] = int(now_s) + 604800

    def _bloom_familiar(self, st, h):
        bits = self._bloom_bits(h)
        for gen in st["bloom"]:
            if all(gen[b >> 3] & (1 << (b & 7)) for b in bits):
                return True
        return False

    def _bloom_insert(self, st, h):
        gen = st["bloom"][st["bloom_cur"]]
        for b in self._bloom_bits(h):
            gen[b >> 3] |= 1 << (b & 7)

    def should_drop(self, score):
        return self.mode == self.MODE_DROP and score >= self.threshold and not self.is_warming()

    def evaluate(self, sender, text, first_hop, chash, now_s):
        self.scored += 1
        if self.mode == self.MODE_OFF:
            return 0
        now_s = int(now_s)
        st = self._ensure_state(now_s)
        self._bloom_rotate(st, now_s)
        sender = sender or ""
        text = text or ""
        h32 = _fnv1a32(sender.encode("utf-8", "ignore")) if sender else 2166136261
        name_hash = (((h32 >> 16) ^ h32) & 0xFFFF) or 1
        is_new = (not sender) or not self._bloom_familiar(st, h32)
        fp, sentence = _spam_fingerprint(text)
        rscore = spam_random_name_score(sender) if (sender and (is_new or sentence)) else 0

        tick = now_s // 4
        entry = st["senders"].get(name_hash)
        fresh_entry = entry is None or (now_s - entry["line_first_s"] > 21600)
        if entry is None or fresh_entry:
            sender10 = 1
            same_line = False
            line_count = 1
            fast_now = 0
            dense_now = 1
            fresh = bool(is_new and st["warm_done"])
        else:
            sender10 = _decay_count(entry["count10"], entry["last_s"], now_s, 600) + 1
            same_line = entry["line_fp"] == fp and (now_s - entry["line_first_s"] <= 21600)
            if same_line:
                line_count = min(12, entry["line_copies"] + 1)
                fast_now = _decay_count(entry["fast"], entry["last_s"], now_s, 3600)
                if tick - entry["last_tick"] <= 5:
                    fast_now = min(8, fast_now + 1)
                if now_s - entry["dense_start_s"] <= 900:
                    dense_now = min(5, entry["dense"] + 1)
                else:
                    dense_now = 1
            else:
                line_count = 1
                fast_now = 0
                dense_now = 1
            fresh = bool(entry["fresh"])

        hub_key = ((int(first_hop) & 0xFF) << 8) | (int(chash) & 0xFF)
        if hub_key == 0:
            hub_key = 0xFFFF
        hub = st["hubs"].get(hub_key)
        if hub is None:
            hub = {"msgs10": 0, "new10": 0, "rand10": 0, "new1h": 0, "last_s": now_s}
            st["hubs"][hub_key] = hub
            if len(st["hubs"]) > 32:
                st["hubs"].pop(next(iter(st["hubs"])))
        hub_msgs10 = _decay_count(hub["msgs10"], hub["last_s"], now_s, 600) + 1
        hub_new10 = _decay_count(hub["new10"], hub["last_s"], now_s, 600) + (1 if is_new else 0)
        hub_rand10 = _decay_count(hub["rand10"], hub["last_s"], now_s, 600) + (1 if (is_new and rscore >= 3) else 0)
        hub_new1h = _decay_count(hub["new1h"], hub["last_s"], now_s, 3600) + (1 if is_new else 0)

        line_distinct = 0
        line_new = 0
        convicted_hit = False
        if sentence:
            line = st["lines"].get(fp)
            if line is None or (now_s - line["first_s"] > 21600 and now_s - line["last_s"] > 0 and (now_s - line["last_s"]) + (line["last_s"] - line["first_s"]) > 21600):
                line = {"first_s": now_s, "last_s": now_s, "senders": [], "new_posts": 0}
                st["lines"][fp] = line
                if len(st["lines"]) > 32:
                    st["lines"].pop(next(iter(st["lines"])))
            # expiry check per fork: last age plus first-to-last span over 6h resets (handled above on read)
            senders = list(line["senders"])
            if name_hash not in senders and len(senders) < 3:
                senders.append(name_hash)
            line_distinct = len(senders)
            line_new = line["new_posts"] + (1 if is_new else 0)
            until = st["convicted"].get(fp)
            convicted_hit = until is not None and now_s < until
        else:
            senders = []
            line = None

        score = 0
        convict = False
        floor = False
        if sentence and (dense_now >= 5 or line_count >= 10):
            floor = True
            convict = True
        elif sentence and convicted_hit and (is_new or line_count >= 2):
            floor = True
        elif sentence and fast_now >= 5 and line_count >= 2:
            floor = True
        elif sentence and line_distinct >= 3 and line_new >= 2:
            floor = True
            convict = True
        elif sender10 >= 32:
            floor = True
        elif is_new and hub_new10 >= 6:
            floor = True
        elif is_new and rscore >= 3 and hub_rand10 >= 2:
            floor = True
        if floor:
            score = 100
        elif sentence:
            f0 = min(sender10, 30) - 1 if sender10 > 1 else 0
            feats = (
                f0,
                line_count - 1 if line_count > 1 else 0,
                fast_now,
                line_distinct - 1 if line_distinct > 1 else 0,
                min(line_new - 1, 4) if line_new > 1 else 0,
                min(hub_msgs10, 30) - 1 if hub_msgs10 > 1 else 0,
                min(hub_new10, 12) - 1 if hub_new10 > 1 else 0,
                min(hub_rand10, 8) - 1 if hub_rand10 > 1 else 0,
                min(hub_new1h, 20) - 1 if hub_new1h > 1 else 0,
                (rscore if rscore >= 3 else 0) * min(f0, 16),
                f0 if fresh else 0,
            )
            total = 0
            for w, f in zip(_SPAM_WEIGHTS_Q8, feats):
                total += w * f
            score = total >> 8
            if score < 0:
                score = 0
            elif score > 100:
                score = 100

        # commit sender entry
        if entry is None or len(st["senders"]) >= 48 and name_hash not in st["senders"]:
            if len(st["senders"]) >= 48:
                st["senders"].pop(next(iter(st["senders"])))
        if entry is None or fresh_entry:
            st["senders"][name_hash] = {
                "count10": sender10,
                "last_s": now_s,
                "last_tick": tick,
                "line_fp": fp,
                "line_first_s": now_s,
                "line_copies": 1,
                "fast": 0,
                "dense_start_s": now_s,
                "dense": 1,
                "fresh": bool(fresh),
            }
        else:
            entry["count10"] = sender10
            entry["last_s"] = now_s
            entry["last_tick"] = tick
            if same_line:
                entry["line_copies"] = line_count
                entry["fast"] = fast_now
                if dense_now == 1 and entry["dense"] != 1 and now_s - entry["dense_start_s"] > 900:
                    entry["dense_start_s"] = now_s
                entry["dense"] = dense_now
            else:
                entry["line_fp"] = fp
                entry["line_first_s"] = now_s
                entry["line_copies"] = 1
                entry["fast"] = 0
                entry["dense_start_s"] = now_s
                entry["dense"] = 1
                entry["fresh"] = bool(fresh)
        # commit hub
        hub["msgs10"] = hub_msgs10
        hub["new10"] = hub_new10
        hub["rand10"] = hub_rand10
        hub["new1h"] = hub_new1h
        hub["last_s"] = now_s
        # commit line
        if sentence and line is not None:
            line["senders"] = senders
            line["new_posts"] = line_new
            line["last_s"] = now_s
        if convict:
            if fp in st["convicted"]:
                del st["convicted"][fp]
            st["convicted"][fp] = now_s + 604800
            if len(st["convicted"]) > 32:
                st["convicted"].pop(next(iter(st["convicted"])))
        if is_new and sender:
            self._bloom_insert(st, h32)
            if st["learned"] < 65535:
                st["learned"] += 1
        # warm-up latch at end of evaluate
        if not st["warm_done"]:
            elapsed = now_s - st["warm_start"]
            time_pct = 100 if elapsed >= _SPAM_WARMUP_S else (elapsed * 100 // _SPAM_WARMUP_S if elapsed > 0 else 0)
            name_pct = st["learned"] * 100 // _SPAM_WARM_NAMES
            if name_pct > 100:
                name_pct = 100
            if max(time_pct, name_pct) >= 100:
                st["warm_done"] = True
        if score >= self.threshold:
            self.flagged += 1
        return score

    def reset_counters(self):
        self.scored = 0
        self.flagged = 0
        self.dropped = 0


# -- Dead-pair backoff (fork DeadPairFilter.cpp) -------------------------------

DEADPAIR_SLOTS = 128
_DEAD_AFTER = 8
_SPAN_MIN = 120
_HOLD_MIN = 60
_TIMEOUT_MIN = 10080
_KEEP_DEAD_MIN = 360


class DeadPairFilter:
    def __init__(self):
        self.enabled = False
        self._slots = []
        self.refused_req = 0
        self.refused_anon = 0
        self.probes = 0
        self.timed_out = 0
        self._clock_started = False
        self._last_advance_ms = 0
        self._next_hour_ms = 0

    @staticmethod
    def _minute(now_ms):
        return int(now_ms) // 60000

    def num_used(self):
        return len(self._slots)

    def num_dead(self):
        return sum(1 for s in self._slots if s["dead"])

    def clear(self):
        self._slots = []
        self.refused_req = 0
        self.refused_anon = 0
        self.probes = 0
        self.timed_out = 0

    def reset_counters(self):
        self.refused_req = 0
        self.refused_anon = 0
        self.probes = 0
        self.timed_out = 0

    def _restart_clock(self, now_ms):
        self._clock_started = True
        self._last_advance_ms = int(now_ms)
        self._next_hour_ms = int(now_ms) + 3600000

    def _hourly(self, minute):
        keep = []
        for s in self._slots:
            if minute - s["t_use"] >= _TIMEOUT_MIN:
                self.timed_out += 1
                continue
            s["rate"] >>= 1
            if s["streak"] > 0 and minute - s["t_streak"] >= _SPAN_MIN:
                s["span"] = True
            keep.append(s)
        self._slots = keep

    def advance(self, now_ms):
        now_ms = int(now_ms)
        if not self._clock_started:
            self._restart_clock(now_ms)
            return
        if now_ms < self._last_advance_ms:
            self._slots = []
            self._restart_clock(now_ms)
            return
        if now_ms - self._last_advance_ms >= 7 * 24 * 3600000:
            self.timed_out += len(self._slots)
            self._slots = []
            self._restart_clock(now_ms)
            return
        while now_ms >= self._next_hour_ms:
            self._hourly(self._next_hour_ms // 60000)
            self._next_hour_ms += 3600000
        self._last_advance_ms = now_ms

    def _allocate(self, now_min):
        if len(self._slots) < DEADPAIR_SLOTS:
            slot = {
                "key": b"\x00\x00\x00\x00",
                "dst": 0,
                "anon": False,
                "dead": False,
                "span": False,
                "streak": 0,
                "rate": 0,
                "t_streak": now_min,
                "t_fwd": now_min,
                "t_use": now_min,
            }
            self._slots.append(slot)
            return slot

        def victim_key(s):
            keep = 1 if (s["dead"] and now_min - s["t_use"] < _KEEP_DEAD_MIN) else 0
            return (keep, s["streak"] + s["rate"], s["t_use"])

        victim = min(self._slots, key=victim_key)
        victim.update(
            {
                "key": b"\x00\x00\x00\x00",
                "dst": 0,
                "anon": False,
                "dead": False,
                "span": False,
                "streak": 0,
                "rate": 0,
                "t_streak": now_min,
                "t_fwd": now_min,
                "t_use": now_min,
            }
        )
        return victim

    def _find(self, anon, key, dst, now_min):
        for s in self._slots:
            if s["anon"] == anon and s["key"] == key and s["dst"] == dst:
                return s
        slot = self._allocate(now_min)
        slot["anon"] = anon
        slot["key"] = key
        slot["dst"] = dst
        return slot

    def check_request(self, pkt, now_ms, self_hash):
        """True to forward, False to refuse (dead pair inside hold window)."""
        if not self.enabled:
            return True
        if pkt.payload_type not in (PAYLOAD_REQ, PAYLOAD_ANON_REQ):
            return True
        if not pkt.is_flood:
            return True
        payload = pkt.payload
        if pkt.payload_type == PAYLOAD_REQ and len(payload) < 2:
            return True
        if pkt.payload_type == PAYLOAD_ANON_REQ and len(payload) < 33:
            return True
        if payload[0] == (int(self_hash) & 0xFF):
            return True
        self.advance(now_ms)
        now_min = self._minute(now_ms)
        dst = payload[0]
        if pkt.payload_type == PAYLOAD_REQ:
            key = bytes((payload[1], 0, 0, 0))
            anon = False
        else:
            key = bytes(payload[1:5])
            anon = True
        slot = self._find(anon, key, dst, now_min)
        slot["t_use"] = now_min
        if slot["rate"] < 255:
            slot["rate"] += 1
        if not slot["span"] and slot["streak"] > 0 and now_min - slot["t_streak"] >= _SPAN_MIN:
            slot["span"] = True
        if slot["streak"] >= _DEAD_AFTER and slot["span"]:
            slot["dead"] = True
            if now_min - slot["t_fwd"] < _HOLD_MIN:
                if anon:
                    self.refused_anon += 1
                else:
                    self.refused_req += 1
                return False
            self.probes += 1
            slot["t_fwd"] = now_min
            if slot["streak"] < 31:
                slot["streak"] += 1
            return True
        slot["t_fwd"] = now_min
        if slot["streak"] == 0:
            slot["t_streak"] = now_min
            slot["span"] = False
        if slot["streak"] < 31:
            slot["streak"] += 1
        return True

    def note_reply(self, pkt, now_ms):
        if not self.enabled:
            return
        if pkt.payload_type not in (PAYLOAD_RESPONSE, PAYLOAD_PATH, PAYLOAD_TXT_MSG):
            return
        payload = pkt.payload
        if len(payload) < 2:
            return
        self.advance(now_ms)
        now_min = self._minute(now_ms)
        requester = payload[0]
        target = payload[1]
        for s in self._slots:
            if s["key"][0] == requester and s["dst"] == target:
                s["dead"] = False
                s["span"] = False
                s["streak"] = 0
                s["t_use"] = now_min


def parse_pattern(text, max_len):
    if text is None or len(text) == 0:
        raise ValueError("empty pattern")
    if len(text) > max_len:
        raise ValueError("pattern too long")
    return TinyPattern(text)


def _round_snr_q4(value):
    return int(math.floor(float(value) * 4.0 + 0.5))


def _parse_interval_number(text, kind):
    text = text.strip()
    if kind == "snr":
        v = _round_snr_q4(float(text))
        if v < -32768 or v > 32767:
            raise ValueError("snr range")
        return v
    if kind == "rssi":
        v = int(math.floor(float(text) + 0.5)) if ("." in text) else int(text, 10)
        if v < -32768 or v > 32767:
            raise ValueError("rssi range")
        return v
    v = int(text, 10)
    if v < 0 or v > 32767:
        raise ValueError("uint range")
    return v


def parse_interval(text, kind):
    """Parse fork interval syntax into [lo, lo_incl, hi, hi_incl]."""
    text = (text or "").strip()
    if not text:
        raise ValueError("empty interval")
    if text[0] in "[(":
        if len(text) < 3 or text[-1] not in "])":
            raise ValueError("bad interval")
        parts = text[1:-1].split(",")
        if len(parts) != 2:
            raise ValueError("bad interval")
        lo = None if parts[0].strip() == "*" else _parse_interval_number(parts[0], kind)
        hi = None if parts[1].strip() == "*" else _parse_interval_number(parts[1], kind)
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("reversed interval")
        return [lo, text[0] == "[", hi, text[-1] == "]"]
    v = _parse_interval_number(text, kind)
    return [v, True, v, True]


def _format_interval_number(v, kind):
    if kind == "snr":
        text = "%.2f" % (v / 4.0)
        text = text.rstrip("0").rstrip(".")
        return text if text not in ("", "-0") else "0"
    return str(v)


def format_interval(iv, kind):
    lo, lo_incl, hi, hi_incl = iv
    if lo is not None and lo == hi and lo_incl and hi_incl:
        return _format_interval_number(lo, kind)
    left = "[" if lo is None or lo_incl else "("
    right = "]" if hi is None or hi_incl else ")"
    los = "*" if lo is None else _format_interval_number(lo, kind)
    his = "*" if hi is None else _format_interval_number(hi, kind)
    return "%s%s,%s%s" % (left, los, his, right)


def _interval_contains(iv, v):
    if iv is None:
        return True
    lo, lo_incl, hi, hi_incl = iv
    if lo is not None:
        if v < lo or (v == lo and not lo_incl):
            return False
    if hi is not None:
        if v > hi or (v == hi and not hi_incl):
            return False
    return True


def _parse_int_range(text, lo, hi):
    if text is None:
        return None
    text = str(text).strip()
    if not text or not text.lstrip("-").isdigit():
        return None
    try:
        v = int(text, 10)
    except Exception:
        return None
    if v < lo or v > hi:
        return None
    return v


def _all_digits(text):
    return bool(text) and all("0" <= c <= "9" for c in text)


def channel_psk(name, psk_hex):
    """Resolve a filter channel store entry to PSK bytes for registration."""
    if psk_hex:
        return bytes.fromhex(psk_hex)
    if name == "Public":
        return PUBLIC_PSK
    if name.startswith("#"):
        return hashlib.sha256(name.encode()).digest()[:16]
    return None


def channel_hash(name, psk_hex):
    psk = channel_psk(name, psk_hex)
    if psk is None:
        return 0
    return hashlib.sha256(psk).digest()[0]


def _new_rule():
    return {
        "enabled": True,
        "action": "drop",
        "types": [],
        "route": None,
        "hops": None,
        "len": None,
        "snr": None,
        "rssi": None,
        "src": [],
        "path_first": False,
        "path_last": False,
        "path": [],
        "hsize": [],
        "chans_set": False,
        "chans": [],
        "chanhash": None,
        "regions": [],
        "sender": None,
        "text": None,
        "prob": 0,
        "throttle": 0,
        "hits": 0,
        "pass": 0,
        "air_ms": 0,
        "last_pass_ms": None,
        "_sender_pat": None,
        "_text_pat": None,
    }


def _rule_public(rule):
    out = {}
    for k, v in rule.items():
        if k.startswith("_") or k in ("hits", "pass", "air_ms", "last_pass_ms"):
            continue
        out[k] = v
    return out


class PacketFilter:
    """Fork packet filter rules, channel store, advert limiter and CLI."""

    def __init__(self):
        self.enabled = True
        self.rules = []
        self.channels = []  # [{"name": str, "psk": hex str}]
        self.advert_window_h = 0
        self._advert_cache = {}  # origin hash bytes -> admitted now_ms
        self.limiter_drops = 0
        self.aborts = 0
        self.air_saved_ms = 0
        self.air_evaluated_ms = 0
        self.spam = SpamScorer()
        self.deadpair = DeadPairFilter()
        # Injected by RepeaterServer; all optional.
        self.on_chan_add = None  # fn(name, psk_hex)
        self.on_chan_del = None  # fn(name)
        self.find_region = None  # fn(token) -> canonical name or None
        self.on_change = None  # fn() called after persisted-state mutations

    # -- persistence helpers ------------------------------------------------

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "advert_window_h": int(self.advert_window_h),
            "deadpair_enabled": bool(self.deadpair.enabled),
            "spam_mode": int(self.spam.mode),
            "spam_threshold": int(self.spam.threshold),
            "channels": [dict(c) for c in self.channels],
            "rules": [_rule_public(r) for r in self.rules],
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        self.enabled = bool(data.get("enabled", True))
        self.advert_window_h = int(data.get("advert_window_h", 0) or 0)
        self.deadpair.enabled = bool(data.get("deadpair_enabled", False))
        spam_mode = data.get("spam_mode", 0)
        self.spam.mode = int(spam_mode) if spam_mode in (0, 1, 2) else 0
        spam_threshold = data.get("spam_threshold", 80)
        self.spam.threshold = int(spam_threshold) if isinstance(spam_threshold, int) and 1 <= spam_threshold <= 100 else 80
        self.channels = []
        for c in data.get("channels", []) or []:
            try:
                name = str(c["name"])
                psk = str(c.get("psk", "") or "")
                if name and len(name) < CHAN_NAME_LEN:
                    self.channels.append({"name": name, "psk": psk})
            except Exception:
                continue
        self.rules = []
        for r in data.get("rules", []) or []:
            try:
                rule = _new_rule()
                for k in rule:
                    if k in r:
                        rule[k] = r[k]
                self._compile_rule(rule)
                self.rules.append(rule)
            except Exception:
                continue

    def _compile_rule(self, rule):
        rule["_sender_pat"] = (
            TinyPattern(rule["sender"]) if rule.get("sender") else None
        )
        rule["_text_pat"] = TinyPattern(rule["text"]) if rule.get("text") else None

    def _changed(self):
        cb = self.on_change
        if cb is not None:
            try:
                cb()
            except Exception:
                pass

    # -- channel store --------------------------------------------------------

    def _chan_index(self, name):
        for i, c in enumerate(self.channels):
            if c["name"] == name:
                return i
        return -1

    def _add_channel_store(self, name, psk_hex, register=True):
        if self._chan_index(name) >= 0 or len(self.channels) >= MAX_CHANNELS:
            return None
        entry = {"name": name, "psk": psk_hex or ""}
        self.channels.append(entry)
        if register and self.on_chan_add is not None:
            try:
                self.on_chan_add(name, entry["psk"])
            except Exception:
                pass
        return entry

    def _del_channel_store(self, idx, unregister=True):
        entry = self.channels.pop(idx)
        name = entry["name"]
        for r in self.rules:
            if name in r["chans"]:
                r["chans"] = [c for c in r["chans"] if c != name]
        if unregister and self.on_chan_del is not None:
            try:
                self.on_chan_del(name)
            except Exception:
                pass
        return entry

    def _distinct_keys_on_hash(self, h):
        seen = []
        for c in self.channels:
            if channel_hash(c["name"], c["psk"]) != h:
                continue
            psk = channel_psk(c["name"], c["psk"])
            if psk not in seen:
                seen.append(psk)
        return len(seen)

    # -- rule display ---------------------------------------------------------

    def format_rule_body(self, rule, max_len=None):
        fields = []
        if rule.get("action") == "forward":
            head = "forward"
        else:
            head = "drop"
        if not rule.get("enabled", True):
            head = "disabled " + head
        fields.append(head)
        types = rule.get("types") or []
        if types:
            names = [n for n, t in _TYPE_NAMES if t in types]
            fields.append("type=%s" % ",".join(names))
        if rule.get("route"):
            fields.append("route=%s" % rule["route"])
        if rule.get("hops") is not None:
            fields.append("hops=%s" % format_interval(rule["hops"], "uint"))
        if rule.get("len") is not None:
            fields.append("len=%s" % format_interval(rule["len"], "uint"))
        if rule.get("snr") is not None:
            fields.append("snr=%s" % format_interval(rule["snr"], "snr"))
        if rule.get("path"):
            p = "^" if rule.get("path_first") else ""
            p += ">".join(rule["path"])
            if rule.get("path_last"):
                p += "$"
            fields.append("path=%s" % p)
        if rule.get("hsize"):
            fields.append("hsize=%s" % ",".join(str(s) for s in sorted(rule["hsize"])))
        if rule.get("chans_set"):
            names = [c["name"] for c in self.channels if c["name"] in rule["chans"]]
            # keep stored order for names no longer in the store (none: del prunes)
            for n in rule["chans"]:
                if n not in names:
                    names.append(n)
            value = ",".join(names)
            quote = any(" " in n for n in names)
            fields.append('chan="%s"' % value if quote else "chan=%s" % value)
        if rule.get("chanhash") is not None:
            fields.append("chanhash=%02X" % rule["chanhash"])
        if rule.get("src"):
            fields.append("src=%s" % ",".join("%02X" % s for s in rule["src"]))
        if rule.get("rssi") is not None:
            fields.append("rssi=%s" % format_interval(rule["rssi"], "rssi"))
        if rule.get("regions"):
            names = []
            for r in rule["regions"]:
                names.append(r[1:] if r.startswith("#") else r)
            fields.append("region=%s" % ",".join(names))
        if rule.get("sender"):
            s = rule["sender"]
            fields.append('sender="%s"' % s if " " in s else "sender=%s" % s)
        if rule.get("text"):
            s = rule["text"]
            fields.append('text="%s"' % s if " " in s else "text=%s" % s)
        if rule.get("prob"):
            fields.append("prob=%d" % rule["prob"])
        if rule.get("throttle"):
            fields.append("throttle=%d" % rule["throttle"])
        out = " ".join(fields)
        if max_len is not None and len(out) > max_len:
            # cut at a field boundary, marking with ".." like the fork
            cut = head
            for f in fields[1:]:
                if len(cut) + 1 + len(f) + 2 > max_len:
                    break
                cut += " " + f
            out = cut + ".."
            if len(out) > max_len:
                out = out[: max(0, max_len - 2)] + ".."
        return out

    # -- rule matching --------------------------------------------------------

    def _path_matches(self, rule, pkt):
        entries = rule["path"]
        tokens = []
        for tok in pkt.path_tokens():
            tokens.append(tok.hex().upper())
        # chain must appear adjacently, each entry a prefix of its token
        starts = range(len(tokens))
        if rule.get("path_first"):
            starts = (0,) if tokens else ()
        for s in starts:
            if rule.get("path_last") and s + len(entries) != len(tokens):
                continue
            ok = True
            for i, entry in enumerate(entries):
                if s + i >= len(tokens) or not tokens[s + i].startswith(entry):
                    ok = False
                    break
            if ok:
                return True
        return False

    def _rule_matches(self, rule, pkt):
        types = rule.get("types") or []
        if types and pkt.payload_type not in types:
            return False
        if rule.get("route") == "flood" and not pkt.is_flood:
            return False
        if rule.get("route") == "direct" and pkt.is_flood:
            return False
        if rule.get("hops") is not None:
            if not pkt.is_flood or not _interval_contains(rule["hops"], pkt.hops):
                return False
        if rule.get("len") is not None and not _interval_contains(rule["len"], pkt.payload_len):
            return False
        if rule.get("snr") is not None and not _interval_contains(rule["snr"], pkt.snr_q4):
            return False
        if rule.get("rssi") is not None and not _interval_contains(rule["rssi"], pkt.rssi):
            return False
        if rule.get("src"):
            if pkt.src_hash is None or pkt.src_hash not in rule["src"]:
                return False
        if rule.get("path"):
            if not pkt.is_flood or not self._path_matches(rule, pkt):
                return False
        if rule.get("hsize"):
            if pkt.path_hash_size not in rule["hsize"]:
                return False
        if rule.get("chans_set"):
            if pkt.channel is None or pkt.channel not in rule["chans"]:
                return False
        if rule.get("chanhash") is not None:
            if pkt.channel_hash is None or pkt.channel_hash != rule["chanhash"]:
                return False
        if rule.get("regions"):
            if not pkt.is_flood:
                return False
            region = pkt.region if pkt.region is not None else "unscoped"
            if region not in rule["regions"]:
                return False
        if rule.get("sender") is not None:
            if pkt.sender is None:
                return False
            pat = rule.get("_sender_pat")
            if pat is None or not pat.match(pkt.sender):
                if pat is not None and pat.aborted:
                    self.aborts += 1
                return False
            if pat.aborted:
                self.aborts += 1
        if rule.get("text") is not None:
            if pkt.text is None:
                return False
            pat = rule.get("_text_pat")
            if pat is None or not pat.match(pkt.text):
                if pat is not None and pat.aborted:
                    self.aborts += 1
                return False
            if pat.aborted:
                self.aborts += 1
        return True

    def _prob_passes(self, rule, pkt):
        prob = rule.get("prob") or 0
        if not prob:
            return True
        body = self.format_rule_body(rule)
        h = hashlib.sha256()
        h.update(body.encode("utf-8"))
        h.update(bytes((pkt.payload_type & 0xFF,)))
        h.update(pkt.payload)
        d = h.digest()
        roll = (d[0] | (d[1] << 8) | (d[2] << 16) | (d[3] << 24)) % 100
        return roll < prob

    def evaluate(self, pkt, now_ms, airtime_ms=0):
        """Run the manual rule list. Returns 'drop', 'forward' or None."""
        if not self.enabled:
            return None
        self.air_evaluated_ms += int(airtime_ms)
        for rule in self.rules:
            if not rule.get("enabled", True):
                continue
            if not self._rule_matches(rule, pkt):
                continue
            if not self._prob_passes(rule, pkt):
                continue
            throttle = rule.get("throttle") or 0
            if throttle:
                last = rule.get("last_pass_ms")
                if last is None or int(now_ms) - int(last) >= throttle * 1000:
                    rule["last_pass_ms"] = int(now_ms)
                    rule["pass"] += 1
                    continue
            rule["hits"] += 1
            if rule.get("action") == "forward":
                return "forward"
            rule["air_ms"] += int(airtime_ms)
            self.air_saved_ms += int(airtime_ms)
            return "drop"
        return None

    # -- advert rate limiter ----------------------------------------------------

    def _prune_advert_cache(self, now_ms):
        if not self.advert_window_h:
            return
        cutoff = int(now_ms) - self.advert_window_h * 3600000
        stale = [k for k, t in self._advert_cache.items() if t <= cutoff]
        for k in stale:
            del self._advert_cache[k]

    def advert_cache_count(self, now_ms):
        self._prune_advert_cache(now_ms)
        return len(self._advert_cache)

    def advert_admit(self, pkt, now_ms):
        """True if this advert may relay now (and records the admission)."""
        if not self.advert_window_h:
            return True
        payload = pkt.payload
        if len(payload) < 32:
            return True
        origin = hashlib.sha256(bytes(payload[:32])).digest()[:8]
        self._prune_advert_cache(now_ms)
        last = self._advert_cache.get(origin)
        if last is not None:
            self.limiter_drops += 1
            self.air_saved_ms += 0  # caller bills limiter drops
            return False
        self._advert_cache[origin] = int(now_ms)
        if len(self._advert_cache) > ADVERT_CACHE_MAX:
            oldest = next(iter(self._advert_cache))
            del self._advert_cache[oldest]
        return True

    def bill_limiter_drop(self, airtime_ms):
        self.air_saved_ms += int(airtime_ms)

    def clear_advert_cache(self):
        self._advert_cache = {}

    # -- stats ------------------------------------------------------------------

    def air_saved_percent(self):
        if self.air_evaluated_ms <= 0:
            return 0
        return int(100.0 * self.air_saved_ms / self.air_evaluated_ms + 0.5)

    def reset_stats(self):
        self.limiter_drops = 0
        self.aborts = 0
        self.air_saved_ms = 0
        self.air_evaluated_ms = 0
        self.deadpair.reset_counters()
        for r in self.rules:
            r["hits"] = 0
            r["pass"] = 0
            r["air_ms"] = 0

    # -- rule parsing -------------------------------------------------------------

    def _parse_rule(self, tokens):
        """Parse key=value tokens. Returns (rule, err, auto_added_names)."""
        rule = _new_rule()
        auto_added = []
        chans_before = len(self.channels)
        err = None
        for tok in tokens:
            eq = tok.find("=")
            if eq < 0:
                err = ERR_VALUE
                break
            key = tok[:eq]
            val = tok[eq + 1:]
            err = self._add_param(rule, key, val, auto_added)
            if err is not None:
                break
        if err is None:
            types = rule.get("types") or []
            has_content = bool(rule.get("chans_set") or rule.get("sender") is not None or rule.get("text") is not None)
            if has_content and types and not any(t in types for t in _GROUP_TYPES):
                err = ERR_VALUE
            if rule.get("src") and (
                has_content
                or rule.get("chanhash") is not None
                or (types and not any(t in types for t in _SRC_TYPES))
            ):
                err = ERR_VALUE
        if err is not None:
            # roll back auto-provisioned channels (appended at the tail)
            while len(self.channels) > chans_before:
                self._del_channel_store(len(self.channels) - 1)
            return None, err, auto_added
        try:
            self._compile_rule(rule)
        except Exception:
            while len(self.channels) > chans_before:
                self._del_channel_store(len(self.channels) - 1)
            return None, ERR_VALUE, auto_added
        return rule, None, auto_added

    def _add_param(self, rule, key, val, auto_added):
        if key == "chan":
            mask_names = []
            for name in val.split(","):
                if not name or name == "#":
                    return ERR_NAME
                idx = self._chan_index(name)
                if idx < 0:
                    if len(name) >= CHAN_NAME_LEN:
                        return ERR_NOT_FOUND
                    if name.startswith("#"):
                        if len(self.channels) >= MAX_CHANNELS:
                            return ERR_FULL
                        entry = self._add_channel_store(name, "")
                        if entry is None:
                            return ERR_FULL
                        auto_added.append(name)
                    else:
                        return ERR_NOT_FOUND
                mask_names.append(name)
            rule["chans"] = mask_names
            rule["chans_set"] = True
            return None
        if key == "chanhash":
            if len(val) != 2:
                return ERR_VALUE
            try:
                rule["chanhash"] = int(val, 16)
            except Exception:
                return ERR_VALUE
            return None
        if key == "src":
            parts = val.split(",")
            if len(parts) > SRC_MAX:
                return ERR_RANGE
            out = []
            for p in parts:
                if len(p) != 2:
                    return ERR_VALUE
                try:
                    out.append(int(p, 16))
                except Exception:
                    return ERR_VALUE
            rule["src"] = out
            return None
        if key == "type":
            types = []
            any_mode = False
            for t in val.split(","):
                if t == "any":
                    any_mode = True
                    continue
                if t not in _TYPE_BY_NAME:
                    return ERR_NOT_FOUND
                types.append(_TYPE_BY_NAME[t])
            rule["types"] = [] if any_mode else types
            return None
        if key == "route":
            if val not in ("flood", "direct"):
                return ERR_VALUE
            rule["route"] = val
            return None
        if key in ("hops", "len", "snr", "rssi"):
            kind = "uint" if key in ("hops", "len") else key
            try:
                rule[key] = parse_interval(val, kind)
            except Exception:
                return ERR_VALUE
            return None
        if key == "path":
            try:
                first = val.startswith("^")
                body = val[1:] if first else val
                last = body.endswith("$")
                if last:
                    body = body[:-1]
                entries = body.split(">") if body else []
                if not entries or len(entries) > 4:
                    raise ValueError("path")
                for e in entries:
                    if len(e) not in (2, 4, 6, 8):
                        raise ValueError("path entry")
                    int(e, 16)
            except Exception:
                return ERR_VALUE
            rule["path_first"] = first
            rule["path_last"] = last
            rule["path"] = [e.upper() for e in entries]
            return None
        if key == "region":
            out = []
            for t in val.split(","):
                if not t:
                    return ERR_NAME
                if t in ("unscoped", "*"):
                    canon = "unscoped"
                else:
                    canon = self.find_region(t) if self.find_region is not None else None
                    if canon is None:
                        return ERR_NOT_FOUND
                if canon not in out:
                    out.append(canon)
            rule["regions"] = out
            return None
        if key == "hsize":
            out = []
            for p in val.split(","):
                v = _parse_int_range(p, 1, 4)
                if v is None:
                    return ERR_RANGE
                out.append(v)
            rule["hsize"] = out
            return None
        if key in ("sender", "text"):
            if not val:
                return ERR_VALUE
            limit = SENDER_PATTERN_LEN if key == "sender" else TEXT_PATTERN_LEN
            try:
                parse_pattern(val, limit)
            except Exception:
                return ERR_VALUE
            rule[key] = val
            return None
        if key == "action":
            if val not in ("drop", "forward"):
                return ERR_VALUE
            rule["action"] = val
            return None
        if key == "prob":
            v = _parse_int_range(val, 1, 100)
            if v is None:
                return ERR_RANGE
            rule["prob"] = v
            return None
        if key == "throttle":
            v = _parse_int_range(val, 1, 65535)
            if v is None:
                return ERR_RANGE
            rule["throttle"] = v
            return None
        return ERR_NOT_FOUND

    # -- CLI ----------------------------------------------------------------------

    def _rule_idx(self, tok):
        """Returns (idx, err). Non-digits are Err-value, out of range not-found."""
        if tok is None or not _all_digits(tok):
            return None, ERR_VALUE
        idx = int(tok, 10)
        if idx < 0 or idx >= len(self.rules):
            return None, ERR_NOT_FOUND
        return idx, None

    def _status_text(self, now_ms):
        return "%s; rules %d/%d; chans %d/%d; ratelimit advert %uh; cache %d; limiter %d; aborted %d" % (
            "on" if self.enabled else "off",
            len(self.rules),
            MAX_RULES,
            len(self.channels),
            MAX_CHANNELS,
            self.advert_window_h,
            self.advert_cache_count(now_ms),
            self.limiter_drops,
            self.aborts,
        )

    def _chan_list_text(self, start):
        n = len(self.channels)
        if n == 0:
            return "no channels"
        if start >= n:
            return ERR_RANGE
        out = ""
        i = start
        while i < n:
            c = self.channels[i]
            entry = "%s%d:%s:%02X" % ("" if i == start else " ", i, c["name"], channel_hash(c["name"], c["psk"]))
            if len(out) + len(entry) > CLI_REPLY_MAX:
                break
            out += entry
            i += 1
        if i < n:
            # re-list reserving room for "; next=N"
            out = ""
            i = start
            while i < n:
                c = self.channels[i]
                entry = "%s%d:%s:%02X" % ("" if i == start else " ", i, c["name"], channel_hash(c["name"], c["psk"]))
                if len(out) + len(entry) + 10 > CLI_REPLY_MAX:
                    break
                out += entry
                i += 1
            out += "; next=%d" % i
        return out

    def _list_text(self, start):
        n = len(self.rules)
        if n == 0:
            return "no rules"
        if start >= n:
            return ERR_RANGE
        lines = []
        total = 0
        i = start
        while i < n:
            body = self.format_rule_body(self.rules[i])
            entry = "%d: %s" % (i, body)
            add = len(entry) + (1 if lines else 0)
            if lines and total + add + LIST_MARKER > CLI_REPLY_MAX:
                break
            if not lines and len(entry) > CLI_REPLY_MAX:
                entry = "%d: %s" % (i, self.format_rule_body(self.rules[i], CLI_REPLY_MAX - len(str(i)) - 2))
                lines.append(entry)
                i += 1
                break
            lines.append(entry)
            total += add
            i += 1
        out = "\n".join(lines)
        if i < n:
            out += "\n..."
        return out

    def execute(self, tokens, now_ms):
        """Handle one ``filter ...`` command (tokens after the verb)."""
        if not tokens:
            return self._status_text(now_ms)
        cmd = tokens[0]
        args = tokens[1:]
        if cmd in ("on", "off"):
            if args:
                return ERR_USAGE
            self.enabled = cmd == "on"
            self._changed()
            return "OK - filter %s" % cmd
        if cmd == "chan":
            return self._cli_chan(args)
        if cmd == "add":
            if len(self.rules) >= MAX_RULES:
                return ERR_FULL
            rule, err, _auto = self._parse_rule(args)
            if err is not None:
                return err
            self.rules.append(rule)
            self._changed()
            return "OK - rule %d added" % (len(self.rules) - 1)
        if cmd == "insert":
            if not args or not _all_digits(args[0]):
                return ERR_VALUE
            idx = int(args[0], 10)
            if idx > len(self.rules):
                return ERR_RANGE
            if len(self.rules) >= MAX_RULES:
                return ERR_FULL
            rule, err, _auto = self._parse_rule(args[1:])
            if err is not None:
                return err
            self.rules.insert(idx, rule)
            self._changed()
            return "OK - rule %d inserted" % idx
        if cmd == "replace":
            idx, err = self._rule_idx(args[0] if args else None)
            if err is not None:
                return err
            rule, perr, _auto = self._parse_rule(args[1:])
            if perr is not None:
                return perr
            self.rules[idx] = rule
            self._changed()
            return "OK - rule %d replaced" % idx
        if cmd == "list":
            start = 0
            if args:
                v = _parse_int_range(args[0], 0, MAX_RULES - 1)
                if v is None:
                    return ERR_USAGE
                start = v
            if len(args) > 1:
                return ERR_USAGE
            return self._list_text(start)
        if cmd == "get":
            idx, err = self._rule_idx(args[0] if args else None)
            if err is not None:
                return err
            if len(args) > 1:
                return ERR_USAGE
            rule = self.rules[idx]
            out = self.format_rule_body(rule)
            out += " hits=%d" % rule["hits"]
            if rule.get("throttle"):
                out += " pass=%d" % rule["pass"]
            out += " air=%ds" % (rule["air_ms"] // 1000)
            return out
        if cmd in ("enable", "disable"):
            enable = cmd == "enable"
            tok = args[0] if args else None
            if tok == "all":
                if not enable or len(args) > 1:
                    return ERR_USAGE
                for r in self.rules:
                    r["enabled"] = True
                self.enabled = True
                self._changed()
                return "OK - all rules enabled"
            idx, err = self._rule_idx(tok)
            if err is not None:
                return err
            if len(args) > 1:
                return ERR_USAGE
            self.rules[idx]["enabled"] = enable
            self._changed()
            return "OK - rule %d %s" % (idx, "enabled" if enable else "disabled")
        if cmd == "move":
            frm, err = self._rule_idx(args[0] if len(args) > 0 else None)
            if err is not None:
                return err
            to, err = self._rule_idx(args[1] if len(args) > 1 else None)
            if err is not None:
                return err
            if len(args) > 2:
                return ERR_USAGE
            if frm == to:
                return ERR_VALUE
            rule = self.rules.pop(frm)
            self.rules.insert(to, rule)
            self._changed()
            return "OK - rule %d moved to %d" % (frm, to)
        if cmd == "del":
            idx, err = self._rule_idx(args[0] if args else None)
            if err is not None:
                return err
            if len(args) > 1:
                return ERR_USAGE
            del self.rules[idx]
            self._changed()
            return "OK - rule %d deleted" % idx
        if cmd == "clear":
            if args:
                return ERR_USAGE
            self.rules = []
            self._changed()
            return "OK - rules cleared (chans kept)"
        if cmd == "ratelimit":
            return self._cli_ratelimit(args, now_ms)
        if cmd == "stats":
            if args and args[0] == "reset":
                if len(args) > 1:
                    return ERR_USAGE
                self.reset_stats()
                return "OK - filter stats reset"
            if args:
                return ERR_USAGE
            out = "lim:%d abort:%d air:%ds:%d%%; hits:" % (
                self.limiter_drops,
                self.aborts,
                self.air_saved_ms // 1000,
                self.air_saved_percent(),
            )
            for i, r in enumerate(self.rules):
                out += " %d:%d" % (i, r["hits"])
            return out
        if cmd == "deadpair":
            return self._cli_deadpair(args)
        if cmd == "spam":
            return self._cli_spam(args, now_ms)
        return ERR_USAGE

    def _cli_chan(self, args):
        if not args or args[0] == "list":
            start = 0
            rest = args[1:] if args else []
            if rest:
                v = _parse_int_range(rest[0], 0, MAX_CHANNELS - 1)
                if v is None:
                    return ERR_RANGE
                start = v
            if len(rest) > 1:
                return ERR_USAGE
            return self._chan_list_text(start)
        sub = args[0]
        if sub == "add":
            rest = args[1:]
            if not rest:
                return ERR_USAGE
            if len(rest) > 2:
                return ERR_USAGE
            name = rest[0]
            psk_hex = rest[1] if len(rest) > 1 else None
            if len(name) >= CHAN_NAME_LEN or name == "#":
                return ERR_NAME
            for ch in name:
                o = ord(ch)
                if ch in ',="' or o < 32 or o == 127:
                    return ERR_NAME
            if self._chan_index(name) >= 0:
                return ERR_EXISTS
            if psk_hex:
                if len(psk_hex) not in (32, 64):
                    return ERR_PSK
                try:
                    bytes.fromhex(psk_hex)
                except Exception:
                    return ERR_PSK
            elif not name.startswith("#"):
                return ERR_PSK
            entry = self._add_channel_store(name, (psk_hex or "").lower())
            if entry is None:
                return ERR_VALUE
            self._changed()
            h = channel_hash(name, entry["psk"])
            derived = " (derived)" if psk_hex is None else ""
            multi = " (multiple keys on this hash; core tries 4)" if self._distinct_keys_on_hash(h) > 1 else ""
            return "OK - chan %s h=%02X%s%s" % (name, h, derived, multi)
        if sub == "del":
            rest = args[1:]
            if not rest:
                return ERR_USAGE
            if len(rest) > 1:
                return ERR_USAGE
            idx = self._chan_index(rest[0])
            if idx < 0:
                return ERR_NOT_FOUND
            self._del_channel_store(idx)
            self._changed()
            return "OK - chan %s deleted" % rest[0]
        return ERR_USAGE

    def _cli_ratelimit(self, args, now_ms):
        if not args:
            return "ratelimit advert %uh; cache %d" % (
                self.advert_window_h,
                self.advert_cache_count(now_ms),
            )
        if args[0] == "advert":
            v = _parse_int_range(args[1] if len(args) > 1 else None, 0, ADVERT_HOURS_MAX)
            if v is None:
                return ERR_RANGE
            if len(args) > 2:
                return ERR_USAGE
            if v != self.advert_window_h:
                self.advert_window_h = v
                self.clear_advert_cache()
                self._changed()
            return "OK - advert ratelimit %dh" % v
        if args[0] == "clear":
            if len(args) > 1:
                return ERR_USAGE
            self.clear_advert_cache()
            return "OK - advert cache cleared"
        return ERR_USAGE

    def _cli_deadpair(self, args):
        dp = self.deadpair
        if not args or args[0] == "status":
            if len(args) > 1:
                return ERR_USAGE
            return "%s; pairs %d/%d; dead %d; refused req %d anon %d; probes %d; timed out %d" % (
                "on" if dp.enabled else "off",
                dp.num_used(),
                DEADPAIR_SLOTS,
                dp.num_dead(),
                dp.refused_req,
                dp.refused_anon,
                dp.probes,
                dp.timed_out,
            )
        if args[0] in ("on", "off"):
            if len(args) > 1:
                return ERR_USAGE
            dp.enabled = args[0] == "on"
            self._changed()
            return "OK - deadpair %s" % args[0]
        if args[0] == "clear":
            if len(args) > 1:
                return ERR_USAGE
            dp.clear()
            return "OK - deadpair cleared"
        return ERR_USAGE

    def _cli_spam(self, args, now_ms):
        spam = self.spam
        now_s = int(now_ms) // 1000
        if not args:
            mode_name = (
                "drop" if spam.mode == SpamScorer.MODE_DROP
                else "shadow" if spam.mode == SpamScorer.MODE_SHADOW
                else "off"
            )
            out = "spam %s; threshold %d; scored %d; flagged %d; dropped %d" % (
                mode_name,
                spam.threshold,
                spam.scored,
                spam.flagged,
                spam.dropped,
            )
            if spam.mode != SpamScorer.MODE_OFF:
                rem = spam.warm_remaining_s(now_s)
                if rem > 0:
                    hours = (rem + 3599) // 3600
                    out += "; warming up %dh" % (hours if hours > 0 else 1)
                else:
                    out += "; warmed up"
            return out
        if args[0] in ("off", "shadow", "drop"):
            if len(args) > 1:
                return ERR_USAGE
            mode = {
                "off": SpamScorer.MODE_OFF,
                "shadow": SpamScorer.MODE_SHADOW,
                "drop": SpamScorer.MODE_DROP,
            }[args[0]]
            spam.set_mode(mode, now_s)
            self._changed()
            return "OK - spam %s" % args[0]
        if args[0] == "threshold":
            v = _parse_int_range(args[1] if len(args) > 1 else None, 1, 100)
            if v is None:
                return ERR_RANGE
            if len(args) > 2:
                return ERR_USAGE
            spam.threshold = v
            self._changed()
            return "OK - spam threshold %d" % v
        if args[0] == "reset":
            if len(args) > 1:
                return ERR_USAGE
            spam.reset_counters()
            return "OK - spam counters reset"
        return ERR_USAGE


# === battery gate ===

SAMPLE_MS = 30000
DEBOUNCE_READINGS = 3
MV_MIN = 1
MV_MAX = 10000
DEFAULT_RESUME_MARGIN_MV = 200


def _valid_pair(suspend_mv, resume_mv):
    return (
        MV_MIN <= int(suspend_mv) <= MV_MAX
        and MV_MIN <= int(resume_mv) <= MV_MAX
        and int(resume_mv) > int(suspend_mv)
    )


class BatteryGate:
    def __init__(self):
        self.enabled = False
        self.suspend_mv = 0
        self.resume_mv = 0
        self.suspended = False
        self.drops = 0
        self._count = 0
        self._last_sample_ms = None
        self._sample_pending = True

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "suspend_mv": int(self.suspend_mv),
            "resume_mv": int(self.resume_mv),
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        try:
            enabled = bool(data.get("enabled", False))
            suspend_mv = int(data.get("suspend_mv", 0) or 0)
            resume_mv = int(data.get("resume_mv", 0) or 0)
        except Exception:
            return
        if suspend_mv == 0 and resume_mv == 0 and not enabled:
            self.enabled = False
            self.suspend_mv = 0
            self.resume_mv = 0
            return
        if not _valid_pair(suspend_mv, resume_mv):
            self.enabled = False
            self.suspend_mv = 0
            self.resume_mv = 0
            return
        self.enabled = enabled
        self.suspend_mv = suspend_mv
        self.resume_mv = resume_mv

    def set_enabled(self, on):
        """Returns True when the persisted flag changed."""
        changed = bool(on) != self.enabled
        if on:
            self.enabled = True
            self._sample_pending = True
        else:
            self.enabled = False
            self.suspended = False
            self._count = 0
            self._sample_pending = False
        return changed

    def set_thresholds(self, suspend_mv, resume_mv):
        if not _valid_pair(suspend_mv, resume_mv):
            return False
        self.suspend_mv = int(suspend_mv)
        self.resume_mv = int(resume_mv)
        self.enabled = True
        self._count = 0
        self._sample_pending = True
        return True

    def loop(self, now_ms, read_mv):
        """Sample when due. Returns (suspended, mv) on a transition, else None."""
        if not self.enabled:
            return None
        now_ms = int(now_ms)
        if not (
            self._sample_pending
            or self._last_sample_ms is None
            or now_ms - self._last_sample_ms >= SAMPLE_MS
        ):
            return None
        self._sample_pending = False
        self._last_sample_ms = now_ms
        try:
            mv = int(read_mv())
        except Exception:
            return None
        if mv <= 0:
            return None
        if self.suspended:
            qualifying = mv >= self.resume_mv
        else:
            qualifying = mv < self.suspend_mv
        if not qualifying:
            self._count = 0
            return None
        self._count += 1
        if self._count < DEBOUNCE_READINGS:
            return None
        self._count = 0
        self.suspended = not self.suspended
        return (self.suspended, mv)

    def check_forward(self):
        """True to forward. Counts the drop while suspended."""
        if self.enabled and self.suspended:
            self.drops += 1
            return False
        return True

    @property
    def is_suspended(self):
        return bool(self.enabled and self.suspended)

    def status_text(self, mv):
        mv = int(mv) if mv and int(mv) > 0 else 0
        out = "batt %dmV; gate %s" % (mv, "on" if self.enabled else "off")
        if self.enabled:
            out += "; SUSPENDED" if self.suspended else "; forwarding"
        if self.suspend_mv:
            out += "; suspend <%dmV; resume >=%dmV" % (self.suspend_mv, self.resume_mv)
        out += "; drops %d" % self.drops
        return out


# === chat bot ===

RATE_MS = 5000
BOT_CHANNEL_NAME = "mcmpy-bot"
_TRIGGERS_PATH = ("test", "path", "mt", "t", "p", "m")


def _valid_channel_name(name):
    for ch in name:
        o = ord(ch)
        if o < 0x20 or o == 0x7F or ch in ',="':
            return False
    return True


def _sanitise(text):
    out = []
    for ch in text or "":
        o = ord(ch)
        if 0x20 <= o <= 0x7E:
            if ch == " " and not out:
                continue
            out.append(ch)
    text = "".join(out).rstrip(" ")
    return text[:16]


class ChatBot:
    def __init__(self, server):
        self.server = server
        self.enabled = False
        self.name = ""
        self.psk = b""
        self.chan_name = None
        self._registered_name = None
        self._last_reply_ms = 0
        self._has_replied = False

    @property
    def chan_hash(self):
        if not self.psk:
            return None
        return hashlib.sha256(self.psk).digest()[0]

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "name": self.name,
            "psk": self.psk.hex(),
            "chan_name": self.chan_name or "",
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        self.enabled = bool(data.get("enabled", False))
        name = data.get("name", "")
        self.name = str(name)[:16] if isinstance(name, str) else ""
        try:
            psk = bytes.fromhex(str(data.get("psk", "") or ""))
        except Exception:
            psk = b""
        if len(psk) in (16, 32):
            self.psk = psk
        chan_name = data.get("chan_name", "")
        self.chan_name = chan_name if isinstance(chan_name, str) and chan_name else None

    def register_channel(self):
        if not self.psk:
            return
        name = self.chan_name or BOT_CHANNEL_NAME
        registered = self.server.register_aux_channel(name, self.psk)
        self._registered_name = registered

    def _unregister_channel(self):
        if self._registered_name:
            self.server.unregister_aux_channel(self._registered_name)
            self._registered_name = None

    def _display_name(self):
        candidate = self.name or self.server.node.name() or "bot"
        return _sanitise(candidate) or "bot"

    def on_forward(self, pkt):
        if not self.enabled or not self.psk or not self._registered_name:
            return
        if pkt.payload_type != PAYLOAD_GRP_TXT or pkt.channel != self._registered_name:
            return
        if pkt.text is None or pkt.sender is None:
            return
        now_ms = int(pkt.timestamp_ms)
        if self._has_replied and ((now_ms - self._last_reply_ms) & 0xFFFFFFFF) < RATE_MS:
            return
        raw_text = pkt.text
        if len(raw_text.encode("utf-8", "replace")) >= 23:
            return
        trigger = raw_text.strip().lower()
        display = self._display_name()
        sender_disp = _sanitise(pkt.sender) or "anon"
        if trigger in _TRIGGERS_PATH:
            if pkt.hops:
                body = "@[%s] %dh\n%s" % (
                    sender_disp,
                    pkt.hops,
                    format_path(pkt.path, pkt.path_hash_size),
                )
            else:
                body = "@[%s] 0h\ndirect" % sender_disp
        elif trigger == "ping":
            body = "@[%s]" % sender_disp
        elif trigger in ("help", "h"):
            body = "Commands: ping, test"
        else:
            return
        if len(body.encode("utf-8", "replace")) > 160:
            body = body[:157] + "..."
        try:
            delay_ms = 1000 + (random.getrandbits(12) % 2001)
        except Exception:
            delay_ms = 1000
        try:
            result = self.server.runtime.send_channel_message(
                self._registered_name,
                body,
                sender_name=display,
                delay_ms=delay_ms,
            )
        except Exception:
            return
        if result is not None and getattr(result, "success", False):
            self._last_reply_ms = now_ms
            self._has_replied = True

    def execute(self, tokens):
        server = self.server
        if not tokens:
            chan = "h=%02X" % self.chan_hash if self.psk else "(none)"
            return "bot: %s, name %s, chan %s" % (
                "on" if self.enabled else "off",
                self.name or "(node)",
                chan,
            )
        cmd = tokens[0]
        if cmd in ("on", "off"):
            if len(tokens) > 1:
                return ERR_USAGE
            self.enabled = cmd == "on"
            server.save()
            return "OK - bot %s" % cmd
        if cmd == "name":
            if len(tokens) > 2:
                return ERR_USAGE
            if len(tokens) == 1 or not tokens[1]:
                self.name = ""
                server.save()
                return "OK - name set"
            if len(tokens[1].encode("utf-8", "replace")) > 16:
                return ERR_NAME
            self.name = tokens[1]
            server.save()
            return "OK - name set"
        if cmd == "chan":
            if len(tokens) > 2:
                return ERR_USAGE
            spec = tokens[1] if len(tokens) > 1 else None
            if spec is None or spec == "off":
                self._unregister_channel()
                self.psk = b""
                self.chan_name = None
                server.save()
                return "OK - chan cleared"
            if spec.startswith("#"):
                if not (2 <= len(spec) <= 15) or not _valid_channel_name(spec):
                    return ERR_NAME
                psk = hashlib.sha256(spec.encode()).digest()[:16]
                chan_name = spec
            else:
                if len(spec) not in (32, 64):
                    return ERR_PSK
                try:
                    psk = bytes.fromhex(spec)
                except Exception:
                    return ERR_PSK
                chan_name = BOT_CHANNEL_NAME
            if psk == self.psk and chan_name == self.chan_name:
                return "OK - chan h=%02X" % self.chan_hash
            self._unregister_channel()
            self.psk = psk
            self.chan_name = chan_name
            self.register_channel()
            server.save()
            return "OK - chan h=%02X" % self.chan_hash
        return ERR_USAGE


# -- Mesh clock sync (fork MeshClockSync.cpp) --------------------------------

MESH_CLOCK_BUILD_FLOOR = 1735689600  # 2025-01-01 UTC, mcmpy build floor


def _s32(v):
    v = int(v) & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


def _signed_str(v):
    return ("+%d" % v) if v >= 0 else str(v)


class MeshClockSync:
    """Median-of-adverts mesh time sync with optional trusted signers."""

    def __init__(self, app):
        self.app = app
        self.enabled = False
        self.slots = 33
        self.min_agree = 22
        self.tolerance = 60
        self.min_diff = 60
        self.mode = 0  # 0 mesh, 1 trusted, 2 auto
        self.timeout_h = 72
        self.trusted = []  # list of 32-byte pubkeys
        self._batch = []  # (fingerprint, offset)
        self._batch_fps = set()
        self._replay = [None, None, None]
        self._source = "mesh"
        self._last_trusted_mono = 0
        self._last_result = "idle"
        self._last_delta = 0
        self._stats = None

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "slots": int(self.slots),
            "min_agree": int(self.min_agree),
            "tolerance": int(self.tolerance),
            "min_diff": int(self.min_diff),
            "mode": int(self.mode),
            "timeout_h": int(self.timeout_h),
            "trusted": [p.hex() for p in self.trusted],
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        try:
            enabled = bool(data.get("enabled", False))
            slots = int(data.get("slots", 33))
            min_agree = int(data.get("min_agree", 22))
            tolerance = int(data.get("tolerance", 60))
            min_diff = int(data.get("min_diff", 60))
            mode = int(data.get("mode", 0))
            timeout_h = int(data.get("timeout_h", 72))
            trusted = []
            for h in data.get("trusted", []) or []:
                pub = bytes.fromhex(str(h))
                if len(pub) != 32:
                    raise ValueError("trusted key")
                trusted.append(pub)
            if len(trusted) > 3 or len(set(trusted)) != len(trusted):
                raise ValueError("trusted list")
            if not (3 <= slots <= 33 and 2 <= min_agree <= slots):
                raise ValueError("slots")
            if not (1 <= tolerance <= 65535 and 0 <= min_diff <= 65535):
                raise ValueError("tolerance")
            if mode not in (0, 1, 2) or not (1 <= timeout_h <= 168):
                raise ValueError("mode/timeout")
        except Exception:
            return
        self.enabled = enabled
        self.slots = slots
        self.min_agree = min_agree
        self.tolerance = tolerance
        self.min_diff = min_diff
        self.mode = mode
        self.timeout_h = timeout_h
        self.trusted = trusted

    def _mode_name(self):
        return ("mesh", "trusted", "auto")[self.mode]

    def _clear_batch(self):
        self._batch = []
        self._batch_fps = set()

    def _reset_trusted_state(self):
        self._replay = [None, None, None]
        self._source = "mesh"
        self._last_trusted_mono = 0

    def loop(self, now_ms):
        if self._source == "trusted":
            if int(now_ms) - self._last_trusted_mono > self.timeout_h * 3600000:
                self._source = "mesh"

    def _decide(self, decided, local_now):
        delta = _s32(decided - local_now)
        self._last_delta = delta
        if abs(delta) <= self.min_diff:
            self._last_result = "in-sync(%d s)" % abs(delta)
            return True
        self.app.set_clock(decided & 0xFFFFFFFF)
        self._last_result = "set(%s s)" % _signed_str(delta)
        return True

    def on_advert(self, adv):
        if not self.enabled:
            return
        try:
            if not adv.get("verified"):
                return
            ts = int(adv["timestamp"]) & 0xFFFFFFFF
            pub = bytes(adv["pubkey"])
        except Exception:
            return
        if len(pub) != 32 or _s32(ts - MESH_CLOCK_BUILD_FLOOR) < 0:
            return
        rt = self.app.runtime
        local_now = int(rt.now_seconds()) & 0xFFFFFFFF
        mono = int(rt.now_ms)
        trusted_idx = -1
        if self.mode != 0:
            for i, key in enumerate(self.trusted):
                if key == pub:
                    trusted_idx = i
                    break
        if trusted_idx >= 0:
            high = self._replay[trusted_idx]
            if high is not None and _s32(ts - high) <= 0:
                return
            if self._decide(ts, local_now):
                self._replay[trusted_idx] = ts
                self._last_trusted_mono = mono
                self._source = "trusted"
                self._clear_batch()
            return
        if self.mode == 1:
            return
        fp = bytes(pub[i] for i in (8, 14, 20, 26))
        if fp in self._batch_fps:
            return
        self._batch_fps.add(fp)
        self._batch.append((fp, _s32(ts - local_now)))
        if len(self._batch) >= self.slots:
            self._evaluate(local_now)

    def _evaluate(self, local_now):
        preds = [(local_now + off) & 0xFFFFFFFF for _fp, off in self._batch]
        ordered = sorted(preds)
        median = ordered[len(ordered) // 2]
        inliers = 0
        for p in preds:
            dist = min((p - median) & 0xFFFFFFFF, (median - p) & 0xFFFFFFFF)
            if dist <= self.tolerance:
                inliers += 1
        deltas = [_s32(p - local_now) for p in preds]
        self._stats = (_s32(median - local_now), min(deltas), max(deltas), inliers)
        stepping = self.mode == 0 or (self.mode == 2 and self._source == "mesh")
        self._clear_batch()
        if not stepping:
            return
        if _s32(median - MESH_CLOCK_BUILD_FLOOR) < 0 or inliers < self.min_agree:
            self._last_result = "no-consensus"
            return
        self._decide(median, local_now)

    def _src_name(self, now_ms):
        if not self.enabled:
            return "none"
        if self.mode == 0:
            return "mesh"
        if self.mode == 1:
            if self._source == "trusted" and int(now_ms) - self._last_trusted_mono <= self.timeout_h * 3600000:
                return "trusted"
            return "none"
        return "trusted" if self._source == "trusted" else "mesh"

    def _status_text(self, now_ms, local_now):
        now_iso = time.gmtime(local_now)
        now_s = "%04d-%02d-%02dT%02d:%02d:%02dZ" % (
            now_iso[0], now_iso[1], now_iso[2], now_iso[3], now_iso[4], now_iso[5],
        )
        tail = "slots=%d/%d tol=%d/%d timeout=%dh now=%s" % (
            self.min_agree, self.slots, self.tolerance, self.min_diff, self.timeout_h, now_s,
        )
        if not self.enabled:
            return "off mode=%s src=none %s" % (self._mode_name(), tail)
        return "on mode=%s src=%s samples=%d/%d last=%s %s" % (
            self._mode_name(),
            self._src_name(now_ms),
            len(self._batch),
            self.slots,
            self._last_result,
            tail,
        )

    def execute(self, tokens, now_ms):
        rt = self.app.runtime
        local_now = int(rt.now_seconds()) & 0xFFFFFFFF
        if not tokens:
            return self._status_text(now_ms, local_now)
        cmd = tokens[0]
        if cmd in ("on", "off"):
            if len(tokens) > 1:
                return ERR_USAGE
            on = cmd == "on"
            if on != self.enabled:
                self.enabled = on
                self._clear_batch()
                self.app.save()
            return "OK - mesh clock sync %s" % cmd
        if cmd == "slots":
            vals = []
            for tok in tokens[1:3]:
                if not _all_digits(tok):
                    return ERR_USAGE
                vals.append(int(tok, 10))
            if len(vals) < 2:
                return ERR_USAGE
            slots, agree = vals
            if not (3 <= slots <= 33 and 2 <= agree <= slots):
                return ERR_RANGE
            if len(tokens) > 3:
                return ERR_USAGE
            if (slots, agree) != (self.slots, self.min_agree):
                self.slots = slots
                self.min_agree = agree
                self._clear_batch()
                self.app.save()
            return "OK - mesh clock slots %d/%d" % (slots, agree)
        if cmd == "tolerance":
            vals = []
            for tok in tokens[1:3]:
                if not _all_digits(tok):
                    return ERR_USAGE
                vals.append(int(tok, 10))
            if len(vals) < 2:
                return ERR_USAGE
            tol, diff = vals
            if not (1 <= tol <= 65535 and 0 <= diff <= 65535):
                return ERR_RANGE
            if len(tokens) > 3:
                return ERR_USAGE
            if (tol, diff) != (self.tolerance, self.min_diff):
                self.tolerance = tol
                self.min_diff = diff
                self._clear_batch()
                self.app.save()
            return "OK - mesh clock tolerance %d/%d" % (tol, diff)
        if cmd == "mode":
            if len(tokens) != 2 or tokens[1] not in ("mesh", "trusted", "auto"):
                return ERR_USAGE
            mode = ("mesh", "trusted", "auto").index(tokens[1])
            if mode != self.mode:
                self.mode = mode
                self._clear_batch()
                self._reset_trusted_state()
                self.app.save()
            return "OK - mesh clock mode %s" % tokens[1]
        if cmd == "timeout":
            tok = tokens[1] if len(tokens) > 1 else None
            if not _all_digits(tok):
                return ERR_USAGE
            hours = int(tok, 10)
            if not (1 <= hours <= 168):
                return ERR_RANGE
            if len(tokens) > 2:
                return ERR_USAGE
            if hours != self.timeout_h:
                self.timeout_h = hours
                self._reset_trusted_state()
                self.app.save()
            return "OK - mesh clock timeout %dh" % hours
        if cmd == "stats":
            if len(tokens) > 1:
                return ERR_USAGE
            if self._stats is None:
                return "none"
            med, lo, hi, inl = self._stats
            return "median=%ss range=%ss/%ss inliers=%d" % (
                _signed_str(med), _signed_str(lo), _signed_str(hi), inl,
            )
        if cmd == "trusted":
            return self._trusted_cli(tokens[1:])
        return ERR_USAGE

    def _trusted_cli(self, tokens):
        if not tokens:
            return ERR_USAGE
        sub = tokens[0]
        if sub == "add":
            tok = tokens[1] if len(tokens) > 1 else None
            if tok is None:
                return ERR_USAGE
            try:
                pub = bytes.fromhex(tok)
            except Exception:
                return ERR_VALUE
            if len(tok) != 64 or len(pub) != 32:
                return ERR_VALUE
            if len(tokens) > 2:
                return ERR_USAGE
            if pub in self.trusted:
                return ERR_EXISTS
            if len(self.trusted) >= 3:
                return ERR_FULL
            self.trusted.append(pub)
            self._reset_trusted_state()
            self.app.save()
            return "OK - mesh clock trusted added"
        if sub == "del":
            tok = tokens[1] if len(tokens) > 1 else None
            v = _parse_int_range(tok, 0, 255)
            if v is None or len(tokens) > 2:
                return ERR_USAGE
            if not self.trusted:
                return ERR_NOT_FOUND
            if v >= len(self.trusted):
                return ERR_RANGE
            del self.trusted[v]
            self._reset_trusted_state()
            self.app.save()
            return "OK - mesh clock trusted deleted %d" % v
        if sub == "clear":
            if len(tokens) > 1:
                return ERR_USAGE
            if self.trusted:
                self.trusted = []
                self._reset_trusted_state()
                self.app.save()
            return "OK - mesh clock trusted cleared"
        if sub == "list":
            start = 0
            if len(tokens) > 1:
                if not _all_digits(tokens[1]) or len(tokens) > 2:
                    return ERR_USAGE
                start = int(tokens[1], 10)
            if not self.trusted:
                return "no trusted keys"
            if start >= len(self.trusted):
                return ERR_RANGE
            out = ""
            i = start
            while i < len(self.trusted):
                entry = "%s%d:%s" % ("" if i == start else " ", i, self.trusted[i].hex())
                if len(out) + len(entry) + 10 > 160:
                    break
                out += entry
                i += 1
            if i < len(self.trusted):
                out += "; next=%d" % i
            return out
        return ERR_USAGE

# -- Ham mode (fork HamMode.cpp) ----------------------------------------------
#
# State, CLI, traffic classification and the station-ID advert timer are
# implemented here. Per-packet TX power switching needs kernel per-packet
# power support (queued forwards never reach Python), so it is the one ham
# piece still pending in mcmpy core; until then traffic transmits at the
# normal set tx power and stats count classifications at the TX observer.

HAM_ID_INTERVAL_MS = 600000
HAM_ID_SEND_DELAY_MS = 1500


def _is_ascii_alnum_byte(b):
    return 48 <= b <= 57 or 65 <= b <= 90 or 97 <= b <= 122


class HamMode:
    def __init__(self, app):
        self.app = app
        self.enabled = False
        self.ham_dbm = 20
        self.callsign = ""
        self.tags = []  # slots, None = hole, entries keep leading '#'
        self.n_public = 0
        self.n_private = 0
        self.was_active = False
        self.next_id_at_ms = 0

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "ham_dbm": int(self.ham_dbm),
            "callsign": self.callsign,
            "tags": [t for t in self.tags if t],
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        try:
            enabled = bool(data.get("enabled", False))
            ham_dbm = int(data.get("ham_dbm", 20))
            callsign = str(data.get("callsign", "") or "")
            tags_in = data.get("tags", []) or []
            if not (-9 <= ham_dbm <= 30):
                raise ValueError("dbm")
            if callsign and not (3 <= len(callsign) <= 15) or any(c.isspace() for c in callsign):
                raise ValueError("callsign")
            tags = []
            for t in tags_in:
                t = str(t)
                if not t.startswith("#") or not (2 <= len(t) <= 15) or any(c.isspace() for c in t):
                    raise ValueError("tag")
                tags.append(t)
            if len(tags) > 8:
                raise ValueError("tags")
        except Exception:
            return
        self.enabled = enabled
        self.ham_dbm = ham_dbm
        self.callsign = callsign.upper()
        self.tags = tags

    def _present_tags(self):
        return [t for t in self.tags if t]

    def active(self):
        if not self.enabled or not self.callsign:
            return False
        rt = self.app.runtime
        name = self.app.node.name() or ""
        budget = 23 if int(getattr(rt, "advert_loc_policy", 0)) else 31
        data = name.encode("utf-8", "ignore")[:budget].lower()
        call = self.callsign.lower().encode("utf-8", "ignore")
        start = 0
        while True:
            idx = data.find(call, start)
            if idx < 0:
                return False
            before_ok = idx == 0 or not _is_ascii_alnum_byte(data[idx - 1])
            after = idx + len(call)
            after_ok = after >= len(data) or not _is_ascii_alnum_byte(data[after])
            if before_ok and after_ok:
                return True
            start = idx + 1

    def classify(self, payload_type, payload):
        """True when this traffic is public (ham power in the fork)."""
        if payload_type in (PAYLOAD_ADVERT, PAYLOAD_ACK, PAYLOAD_TRACE, PAYLOAD_CONTROL):
            return True
        if payload_type == PAYLOAD_MULTIPART:
            return len(payload) >= 1 and (payload[0] & 0x0F) == PAYLOAD_ACK
        if payload_type in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA) and len(payload) >= 19:
            secrets = [PUBLIC_PSK]
            for tag in self._present_tags():
                secrets.append(hashlib.sha256(tag.encode()).digest()[:16])
            for secret in secrets:
                if hashlib.sha256(secret).digest()[0] != payload[0]:
                    continue
                try:
                    dec = self.app.runtime.backend.mac_then_decrypt(
                        _channel_secret32(secret), bytes(payload[1:])
                    )
                except Exception:
                    dec = None
                if dec:
                    return True
            return False
        return False

    def note_tx(self, pkt):
        if pkt.payload_type == PAYLOAD_ADVERT and self.was_active:
            try:
                if bytes(pkt.payload[:32]) == bytes(self.app.runtime.pubkey):
                    self.next_id_at_ms = int(pkt.timestamp_ms) + HAM_ID_INTERVAL_MS - HAM_ID_SEND_DELAY_MS
            except Exception:
                pass
        if not self.was_active:
            return
        if self.classify(pkt.payload_type, pkt.payload):
            self.n_public += 1
        else:
            self.n_private += 1

    def seconds_to_id(self, now_ms):
        if not self.was_active or not self.next_id_at_ms:
            return 0
        rem = self.next_id_at_ms - int(now_ms)
        return rem // 1000 if rem > 0 else 0

    def loop(self, now_ms):
        now_ms = int(now_ms)
        act = self.active()
        if act and not self.was_active:
            self.was_active = True
            self.next_id_at_ms = now_ms
        elif not act and self.was_active:
            self.was_active = False
            self.next_id_at_ms = 0
        if act and self.next_id_at_ms and now_ms >= self.next_id_at_ms:
            self.next_id_at_ms = 0
            try:
                self.app.runtime.after(
                    HAM_ID_SEND_DELAY_MS / 1000.0,
                    lambda: self.app.node.send_advert(flood=False),
                )
            except Exception:
                pass

    def _status_text(self, now_ms):
        if not self.enabled:
            return "off - all packets use normal tx power"
        if not self.callsign:
            return "waiting - no callsign"
        if not self.active():
            return "waiting - node name must include %s" % self.callsign
        normal = int(getattr(self.app.runtime, "tx_power", 0) or 0)
        return "on - call %s, ham tx %d, set tx %d, tags %d, next ID %ds" % (
            self.callsign,
            self.ham_dbm,
            normal,
            len(self._present_tags()),
            self.seconds_to_id(now_ms),
        )

    def execute(self, tokens, now_ms):
        if not tokens or tokens[0] == "status":
            if len(tokens) > 1:
                return ERR_USAGE
            return self._status_text(now_ms)
        cmd = tokens[0]
        if cmd in ("on", "off"):
            if len(tokens) > 1:
                return ERR_USAGE
            self.enabled = cmd == "on"
            self.app.save()
            return "OK - ham %s" % cmd
        if cmd == "callsign":
            if len(tokens) == 1:
                return ("callsign is %s" % self.callsign) if self.callsign else "no callsign set"
            if len(tokens) > 2:
                return ERR_USAGE
            value = tokens[1]
            if not (3 <= len(value) <= 15) or any(c.isspace() for c in value):
                return ERR_NAME
            self.callsign = value.upper()
            self.app.save()
            out = "OK - callsign set to %s" % self.callsign
            if len((self.app.node.name() or "").encode("utf-8", "ignore")) > 23:
                out += "; warning: name over 23 bytes may be cut from adverts with lat/lon"
            return out
        if cmd == "tx":
            if len(tokens) == 1:
                return "ham tx is %d dBm" % self.ham_dbm
            v = _parse_int_range(tokens[1], -9, 30)
            if v is None:
                return ERR_RANGE
            if len(tokens) > 2:
                return ERR_USAGE
            self.ham_dbm = v
            self.app.save()
            return "OK - ham tx set to %d dBm" % v
        if cmd == "channel" or cmd == "channels":
            if cmd == "channels":
                if len(tokens) > 1:
                    return ERR_USAGE
                return "Public" + "".join(", %s" % t for t in self._present_tags())
            if len(tokens) == 1 or tokens[1] == "list":
                if len(tokens) > 2:
                    return ERR_USAGE
                return "Public" + "".join(", %s" % t for t in self._present_tags())
            if tokens[1] == "add":
                if len(tokens) != 3:
                    return ERR_USAGE
                return self._channel_add(tokens[2])
            if tokens[1] == "remove":
                if len(tokens) != 3:
                    return ERR_USAGE
                return self._channel_remove(tokens[2])
            return ERR_USAGE
        if cmd == "stats":
            if len(tokens) > 1:
                return ERR_USAGE
            normal = int(getattr(self.app.runtime, "tx_power", 0) or 0)
            return "%d public, %d private; applied %d dBm; next ID %ds" % (
                self.n_public,
                self.n_private,
                normal,
                self.seconds_to_id(now_ms),
            )
        return ERR_USAGE

    def _norm_tag(self, token):
        name = token if token.startswith("#") else "#" + token
        if not (2 <= len(name) <= 15) or any(c.isspace() for c in name):
            return None
        return name

    def _channel_add(self, token):
        name = self._norm_tag(token)
        if name is None:
            return ERR_NAME
        if name in self._present_tags():
            return ERR_EXISTS
        if len(self._present_tags()) >= 8:
            return ERR_FULL
        for i, t in enumerate(self.tags):
            if t is None:
                self.tags[i] = name
                break
        else:
            self.tags.append(name)
        self.app.save()
        return "OK - %s now uses ham power" % name

    def _channel_remove(self, token):
        name = self._norm_tag(token)
        if name is None:
            return ERR_NAME
        for i, t in enumerate(self.tags):
            if t == name:
                self.tags[i] = None
                self.app.save()
                return "OK - %s removed" % name
        return ERR_NOT_FOUND

# -- Fleet manager (fork FleetManager.cpp / CliScript.cpp) --------------------

FLEET_CHANNEL_NAME = "mcmpy-fleet"
_FLEET_ERROR_PREFIXES = (
    "Err", "ERR", "err", "Unknown command", "unknown config: ",
    "Board not supported", "Bridge not supported", "can't find custom var",
    "Can't find GPS", "gps provider not found", "gps toggle not found",
    "no custom var", "No extra SF configured", "Invalid extra SF config",
)


def _fleet_token_ok(text, max_len):
    if not (1 <= len(text) <= max_len):
        return False
    for c in text:
        o = ord(c)
        if 48 <= o <= 57 or 65 <= o <= 90 or 97 <= o <= 122 or c in "._-":
            continue
        return False
    return True


def _fleet_key_hash(key):
    return hashlib.sha256(key.encode()).digest()[:8]


def _fleet_error_reply(reply):
    if not reply:
        return False
    for prefix in _FLEET_ERROR_PREFIXES:
        if reply.startswith(prefix):
            return True
    return False


class FleetManager:
    """Keyed-channel group scripts executed with deferred CLI privilege."""

    def __init__(self, app):
        self.app = app
        self.enabled = False
        self.psk = b""
        self.tags = []
        self.reply_window_ms = 15000
        self._registered_name = None
        self._queue = []
        self._sched = []
        self._replies = []
        self._seen = []  # key hashes, oldest first, cap 32
        self._cancel_pending = False
        self.ran = 0
        self.dup = 0
        self.noid = 0
        self.refused = 0
        self.badline = 0
        self.offered = 0
        self.matched = 0
        self.rtx = 0

    @property
    def chan_hash(self):
        if not self.psk:
            return None
        return hashlib.sha256(self.psk).digest()[0]

    def to_dict(self):
        return {
            "enabled": bool(self.enabled),
            "psk": self.psk.hex(),
            "tags": list(self.tags),
            "reply_window_ms": int(self.reply_window_ms),
        }

    def from_dict(self, data):
        if not isinstance(data, dict):
            return
        self.enabled = bool(data.get("enabled", False))
        try:
            psk = bytes.fromhex(str(data.get("psk", "") or ""))
        except Exception:
            psk = b""
        if len(psk) in (16, 32):
            self.psk = psk
        tags = data.get("tags", []) or []
        self.tags = [str(t) for t in tags if _fleet_token_ok(str(t), 16)][:8]
        try:
            window = int(data.get("reply_window_ms", 15000) or 0)
        except Exception:
            window = 0
        self.reply_window_ms = window if 1 <= window <= 600000 else 15000

    def register_channel(self):
        if not self.psk:
            return
        self._registered_name = self.app.register_aux_channel(FLEET_CHANNEL_NAME, self.psk)
        self.app.fleet_channel_name = self._registered_name

    def _unregister_channel(self):
        if self._registered_name:
            self.app.unregister_aux_channel(self._registered_name)
            self._registered_name = None
            self.app.fleet_channel_name = None

    def send_alert(self, body):
        if not self.enabled or not self.psk or not self._registered_name:
            return False
        try:
            result = self.app.runtime.send_channel_message(
                self._registered_name, body, sender_name=self.app.node.name()
            )
        except Exception:
            return False
        return bool(result is not None and getattr(result, "success", False))

    # -- seen ring ------------------------------------------------------------

    def _is_seen(self, key):
        return _fleet_key_hash(key) in self._seen

    def _mark_seen(self, key):
        h = _fleet_key_hash(key)
        self._seen.append(h)
        if len(self._seen) > 32:
            del self._seen[0]

    # -- script parsing ---------------------------------------------------------

    def _parse_script(self, text):
        """Returns (status, job) with status ok/noid/refused."""
        if len(text.encode("utf-8", "replace")) > 184:
            return "noid", None
        lines = [ln.rstrip("\r") for ln in text.split("\n")]
        if not lines or not lines[0].startswith("!id "):
            return "noid", None
        key = lines[0][4:]
        if not _fleet_token_ok(key, 32):
            return "refused", None
        tags = None
        ack_mode = None
        at = None
        seen_directives = set()
        idx = 1
        body_idx = len(lines)
        while idx < len(lines):
            line = lines[idx]
            if line == "" or line.startswith("#"):
                idx += 1
                continue
            if not line.startswith("!"):
                body_idx = idx
                break
            rest_all = line[1:]
            if " " in rest_all:
                verb, rest = rest_all.split(" ", 1)
            else:
                verb, rest = rest_all, ""
            if verb not in ("tags", "ack", "at"):
                return "refused", None
            if verb in seen_directives:
                return "refused", None
            seen_directives.add(verb)
            if verb == "tags":
                if not rest:
                    return "refused", None
                items = rest.split(",")
                if len(items) > 8:
                    return "refused", None
                for item in items:
                    if not _fleet_token_ok(item, 16):
                        return "refused", None
                tags = items
            elif verb == "ack":
                if rest == "":
                    ack_mode = "always"
                elif rest == "err":
                    ack_mode = "err"
                else:
                    return "refused", None
            else:  # at
                if len(rest) != 10 or not _all_digits(rest):
                    return "refused", None
                at = int(rest, 10)
                if at > 0xFFFFFFFF:
                    return "refused", None
            idx += 1
        for line in lines[body_idx:]:
            if line == "" or line.startswith("#"):
                continue
            if line.startswith("!"):
                rest_all = line[1:]
                if " " in rest_all:
                    verb, rest = rest_all.split(" ", 1)
                else:
                    verb, rest = rest_all, ""
                if verb != "delay":
                    return "refused", None
                parts = rest.split()
                if len(parts) != 1 or _parse_int_range(parts[0], 1, 300000) is None:
                    return "refused", None
        job = {
            "lines": lines,
            "key": key,
            "ack": ack_mode,
            "tags": tags,
            "at": at,
            "idx": body_idx,
            "sleeping_until": 0,
            "ran_count": 0,
            "last_reply": "",
            "first_err": None,
        }
        return "ok", job

    def on_message(self, msg):
        if not self.enabled or not self.psk or not self._registered_name:
            return
        if getattr(msg, "kind", None) != "channel":
            return
        if getattr(msg, "channel_name", None) != self._registered_name:
            return
        if int(getattr(msg, "txt_type", 0)) != 0:
            return
        status, job = self._parse_script(msg.text or "")
        if status == "noid":
            self.noid += 1
            return
        if status != "ok":
            self.refused += 1
            return
        self.offered += 1
        if job["tags"] is not None and not any(t in self.tags for t in job["tags"]):
            return
        self.matched += 1
        for other in self._queue + self._sched:
            if other["key"] == job["key"]:
                self.dup += 1
                return
        if job["at"] is not None:
            if self._is_seen(job["key"]):
                self.dup += 1
                return
            now_epoch = int(self.app.runtime.now_seconds()) & 0xFFFFFFFF
            if now_epoch < 1735689600:
                self.refused += 1
                return
            if _s32(now_epoch - job["at"]) > 300:
                self.refused += 1
                return
            if len(self._sched) >= 2:
                self.refused += 1
                return
            self._sched.append(job)
            self._mark_seen(job["key"])
            return
        if self._is_seen(job["key"]):
            self.dup += 1
            return
        if len(self._queue) >= 2:
            self.refused += 1
            return
        self._queue.append(job)
        self._mark_seen(job["key"])

    # -- deferred execution ---------------------------------------------------

    def note_heard(self, pkt):
        if pkt.hops == 0:
            return
        content_hash = hashlib.sha256(bytes((pkt.payload_type & 0xFF,)) + pkt.payload).digest()[:8]
        for entry in list(self._replies):
            if entry["awaiting"] and entry["sent_hash"] == content_hash:
                self._replies.remove(entry)

    def run_scripts(self, now_ms):
        now_ms = int(now_ms)
        if self._cancel_pending:
            self._cancel_pending = False
            self._queue = []
            self._sched = []
            self._replies = []
            return
        now_epoch = int(self.app.runtime.now_seconds()) & 0xFFFFFFFF
        for job in list(self._sched):
            if _s32(now_epoch - job["at"]) >= 0:
                if len(self._queue) >= 2:
                    break
                self._sched.remove(job)
                self._queue.append(job)
        if self._queue:
            self._run_head(now_ms)
        self._service_replies(now_ms)

    def _run_head(self, now_ms):
        job = self._queue[0]
        if job["sleeping_until"] and now_ms < job["sleeping_until"]:
            return
        job["sleeping_until"] = 0
        lines = job["lines"]
        while job["idx"] < len(lines):
            line = lines[job["idx"]]
            if line == "" or line.startswith("#"):
                job["idx"] += 1
                continue
            if line.startswith("!"):
                rest = line[1:].split(" ", 1)[1] if " " in line[1:] else ""
                delay = _parse_int_range(rest.strip(), 1, 300000) or 0
                job["idx"] += 1
                job["sleeping_until"] = now_ms + delay
                return
            if len(line.encode("utf-8", "replace")) >= 160:
                self.badline += 1
                job["idx"] += 1
                continue
            reply = self.app.execute_cli(line)
            job["ran_count"] += 1
            job["last_reply"] = reply or ""
            if job["first_err"] is None and _fleet_error_reply(reply):
                job["first_err"] = reply
            job["idx"] += 1
        self._queue.pop(0)
        self.ran += 1
        self._schedule_ack(job, now_ms)

    def _summary(self, job):
        if job["ran_count"] == 1:
            return job["last_reply"]
        if job["first_err"] is not None:
            return "ran %d; err: %s" % (job["ran_count"], job["first_err"])
        return "ran %d ok" % job["ran_count"]

    def _schedule_ack(self, job, now_ms):
        ack_mode = job["ack"]
        if ack_mode is None:
            return
        if ack_mode == "err" and job["first_err"] is None:
            return
        if len(self._replies) >= 2:
            self.refused += 1
            return
        try:
            jitter = random.getrandbits(20) % self.reply_window_ms if self.reply_window_ms > 0 else 0
        except Exception:
            jitter = 0
        self._replies.append(
            {
                "key": job["key"],
                "summary": self._summary(job),
                "deadline": now_ms + jitter,
                "awaiting": False,
                "sent_hash": b"",
                "attempts": 0,
                "frozen_ts": None,
                "frozen_sender": None,
                "body": None,
            }
        )

    def _compose_reply(self, entry):
        name = entry["frozen_sender"]
        prefix = "%s: " % name
        budget = 168 - 5 - len(prefix.encode("utf-8", "replace"))
        key_line = entry["key"] + "\n"
        room = budget - len(key_line.encode("utf-8", "replace"))
        summary = entry["summary"]
        if room < 3:
            room = 3
        if len(summary.encode("utf-8", "replace")) > room:
            summary = summary[: room - 3] + "..."
        return key_line + summary

    def _service_replies(self, now_ms):
        for entry in list(self._replies):
            if now_ms < entry["deadline"]:
                continue
            if not self._registered_name:
                continue
            if entry["frozen_sender"] is None:
                entry["frozen_sender"] = (self.app.node.name() or "")[:31]
                entry["frozen_ts"] = int(self.app.runtime.now_seconds()) & 0xFFFFFFFF
                entry["body"] = self._compose_reply(entry)
            try:
                result = self.app.runtime.send_channel_message(
                    self._registered_name,
                    entry["body"],
                    sender_name=entry["frozen_sender"],
                    timestamp=entry["frozen_ts"],
                )
            except Exception:
                result = None
            success = bool(result is not None and getattr(result, "success", False))
            if not entry["awaiting"]:
                if success:
                    payload = getattr(result, "payload", b"") or b""
                    entry["sent_hash"] = hashlib.sha256(
                        bytes((PAYLOAD_GRP_TXT,)) + bytes(payload)
                    ).digest()[:8]
                    entry["awaiting"] = True
                    entry["attempts"] = 0
                    entry["deadline"] = now_ms + 5000
                else:
                    entry["attempts"] += 1
                    if entry["attempts"] >= 3:
                        self.refused += 1
                        self._replies.remove(entry)
                    else:
                        entry["deadline"] = now_ms + 1000
            else:
                if success:
                    self.rtx += 1
                    self._replies.remove(entry)
                else:
                    entry["attempts"] += 1
                    if entry["attempts"] >= 3:
                        self._replies.remove(entry)
                    else:
                        entry["deadline"] = now_ms + 1000

    # -- CLI --------------------------------------------------------------------

    def _status_text(self):
        chan = "h=%02X" % self.chan_hash if self.psk else "-"
        ackq = sum(1 for e in self._replies if not e["awaiting"])
        await_n = sum(1 for e in self._replies if e["awaiting"])
        out = (
            "%s, chan %s, tags %d/8; scripts ran:%d dup:%d noid:%d refused:%d; "
            "pending %d/2; sched %d/2; seen %d/32; ackq %d await %d rtx %d; badline %d; crowded 0"
            % (
                "on" if self.enabled else "off",
                chan,
                len(self.tags),
                self.ran,
                self.dup,
                self.noid,
                self.refused,
                len(self._queue),
                len(self._sched),
                min(len(self._seen), 32),
                ackq,
                await_n,
                self.rtx,
                self.badline,
            )
        )
        if len(out) > 157:
            out = out[:154] + "..."
        return out

    def execute(self, tokens):
        if not tokens:
            return self._status_text()
        cmd = tokens[0]
        if cmd in ("on", "off"):
            if len(tokens) > 1:
                return ERR_USAGE
            on = cmd == "on"
            if on != self.enabled:
                self.enabled = on
                if not on:
                    self._cancel_pending = True
                self.app.save()
            return "OK - fleet %s" % cmd
        if cmd == "chan":
            if len(tokens) >= 2 and tokens[1] == "set":
                if len(tokens) != 3:
                    return ERR_USAGE
                spec = tokens[2]
                if len(spec) not in (32, 64):
                    return ERR_PSK
                try:
                    psk = bytes.fromhex(spec)
                except Exception:
                    return ERR_PSK
                self._unregister_channel()
                self.psk = psk
                self.register_channel()
                self.app.save()
                return "OK - fleet channel set h=%02X (PSK holder = admin)" % self.chan_hash
            if len(tokens) >= 2 and tokens[1] == "clear":
                if len(tokens) > 2:
                    return ERR_USAGE
                self._unregister_channel()
                self.psk = b""
                self._cancel_pending = True
                self.app.save()
                return "OK - fleet channel cleared"
            return ERR_USAGE
        if cmd == "tag":
            return self._tag_cli(tokens[1:])
        if cmd == "reply":
            if len(tokens) == 1:
                return "reply window %ds" % (self.reply_window_ms // 1000)
            v = _parse_int_range(tokens[1], 1, 600)
            if v is None:
                return ERR_RANGE
            if len(tokens) > 2:
                return ERR_USAGE
            self.reply_window_ms = v * 1000
            self.app.save()
            return "OK - reply window %ds" % v
        if cmd == "seen":
            if len(tokens) == 1:
                return "seen %d/32" % min(len(self._seen), 32)
            if len(tokens) > 2:
                return ERR_USAGE
            if self._is_seen(tokens[1]):
                return "OK - key %s seen" % tokens[1]
            return ERR_NOT_FOUND
        if cmd == "forget":
            if len(tokens) != 2:
                return ERR_USAGE
            if tokens[1] == "all":
                self._seen = []
                return "OK - seen table cleared"
            h = _fleet_key_hash(tokens[1])
            if h in self._seen:
                self._seen.remove(h)
                return "OK - key forgotten"
            return ERR_NOT_FOUND
        return ERR_USAGE

    def _tag_cli(self, tokens):
        if not tokens or tokens[0] == "list":
            if len(tokens) > 1:
                return ERR_USAGE
            if not self.tags:
                return "tags: (none) - broadcast scripts only"
            return "tags: " + " ".join(self.tags)
        sub = tokens[0]
        if sub == "add":
            if len(tokens) != 2:
                return ERR_USAGE
            tag = tokens[1]
            if not _fleet_token_ok(tag, 16):
                return ERR_NAME
            if tag in self.tags:
                return "OK - tag %s already set (%d/8)" % (tag, len(self.tags))
            if len(self.tags) >= 8:
                return ERR_FULL
            self.tags.append(tag)
            self.app.save()
            return "OK - tag %s added (%d/8)" % (tag, len(self.tags))
        if sub == "del":
            if len(tokens) != 2:
                return ERR_USAGE
            if tokens[1] in self.tags:
                self.tags.remove(tokens[1])
                self.app.save()
                return "OK - tag %s deleted" % tokens[1]
            return ERR_NOT_FOUND
        if sub == "clear":
            if len(tokens) > 1:
                return ERR_USAGE
            self.tags = []
            self.app.save()
            return "OK - tags cleared"
        return ERR_USAGE

# -- App glue: public-SDK wiring (gate, handlers, CLI commands, storage) -----


class ForkRepeaterApp:
    def __init__(self, node, features_path=None):
        self.node = node
        self.runtime = node.runtime
        self.fleet_channel_name = None
        if features_path is None:
            try:
                features_path = config_file_path(node.config().path, "features.json")
            except Exception:
                features_path = "features.json"
            if not features_path:
                features_path = "features.json"
        self.features_path = features_path
        self._features = self._load_features()

        self.filter = PacketFilter()
        self.filter.find_region = self._filter_find_region
        self.filter.on_chan_add = self._filter_chan_add
        self.filter.on_chan_del = self._filter_chan_del
        self.filter.on_change = self.save
        self.filter.from_dict(self._features.get("filter", {}))
        for chan in self.filter.channels:
            self._filter_chan_add(chan["name"], chan["psk"])

        self.battery = BatteryGate()
        self.battery.from_dict(self._features.get("battery", {}))

        self.bot = ChatBot(self)
        self.bot.from_dict(self._features.get("bot", {}))
        self.bot.register_channel()

        self.meshclock = MeshClockSync(self)
        self.meshclock.from_dict(self._features.get("clock", {}))

        self.ham = HamMode(self)
        self.ham.from_dict(self._features.get("ham", {}))

        self.fleet = FleetManager(self)
        self.fleet.from_dict(self._features.get("fleet", {}))
        self.fleet.register_channel()

        node.gate("forward", self._forward_gate, budget_ms=50)
        node.on("message", self._on_message)
        node.on("advert", self._on_advert)
        node.on("tx", self._on_tx)
        mesh.every(0.25, self._tick)
        self._register_commands()

    # -- storage --------------------------------------------------------------

    def _load_features(self):
        try:
            if not _storage._exists(self.features_path):
                return {}
            data = json.loads(_storage.read_file(self.features_path).decode())
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def save(self):
        self._features["filter"] = self.filter.to_dict()
        self._features["battery"] = self.battery.to_dict()
        self._features["bot"] = self.bot.to_dict()
        self._features["clock"] = self.meshclock.to_dict()
        self._features["ham"] = self.ham.to_dict()
        self._features["fleet"] = self.fleet.to_dict()
        try:
            _storage.atomic_write(
                self.features_path, json.dumps(self._features).encode() + b"\n"
            )
        except Exception:
            pass

    # -- channel helpers --------------------------------------------------------

    def register_aux_channel(self, name, psk):
        try:
            if self.runtime.channel(name) is not None:
                return name
            self.node.add_channel(name, psk=psk)
            return name
        except Exception:
            return None

    def unregister_aux_channel(self, name):
        try:
            if self.runtime.channel(name) is not None:
                self.node.remove_channel(name)
        except Exception:
            pass

    def _filter_find_region(self, token):
        server = getattr(self.node, "server", None)
        if server is not None:
            return server._find_region(token)
        return None

    def _filter_chan_add(self, name, psk_hex):
        psk = channel_psk(name, psk_hex)
        if psk is not None:
            self.register_aux_channel(name, psk)

    def _filter_chan_del(self, name):
        self.unregister_aux_channel(name)

    # -- privileged CLI executor (fleet scripts) --------------------------------

    def execute_cli(self, line):
        server = getattr(self.node, "server", None)
        if server is not None:
            out = server.execute_cli(line, 0)
            if out != "Unknown command":
                return out or ""
        return self.node.run_command(line)

    def set_clock(self, epoch):
        server = getattr(self.node, "server", None)
        if server is not None and hasattr(server, "_set_clock"):
            server._set_clock(epoch)
            return
        mesh.clock.set_unix(epoch)
        self.runtime.time_offset = 0

    # -- forward gate -------------------------------------------------------------

    def _is_fleet_packet(self, pkt):
        return bool(
            self.fleet_channel_name
            and pkt.payload_type in (PAYLOAD_GRP_TXT, PAYLOAD_GRP_DATA)
            and pkt.channel == self.fleet_channel_name
        )

    def _kernel_blocked(self, pkt):
        rt = self.runtime
        if not getattr(rt, "_forwarding_enabled", True):
            return True
        if not pkt.is_flood:
            return False
        count = pkt.hops
        if count >= int(getattr(rt, "flood_max", 64)):
            return True
        unscoped = int(getattr(rt, "flood_max_unscoped", 64))
        if pkt.route == ROUTE_FLOOD and count >= unscoped:
            return True
        if (
            pkt.route == ROUTE_TRANSPORT_FLOOD
            and len(pkt.transport) >= 2
            and pkt.transport[0] == 0
            and pkt.transport[1] == 0
            and count >= unscoped
        ):
            return True
        if pkt.payload_type == PAYLOAD_ADVERT and count >= int(getattr(rt, "flood_max_advert", 8)):
            return True
        loop_mode = int(getattr(rt, "loop_detect", 1))
        if loop_mode:
            maximums = {1: (0, 4, 2, 1), 2: (0, 2, 1, 1), 3: (0, 1, 1, 1)}.get(loop_mode, (0, 4, 2, 1))
            hs = pkt.path_hash_size
            if 1 <= hs <= 3:
                own = 0
                pub = bytes(rt.pubkey)
                for tok in pkt.path_tokens():
                    if tok == pub[:hs]:
                        own += 1
                if own >= maximums[hs]:
                    return True
        return False

    def _forward_gate(self, pkt):
        pf = self.filter
        now_ms = int(pkt.timestamp_ms)
        try:
            pf.deadpair.note_reply(pkt, now_ms)
            self.fleet.note_heard(pkt)
        except Exception:
            pass
        if self.battery.is_suspended and not self._is_fleet_packet(pkt):
            self.battery.check_forward()
            return False
        try:
            airtime = self.runtime.airtime_ms(len(pkt.raw))
        except Exception:
            airtime = 0
        decision = pf.evaluate(pkt, now_ms, airtime)
        spam_score = None
        if (
            pf.spam.mode != pf.spam.MODE_OFF
            and pkt.payload_type == PAYLOAD_GRP_TXT
            and pkt.channel is not None
        ):
            first_hop = pkt.path[0] if (pkt.is_flood and pkt.hops > 0 and pkt.path) else 0
            try:
                spam_score = pf.spam.evaluate(
                    pkt.sender or "",
                    pkt.text or "",
                    first_hop,
                    pkt.channel_hash or 0,
                    now_ms // 1000,
                )
            except Exception:
                spam_score = None
        if decision == "drop":
            return False
        if decision is None and spam_score is not None and pf.spam.should_drop(spam_score):
            pf.spam.dropped += 1
            pf.air_saved_ms += int(airtime)
            return False
        blocked = None
        if pkt.payload_type == PAYLOAD_ADVERT and pkt.is_flood and pf.advert_window_h:
            blocked = self._kernel_blocked(pkt)
            if not blocked and not pf.advert_admit(pkt, now_ms):
                pf.bill_limiter_drop(airtime)
                return False
        if pkt.payload_type in (PAYLOAD_REQ, PAYLOAD_ANON_REQ):
            if blocked is None:
                blocked = self._kernel_blocked(pkt)
            if not blocked:
                try:
                    admitted = pf.deadpair.check_request(pkt, now_ms, bytes(self.runtime.pubkey)[0])
                except Exception:
                    admitted = True
                if not admitted:
                    pf.air_saved_ms += int(airtime)
                    return False
        try:
            self.bot.on_forward(pkt)
        except Exception:
            pass
        return None

    # -- handlers -----------------------------------------------------------------

    def _on_message(self, msg):
        try:
            self.fleet.on_message(msg)
        except Exception:
            pass

    def _on_advert(self, adv):
        try:
            self.meshclock.on_advert(adv)
        except Exception:
            pass

    def _on_tx(self, pkt):
        try:
            self.ham.note_tx(pkt)
        except Exception:
            pass

    def _tick(self):
        rt = self.runtime
        try:
            transition = self.battery.loop(rt.now_ms, lambda: int(rt.battery_mv))
        except Exception:
            transition = None
        if transition is not None:
            suspended, mv = transition
            body = ("BATT SUSPEND %dmV" if suspended else "BATT RESUME %dmV") % mv
            try:
                self.fleet.send_alert(body)
            except Exception:
                pass
        try:
            self.meshclock.loop(rt.now_ms)
        except Exception:
            pass
        try:
            self.ham.loop(rt.now_ms)
        except Exception:
            pass
        try:
            self.fleet.run_scripts(rt.now_ms)
        except Exception:
            pass

    # -- battery CLI ----------------------------------------------------------------

    def _battery_command(self, rest):
        tokens = split_cli_tokens(rest) if rest else []
        if tokens is None:
            return "Err - usage"
        gate = self.battery
        if not tokens:
            try:
                mv = int(self.runtime.battery_mv)
            except Exception:
                mv = 0
            return gate.status_text(mv)
        if tokens[0] == "off":
            if len(tokens) > 1:
                return "Err - usage"
            if gate.set_enabled(False):
                self.save()
            return "OK - battery gate off"

        def _mv(tok):
            if not _all_digits(tok):
                return None, "Err - usage"
            v = int(tok, 10)
            if v < 1 or v > 10000:
                return None, "Err - range"
            return v, None

        suspend, err = _mv(tokens[0])
        if err is not None:
            return err
        if len(tokens) == 1:
            resume = suspend + 200
            if resume > 10000:
                return "Err - range"
        else:
            resume, err = _mv(tokens[1])
            if err is not None:
                return err
            if resume <= suspend:
                return "Err - value"
        if len(tokens) > 2:
            return "Err - usage"
        if not gate.set_thresholds(suspend, resume):
            return "Err - value"
        self.save()
        return "OK - gate on; suspend <%dmV; resume >=%dmV" % (suspend, resume)

    # -- CLI commands -----------------------------------------------------------------

    def _register_commands(self):
        node = self.node

        @node.command("filter")
        def _filter_cmd(args):
            tokens = split_cli_tokens(args) if args else []
            if tokens is None:
                return "Err - usage"
            return self.filter.execute(tokens, self.runtime.now_ms)

        @node.command("battery")
        def _battery_cmd(args):
            return self._battery_command(args or "")

        @node.command("bot")
        def _bot_cmd(args):
            tokens = split_cli_tokens(args) if args else []
            if tokens is None:
                return "Err - usage"
            return self.bot.execute(tokens)

        @node.command("fleet")
        def _fleet_cmd(args):
            tokens = split_cli_tokens(args) if args else []
            if tokens is None:
                return "Err - usage"
            return self.fleet.execute(tokens)

        @node.command("ham")
        def _ham_cmd(args):
            tokens = split_cli_tokens(args) if args else []
            if tokens is None:
                return "Err - usage"
            return self.ham.execute(tokens, self.runtime.now_ms)

        @node.command("clock")
        def _clock_cmd(args):
            text = (args or "").strip()
            if text == "mesh" or text.startswith("mesh "):
                tokens = split_cli_tokens(text)
                if tokens is None:
                    return "Err - usage"
                return self.meshclock.execute(tokens[1:], self.runtime.now_ms)
            if text == "":
                return "%s - %s UTC" % (mesh.clock.hms()[:5], mesh.clock.dmy())
            if text == "sync":
                return "ERR: clock cannot go backwards"
            return "error: unknown command 'clock'"


def make_fork_repeater(name="repeater", features_path=None, **kwargs):
    node = mesh.Repeater(name, **kwargs)
    app = ForkRepeaterApp(node, features_path)
    node._fork_app = app
    return node


make_fork_repeater()
mesh.run()
