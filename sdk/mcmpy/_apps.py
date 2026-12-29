"""App installation, registry, validation, loading and shared boot runner.

Apps are standalone Python packages under ``/apps/<id>/`` with an ``app.json``
manifest and an entry module exposing ``setup(app)``.  Each app gets a private
:class:`mcmpy._app.AppContext` and private config volume under
``/config/apps/<id>/``.  Any number of installed apps can be enabled; the boot
hook loads them all into one shared device loop.  Enabled apps, boot failures
and quarantine state live in one atomic ``/config/manager/apps.json`` registry.
Manager mode is a built-in recovery surface, not an installed app.
"""

import os
import sys

try:
    from ujson import dumps as _json_dumps
except ImportError:
    from json import dumps as _json_dumps

from . import _config
from . import storage as _storage
from ._app import AppContext
from ._constants import API_VERSION

APPS_DIR = "/apps"
MANIFEST_NAME = "app.json"
REGISTRY_FILENAME = "apps.json"
STAGING_NAME = ".staging"
PREVIOUS_NAME = ".previous"
MAX_BOOT_FAILURES = 3
PACKAGE_INIT = "__init__.py"

_REQUIRED_MANIFEST = ("id", "name", "version", "api_version", "entry", "files")
_ALLOWED_MANIFEST_KEYS = (
    "id",
    "name",
    "version",
    "description",
    "api_version",
    "entry",
    "files",
    "network",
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


def _is_identifier_char(ch, first=False):
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ch == "_":
        return True
    return not first and ("0" <= ch <= "9")


def _valid_identifier(text):
    if not text or not _is_identifier_char(text[0], first=True):
        return False
    for ch in text[1:]:
        if not _is_identifier_char(ch):
            return False
    return True


def validate_app_id(app_id):
    if not isinstance(app_id, str) or not app_id:
        raise ValueError("app id must be a non-empty string")
    if len(app_id) > 48:
        raise ValueError("app id is too long")
    if not ("a" <= app_id[0] <= "z"):
        raise ValueError("app id must start with a lowercase letter")
    for ch in app_id:
        if not (("a" <= ch <= "z") or ("0" <= ch <= "9") or ch == "_"):
            raise ValueError("app id may only contain a-z, 0-9 and '_'")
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
    for part in entry.split("/"):
        if not _valid_identifier(part):
            raise ValueError("app entry must be a Python module path")
    return entry


def entry_module_name(entry):
    return entry.replace("/", ".")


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
    if PACKAGE_INIT not in seen:
        raise ValueError("app files must include %s" % PACKAGE_INIT)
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
    network = manifest.get("network", "optional")
    if network not in ("optional", "required"):
        raise ValueError("app network must be 'optional' or 'required'")
    return {
        "id": mid,
        "name": name,
        "version": version,
        "description": description,
        "api_version": api_version,
        "entry": entry,
        "files": files,
        "network": network,
    }


def _apps_root(apps_dir):
    return apps_dir.rstrip("/") or "/"


# -- enabled app registry / boot failures -----------------------------------

def _registry_path():
    return _config._CONFIG_ROOT.rstrip("/") + "/manager/" + REGISTRY_FILENAME


def _manager_flag_path():
    return _config._CONFIG_ROOT.rstrip("/") + "/manager/manager.flag"


def _normalize_registry(doc):
    registry = {"version": 1, "enabled": [], "apps": {}}
    if not isinstance(doc, dict):
        return registry
    raw_enabled = doc.get("enabled")
    if isinstance(raw_enabled, list):
        for app_id in raw_enabled:
            if not isinstance(app_id, str) or app_id in registry["enabled"]:
                continue
            try:
                validate_app_id(app_id)
            except ValueError:
                continue
            registry["enabled"].append(app_id)
    raw_apps = doc.get("apps")
    if isinstance(raw_apps, dict):
        for app_id, record in raw_apps.items():
            if not isinstance(record, dict):
                continue
            try:
                validate_app_id(app_id)
            except ValueError:
                continue
            try:
                failures = int(record.get("failures", 0) or 0)
            except Exception:
                failures = 0
            if failures < 0:
                failures = 0
            error = record.get("error", "")
            if not isinstance(error, str):
                error = str(error)
            registry["apps"][app_id] = {
                "failures": failures,
                "faulted": bool(record.get("faulted", False)),
                "error": error[:256],
            }
    return registry


def read_registry():
    doc = _read_json(_registry_path(), {})
    return _normalize_registry(doc)


def write_registry(registry):
    path = _registry_path()
    registry = _normalize_registry(registry)
    _storage.ensure_parent(path)
    _storage.atomic_write(path, _json_dumps(registry).encode() + b"\n")
    return registry


def _app_record(registry, app_id):
    record = registry["apps"].get(app_id)
    if record is None:
        record = {"failures": 0, "faulted": False, "error": ""}
        registry["apps"][app_id] = record
    return record


def enabled_app_ids(apps_dir=APPS_DIR):
    return list(read_registry()["enabled"])


def network_required_apps(apps_dir=APPS_DIR):
    """Return enabled app ids whose manifest declares network required."""
    root = _apps_root(apps_dir)
    out = []
    for app_id in read_registry()["enabled"]:
        try:
            manifest = validate_manifest(load_manifest(_join(root, app_id)), app_id)
        except Exception:
            continue
        if manifest.get("network") == "required":
            out.append(app_id)
    return out


def set_app_enabled(app_id, enabled, apps_dir=APPS_DIR):
    app_id = validate_app_id(app_id)
    app_dir = _join(_apps_root(apps_dir), app_id)
    if enabled:
        if not _is_dir(app_dir):
            raise ValueError("app %r is not installed" % (app_id,))
        manifest = validate_manifest(load_manifest(app_dir), app_id)
        if manifest.get("network") == "required":
            try:
                from . import power

                saving = power.powersaving()
            except Exception:
                saving = False
            if saving:
                raise ValueError(
                    "app %s requires network; disable power saving first" % app_id
                )
    registry = read_registry()
    if enabled:
        if app_id not in registry["enabled"]:
            registry["enabled"].append(app_id)
        registry["apps"][app_id] = {"failures": 0, "faulted": False, "error": ""}
    else:
        try:
            registry["enabled"].remove(app_id)
        except ValueError:
            pass
        registry["apps"].pop(app_id, None)
    write_registry(registry)
    return list(registry["enabled"])


def begin_app_attempt(app_id):
    registry = read_registry()
    record = _app_record(registry, app_id)
    record["failures"] = int(record.get("failures", 0)) + 1
    write_registry(registry)
    return record["failures"]


def record_app_failure(app_id, error):
    registry = read_registry()
    record = _app_record(registry, app_id)
    if int(record.get("failures", 0)) < 1:
        record["failures"] = 1
    record["error"] = str(error)[:256]
    record["faulted"] = int(record["failures"]) >= MAX_BOOT_FAILURES
    write_registry(registry)
    return record


def mark_app_healthy(app_id):
    registry = read_registry()
    if app_id not in registry["apps"]:
        return False
    record = registry["apps"][app_id]
    if not record["failures"] and not record["faulted"] and not record["error"]:
        return False
    registry["apps"][app_id] = {"failures": 0, "faulted": False, "error": ""}
    write_registry(registry)
    return True


def clear_app_failure(app_id):
    return mark_app_healthy(app_id)


def clear_boot_record():
    registry = read_registry()
    registry["apps"] = {}
    write_registry(registry)
    return True


def app_boot_state(app_id):
    return dict(_app_record(read_registry(), app_id))


def list_apps(apps_dir=APPS_DIR):
    root = _apps_root(apps_dir)
    registry = read_registry()
    enabled = registry["enabled"]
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
        record = registry["apps"].get(name) or {
            "failures": 0, "faulted": False, "error": ""
        }
        base = {
            "id": name,
            "enabled": name in enabled,
            "faulted": bool(record.get("faulted", False)),
            "failures": int(record.get("failures", 0)),
            "last_error": record.get("error", ""),
            "size": _tree_size(app_dir),
            "has_previous": _is_dir(_join(root, PREVIOUS_NAME + "/" + name)),
        }
        try:
            manifest = validate_manifest(load_manifest(app_dir), name)
        except ValueError as exc:
            base.update({"valid": False, "error": str(exc)})
            out.append(base)
            continue
        base.update({
            "valid": True,
            "manifest": manifest,
            "name": manifest["name"],
            "version": manifest["version"],
            "description": manifest.get("description", ""),
            "entry": manifest["entry"],
            "api_version": manifest["api_version"],
        })
        out.append(base)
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
    if not (_exists(_join(staged, "__init__.py")) or _exists(_join(staged, "__init__.mpy"))):
        raise ValueError("app package is missing __init__.py")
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
    # A fresh install clears stale failure/quarantine state for this app.
    registry = read_registry()
    registry["apps"].pop(app_id, None)
    write_registry(registry)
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
    if not (_exists(_join(previous, "__init__.py")) or _exists(_join(previous, "__init__.mpy"))):
        raise ValueError("previous app package is missing __init__.py")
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
    registry = read_registry()
    registry["apps"].pop(app_id, None)
    write_registry(registry)
    return manifest


def uninstall_app(app_id, apps_dir=APPS_DIR, config_apps_dir=None, delete_configs=False):
    app_id = validate_app_id(app_id)
    root = _apps_root(apps_dir)
    removed = _remove_tree(_join(root, app_id))
    _remove_tree(_join(_join(root, PREVIOUS_NAME), app_id))
    _remove_tree(_join(_join(root, STAGING_NAME), app_id))
    registry = read_registry()
    try:
        registry["enabled"].remove(app_id)
    except ValueError:
        pass
    registry["apps"].pop(app_id, None)
    write_registry(registry)
    if delete_configs and config_apps_dir:
        cfg_root = config_apps_dir.rstrip("/")
        _remove_tree(_join(cfg_root, app_id))
        _remove_tree(_join(_join(cfg_root, STAGING_NAME), app_id))
    return removed


def manager_mode_supported():
    """Return True when this image has the boot hook for manager mode."""
    try:
        from . import boards

        profile = boards.embedded_profile()
    except Exception:
        return True
    return profile is None or profile.get("image") != "kernel"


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


def boot_decision(apps_dir=APPS_DIR, check_button=True):
    """Choose enabled runnable apps for boot, or manager mode.

    Manager mode wins for the explicit boot flag, the recovery button gesture,
    or when no enabled app is left to start.  Faulted apps are quarantined and
    skipped.  Each runnable app gets one boot attempt recorded in the registry.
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
    registry = read_registry()
    enabled = list(registry["enabled"])
    if not enabled:
        return {"mode": "manager", "reason": "no_app"}
    root = _apps_root(apps_dir)
    try:
        from . import power

        saving = power.powersaving()
    except Exception:
        saving = False
    candidates = []
    skipped_power = []
    for app_id in enabled:
        record = registry["apps"].get(app_id) or {}
        if record.get("faulted"):
            continue
        app_dir = _join(root, app_id)
        try:
            if not _is_dir(app_dir):
                raise ValueError("app %r is not installed" % (app_id,))
            manifest = validate_manifest(load_manifest(app_dir), app_id)
            entry_path = resolve_entry_path(app_dir, manifest["entry"])
            if not entry_path:
                raise ValueError("app entry %r is missing" % manifest["entry"])
            if not (
                _exists(_join(app_dir, "__init__.py"))
                or _exists(_join(app_dir, "__init__.mpy"))
            ):
                raise ValueError("app package is missing __init__.py")
        except Exception as exc:
            begin_app_attempt(app_id)
            record_app_failure(app_id, str(exc))
            try:
                sys.print_exception(exc)
            except Exception:
                print("mcmpy app error: %r" % (exc,))
            continue
        if saving and manifest.get("network") == "required":
            skipped_power.append(app_id)
            continue
        begin_app_attempt(app_id)
        candidates.append({
            "app": app_id,
            "manifest": manifest,
            "app_dir": app_dir,
        })
    if not candidates:
        if skipped_power:
            return {
                "mode": "manager",
                "reason": "power_saving",
                "skipped": skipped_power,
            }
        return {"mode": "manager", "reason": "boot_failures"}
    return {
        "mode": "apps",
        "apps": candidates,
        "apps_dir": root,
    }


# -- package loading and shared boot runner ---------------------------------

def clear_app_modules(app_id):
    modules = getattr(sys, "modules", None)
    if modules is None:
        return
    prefix = app_id + "."
    for name in list(modules.keys()):
        if name == app_id or name.startswith(prefix):
            try:
                del modules[name]
            except Exception:
                pass


def _ensure_apps_path(apps_dir):
    root = _apps_root(apps_dir)
    if root not in sys.path:
        sys.path.insert(0, root)


def load_app_module(app_id, apps_dir, manifest):
    clear_app_modules(app_id)
    _ensure_apps_path(apps_dir)
    fullname = app_id + "." + entry_module_name(manifest["entry"])
    __import__(fullname)
    modules = getattr(sys, "modules", None)
    module = modules.get(fullname) if modules is not None else None
    if module is None:
        package = sys.modules.get(app_id) if modules is not None else None
        module = package
        for part in entry_module_name(manifest["entry"]).split("."):
            module = getattr(module, part)
    return module


def load_app(app_id, apps_dir=APPS_DIR):
    """Import one installed app package and call setup(app)."""
    app_id = validate_app_id(app_id)
    app_dir = _join(_apps_root(apps_dir), app_id)
    manifest = validate_manifest(load_manifest(app_dir), app_id)
    context = AppContext(
        app_id,
        app_dir,
        name=manifest.get("name", app_id),
        version=manifest.get("version", ""),
    )
    try:
        module = load_app_module(app_id, apps_dir, manifest)
        setup = getattr(module, "setup", None)
        if not callable(setup):
            raise ValueError("app entry must define setup(app)")
        setup(context)
    except Exception:
        context.dispose()
        clear_app_modules(app_id)
        raise
    return context, manifest


def load_boot_apps(decision):
    """Load every runnable app from a boot decision, recording failures."""
    loaded = []
    apps_dir = decision.get("apps_dir", APPS_DIR)
    for entry in decision.get("apps", []):
        app_id = entry["app"]
        try:
            context, manifest = load_app(app_id, apps_dir)
        except Exception as exc:
            clear_app_modules(app_id)
            record_app_failure(app_id, str(exc))
            try:
                sys.print_exception(exc)
            except Exception:
                print("mcmpy app error %s: %r" % (app_id, exc))
            continue
        loaded.append((context, manifest))
    return loaded


async def start_loaded_apps(loaded):
    """Start the shared device and app startup hooks, skipping failed apps."""
    from . import _device

    device = _device.get_device()
    device.start(run_boot=False)
    started = []
    for context, manifest in loaded:
        try:
            # Node runtime lifecycle hooks may return startup coroutines
            # (TCP/TLS/BLE server setup); await them while this app is still
            # attributable and rollback-able.
            for node in list(context._nodes):
                pending = getattr(node.runtime, "_pending_coros", None)
                if pending:
                    delayed = list(pending)
                    del pending[:]
                    for coro in delayed:
                        await coro
            await context.run_boot_hooks()
        except Exception as exc:
            context.dispose()
            clear_app_modules(context.id)
            record_app_failure(context.id, str(exc))
            try:
                sys.print_exception(exc)
            except Exception:
                print("mcmpy app error %s: %r" % (context.id, exc))
            continue
        mark_app_healthy(context.id)
        started.append(context)
    return started


def _run_manager_and_exit():
    from . import _manager

    _manager.run_manager_blocking()
    raise SystemExit(0)


def run_apps(decision, step_ms=5):
    """Load, start and run all enabled apps on one shared device loop."""
    loaded = load_boot_apps(decision)
    if not loaded:
        _run_manager_and_exit()
    from . import _device
    from .util import _run_until_complete

    device = _device.get_device()

    async def _run():
        started = await start_loaded_apps(loaded)
        if not started:
            return False
        device._running = True
        await device._loop_after_started(step_ms)
        return True

    if not _run_until_complete(_run()):
        _run_manager_and_exit()
    raise SystemExit(0)


def boot_entry():
    """Frozen boot hook entry point (no legacy /main.py boot path)."""
    decision = boot_decision()
    try:
        from . import _ota

        _ota.confirm_boot()
    except Exception:
        pass
    if decision["mode"] == "manager":
        try:
            from . import power

            power.boot(manager=True)
        except Exception:
            pass
        _run_manager_and_exit()
        return
    try:
        from . import power

        power.boot(manager=False)
    except Exception:
        pass
    run_apps(decision)
