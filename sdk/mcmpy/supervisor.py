"""App supervisor: manifest validation, loading from /apps, safe mode.

An app is a directory containing ``app.json`` and an entry script (default
``main.py``). The entry script uses the normal ``mcmpy`` decorators; the
supervisor executes it, tracks everything it registered, and can unload/reload
it later.

    {
      "name": "bot",
      "version": "0.1.0",
      "api_version": 1,
      "entry": "main.py",
      "enabled": true,
      "capabilities": ["radio", "config", "commands"],
      "channels": ["home"],
      "description": "example bot"
    }

Safe mode: a boot counter is kept in core KV (and saved to ``state_path`` when
provided). If the node boots ``safe_mode_threshold`` times without a healthy
settle, apps are skipped; ``supervisor reset`` clears the counter.
"""

import os
import sys

try:
    import json
except ImportError:  # older MicroPython builds
    import ujson as json

from ._constants import API_VERSION


def _join(a, b):
    if not a:
        return b
    if a.endswith("/"):
        return a + b
    return a + "/" + b


def _exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _isdir(path):
    try:
        os.listdir(path)
        return True
    except OSError:
        return False


KV_BOOT_COUNT = "sys.boot_count"
KV_SAFE_MODE = "sys.safe_mode"


class AppRecord:
    __slots__ = ("name", "path", "manifest", "status", "error", "ns")

    def __init__(self, name, path, manifest=None, status="pending", error=None):
        self.name = name
        self.path = path
        self.manifest = manifest or {}
        self.status = status
        self.error = error
        self.ns = None

    def to_dict(self):
        return {
            "name": self.name,
            "path": self.path,
            "version": self.manifest.get("version", "0.0.0"),
            "api_version": self.manifest.get("api_version", 1),
            "status": self.status,
            "error": self.error,
            "description": self.manifest.get("description", ""),
            "capabilities": self.manifest.get("capabilities", []),
            "channels": self.manifest.get("channels", []),
        }


def validate_manifest(manifest, default_name=None):
    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")
    name = manifest.get("name", default_name)
    if not isinstance(name, str) or not name:
        raise ValueError("manifest name is required")
    version = manifest.get("version", "0.0.0")
    if not isinstance(version, str):
        raise ValueError("version must be a string")
    api_version = manifest.get("api_version", API_VERSION)
    if not isinstance(api_version, int) or isinstance(api_version, bool):
        raise ValueError("api_version must be an integer")
    if api_version < 1 or api_version > API_VERSION:
        raise ValueError("unsupported api_version %d (kernel API %d)" % (api_version, API_VERSION))
    entry = manifest.get("entry", "main.py")
    if not isinstance(entry, str) or not entry or "/" in entry or "\\" in entry or entry.startswith("."):
        raise ValueError("entry must be a simple .py filename")
    enabled = manifest.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be a boolean")
    capabilities = manifest.get("capabilities", [])
    if not isinstance(capabilities, list) or any(not isinstance(c, str) for c in capabilities):
        raise ValueError("capabilities must be a list of strings")
    channels = manifest.get("channels", [])
    if not isinstance(channels, list) or any(not isinstance(c, str) for c in channels):
        raise ValueError("channels must be a list of strings")
    description = manifest.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    return {
        "name": name,
        "version": version,
        "api_version": api_version,
        "entry": entry,
        "enabled": enabled,
        "capabilities": capabilities,
        "channels": channels,
        "description": description,
    }


class Supervisor:
    def __init__(
        self,
        runtime,
        apps_dir="/apps",
        state_path=None,
        safe_mode=False,
        safe_mode_threshold=3,
        settle_seconds=10,
        auto_commands=True,
        auto_save_seconds=30,
        trusted_signers=None,
    ):
        self.runtime = runtime
        self.apps_dir = apps_dir
        self.state_path = state_path
        self.force_safe_mode = bool(safe_mode)
        self.safe_mode_threshold = safe_mode_threshold
        self.settle_seconds = settle_seconds
        self.auto_save_seconds = auto_save_seconds
        self._autosave_scheduled = False
        self.trusted_signers = []
        if trusted_signers:
            from .bundle import _normalize_signers

            self.trusted_signers = _normalize_signers(trusted_signers)
        self.safe_mode = False
        self.healthy = False
        self.boot_count = 0
        self.records = {}
        self._order = []
        self._app_paths = {}
        self._settle_scheduled = False
        runtime.supervisor = self
        if auto_commands:
            self._register_commands()

    # -- manifest/discovery ----------------------------------------------

    def _read_manifest(self, app_dir, dir_name):
        path = _join(app_dir, "app.json")
        try:
            with open(path, "r") as f:
                raw = f.read()
        except OSError:
            raise ValueError("missing app.json")
        try:
            manifest = json.loads(raw)
        except Exception as exc:
            raise ValueError("invalid app.json: %r" % (exc,))
        return validate_manifest(manifest, dir_name)

    def discover(self):
        found = []
        try:
            names = os.listdir(self.apps_dir)
        except OSError:
            return found
        for dir_name in sorted(names):
            app_dir = _join(self.apps_dir, dir_name)
            try:
                if not _isdir(app_dir):
                    continue
            except OSError:
                continue
            found.append((dir_name, app_dir))
        return found

    # -- loading ----------------------------------------------------------

    def _load_state(self):
        if self.state_path and (_exists(self.state_path) or _exists(self.state_path + ".bak")):
            try:
                self.runtime.load(self.state_path)
            except Exception:
                pass

    def _save_state(self):
        if self.state_path:
            try:
                self.runtime.save(self.state_path)
            except Exception:
                pass

    def _autosave_tick(self):
        if self.state_path and self.runtime.is_dirty():
            self._save_state()

    def _register_commands(self):
        rt = self.runtime
        prev = rt.begin_app(None)

        def _cmd_supervisor(args):
            parts = (args or "").strip().split()
            action = parts[0] if parts else "status"
            if action in ("status", ""):
                out = [
                    "safe_mode=%s boot_count=%d healthy=%s dirty=%s apps_dir=%s"
                    % (
                        self.safe_mode,
                        self.boot_count,
                        self.healthy,
                        self.runtime.is_dirty(),
                        self.apps_dir,
                    )
                ]
                for name in self._order:
                    rec = self.records[name]
                    line = "%s %s %s" % (name, rec.status, rec.manifest.get("version", "?"))
                    if rec.error:
                        line += " (%s)" % rec.error
                    out.append(line)
                return "\n".join(out)
            if action == "reset":
                self.clear_safe_mode()
                return "safe mode cleared; reboot to load apps"
            if action == "healthy":
                self.mark_healthy()
                return "boot counter reset"
            if action == "save":
                self._save_state()
                return "saved"
            return "error: usage: supervisor [status|reset|healthy|save]"

        def _cmd_app(args):
            parts = (args or "").strip().split()
            action = parts[0] if parts else "list"
            if action == "list":
                if not self._order:
                    return "(no apps)"
                return "\n".join(
                    "%s %s" % (n, self.records[n].status) for n in self._order
                )
            if action == "info":
                if len(parts) < 2 or parts[1] not in self.records:
                    return "error: usage: app info <name>"
                return json.dumps(self.records[parts[1]].to_dict())
            if action in ("enable", "disable", "reload", "rollback"):
                if len(parts) < 2:
                    return "error: usage: app %s <name>" % action
                name = parts[1]
                if action == "enable":
                    return self.enable_app(name)
                if action == "disable":
                    return self.disable_app(name)
                if action == "rollback":
                    return self.rollback_app(name)
                return self.reload_app(name)
            if action == "install":
                if len(parts) < 2:
                    return "error: usage: app install <bundle-path>"
                try:
                    with open(parts[1], "rb") as f:
                        data = f.read()
                except OSError as exc:
                    return "error: %r" % (exc,)
                try:
                    res = self.install_bundle(data)
                except Exception as exc:
                    return "error: %r" % (exc,)
                return "installed %s %s (%s)" % (res["name"], res["version"], res["status"])
            return "error: usage: app [list|info|enable|disable|reload|rollback|install] ..."

        rt.command("supervisor", _cmd_supervisor)
        rt.command("app", _cmd_app)
        rt.end_app(prev)

    def _check_capabilities(self, manifest):
        for cap in manifest.get("capabilities", []):
            if cap not in self.runtime.capabilities:
                raise ValueError("missing capability %r" % (cap,))

    def _check_channels(self, manifest):
        for name in manifest.get("channels", []):
            try:
                self.runtime._channel_hash(name)
            except Exception:
                raise ValueError("missing channel %r" % (name,))

    def _load_manifest_app(self, name, app_dir, manifest, record=None):
        if record is None:
            record = self.records.get(name)
        if record is None:
            record = AppRecord(name, app_dir, manifest)
            self.records[name] = record
            if name not in self._order:
                self._order.append(name)
        record.path = app_dir
        record.manifest = manifest
        record.error = None
        try:
            self._check_capabilities(manifest)
            self._check_channels(manifest)
        except Exception as exc:
            record.status = "failed"
            record.error = repr(exc)
            return False
        entry_path = _join(app_dir, manifest["entry"])
        try:
            with open(entry_path, "r") as f:
                source = f.read()
        except OSError as exc:
            record.status = "failed"
            record.error = "entry read failed: %r" % (exc,)
            return False
        added_path = False
        if app_dir not in sys.path:
            sys.path.append(app_dir)
            added_path = True
            self._app_paths[name] = app_dir
        with self.runtime:
            prev = self.runtime.begin_app(name)
            try:
                code = compile(source, entry_path, "exec")
                ns = {"__name__": "mcmpy_app_" + name, "__file__": entry_path}
                exec(code, ns)
                record.ns = ns
                record.status = "loaded"
                record.error = None
                return True
            except Exception as exc:
                self.runtime.unload_app(name)
                record.status = "failed"
                record.error = repr(exc)
                if added_path:
                    try:
                        sys.path.remove(app_dir)
                    except ValueError:
                        pass
                    self._app_paths.pop(name, None)
                return False
            finally:
                self.runtime.end_app(prev)

    def load_all(self):
        self._load_state()
        try:
            count = int((self.runtime.kv_get(KV_BOOT_COUNT) or b"0").decode())
        except Exception:
            count = 0
        self.boot_count = count + 1
        self.runtime.kv_set(KV_BOOT_COUNT, str(self.boot_count).encode())
        self.safe_mode = self.force_safe_mode or (
            self.safe_mode_threshold > 0 and self.boot_count >= self.safe_mode_threshold
        )
        self.runtime.kv_set(KV_SAFE_MODE, b"1" if self.safe_mode else b"0")
        self.healthy = False

        for dir_name, app_dir in self.discover():
            name = dir_name
            manifest = None
            record = AppRecord(name, app_dir)
            try:
                manifest = self._read_manifest(app_dir, dir_name)
                name = manifest["name"]
                record.name = name
                record.manifest = manifest
            except Exception as exc:
                record.status = "failed"
                record.error = repr(exc)
                self.records[name] = record
                if name not in self._order:
                    self._order.append(name)
                continue
            if name in self.records:
                record = self.records[name]
                record.path = app_dir
                record.manifest = manifest
            else:
                self.records[name] = record
                self._order.append(name)
            if self.safe_mode:
                record.status = "blocked"
                record.error = "safe mode"
                continue
            if not manifest["enabled"] or self.runtime.kv_get("app.%s.disabled" % name) == b"1":
                record.status = "disabled"
                continue
            self._load_manifest_app(name, app_dir, manifest, record)

        if not self.safe_mode and self.settle_seconds and self.settle_seconds > 0:
            if not self._settle_scheduled:
                self.runtime.after(seconds=self.settle_seconds, fn=self._on_settle)
                self._settle_scheduled = True
        if (
            self.state_path
            and self.auto_save_seconds
            and self.auto_save_seconds > 0
            and not self._autosave_scheduled
        ):
            self.runtime.every(seconds=self.auto_save_seconds, fn=self._autosave_tick)
            self._autosave_scheduled = True
        self._save_state()
        return [self.records[n] for n in self._order]

    def _on_settle(self):
        if not self.safe_mode:
            self.mark_healthy()

    def mark_healthy(self):
        self.boot_count = 0
        self.healthy = True
        self.runtime.kv_set(KV_BOOT_COUNT, b"0")
        self.runtime.kv_set(KV_SAFE_MODE, b"0")
        self._save_state()

    def clear_safe_mode(self):
        self.safe_mode = False
        self.force_safe_mode = False
        self.boot_count = 0
        self.healthy = True
        self.runtime.kv_set(KV_BOOT_COUNT, b"0")
        self.runtime.kv_set(KV_SAFE_MODE, b"0")
        self._save_state()

    def unload_app(self, name):
        rec = self.records.get(name)
        if rec is None:
            return "error: unknown app %r" % (name,)
        self.runtime.unload_app(name)
        app_dir = self._app_paths.pop(name, None)
        if app_dir is not None:
            try:
                sys.path.remove(app_dir)
            except ValueError:
                pass
        rec.status = "unloaded"
        rec.ns = None
        return "unloaded %s" % name

    def reload_app(self, name):
        rec = self.records.get(name)
        if rec is None:
            return "error: unknown app %r" % (name,)
        if self.safe_mode:
            return "error: safe mode active"
        if not rec.manifest:
            return "error: app has no valid manifest"
        self.unload_app(name)
        if self._load_manifest_app(name, rec.path, rec.manifest, rec):
            return "reloaded %s" % name
        return "error: reload failed: %s" % (rec.error or "unknown")

    def disable_app(self, name):
        rec = self.records.get(name)
        if rec is None:
            return "error: unknown app %r" % (name,)
        self.runtime.kv_set("app.%s.disabled" % name, b"1")
        self.runtime.unload_app(name)
        app_dir = self._app_paths.pop(name, None)
        if app_dir is not None:
            try:
                sys.path.remove(app_dir)
            except ValueError:
                pass
        rec.status = "disabled"
        rec.ns = None
        self._save_state()
        return "disabled %s" % name

    def enable_app(self, name):
        rec = self.records.get(name)
        if rec is None:
            return "error: unknown app %r" % (name,)
        self.runtime.kv_del("app.%s.disabled" % name)
        if self.safe_mode:
            self._save_state()
            return "enabled %s (safe mode: reboot to load)" % name
        if not rec.manifest:
            self._save_state()
            return "error: app has no valid manifest"
        if self._load_manifest_app(name, rec.path, rec.manifest, rec):
            self._save_state()
            return "enabled %s" % name
        self._save_state()
        return "error: enable failed: %s" % (rec.error or "unknown")

    def refresh_app(self, name):
        """Discover/reload an app directory that was just installed or swapped."""
        app_dir = _join(self.apps_dir, name)
        rec = self.records.get(name)
        if rec is None:
            manifest = None
            try:
                manifest = self._read_manifest(app_dir, name)
                name = manifest["name"]
            except Exception as exc:
                rec = AppRecord(name, app_dir, status="failed", error=repr(exc))
                self.records[name] = rec
                if name not in self._order:
                    self._order.append(name)
                return "error: %r" % (exc,)
            rec = AppRecord(name, app_dir, manifest)
            self.records[name] = rec
            if name not in self._order:
                self._order.append(name)
        else:
            try:
                rec.manifest = self._read_manifest(app_dir, name)
            except Exception as exc:
                rec.status = "failed"
                rec.error = repr(exc)
                return "error: %r" % (exc,)
        if self.safe_mode:
            rec.status = "blocked"
            rec.error = "safe mode"
            return "error: safe mode active"
        if not rec.manifest.get("enabled", True) or self.runtime.kv_get("app.%s.disabled" % name) == b"1":
            rec.status = "disabled"
            rec.error = None
            return "disabled %s" % name
        self.unload_app(name)
        if self._load_manifest_app(name, app_dir, rec.manifest, rec):
            return "reloaded %s" % name
        return "error: reload failed: %s" % (rec.error or "unknown")

    def install_bundle(self, data, allowed_signers=None, allow_unsigned=False):
        from .bundle import install_bundle

        signers = self.trusted_signers if allowed_signers is None else allowed_signers
        if not signers and not allow_unsigned:
            raise ValueError("no trusted signers configured")
        return install_bundle(
            self.runtime,
            self.apps_dir,
            data,
            allowed_signers=signers,
            allow_unsigned=allow_unsigned,
            supervisor=self,
        )

    def rollback_app(self, name):
        from .bundle import has_rollback, rollback_app

        if name not in self.records and not has_rollback(self.apps_dir, name):
            return "error: unknown app %r" % (name,)
        try:
            rollback_app(self.apps_dir, name)
        except Exception as exc:
            return "error: %r" % (exc,)
        res = self.refresh_app(name)
        if res.startswith("error:"):
            return "rolled back %s (load failed: %s)" % (name, res[7:])
        self._save_state()
        return "rolled back %s" % name

    def status(self):
        return {
            "safe_mode": self.safe_mode,
            "boot_count": self.boot_count,
            "healthy": self.healthy,
            "apps": [self.records[n].to_dict() for n in self._order],
        }
