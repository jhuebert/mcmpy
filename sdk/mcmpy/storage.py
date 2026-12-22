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


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def exists(path):
    """Return True when ``path`` exists."""
    return _exists(path)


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
    return True


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def load_json(path, default=None):
    """Load a JSON document from ``path`` (or its ``.bak``) or return ``default``."""
    if not path:
        return default
    for candidate in (path, path + ".bak"):
        if not _exists(candidate):
            continue
        try:
            return json.loads(read_file(candidate).decode())
        except Exception:
            continue
    return default


def save_json(path, doc):
    """Atomically write ``doc`` as JSON with a trailing newline."""
    return atomic_write(path, json.dumps(doc).encode() + b"\n")


def load_snapshot(runtime, path):
    """Restore a runtime snapshot from ``path`` (or its ``.bak`` fallback)."""
    for candidate in (path, path + ".bak"):
        if not _exists(candidate):
            continue
        try:
            data = read_file(candidate)
        except OSError:
            continue
        if runtime.restore(data):
            return True
    return False


def save_snapshot(runtime, path):
    data = runtime.snapshot()
    if data is None:
        return False
    atomic_write(path, data)
    return True


def statvfs_kb(path="."):
    """Return ``(used_kb, total_kb)`` for the filesystem containing path."""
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
    return used_kb, total_kb


def file_size(path):
    try:
        return os.stat(path)[6]
    except Exception:
        try:
            return os.stat(path).st_size
        except Exception:
            return 0
