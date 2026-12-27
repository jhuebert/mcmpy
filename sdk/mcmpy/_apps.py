"""Internal app layout, validation, installer and launcher helpers.

Apps are directories under /apps/<id>/ with a small app.json manifest.  Only
one app is active at a time; /apps/active holds its id.  App-owned configs
live under /config/apps/<id>/ (see _config._set_app_id), while device-global
configs stay directly under /config.  Manager mode is a built-in recovery and
file-management surface, not an installed app.
"""

import os
import sys

from . import _config
from . import log as _log
from . import storage as _storage
from ._constants import API_VERSION

APPS_DIR = "/apps"
MANIFEST_NAME = "app.json"
ACTIVE_NAME = "active"
STAGING_NAME = ".staging"
PREVIOUS_NAME = ".previous"
MAX_BOOT_FAILURES = 3

_REQUIRED_MANIFEST = ("id", "name", "version", "api_version", "entry", "files")
_ALLOWED_MANIFEST_KEYS = (
    "id",
    "name",
    "version",
    "description",
    "api_version",
    "entry",
    "files",
)
_ALLOWED_FILE_KEYS = ("path", "compress")
_GENERATED_SUFFIXES = (".mpy", ".pyc", ".pyo", ".uploading", ".tmp")

_join = _storage._join
_exists = _storage._exists
_ensure_dir = _storage.ensure_dir
_read_json = _storage.load_json


def _is_dir(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False
    except Exception:
        return False


def _remove_tree(path):
    """Remove a file or directory tree. Returns True if anything was removed."""
    if not path or path == "/" or not _exists(path):
        return False
    if not _is_dir(path):
        try:
            os.remove(path)
            return True
        except OSError:
            return False
    try:
        entries = os.listdir(path)
    except OSError:
        entries = []
    for name in entries:
        _remove_tree(_join(path, name))
    try:
        os.rmdir(path)
        return True
    except OSError:
        return False


def _copy_tree(src, dst):
    if not _is_dir(src):
        _storage.ensure_parent(dst)
        with open(src, "rb") as fin, open(dst, "wb") as fout:
            while True:
                chunk = fin.read(1024)
                if not chunk:
                    break
                fout.write(chunk)
        return dst
    _ensure_dir(dst)
    for name in os.listdir(src):
        _copy_tree(_join(src, name), _join(dst, name))
    return dst


def _move_path(src, dst):
    _storage.ensure_parent(dst)
    if _exists(dst):
        _remove_tree(dst)
    _ensure_dir(_storage.dirname(dst) or "/")
    try:
        os.rename(src, dst)
        return True
    except OSError:
        _copy_tree(src, dst)
        _remove_tree(src)
        return True


def _tree_size(path):
    if not _exists(path):
        return 0
    if not _is_dir(path):
        return _storage.file_size(path)
    total = 0
    try:
        names = os.listdir(path)
    except OSError:
        names = []
    for name in names:
        total += _tree_size(_join(path, name))
    return total


def validate_app_id(app_id):
    if not isinstance(app_id, str) or not app_id:
        raise ValueError("app id must be a non-empty string")
    if len(app_id) > 48:
        raise ValueError("app id is too long")
    first = app_id[0]
    if not (("a" <= first <= "z") or ("0" <= first <= "9")):
        raise ValueError("app id must start with a lowercase letter or digit")
    for ch in app_id:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in ("_", "-")):
            raise ValueError("app id may only contain a-z, 0-9, '_' and '-'")
    return app_id


def _validate_relative_path(path, label):
    if not isinstance(path, str) or not path:
        raise ValueError("%s must be a non-empty relative path" % label)
    if path.startswith("/") or "\\" in path or "\x00" in path:
        raise ValueError("%s must be a relative path" % label)
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise ValueError("%s contains an invalid path segment" % label)
    return path


def validate_entry(entry):
    entry = _validate_relative_path(entry, "app entry")
    if entry.endswith(".py") or entry.endswith(".mpy"):
        raise ValueError("app entry must omit the .py or .mpy extension")
    return entry


def _validate_files(files, entry):
    if not isinstance(files, list) or not files:
        raise ValueError("app files must be a non-empty list")
    seen = {}
    out = []
    for item in files:
        if not isinstance(item, dict):
            raise ValueError("app files entries must be objects")
        for key in item:
            if key not in _ALLOWED_FILE_KEYS:
                raise ValueError("unknown app file field %r" % key)
        if "path" not in item:
            raise ValueError("app file entry is missing 'path'")
        path = _validate_relative_path(item.get("path"), "app file path")
        if path == MANIFEST_NAME:
            raise ValueError("app files must not include %s" % MANIFEST_NAME)
        for suffix in _GENERATED_SUFFIXES:
            if path.endswith(suffix):
                raise ValueError("app files must not include generated file %r" % path)
        if path in seen:
            raise ValueError("duplicate app file %r" % path)
        compress = item.get("compress", False)
        if not isinstance(compress, bool):
            raise ValueError("app file compress must be a boolean")
        if compress and path.endswith(".py"):
            raise ValueError("app file %r cannot be compressed" % path)
        if compress and path.endswith(".gz"):
            raise ValueError("app file %r is already compressed" % path)
        seen[path] = True
        out.append({"path": path, "compress": compress})
    entry_source = entry + ".py"
    if entry_source not in seen:
        raise ValueError("app files must include entry source %r" % entry_source)
    return out


def resolve_entry_path(app_dir, entry):
    """Find the source or compiled file for an extensionless app entry."""
    for suffix in (".py", ".mpy"):
        path = _join(app_dir, entry + suffix)
        if _exists(path) and not _is_dir(path):
            return path
    return None


def load_manifest(app_dir):
    path = _join(app_dir, MANIFEST_NAME)
    if not _exists(path):
        raise ValueError("missing %s" % MANIFEST_NAME)
    doc = _read_json(path)
    if not isinstance(doc, dict):
        raise ValueError("%s must be a JSON object" % MANIFEST_NAME)
    return doc


def validate_manifest(manifest, app_id=None):
    if not isinstance(manifest, dict):
        raise ValueError("app manifest must be a JSON object")
    for key in _REQUIRED_MANIFEST:
        if key not in manifest:
            raise ValueError("app manifest missing %r" % key)
    for key in manifest:
        if key not in _ALLOWED_MANIFEST_KEYS:
            raise ValueError("unknown app manifest field %r" % key)
    mid = validate_app_id(manifest.get("id"))
    if app_id is not None and mid != app_id:
        raise ValueError("manifest id %r does not match app directory %r" % (mid, app_id))
    name = manifest.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 64:
        raise ValueError("app name must be 1..64 characters")
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 32:
        raise ValueError("app version must be 1..32 characters")
    description = manifest.get("description", "")
    if not isinstance(description, str) or len(description) > 256:
        raise ValueError("app description must be a string up to 256 characters")
    api_version = manifest.get("api_version")
    if isinstance(api_version, bool) or not isinstance(api_version, int) or api_version < 1:
        raise ValueError("app api_version must be a positive integer")
    if api_version > API_VERSION:
        raise ValueError(
            "app requires SDK API %d but this device provides %d"
            % (api_version, API_VERSION)
        )
    entry = validate_entry(manifest.get("entry"))
    files = _validate_files(manifest.get("files"), entry)
    return {
        "id": mid,
        "name": name,
        "version": version,
        "description": description,
        "api_version": api_version,
        "entry": entry,
        "files": files,
    }


def _apps_root(apps_dir):
    return apps_dir.rstrip("/") or "/"


def active_app_id(apps_dir=APPS_DIR):
    path = _join(_apps_root(apps_dir), ACTIVE_NAME)
    if not _exists(path):
        return ""
    try:
        app_id = _storage.read_file(path).decode().strip()
    except Exception:
        return ""
    return app_id


def set_active_app(app_id, apps_dir=APPS_DIR):
    root = _apps_root(apps_dir)
    path = _join(root, ACTIVE_NAME)
    if not app_id:
        try:
            os.remove(path)
        except OSError:
            pass
        return ""
    app_id = validate_app_id(app_id)
    app_dir = _join(root, app_id)
    if not _is_dir(app_dir):
        raise ValueError("app %r is not installed" % (app_id,))
    validate_manifest(load_manifest(app_dir), app_id)
    _ensure_dir(root)
    _storage.atomic_write(path, app_id.encode())
    return app_id


def list_apps(apps_dir=APPS_DIR):
    root = _apps_root(apps_dir)
    active = active_app_id(root)
    out = []
    if not _is_dir(root):
        return out
    try:
        names = sorted(os.listdir(root))
    except OSError:
        names = []
    for name in names:
        if not name or name.startswith("."):
            continue
        app_dir = _join(root, name)
        if not _is_dir(app_dir):
            continue
        try:
            manifest = validate_manifest(load_manifest(app_dir), name)
        except ValueError as exc:
            out.append({
                "id": name,
                "valid": False,
                "error": str(exc),
                "active": name == active,
                "size": _tree_size(app_dir),
                "has_previous": _is_dir(_join(root, PREVIOUS_NAME + "/" + name)),
            })
            continue
        out.append({
            "id": name,
            "valid": True,
            "manifest": manifest,
            "name": manifest["name"],
            "version": manifest["version"],
            "description": manifest.get("description", ""),
            "entry": manifest["entry"],
            "api_version": manifest["api_version"],
            "active": name == active,
            "size": _tree_size(app_dir),
            "has_previous": _is_dir(_join(root, PREVIOUS_NAME + "/" + name)),
        })
    return out


def stage_app(app_id, apps_dir=APPS_DIR, config_apps_dir=None, restore_configs=False):
    app_id = validate_app_id(app_id)
    root = _apps_root(apps_dir)
    staging = _join(root, STAGING_NAME)
    _ensure_dir(staging)
    app_stage = _join(staging, app_id)
    if _exists(app_stage):
        _remove_tree(app_stage)
    _ensure_dir(app_stage)
    cfg_stage = None
    if restore_configs:
        if not config_apps_dir:
            raise ValueError("config staging directory is required")
        cfg_root = config_apps_dir.rstrip("/")
        _ensure_dir(cfg_root)
        cfg_stage = _join(_join(cfg_root, STAGING_NAME), app_id)
        if _exists(cfg_stage):
            _remove_tree(cfg_stage)
        _ensure_dir(cfg_stage)
    return {"app_dir": app_stage, "config_dir": cfg_stage}


def install_staged(app_id, apps_dir=APPS_DIR, config_apps_dir=None, restore_configs=False):
    app_id = validate_app_id(app_id)
    root = _apps_root(apps_dir)
    staged = _join(_join(root, STAGING_NAME), app_id)
    if not _is_dir(staged):
        raise ValueError("no staged files for app %r" % (app_id,))
    manifest = validate_manifest(load_manifest(staged), app_id)
    entry_path = resolve_entry_path(staged, manifest["entry"])
    if not entry_path:
        raise ValueError("app entry %r is missing" % manifest["entry"])
    cfg_stage = None
    if restore_configs:
        if not config_apps_dir:
            raise ValueError("config staging directory is required")
        cfg_stage = _join(_join(config_apps_dir.rstrip("/"), STAGING_NAME), app_id)
        if not _is_dir(cfg_stage):
            raise ValueError("no staged configs for app %r" % (app_id,))

    target = _join(root, app_id)
    previous_root = _join(root, PREVIOUS_NAME)
    previous = _join(previous_root, app_id)
    _ensure_dir(previous_root)
    if _exists(previous):
        _remove_tree(previous)
    if _exists(target):
        _move_path(target, previous)
    try:
        _move_path(staged, target)
    except Exception:
        if _exists(previous) and not _exists(target):
            _move_path(previous, target)
        raise
    if restore_configs and cfg_stage is not None:
        cfg_root = config_apps_dir.rstrip("/")
        cfg_target = _join(cfg_root, app_id)
        _ensure_dir(cfg_root)
        if _exists(cfg_target):
            _remove_tree(cfg_target)
        _move_path(cfg_stage, cfg_target)
    # A fresh install clears stale boot failure records for this app.
    boot = _read_boot_record()
    if boot.get("app") == app_id:
        _write_boot_record({})
    return manifest


def rollback_app(app_id, apps_dir=APPS_DIR):
    app_id = validate_app_id(app_id)
    root = _apps_root(apps_dir)
    target = _join(root, app_id)
    previous = _join(_join(root, PREVIOUS_NAME), app_id)
    if not _is_dir(previous):
        raise ValueError("no previous version for app %r" % (app_id,))
    manifest = validate_manifest(load_manifest(previous), app_id)
    entry = resolve_entry_path(previous, manifest["entry"])
    if not entry:
        raise ValueError("previous app entry is missing")
    temp = _join(_join(root, STAGING_NAME), app_id + ".swap")
    if _exists(temp):
        _remove_tree(temp)
    _ensure_dir(_join(root, STAGING_NAME))
    if _exists(target):
        _move_path(target, temp)
    try:
        _move_path(previous, target)
    except Exception:
        if _exists(temp) and not _exists(target):
            _move_path(temp, target)
        raise
    if _exists(temp):
        _move_path(temp, previous)
    return manifest


def uninstall_app(app_id, apps_dir=APPS_DIR, config_apps_dir=None, delete_configs=False, logs_dir=None):
    app_id = validate_app_id(app_id)
    root = _apps_root(apps_dir)
    removed = _remove_tree(_join(root, app_id))
    _remove_tree(_join(_join(root, PREVIOUS_NAME), app_id))
    _remove_tree(_join(_join(root, STAGING_NAME), app_id))
    if active_app_id(root) == app_id:
        try:
            os.remove(_join(root, ACTIVE_NAME))
        except OSError:
            pass
    if delete_configs and config_apps_dir:
        cfg_root = config_apps_dir.rstrip("/")
        _remove_tree(_join(cfg_root, app_id))
        _remove_tree(_join(_join(cfg_root, STAGING_NAME), app_id))
    if logs_dir:
        _remove_tree(_join(logs_dir.rstrip("/") or "/", app_id))
    return removed


def starter_source(app_id, entry="main"):
    """Return the starter entry source for an app created by the manager."""
    path = entry + ".py"
    return (
        "# Generated by the mcmpy manager Developer view.\n"
        "# Edit this file in manager mode -> Files -> /apps/%s/%s.\n"
        "import mcmpy as mesh\n"
        "from mcmpy import log\n"
        "\n"
        "APP_ID = %r\n"
        "\n"
        "log.info(\"starting\")\n"
        "print(\"%s started; returning to manager in 30 seconds\")\n"
        "\n"
        "# Starter timer: return to manager so you can inspect logs in Files.\n"
        "# Remove this timer once the app is ready to stay running.\n"
        "@mesh.after(30)\n"
        "def return_to_manager():\n"
        "    log.info(\"returning to manager\")\n"
        "    mesh.reboot_to_manager()\n"
        "\n"
        "mesh.run()\n"
    ) % (app_id, path, app_id, app_id)


def create_app(app_id, name, version, description="", entry="main", apps_dir=APPS_DIR):
    """Validate and install a new app with a starter entry file."""
    app_id = validate_app_id(app_id)
    entry = validate_entry(entry)
    root = _apps_root(apps_dir)
    if _exists(_join(root, app_id)):
        raise ValueError("app %r already exists" % app_id)
    manifest = validate_manifest({
        "id": app_id,
        "name": name,
        "version": version,
        "description": description,
        "api_version": API_VERSION,
        "entry": entry,
        "files": [{"path": entry + ".py"}],
    }, app_id)
    stage_app(app_id, apps_dir)
    staged = _join(_join(root, STAGING_NAME), app_id)
    try:
        _storage.save_json(_join(staged, MANIFEST_NAME), manifest)
        source_path = _join(staged, entry + ".py")
        _storage.ensure_parent(source_path)
        _storage.atomic_write(source_path, starter_source(app_id, entry).encode())
        return install_staged(app_id, apps_dir)
    except Exception:
        _remove_tree(staged)
        raise


# -- boot state / launcher --------------------------------------------------


def _boot_state_path():
    return _config._CONFIG_ROOT.rstrip("/") + "/manager/boot.json"


def _manager_flag_path():
    return _config._CONFIG_ROOT.rstrip("/") + "/manager/manager.flag"


def _read_boot_record():
    doc = _read_json(_boot_state_path(), {})
    if not isinstance(doc, dict):
        doc = {}
    return doc


def _write_boot_record(doc):
    path = _boot_state_path()
    try:
        if not doc:
            if _exists(path):
                os.remove(path)
            return
        _storage.save_json(path, doc)
    except OSError:
        pass


def clear_boot_record():
    _write_boot_record({})
    return True


def mark_app_healthy():
    """Called by the device loop once an active app has actually started."""
    if not _config._get_app_id():
        return False
    _write_boot_record({})
    return True


def request_manager_boot(reset=True):
    """Set the boot flag so the next reset enters manager mode."""
    path = _manager_flag_path()
    try:
        _ensure_dir(_storage.dirname(path))
        _storage.atomic_write(path, b"1\n")
    except OSError:
        return False
    if reset:
        try:
            import machine

            machine.reset()
        except Exception:
            pass
    return True


def _button_gesture(wait_ms=700, hold_ms=200):
    try:
        import machine
        from . import boards
        from .util import _mono_ms
    except Exception:
        return False
    profile = boards.embedded_profile()
    if not profile:
        return False
    pin = (profile.get("peripherals") or {}).get("button")
    if isinstance(pin, bool) or not isinstance(pin, int):
        return False
    try:
        p = machine.Pin(pin, machine.Pin.IN, machine.Pin.PULL_UP)
    except Exception:
        try:
            p = machine.Pin(pin, machine.Pin.IN)
        except Exception:
            return False
    start = _mono_ms()
    held_since = None
    while True:
        try:
            pressed = p.value() == 0
        except Exception:
            pressed = False
        now = _mono_ms()
        if pressed:
            if held_since is None:
                held_since = now
            if now - held_since >= hold_ms:
                return True
        else:
            held_since = None
        if now - start >= wait_ms:
            return False
        try:
            import time

            if hasattr(time, "sleep_ms"):
                time.sleep_ms(20)
            else:
                time.sleep(0.02)
        except Exception:
            pass


def boot_decision(apps_dir=APPS_DIR, legacy_main="/main.py", check_button=True):
    """Decide what the frozen boot hook should start.

    Returns ``{"mode": "manager"|"app"|"legacy", ...}``.  Manager mode wins for
    the explicit boot flag, the recovery button gesture, a broken active app,
    or repeated boot failures.  With no active app, an existing /main.py keeps
    the legacy CLI-deployed behavior; otherwise first boot goes to manager.
    """
    flag = _manager_flag_path()
    if _exists(flag):
        try:
            os.remove(flag)
        except OSError:
            pass
        return {"mode": "manager", "reason": "flag"}
    if check_button and _button_gesture():
        return {"mode": "manager", "reason": "button"}
    active = active_app_id(apps_dir)
    if active:
        app_dir = _join(_apps_root(apps_dir), active)
        try:
            manifest = validate_manifest(load_manifest(app_dir))
            if manifest["id"] != active:
                raise ValueError("manifest id mismatch")
        except Exception as exc:
            return {"mode": "manager", "reason": "invalid_active", "error": str(exc)}
        boot = _read_boot_record()
        failures = 0
        if boot.get("app") == active:
            try:
                failures = int(boot.get("failures", 0))
            except Exception:
                failures = 0
        if failures >= MAX_BOOT_FAILURES:
            return {"mode": "manager", "reason": "boot_failures"}
        _write_boot_record({"app": active, "failures": failures + 1})
        return {
            "mode": "app",
            "app": active,
            "manifest": manifest,
            "app_dir": app_dir,
            "apps_dir": _apps_root(apps_dir),
        }
    if legacy_main and _exists(legacy_main):
        return {"mode": "legacy"}
    return {"mode": "manager", "reason": "no_app"}


def _run_mpy_entry(app_dir, entry_path):
    entry_dir = _storage.dirname(entry_path)
    name = entry_path.rsplit("/", 1)[-1]
    if name.endswith(".mpy"):
        name = name[:-4]
    for path in (app_dir, entry_dir):
        if path and path not in sys.path:
            sys.path.insert(0, path)
    modules = getattr(sys, "modules", None)
    if modules is not None:
        try:
            if name in modules:
                del modules[name]
        except Exception:
            pass
    __import__(name)


def run_app_manifest(app_id, apps_dir=APPS_DIR):
    """Run an installed app's entry script with its config scope applied."""
    app_id = validate_app_id(app_id)
    app_dir = _join(_apps_root(apps_dir), app_id)
    manifest = validate_manifest(load_manifest(app_dir))
    _log._start_run(app_id, manifest.get("version", ""))
    entry_path = resolve_entry_path(app_dir, manifest["entry"])
    if not entry_path:
        raise ValueError("app entry missing: %s" % manifest["entry"])
    _config._set_app_id(app_id)
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    if entry_path.endswith(".mpy"):
        _run_mpy_entry(app_dir, entry_path)
    else:
        with open(entry_path, "r") as f:
            source = f.read()
        code = compile(source, entry_path, "exec")
        env = {"__name__": "__main__", "__file__": entry_path}
        exec(code, env)
    mark_app_healthy()


def _run_manager_and_exit():
    from . import _manager

    _manager.run_manager_blocking()
    raise SystemExit(0)


def boot_entry():
    """Frozen boot hook entry point.

    Returns for legacy /main.py boots (MicroPython then runs main.py) and
    raises SystemExit after starting an active app or manager mode.
    """
    decision = boot_decision()
    try:
        from . import _ota

        _ota.confirm_boot()
    except Exception:
        pass
    if decision["mode"] == "legacy":
        return
    if decision["mode"] == "manager":
        _config._set_app_id(None)
        _run_manager_and_exit()
    app_id = decision["app"]
    try:
        run_app_manifest(app_id, decision["apps_dir"])
        raise SystemExit(0)
    except SystemExit:
        raise
    except Exception as exc:
        _log._exception("boot", exc)
        try:
            sys.print_exception(exc)
        except Exception:
            print("mcmpy app error: %r" % (exc,))
        try:
            _write_boot_record({"app": app_id, "failures": MAX_BOOT_FAILURES})
        except Exception:
            pass
        _config._set_app_id(None)
        _run_manager_and_exit()
