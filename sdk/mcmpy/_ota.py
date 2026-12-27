"""ESP32 A/B firmware OTA engine for manager mode.

Uses MicroPython's ``esp32.Partition`` API: writes are streamed into the
inactive OTA slot in 4 KiB blocks, verified against the package SHA-256, and
only then selected with ``set_boot()``.  The ESP-IDF bootloader keeps the old
slot until the frozen boot hook confirms a successful boot through
``mark_app_valid_cancel_rollback()``.
"""

import binascii
import hashlib

from . import _config
from . import _ota_format
from . import storage as _storage
from ._constants import VERSION

BLOCK_SIZE = 4096
ESP_IMAGE_MAGIC = 0xE9


def current_board_id():
    try:
        from . import boards

        profile = boards.embedded_profile()
        if profile and profile.get("id"):
            return str(profile["id"])
    except Exception:
        pass
    try:
        from . import radio

        return str(radio.status().get("board") or "")
    except Exception:
        return ""


class _Esp32OtaBackend:
    """Thin wrapper around MicroPython's esp32.Partition objects."""

    def __init__(self):
        self._ready = None
        self._esp32 = None
        self._running = None
        self._inactive = None
        self._running_label = ""
        self._inactive_label = ""
        self._sizes = {}

    def _init(self):
        if self._ready is not None:
            return self._ready
        try:
            import esp32

            running = esp32.Partition(esp32.Partition.RUNNING)
            rinfo = running.info()
            rlabel = str(rinfo[4])
            rsize = int(rinfo[3])
            inactive = running.get_next_update()
            iinfo = inactive.info()
            ilabel = str(iinfo[4])
            isize = int(iinfo[3])
            if (
                not rlabel
                or not ilabel
                or rlabel == ilabel
                or rsize <= 0
                or isize <= 0
            ):
                raise ValueError("no usable OTA slot pair")
            self._esp32 = esp32
            self._running = running
            self._inactive = inactive
            self._running_label = rlabel
            self._inactive_label = ilabel
            self._sizes = {rlabel: rsize, ilabel: isize}
            self._ready = True
        except Exception:
            self._ready = False
        return self._ready

    def available(self):
        return self._init()

    def running_label(self):
        return self._running_label if self._init() else ""

    def inactive_label(self):
        return self._inactive_label if self._init() else ""

    def slot_size(self, label):
        if not self._init():
            return 0
        if label in self._sizes:
            return self._sizes[label]
        try:
            info = self._esp32.Partition(label).info()
            size = int(info[3])
            if str(info[4]) != label:
                return 0
            self._sizes[label] = size
            return size
        except Exception:
            return 0

    def slot_exists(self, label):
        return self.slot_size(label) > 0

    def write_inactive(self, block_index, data):
        if not self._init():
            raise OSError("firmware OTA is not available")
        self._inactive.writeblocks(block_index, data)

    def set_boot_inactive(self):
        if not self._init():
            raise OSError("firmware OTA is not available")
        self._inactive.set_boot()

    def set_boot_slot(self, label):
        if not self._init():
            raise OSError("firmware OTA is not available")
        if not self.slot_exists(label):
            raise ValueError("firmware slot %r was not found" % label)
        self._esp32.Partition(label).set_boot()

    def mark_valid(self):
        if not self._init():
            return False
        self._esp32.Partition.mark_app_valid_cancel_rollback()
        return True


def _slot_entry(value):
    if not isinstance(value, dict):
        return None
    version = value.get("version")
    slot = value.get("slot")
    if not isinstance(version, str) or not version:
        return None
    if not isinstance(slot, str) or not slot:
        return None
    return {"version": version, "slot": slot}


def _pending_entry(value):
    base = _slot_entry(value)
    if base is None:
        return None
    out = dict(base)
    out["action"] = value.get("action") if isinstance(value.get("action"), str) else "update"
    for key in ("from_version", "from_slot"):
        if isinstance(value.get(key), str):
            out[key] = value[key]
    return out


def _failed_entry(value):
    base = _slot_entry(value)
    if base is None:
        return None
    out = dict(base)
    out["action"] = value.get("action") if isinstance(value.get("action"), str) else "update"
    return out


class FirmwareOta:
    """Firmware update controller shared by manager mode and the boot hook."""

    def __init__(self, state_path=None, backend=None, board_id=None, version=None):
        self._state_path = state_path
        self._backend = backend if backend is not None else _Esp32OtaBackend()
        self._board_id = board_id
        self._version = version or VERSION
        self._session = None

    # -- state -----------------------------------------------------------------

    def _state_file(self):
        if self._state_path:
            return self._state_path
        return _config._CONFIG_ROOT.rstrip("/") + "/firmware/state.json"

    def _load_state(self):
        doc = _storage.load_json(self._state_file(), {})
        return doc if isinstance(doc, dict) else {}

    def _save_state(self, doc):
        path = self._state_file()
        _storage.ensure_parent(path)
        _storage.save_json(path, doc)

    def _board(self):
        if self._board_id is not None:
            return self._board_id
        return current_board_id()

    def _current_record(self, state):
        running = self._backend.running_label()
        current = _slot_entry(state.get("current"))
        if (
            current is None
            or current["slot"] != running
            or current["version"] != self._version
        ):
            current = {"version": self._version, "slot": running}
        return current

    # -- status ----------------------------------------------------------------

    def status(self):
        supported = bool(self._backend.available())
        state = self._load_state()
        running = self._backend.running_label() if supported else ""
        current = {
            "version": self._version,
            "slot": running,
        }
        previous = _slot_entry(state.get("previous")) if supported else None
        if previous and previous["slot"] == running:
            previous = None
        pending = _pending_entry(state.get("pending")) if supported else None
        last_failed = _failed_entry(state.get("last_failed"))
        upload = None
        session = self._session
        if session is not None:
            upload = {
                "in_progress": True,
                "board": session["board"],
                "version": session["version"],
                "offset": session["offset"],
                "size": session["size"],
                "slot": session["slot"],
            }
        return {
            "ok": True,
            "supported": supported,
            "board": self._board(),
            "version": current["version"],
            "slot": current["slot"],
            "previous": previous,
            "pending": pending,
            "last_failed": last_failed,
            "upload": upload,
        }

    # -- upload ----------------------------------------------------------------

    def begin(self, header):
        if not self._backend.available():
            raise ValueError("firmware OTA is not supported on this device")
        parsed = _ota_format.parse_header(header)
        board = self._board()
        if not board:
            raise ValueError("device board id is unavailable")
        if parsed["board"] != board:
            raise ValueError(
                "firmware package is for board %r, not %r"
                % (parsed["board"], board)
            )
        inactive = self._backend.inactive_label()
        running = self._backend.running_label()
        if not inactive or inactive == running:
            raise ValueError("no inactive firmware slot is available")
        slot_size = self._backend.slot_size(inactive)
        if slot_size <= 0:
            raise ValueError("inactive firmware slot size is unavailable")
        if parsed["payload_size"] > slot_size:
            raise ValueError(
                "firmware image is too large for the inactive slot (%d > %d bytes)"
                % (parsed["payload_size"], slot_size)
            )
        state = self._load_state()
        if _pending_entry(state.get("pending")) is not None:
            raise ValueError("a firmware update is pending reboot")
        self._session = None
        self._session = {
            "board": parsed["board"],
            "version": parsed["version"],
            "size": parsed["payload_size"],
            "sha256": parsed["sha256"],
            "slot": inactive,
            "offset": 0,
            "hash": hashlib.sha256(),
            "block_index": 0,
            "block_buf": bytearray(BLOCK_SIZE),
            "block_filled": 0,
            "started": False,
        }
        return {
            "ok": True,
            "in_progress": True,
            "board": parsed["board"],
            "version": parsed["version"],
            "size": parsed["payload_size"],
            "slot": inactive,
        }

    def _mark_upload_started(self):
        state = self._load_state()
        current = self._current_record(state)
        new_state = {"current": current}
        # Writing the inactive slot consumes the previous rollback image.
        last_failed = _failed_entry(state.get("last_failed"))
        if last_failed is not None:
            new_state["last_failed"] = last_failed
        self._save_state(new_state)

    def write_chunk(self, offset, data):
        session = self._session
        if session is None:
            raise ValueError("no firmware upload in progress")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset must be a non-negative integer")
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("firmware chunk must be bytes")
        if not data:
            raise ValueError("firmware chunk is empty")
        if offset != session["offset"]:
            raise ValueError("upload offset mismatch")
        if offset + len(data) > session["size"]:
            raise ValueError("firmware chunk exceeds declared size")
        if offset == 0 and data[0] != ESP_IMAGE_MAGIC:
            raise ValueError("not an ESP32 firmware image")
        try:
            if not session["started"]:
                self._mark_upload_started()
                session["started"] = True
            session["hash"].update(data)
            pos = 0
            total = len(data)
            buf = session["block_buf"]
            while pos < total:
                take = BLOCK_SIZE - session["block_filled"]
                if take > total - pos:
                    take = total - pos
                start = session["block_filled"]
                buf[start:start + take] = data[pos:pos + take]
                session["block_filled"] += take
                pos += take
                if session["block_filled"] == BLOCK_SIZE:
                    self._backend.write_inactive(session["block_index"], buf)
                    session["block_index"] += 1
                    session["block_filled"] = 0
            session["offset"] = offset + total
        except Exception:
            self._session = None
            raise
        if session["offset"] == session["size"]:
            return self._finish_upload()
        return {
            "ok": True,
            "offset": session["offset"],
            "size": session["size"],
            "complete": False,
            "final": False,
        }

    def _finish_upload(self):
        session = self._session
        digest = None
        try:
            if session["block_filled"] > 0:
                fill = BLOCK_SIZE - session["block_filled"]
                start = session["block_filled"]
                session["block_buf"][start:start + fill] = b"\xff" * fill
                self._backend.write_inactive(session["block_index"], session["block_buf"])
                session["block_index"] += 1
                session["block_filled"] = 0
            digest = session["hash"].digest()
            if digest != session["sha256"]:
                raise ValueError("firmware checksum mismatch")
            self._arm_boot(session["version"], session["slot"], "update")
        except Exception:
            self._session = None
            raise
        result = {
            "ok": True,
            "offset": session["size"],
            "size": session["size"],
            "complete": True,
            "final": True,
            "reboot_required": True,
            "version": session["version"],
            "slot": session["slot"],
            "sha256": binascii.hexlify(digest).decode(),
        }
        self._session = None
        return result

    def abort(self):
        self._session = None
        return {"ok": True}

    # -- boot selection / confirmation -----------------------------------------

    def _arm_boot(self, version, slot, action):
        if not self._backend.available():
            raise ValueError("firmware OTA is not supported on this device")
        running = self._backend.running_label()
        if slot == running:
            raise ValueError("target firmware slot is already running")
        if not self._backend.slot_exists(slot):
            raise ValueError("target firmware slot %r was not found" % slot)
        state = self._load_state()
        current = self._current_record(state)
        pending = {
            "version": version,
            "slot": slot,
            "action": action,
            "from_version": self._version,
            "from_slot": running,
        }
        new_state = {"current": current, "pending": pending}
        if action == "rollback":
            previous = _slot_entry(state.get("previous"))
            if previous is not None:
                new_state["previous"] = previous
        last_failed = _failed_entry(state.get("last_failed"))
        if last_failed is not None:
            new_state["last_failed"] = last_failed
        self._save_state(new_state)
        try:
            if action == "rollback":
                self._backend.set_boot_slot(slot)
            else:
                self._backend.set_boot_inactive()
        except Exception:
            try:
                self._save_state(state)
            except Exception:
                pass
            raise

    def rollback(self):
        if not self._backend.available():
            raise ValueError("firmware OTA is not supported on this device")
        state = self._load_state()
        if _pending_entry(state.get("pending")) is not None:
            raise ValueError("a firmware update is pending reboot")
        previous = _slot_entry(state.get("previous"))
        if previous is None:
            raise ValueError("no previous firmware is available")
        running = self._backend.running_label()
        if previous["slot"] == running:
            raise ValueError("previous firmware slot is already running")
        self._arm_boot(previous["version"], previous["slot"], "rollback")
        return {
            "ok": True,
            "reboot_required": True,
            "pending": {
                "version": previous["version"],
                "slot": previous["slot"],
                "action": "rollback",
            },
        }

    def confirm_boot(self):
        if not self._backend.available():
            return False
        # The boot hook calls this before starting manager mode or the active app.
        running = self._backend.running_label()
        state = self._load_state()
        pending = _pending_entry(state.get("pending"))
        if pending is not None:
            if pending["slot"] == running:
                try:
                    self._backend.mark_valid()
                except Exception:
                    return False
                previous = None
                from_version = pending.get("from_version")
                from_slot = pending.get("from_slot")
                if (
                    isinstance(from_version, str)
                    and from_version
                    and isinstance(from_slot, str)
                    and from_slot
                    and from_slot != running
                ):
                    previous = {"version": from_version, "slot": from_slot}
                new_state = {
                    "current": {"version": self._version, "slot": running},
                }
                if previous is not None:
                    new_state["previous"] = previous
                self._save_state(new_state)
                return True
            self._save_state({
                "current": {"version": self._version, "slot": running},
                "last_failed": {
                    "version": pending["version"],
                    "slot": pending["slot"],
                    "action": pending["action"],
                },
            })
            try:
                self._backend.mark_valid()
            except Exception:
                pass
            return False
        current = _slot_entry(state.get("current"))
        previous = _slot_entry(state.get("previous"))
        changed = False
        if current is None:
            current = {"version": self._version, "slot": running}
            changed = True
        elif current["slot"] != running or current["version"] != self._version:
            if current["slot"] and current["slot"] != running:
                previous = {"version": current["version"], "slot": current["slot"]}
            current = {"version": self._version, "slot": running}
            changed = True
        if previous is not None and previous["slot"] == running:
            previous = None
            changed = True
        if not _storage._exists(self._state_file()):
            changed = True
        if changed:
            new_state = {"current": current}
            if previous is not None:
                new_state["previous"] = previous
            last_failed = _failed_entry(state.get("last_failed"))
            if last_failed is not None:
                new_state["last_failed"] = last_failed
            self._save_state(new_state)
        return False


def confirm_boot():
    """Confirm a pending firmware image from the frozen boot hook."""
    return FirmwareOta().confirm_boot()
