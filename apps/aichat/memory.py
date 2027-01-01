# Bounded conversation memory for the AI Chat app.
#
# The transcript keeps the newest channel messages across reboots up to a
# fixed entry and byte budget. The model maintains its own short private notes
# separately through the update_memory tool. Age labels are relative to the
# current boot; entries left from an earlier boot are marked "earlier".
try:
    import json
except ImportError:  # pragma: no cover - MicroPython
    import ujson as json

from mcmpy import storage

MAX_TRANSCRIPT_ENTRIES = 100
MAX_TRANSCRIPT_BYTES = 32768
MAX_MEMORY_CHARS = 1500
MAX_ENTRY_SENDER_CHARS = 64
MAX_ENTRY_TEXT_CHARS = 400


def truncate_chars(text, limit):
    if not isinstance(text, str):
        text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit]


def clean_prompt_line(text):
    value = str(text or "")
    out = []
    space = False
    for ch in value:
        code = ord(ch)
        if ch in "\r\n\t" or code < 32 or code == 127:
            space = True
            continue
        if ch == " ":
            space = True
            continue
        if space and out:
            out.append(" ")
        out.append(ch)
        space = False
    return "".join(out).strip()


def clean_notes(text):
    value = str(text or "")
    out = []
    for ch in value:
        code = ord(ch)
        if ch == "\r":
            continue
        if code == 0 or code == 127 or (code < 32 and ch not in "\n\t"):
            continue
        out.append(ch)
    return "".join(out).strip()


def age_label(age_s):
    if age_s is None:
        return "earlier"
    age = int(age_s)
    if age < 0:
        age = 0
    if age < 5:
        return "just now"
    if age < 60:
        return "%ds ago" % age
    if age < 3600:
        return "%dm ago" % (age // 60)
    if age < 86400:
        return "%dh ago" % (age // 3600)
    return "%dd ago" % (age // 86400)


def _entry_doc(entry):
    return {
        "sender": entry.get("sender", ""),
        "text": entry.get("text", ""),
        "from_bot": bool(entry.get("from_bot", False)),
        "uptime_s": int(entry.get("uptime_s", 0) or 0),
        "boot": entry.get("boot", ""),
    }


class ConversationMemory:
    """Persisted transcript entries and model-maintained private notes."""

    def __init__(self, path, boot_id):
        self.path = path
        self.boot_id = str(boot_id or "boot")
        self.notes = ""
        self.entries = []
        self._next_id = 1
        self.byte_size = 0
        self.last_error = ""
        self.load()

    def load(self):
        doc = storage.load_json(self.path, None)
        if not isinstance(doc, dict):
            doc = {}
        notes = doc.get("notes", "")
        if isinstance(notes, str):
            self.notes = truncate_chars(clean_notes(notes), MAX_MEMORY_CHARS)
        else:
            self.notes = ""
        loaded = []
        raw = doc.get("entries")
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                sender = item.get("sender", "")
                text = item.get("text", "")
                if not isinstance(sender, str) or not isinstance(text, str):
                    continue
                uptime_s = item.get("uptime_s", 0)
                if isinstance(uptime_s, bool) or not isinstance(uptime_s, int):
                    uptime_s = 0
                boot = item.get("boot", "")
                if not isinstance(boot, str):
                    boot = ""
                loaded.append({
                    "id": 0,
                    "sender": truncate_chars(sender, MAX_ENTRY_SENDER_CHARS),
                    "text": truncate_chars(text, MAX_ENTRY_TEXT_CHARS),
                    "from_bot": bool(item.get("from_bot", False)),
                    "uptime_s": max(0, uptime_s),
                    "boot": boot,
                })
        self.entries = loaded[-MAX_TRANSCRIPT_ENTRIES:]
        self._trim()
        self._reindex()
        self.byte_size = self._measure()

    def _reindex(self):
        next_id = 1
        for entry in self.entries:
            entry["id"] = next_id
            next_id += 1
        self._next_id = next_id

    def _document(self):
        return {
            "notes": self.notes,
            "entries": [_entry_doc(entry) for entry in self.entries],
        }

    def _measure(self):
        try:
            return len(json.dumps(self._document()).encode("utf-8")) + 1
        except Exception:
            return 0

    def _trim(self):
        while len(self.entries) > MAX_TRANSCRIPT_ENTRIES:
            self.entries.pop(0)
        while self.entries and self._measure() > MAX_TRANSCRIPT_BYTES:
            self.entries.pop(0)

    def save(self):
        self.byte_size = self._measure()
        try:
            storage.save_json(self.path, self._document())
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = str(exc)[:120]
            return False

    def append(self, sender, text, from_bot=False, now_s=0):
        entry = {
            "id": self._next_id,
            "sender": truncate_chars(clean_prompt_line(sender), MAX_ENTRY_SENDER_CHARS),
            "text": truncate_chars(clean_prompt_line(text), MAX_ENTRY_TEXT_CHARS),
            "from_bot": bool(from_bot),
            "uptime_s": max(0, int(now_s or 0)),
            "boot": self.boot_id,
        }
        self._next_id += 1
        self.entries.append(entry)
        self._trim()
        if self._next_id <= len(self.entries):
            self._reindex()
        self.save()
        return entry

    def set_notes(self, notes):
        if not isinstance(notes, str):
            return False
        self.notes = truncate_chars(clean_notes(notes), MAX_MEMORY_CHARS)
        return self.save()

    def clear(self):
        self.notes = ""
        self.entries = []
        self._next_id = 1
        return self.save()

    def age_seconds(self, entry, now_s):
        if entry.get("boot") != self.boot_id:
            return None
        return max(0, int(now_s) - int(entry.get("uptime_s", 0) or 0))

    def snapshot(self):
        return {
            "notes": self.notes,
            "notes_chars": len(self.notes),
            "notes_max": MAX_MEMORY_CHARS,
            "transcript_entries": len(self.entries),
            "transcript_bytes": self.byte_size,
            "transcript_max_entries": MAX_TRANSCRIPT_ENTRIES,
            "transcript_max_bytes": MAX_TRANSCRIPT_BYTES,
        }
