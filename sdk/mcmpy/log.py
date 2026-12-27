"""Optional per-app file logging.

Logging is configured in manager mode and writes only while an app runs.
Calls are no-ops when logging is disabled, and file errors never raise into
application code. Each app keeps two rotating 16 KB segments under
/logs/<app-id>/.
"""

import os
import sys

from . import _config
from . import storage as _storage
from .util import _elapsed, _mono_ms

_LOG_ROOT = "/logs"
CURRENT_NAME = "current.log"
PREVIOUS_NAME = "previous.log"
SEGMENT_BYTES = 16 * 1024
LEVELS = ("debug", "info", "warn", "error")
_LEVEL_NUM = {"debug": 10, "info": 20, "warn": 30, "error": 40}

_active = False
_failed = False
_level = 20
_current = ""
_previous = ""
_size = 0
_start_ms = 0


def _level_value(name):
    if isinstance(name, str):
        return _LEVEL_NUM.get(name.strip().lower(), 20)
    return 20


def _load_settings():
    try:
        cfg = _config.ManagerConfig("manager")
        return bool(cfg.app_logging.get()), cfg.app_log_level.get()
    except Exception:
        return False, "info"


def _move_file(src, dst):
    if _storage._exists(dst):
        os.remove(dst)
    try:
        os.rename(src, dst)
        return
    except OSError:
        pass
    _storage.atomic_write(dst, _storage.read_file(src))
    try:
        os.remove(src)
    except OSError:
        pass


def _rotate():
    global _size
    if not _current:
        return
    if _storage._exists(_current):
        _move_file(_current, _previous)
    _size = 0


def _write_bytes(data):
    global _failed, _size
    if not _active or _failed:
        return
    try:
        if _size > 0 and _size + len(data) > SEGMENT_BYTES:
            _rotate()
        _storage.ensure_parent(_current)
        with open(_current, "ab") as f:
            f.write(data)
        _size += len(data)
    except Exception:
        _failed = True


def _start_run(app_id, version=""):
    global _active, _failed, _level, _current, _previous, _size, _start_ms
    _active = False
    _failed = False
    _current = ""
    _previous = ""
    _size = 0
    if not app_id:
        return False
    enabled, level_name = _load_settings()
    if not enabled:
        return False
    _level = _level_value(level_name)
    _start_ms = _mono_ms()
    base = _storage._join(_LOG_ROOT, app_id)
    _current = _storage._join(base, CURRENT_NAME)
    _previous = _storage._join(base, PREVIOUS_NAME)
    try:
        _storage.ensure_dir(base)
        if _storage._exists(_current):
            _move_file(_current, _previous)
        _active = True
        _write_bytes(("=== %s v%s start ===\n" % (app_id, version or "?")).encode())
    except Exception:
        _active = False
        _failed = True
    return _active and not _failed


def _write(level_name, message):
    global _failed
    if not _active or _failed:
        return
    if _LEVEL_NUM.get(level_name.lower(), 20) < _level:
        return
    try:
        line = "[%d] %s %s\n" % (
            _elapsed(_start_ms, _mono_ms()),
            level_name,
            message,
        )
        data = line.encode()
        if len(data) > SEGMENT_BYTES:
            data = data[:SEGMENT_BYTES - 1] + b"\n"
        _write_bytes(data)
    except Exception:
        _failed = True


def _exception(where, exc):
    global _size
    if not _active or _failed:
        return
    _write("ERROR", "%s: %r" % (where, exc))
    if not _active or _failed or not _current:
        return
    try:
        if _size > SEGMENT_BYTES - 512:
            _rotate()
        if hasattr(sys, "print_exception"):
            with open(_current, "a") as f:
                sys.print_exception(exc, f)
        else:
            import traceback

            with open(_current, "a") as f:
                traceback.print_exception(type(exc), exc, exc.__traceback__, file=f)
        _size = _storage.file_size(_current)
    except Exception:
        pass


def _reset():
    global _active, _failed, _level, _current, _previous, _size, _start_ms
    _active = False
    _failed = False
    _level = 20
    _current = ""
    _previous = ""
    _size = 0
    _start_ms = 0


def debug(message):
    _write("DEBUG", message)


def info(message):
    _write("INFO", message)


def warn(message):
    _write("WARN", message)


def error(message):
    _write("ERROR", message)
