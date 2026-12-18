"""Declarative app config with automatic CLI/companion commands."""

from ._constants import PASS, DROP  # noqa: F401 (re-exported convenience)


class Field:
    kind = "any"

    def __init__(self, default=None, help=""):
        self.default = default
        self.help = help

    def parse(self, raw):
        return raw

    def format(self, value):
        return str(value)


class Str(Field):
    kind = "str"

    def __init__(self, default="", help=""):
        Field.__init__(self, default, help)


class Int(Field):
    kind = "int"

    def __init__(self, default=0, min=None, max=None, help=""):
        Field.__init__(self, default, help)
        self.min = min
        self.max = max

    def parse(self, raw):
        if isinstance(raw, bool):
            value = int(raw)
        elif isinstance(raw, int):
            value = raw
        else:
            value = int(str(raw), 0)
        if self.min is not None and value < self.min:
            raise ValueError("value below minimum %d" % self.min)
        if self.max is not None and value > self.max:
            raise ValueError("value above maximum %d" % self.max)
        return value


class Bool(Field):
    kind = "bool"

    def __init__(self, default=False, help=""):
        Field.__init__(self, default, help)

    def parse(self, raw):
        if isinstance(raw, bool):
            return raw
        s = str(raw).strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
        raise ValueError("expected bool (true/false/on/off)")


class Float(Field):
    kind = "float"

    def __init__(self, default=0.0, min=None, max=None, help=""):
        Field.__init__(self, default, help)
        self.min = min
        self.max = max

    def parse(self, raw):
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            value = float(raw)
        else:
            value = float(str(raw))
        if self.min is not None and value < self.min:
            raise ValueError("value below minimum %s" % self.min)
        if self.max is not None and value > self.max:
            raise ValueError("value above maximum %s" % self.max)
        return value


class Config:
    """Typed app settings. Registers with the active runtime and persists to core KV."""

    def __init__(self, app, **fields):
        if not isinstance(app, str) or not app:
            raise ValueError("app name required")
        for key, value in fields.items():
            if not isinstance(value, Field):
                raise TypeError("Config field %s must be a Field (Str/Int/Bool/Float)" % key)
        self._app = app
        self._fields = fields
        self._values = {}
        for key, field in fields.items():
            self._values[key] = field.default
        self._runtime = None
        try:
            from . import _runtime

            rt = _runtime.get_runtime()
            if rt is not None:
                rt.register_config(self)
        except ImportError:
            pass

    @property
    def app(self):
        return self._app

    def _attach(self, runtime):
        self._runtime = runtime
        for key in self._fields:
            stored = runtime.backend.kv_get("%s.%s" % (self._app, key))
            if stored is not None:
                try:
                    self._values[key] = self._fields[key].parse(stored.decode())
                except Exception:
                    pass

    def __getattr__(self, name):
        values = self.__dict__.get("_values")
        if values is not None and name in values:
            return values[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        if "_fields" in self.__dict__ and name in self._fields:
            self.set(name, value)
            return
        object.__setattr__(self, name, value)

    def set(self, key, raw):
        if key not in self._fields:
            raise KeyError("unknown config key %s" % key)
        field = self._fields[key]
        value = field.parse(raw)
        self._values[key] = value
        if self._runtime is not None:
            self._runtime.backend.kv_set("%s.%s" % (self._app, key), field.format(value).encode())
        return value

    def get(self, key):
        if key not in self._fields:
            raise KeyError("unknown config key %s" % key)
        return self._values[key]

    def to_dict(self):
        return dict(self._values)

    def schema(self):
        out = []
        for key, field in self._fields.items():
            out.append((key, field.kind, field.format(field.default), field.help))
        return out

    def __repr__(self):
        return "<Config %s %s>" % (self._app, self._values)
