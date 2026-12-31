"""Flash/filesystem persistence helpers (MicroPython + CPython compatible).

Snapshots are written to a temporary file, then atomically swapped into place
with a ``.bak`` fallback for filesystems whose ``rename`` refuses to replace an
existing target (LittleFS/FAT variants). Loads fall back to ``.bak`` when the
primary file is missing or fails validation.
"""

import os

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

from .util import _elapsed, _mono_ms

_STATVFS_CACHE_MS = 2000
_statvfs_cache = None


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def exists(path):
    """Return True when ``path`` exists."""
    return _exists(path)


def stat_info(path):
    """Return ``(is_dir, size)`` from one ``os.stat`` call.

    Directories report size 0. Missing paths raise ``OSError``.
    """
    st = os.stat(path)
    try:
        mode = int(st[0])
        size = int(st[6])
    except Exception:
        mode = int(st.st_mode)
        size = int(st.st_size)
    is_dir = (mode & 0xF000) == 0x4000
    return is_dir, 0 if is_dir else size


def is_dir(path):
    """Return True when ``path`` is a directory, using a single stat."""
    try:
        return stat_info(path)[0]
    except Exception:
        return False


def list_entries(path):
    """Return ``[(name, is_dir, size), ...]`` from one directory scan.

    MicroPython's ``os.ilistdir`` exposes entry type and, on LittleFS, size
    without follow-up stats. POSIX ``ilistdir`` tuples omit size, so files
    fall back to one stat each. CPython uses ``os.scandir``.
    """
    entries = []
    ilistdir = getattr(os, "ilistdir", None)
    if ilistdir is not None:
        for entry in ilistdir(path):
            name = entry[0]
            if isinstance(name, bytes):
                name = name.decode()
            try:
                mode = int(entry[1])
            except Exception:
                mode = 0
            size = None
            if len(entry) > 3:
                try:
                    size = int(entry[3])
                except Exception:
                    size = None
            kind = mode & 0xF000
            if kind == 0x4000:
                entries.append((name, True, 0))
                continue
            if kind == 0x8000 and size is not None:
                entries.append((name, False, max(0, size)))
                continue
            # Unknown type (0 on some POSIX filesystems), symlinks, or a
            # tuple without size: resolve just this entry with one stat.
            try:
                is_dir_entry, entry_size = stat_info(_join(path, name))
            except Exception:
                continue
            entries.append((name, is_dir_entry, entry_size))
        return entries
    scandir = getattr(os, "scandir", None)
    if scandir is not None:
        with scandir(path) as it:
            for entry in it:
                try:
                    is_dir_entry = bool(entry.is_dir())
                    if is_dir_entry:
                        entries.append((entry.name, True, 0))
                    else:
                        entries.append(
                            (entry.name, False, int(entry.stat().st_size))
                        )
                except Exception:
                    continue
        return entries
    for name in os.listdir(path):
        try:
            is_dir_entry, entry_size = stat_info(_join(path, name))
        except Exception:
            continue
        entries.append((name, is_dir_entry, entry_size))
    return entries


def tree_size(path):
    """Return the total file bytes under ``path`` using single-pass scans."""
    try:
        is_dir_root, size = stat_info(path)
    except Exception:
        return 0
    if not is_dir_root:
        return size
    return _tree_size_dir(path)


def _tree_size_dir(path):
    total = 0
    try:
        entries = list_entries(path)
    except OSError:
        return 0
    for name, entry_is_dir, size in entries:
        if entry_is_dir:
            total += _tree_size_dir(_join(path, name))
        else:
            total += size
    return total


def _remove_tree_dir(path):
    try:
        entries = list_entries(path)
    except OSError:
        entries = []
    for name, child_is_dir, _size in entries:
        child = _join(path, name)
        if child_is_dir:
            _remove_tree_dir(child)
        else:
            _remove(child)
    try:
        os.rmdir(path)
        invalidate_statvfs()
        return True
    except OSError:
        return False


def remove_tree(path):
    """Remove a file or directory tree. Returns True if anything was removed."""
    if not path or path == "/":
        return False
    try:
        path_is_dir, _size = stat_info(path)
    except Exception:
        return False
    if not path_is_dir:
        return _remove(path)
    return _remove_tree_dir(path)


def invalidate_statvfs():
    """Drop the cached filesystem usage snapshot."""
    global _statvfs_cache
    _statvfs_cache = None


def dirname(path):
    idx = path.rfind("/")
    if idx <= 0:
        return "" if idx < 0 else "/"
    return path[:idx]


def ensure_dir(path):
    if not path or path == "/" or _exists(path):
        return True
    parent = dirname(path)
    if parent and parent != path:
        try:
            ensure_dir(parent)
        except OSError:
            pass
    try:
        os.mkdir(path)
    except OSError:
        if not _exists(path):
            raise
    invalidate_statvfs()
    return True


def ensure_parent(path):
    parent = dirname(path)
    if parent and parent not in (".", "/"):
        try:
            ensure_dir(parent)
        except OSError:
            pass


def _remove(path):
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def atomic_write(path, data):
    """Write bytes to ``path`` atomically (as far as the filesystem allows)."""
    data = bytes(data)
    ensure_parent(path)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        try:
            f.flush()
        except Exception:
            pass
    try:
        os.rename(tmp, path)
        invalidate_statvfs()
        return True
    except OSError:
        pass
    # Filesystems that do not overwrite on rename: keep a .bak while swapping.
    bak = path + ".bak"
    had_old = _exists(path)
    if had_old:
        _remove(bak)
        try:
            os.rename(path, bak)
        except OSError:
            had_old = False
    try:
        os.rename(tmp, path)
    except OSError:
        if had_old:
            try:
                os.rename(bak, path)
            except OSError:
                pass
        _remove(tmp)
        raise
    if had_old:
        _remove(bak)
    invalidate_statvfs()
    return True


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def load_json(path, default=None):
    """Load a JSON document from ``path`` (or its ``.bak``) or return ``default``."""
    if not path:
        return default
    for candidate in (path, path + ".bak"):
        try:
            raw = read_file(candidate)
        except OSError:
            continue
        try:
            return json.loads(raw.decode())
        except Exception:
            continue
    return default


def save_json(path, doc):
    """Atomically write ``doc`` as JSON with a trailing newline."""
    return atomic_write(path, json.dumps(doc).encode() + b"\n")


def load_snapshot(runtime, path):
    """Restore a runtime snapshot from ``path`` (or its ``.bak`` fallback)."""
    for candidate in (path, path + ".bak"):
        try:
            data = read_file(candidate)
        except OSError:
            continue
        if runtime.restore(data):
            return True
    return False


def statvfs_kb(path=".", cached=False):
    """Return ``(used_kb, total_kb)`` for the filesystem containing path.

    LittleFS ``os.statvfs`` traverses every filesystem block. Hot snapshot
    callers pass ``cached=True`` to reuse a recent result until a write
    invalidates it or the short TTL expires.
    """
    global _statvfs_cache
    if not hasattr(os, "statvfs"):
        return 0, 0
    target = path
    while target and target != "/" and not _exists(target):
        parent = dirname(target)
        if parent == target:
            break
        target = parent
    if not target:
        target = "."
    now = 0
    if cached:
        now = _mono_ms()
        hit = _statvfs_cache
        if (
            hit is not None
            and hit[0] == target
            and _elapsed(hit[3], now) < _STATVFS_CACHE_MS
        ):
            return hit[1], hit[2]
    try:
        st = os.statvfs(target)
    except OSError:
        return 0, 0
    try:
        bsize = st[1]
        blocks = st[2]
        bfree = st[3]
    except Exception:
        try:
            bsize = st.f_bsize
            blocks = st.f_blocks
            bfree = st.f_bfree
        except Exception:
            return 0, 0
    total_kb = (bsize * blocks) // 1024
    free_kb = (bsize * bfree) // 1024
    used_kb = total_kb - free_kb
    if used_kb < 0:
        used_kb = 0
    if cached:
        _statvfs_cache = (target, used_kb, total_kb, now)
    return used_kb, total_kb
