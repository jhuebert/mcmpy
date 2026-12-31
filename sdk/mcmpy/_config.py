"""Typed, schema-backed persistent configuration.

A ``Config`` is a named document made of typed fields.  Field values are
accessed through bound field handles::

    cfg = mesh.Config(
        "filter",
        min_snr=mesh.Float(-12.0, min=-30.0, max=10.0, help="drop threshold"),
    )
    cfg.min_snr.get()
    cfg.min_snr.set(-10.0)
    cfg.min_snr.schema()
    cfg.save()

There is intentionally no generic ``cfg.get("key")``/``cfg.set("key", value)``
API: the schema is known up front, which keeps validation and migration exact.
Every field starts at its declared default when no persisted value is present.
"""

try:
    import json
except ImportError:  # pragma: no cover - older MicroPython builds
    import ujson as json

from . import storage as _storage
from .boards import SUPPORTED_BANDWIDTHS_HZ
from .util import _add_listener, _remove_listener

_UNSET = object()

CONFIG_FILENAME = "config.json"
ACL_FILENAME = "acl.json"
ADVERTS_FILENAME = "adverts.json"
BLE_SECRETS_FILENAME = "ble_secrets.json"


def config_file_path(path, filename=CONFIG_FILENAME):
    """Return a file path inside a config directory."""
    if not path:
        return None
    if path.endswith("/"):
        return path + filename
    return path + "/" + filename


_CONFIG_ROOT = "/config"


def app_root(app_id):
    """Return the private config root for an app, with no trailing slash."""
    root = _CONFIG_ROOT.rstrip("/")
    if not app_id:
        return root or "/"
    return (root or "") + "/apps/" + app_id


def app_config_dir(app_id, name=None):
    """Return an app's config directory, with a trailing slash."""
    if name:
        return _default_path(name, app_id=app_id)
    root = app_root(app_id)
    return root if root.endswith("/") else root + "/"


def _default_path(name, global_root=False, app_id=None):
    if not name:
        return None
    if global_root:
        root = _CONFIG_ROOT
    elif app_id:
        root = app_root(app_id)
    else:
        root = _CONFIG_ROOT
    root = (root or "").rstrip("/")
    return (root or "") + "/" + name + "/"


class Field:
    """Base field definition (schema + validation)."""

    kind = "any"

    def __init__(self, default=None, help="", secret=False):
        self.default = default
        self.help = help
        self.secret = secret
        self._check(default)

    def _check(self, value):
        return value

    def validate(self, value):
        return self._check(value)

    def parse(self, raw):
        """Parse a CLI/serialized string into a typed value."""
        return self.validate(raw)

    def format(self, value):
        return str(value)

    def to_json(self, value):
        return value

    def from_json(self, raw):
        return self.validate(raw)

    def schema(self, name):
        out = {
            "name": name,
            "type": self.kind,
            "default": self.default,
            "default_text": self.format(self.default),
            "help": self.help,
            "secret": bool(self.secret),
        }
        return out


class _SizedField(Field):
    def __init__(self, default="", min_len=None, max_len=None, help="", secret=False):
        self.min_len = min_len
        self.max_len = max_len
        Field.__init__(self, default, help=help, secret=secret)

    def _check_len(self, value, label):
        if self.min_len is not None and len(value) < self.min_len:
            raise ValueError("%s shorter than minimum %d" % (label, self.min_len))
        if self.max_len is not None and len(value) > self.max_len:
            raise ValueError("%s longer than maximum %d" % (label, self.max_len))

    def schema(self, name):
        out = Field.schema(self, name)
        out["min_len"] = self.min_len
        out["max_len"] = self.max_len
        return out


class Str(_SizedField):
    kind = "str"

    def _check(self, value):
        if not isinstance(value, str):
            raise TypeError("expected str")
        self._check_len(value, "string")
        return value

    def parse(self, raw):
        if isinstance(raw, str):
            return self.validate(raw)
        raise ValueError("expected string")


class _Choice(Str):
    """String field constrained to a closed set of choices."""

    def __init__(self, default, choices, help=""):
        self.choices = tuple(choices)
        max_len = max(len(item) for item in self.choices)
        Str.__init__(self, default, max_len=max_len, help=help)

    def _check(self, value):
        value = Str._check(self, value)
        if value not in self.choices:
            raise ValueError("value must be one of: %s" % ", ".join(self.choices))
        return value

    def schema(self, name):
        out = Str.schema(self, name)
        out["choices"] = list(self.choices)
        return out


class _RangeField(Field):
    def __init__(self, default, min=None, max=None, help="", secret=False):
        self.min = min
        self.max = max
        Field.__init__(self, default, help=help, secret=secret)

    def schema(self, name):
        out = Field.schema(self, name)
        out["min"] = self.min
        out["max"] = self.max
        return out


class Int(_RangeField):
    kind = "int"

    def __init__(self, default=0, min=None, max=None, help="", secret=False):
        _RangeField.__init__(self, default, min, max, help, secret)

    def _check(self, value):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("expected int")
        if self.min is not None and value < self.min:
            raise ValueError("value below minimum %d" % self.min)
        if self.max is not None and value > self.max:
            raise ValueError("value above maximum %d" % self.max)
        return value

    def parse(self, raw):
        if isinstance(raw, bool):
            raise ValueError("expected int")
        if isinstance(raw, int):
            return self.validate(raw)
        text = str(raw).strip()
        try:
            value = int(text, 0)
        except ValueError:
            value = int(text)
        return self.validate(value)


class _DiscreteInt(Int):
    """Integer field constrained to an explicit set of values."""

    def __init__(self, default=0, choices=(), help=""):
        self.choices = tuple(choices)
        Int.__init__(self, default, min=min(self.choices), max=max(self.choices), help=help)

    def _check(self, value):
        value = Int._check(self, value)
        if value not in self.choices:
            raise ValueError("value must be one of: %s" % ", ".join(str(v) for v in self.choices))
        return value

    def schema(self, name):
        out = Int.schema(self, name)
        out["choices"] = list(self.choices)
        return out


class Float(_RangeField):
    kind = "float"

    def __init__(self, default=0.0, min=None, max=None, help="", secret=False):
        _RangeField.__init__(self, default, min, max, help, secret)

    def _check(self, value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError("expected float")
        value = float(value)
        if self.min is not None and value < self.min:
            raise ValueError("value below minimum %s" % self.min)
        if self.max is not None and value > self.max:
            raise ValueError("value above maximum %s" % self.max)
        return value

    def parse(self, raw):
        if isinstance(raw, bool):
            raise ValueError("expected float")
        if isinstance(raw, (int, float)):
            return self.validate(raw)
        return self.validate(float(str(raw).strip()))

    def to_json(self, value):
        return float(value)


class Bool(Field):
    kind = "bool"

    def __init__(self, default=False, help="", secret=False):
        Field.__init__(self, default, help=help, secret=secret)

    def _check(self, value):
        if not isinstance(value, bool):
            raise TypeError("expected bool")
        return value

    def parse(self, raw):
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
        raise ValueError("expected bool (true/false/on/off)")


class Bytes(_SizedField):
    kind = "bytes"

    def __init__(
        self, default=b"", min_len=None, max_len=None, help="", secret=False
    ):
        if isinstance(default, (bytearray, memoryview)):
            default = bytes(default)
        _SizedField.__init__(self, default, min_len, max_len, help, secret)

    def _check(self, value):
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise TypeError("expected bytes")
        value = bytes(value)
        self._check_len(value, "bytes")
        return value

    def parse(self, raw):
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return self.validate(raw)
        text = str(raw).strip()
        if not text:
            return b""
        if text.startswith("0x") or text.startswith("0X"):
            text = text[2:]
        if len(text) % 2:
            raise ValueError("hex string must have an even length")
        return self.validate(bytes.fromhex(text))

    def format(self, value):
        value = bytes(value)
        return value.hex() if len(value) else ""

    def to_json(self, value):
        return bytes(value).hex()

    def from_json(self, raw):
        if isinstance(raw, str):
            if not raw:
                return b""
            return self.validate(bytes.fromhex(raw))
        return self.validate(raw)

    def schema(self, name):
        out = _SizedField.schema(self, name)
        # Keep schema JSON-safe / non-leaking by default.
        out["default"] = self.format(self.default)
        return out


class BoundField:
    """A field definition bound to one Config instance."""

    __slots__ = ("config", "name", "definition")

    def __init__(self, config, name, definition):
        self.config = config
        self.name = name
        self.definition = definition

    def get(self):
        return self.config._values[self.name]

    def set(self, value):
        definition = self.definition
        value = definition.validate(value)
        self.config._field_set(self.name, value, autosave=True)
        return value

    def _set_from_cli(self, raw):
        value = self.definition.parse(raw)
        self.config._field_set(self.name, value, autosave=True)
        return value

    def _set_internal(self, value):
        value = self.definition.validate(value)
        self.config._field_set(self.name, value, autosave=False, notify=False)
        return value

    def schema(self):
        return self.definition.schema(self.name)

    def __repr__(self):
        return "<Field %s=%r>" % (self.name, self.get())

    def __str__(self):
        return self.definition.format(self.get())

    def __bool__(self):
        return bool(self.get())

    def __eq__(self, other):
        if isinstance(other, BoundField):
            return self.get() == other.get()
        return self.get() == other

    def __ne__(self, other):
        return not self.__eq__(other)


_CONFIG_RESERVED = frozenset(
    (
        "config_name",
        "app",
        "path",
        "save",
        "autosave",
        "schema",
        "is_dirty",
        "clear_dirty",
        "_fields",
        "_values",
        "_path",
        "_autosave",
        "_persisted",
        "_dirty",
        "_listeners",
    )
)


class Config:
    """Generic schema-backed persistent config document."""

    _FIXED_FIELDS = None

    def __init__(self, name=None, autosave=True, _app_id=None, **fields):
        object.__setattr__(self, "_fields", {})
        object.__setattr__(self, "_values", {})
        object.__setattr__(self, "_listeners", [])
        object.__setattr__(self, "_dirty", False)
        object.__setattr__(self, "_persisted", False)

        fixed = self._FIXED_FIELDS
        if name is not None and not isinstance(name, str):
            raise TypeError("config name must be a string")
        config_name = name or ""
        if fixed is not None:
            if fields:
                raise TypeError(
                    "%s has a fixed schema; extra fields are not allowed"
                    % type(self).__name__
                )
            definitions = dict(fixed)
        else:
            definitions = {}
            for key, definition in fields.items():
                if not isinstance(definition, Field):
                    raise TypeError(
                        "Config field %s must be a Field (Str/Int/Float/Bool/Bytes)"
                        % key
                    )
                if key in _CONFIG_RESERVED or key.startswith("_"):
                    raise ValueError("reserved config field name %r" % key)
                definitions[key] = definition

        object.__setattr__(self, "config_name", config_name)
        object.__setattr__(
            self,
            "_path",
            _default_path(
                config_name,
                getattr(type(self), "_GLOBAL", False),
                app_id=_app_id,
            ),
        )
        object.__setattr__(self, "_autosave", bool(autosave))

        # Bind fields and defaults.
        for key, definition in definitions.items():
            self._fields[key] = BoundField(self, key, definition)
            self._values[key] = definition.validate(definition.default)

        if self._path:
            file_path = config_file_path(self._path)
            if _storage._exists(file_path):
                self._load_file(file_path)
            elif _storage._exists(file_path + ".bak"):
                self._load_file(file_path + ".bak")

    # -- properties -------------------------------------------------------

    @property
    def path(self):
        return self._path

    def __getattr__(self, name):
        fields = self.__dict__.get("_fields")
        if fields is not None and name in fields:
            return fields[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        fields = self.__dict__.get("_fields")
        if fields is not None and name in fields:
            raise AttributeError(
                "use %s.%s.set(value) instead of attribute assignment" % (type(self).__name__, name)
            )
        if fields is not None and not name.startswith("_") and not hasattr(type(self), name):
            raise AttributeError("unknown config attribute %r" % name)
        object.__setattr__(self, name, value)

    # -- persistence ------------------------------------------------------

    def is_dirty(self):
        return bool(self._dirty)

    def clear_dirty(self):
        object.__setattr__(self, "_dirty", False)

    def _encode(self):
        data = {}
        for key in self._fields:
            definition = self._fields[key].definition
            data[key] = definition.to_json(self._values[key])
        # Flat JSON key/value document: new/removed fields can evolve the
        # schema without a wrapper format or version header. Unknown keys are
        # ignored on load and disappear on the next save.
        return json.dumps(data).encode() + b"\n"

    def _load_file(self, path):
        try:
            raw = _storage.read_file(path)
        except OSError:
            return False
        try:
            doc = json.loads(raw.decode())
        except Exception:
            return False
        if not isinstance(doc, dict):
            return False
        for key, bound in self._fields.items():
            if key not in doc:
                continue
            try:
                value = bound.definition.from_json(doc[key])
            except Exception:
                continue
            self._values[key] = value
        object.__setattr__(self, "_persisted", True)
        object.__setattr__(self, "_dirty", False)
        return True

    def save(self):
        """Persist the config now. Returns True on success."""
        path = self._path
        if not path:
            return False
        data = self._encode()
        _storage.atomic_write(config_file_path(path), data)
        object.__setattr__(self, "_persisted", True)
        object.__setattr__(self, "_dirty", False)
        return True

    def autosave(self, value=_UNSET):
        if value is _UNSET:
            return self._autosave
        object.__setattr__(self, "_autosave", bool(value))
        if value and self._dirty:
            self._maybe_autosave()
        return self

    def _maybe_autosave(self):
        if not self._autosave or not self._path:
            return
        try:
            self.save()
        except OSError:
            # Keep values in memory if the filesystem is not available (e.g.
            # CPython tests without a writable /config). An explicit save()
            # still raises so callers can see real errors.
            pass

    # -- internal updates -------------------------------------------------

    def _field_set(self, name, value, autosave=True, notify=True):
        if name not in self._fields:
            raise KeyError(name)
        changed = self._values.get(name) != value
        self._values[name] = value
        object.__setattr__(self, "_dirty", True)
        if notify:
            for fn in list(self._listeners):
                try:
                    fn(self, name, value)
                except Exception:
                    pass
        if autosave and self._autosave:
            self._maybe_autosave()
        return changed

    def _set_internal(self, name, value):
        """Update a field without notifying/mirroring or triggering autosave."""
        return self._fields[name]._set_internal(value)

    def add_listener(self, fn):
        return _add_listener(self._listeners, fn)

    def remove_listener(self, fn):
        _remove_listener(self._listeners, fn)

    # -- introspection ----------------------------------------------------

    def schema(self):
        """Return a mapping of field name -> field schema metadata."""
        out = {}
        for key in self._fields:
            out[key] = self._fields[key].schema()
        return out

    def __repr__(self):
        return "<%s %s fields=%s>" % (
            type(self).__name__,
            self.config_name,
            sorted(self._fields.keys()),
        )


# Fixed node config schemas. Core node implementations own these fields; user
# code selects the node config name and interacts through node methods.
_NODE_FIELDS = {
    "version": Int(1, min=1, help="node config schema version"),
    "name": Str("", max_len=31, help="node display name"),
    "private_key": Bytes(b"", min_len=0, max_len=64, secret=True, help="Ed25519 identity seed/private key"),
    "public_key": Bytes(b"", min_len=0, max_len=32, help="Ed25519 public key"),
    "latitude": Float(0.0, min=-90.0, max=90.0, help="node latitude in degrees"),
    "longitude": Float(0.0, min=-180.0, max=180.0, help="node longitude in degrees"),
    "multi_acks": Bool(False, help="send two ACKs for direct messages (multipart + final)"),
    "repeat": Bool(False, help="client repeat mode enabled (companion radio)"),
    "path_hash_mode": Int(0, min=0, max=2, help="path hash size mode 0..2"),
    "autoadd_config": Int(0, min=0, max=255, help="contact auto-add bitmask"),
    "autoadd_max_hops": Int(0, min=0, max=64, help="contact auto-add max hop count"),
    "manual_add_contacts": Int(0, min=0, max=255, help="manual contact add flags"),
    "telemetry_modes": Int(0, min=0, max=63, help="packed telemetry mode flags"),
    "advert_loc_policy": Int(0, min=0, max=2, help="advert location policy"),
    "ble_pin": Int(0, min=0, max=999999, help="BLE pairing PIN"),
    "tuning_rx_ms": Int(0, min=0, help="rx delay tuning in ms"),
    "default_scope_name": Str("", max_len=31, help="default flood scope name"),
    "default_scope_key": Bytes(b"", max_len=16, help="default flood scope transport key"),
    "guest_password": Str("", max_len=15, help="guest password"),
    "read_only_password": Str("", max_len=15, help="read-only password"),
    "allow_read_only": Bool(False, help="allow read-only logins"),
    "owner_info": Str("", max_len=120, help="owner info text"),
    "flood_max": Int(64, min=0, max=64, help="max flood hops"),
    "flood_max_unscoped": Int(64, min=0, max=64, help="max unscoped flood hops"),
    "flood_max_advert": Int(8, min=0, max=64, help="max flood hops for adverts"),
    "loop_detect": Int(1, min=0, max=3, help="flood loop detection mode"),
    "rx_delay_base": Float(0.0, min=0.0, max=20.0, help="flood rx delay base"),
    "tx_delay_factor": Float(0.5, min=0.0, max=2.0, help="flood tx delay factor"),
    "direct_tx_delay_factor": Float(0.2, min=0.0, max=2.0, help="direct tx delay factor"),
    "state": Bytes(b"", secret=True, help="opaque core node state snapshot"),
}


class _NodeConfig(Config):
    _FIXED_FIELDS = _NODE_FIELDS


def _node_fields(**overrides):
    fields = dict(_NODE_FIELDS)
    fields.update(overrides)
    return fields


class RepeaterConfig(_NodeConfig):
    """Fixed-schema configuration for a Repeater node."""

    _FIXED_FIELDS = _node_fields(
        repeat=Bool(True, help="forwarding/repeat mode enabled"),
        advert_loc_policy=Int(2, min=0, max=2, help="advert location policy"),
        direct_tx_delay_factor=Float(
            0.3, min=0.0, max=2.0, help="direct tx delay factor"
        ),
    )


class CompanionConfig(_NodeConfig):
    """Fixed-schema configuration for a Companion node."""

    _FIXED_FIELDS = _node_fields()


_RADIO_FIELDS = {
    "freq_khz": Int(869618, min=150000, max=2500000, help="center frequency in kHz"),
    "bw_hz": _DiscreteInt(
        62500,
        SUPPORTED_BANDWIDTHS_HZ,
        help="LoRa bandwidth in Hz (SX1262 discrete: 7800, 10400, 15600, 20800, 31250, 41700, 62500, 125000, 250000, 500000)",
    ),
    "sf": Int(8, min=5, max=12, help="spreading factor 5..12"),
    "cr": Int(5, min=5, max=8, help="coding rate 5..8 (4/5..4/8)"),
    "tx_power": Int(22, min=-9, max=22, help="TX power in dBm"),
    "preamble": Int(
        0,
        min=0,
        max=65535,
        help="preamble symbols; 0 = automatic by SF (32 for SF<=8, 16 for SF>8)",
    ),
    "tx_duty_cycle": Float(
        50.0,
        min=1.0,
        max=100.0,
        help="TX duty cycle percent 1..100; lower for regional limits",
    ),
    "cad_enabled": Bool(True, help="hardware CAD/LBT before TX (OpenHop default on)"),
    "rx_power_saving": _Choice(
        "off",
        ("off", "conservative", "balanced", "max"),
        help="SX1262 RX power saving preset (derived from SF/BW/preamble)",
    ),
    "rx_boosted_gain": Bool(
        True,
        help="SX1262 boosted RX gain (off saves ~0.5 mA with 1-2 dB less sensitivity)",
    ),
}


class RadioConfig(Config):
    """Fixed-schema configuration for the device-global radio."""

    _GLOBAL = True
    _FIXED_FIELDS = _RADIO_FIELDS


_NETWORK_FIELDS = {
    "mode": Str("sta_ap", max_len=8, help="WiFi mode: ap, sta, or sta_ap"),
    "sta_ssid": Str("", max_len=64, help="saved WiFi station SSID"),
    "sta_password": Str("", max_len=64, secret=True, help="saved WiFi station password"),
    "sta_hostname": Str("mcmpy-manager", max_len=63, help="DHCP/mDNS hostname"),
    "ap_ssid": Str("mcmpy-manager", max_len=31, help="manager setup AP SSID"),
    "ap_password": Str("mcmpy-setup", max_len=64, secret=True, help="manager setup AP passphrase"),
    "wifi_pm": _Choice(
        "min_modem",
        ("default", "none", "min_modem", "max_modem"),
        help="WiFi station power save mode (default min_modem)",
    ),
    "wifi_tx_power": Float(
        0.0,
        min=0.0,
        max=20.0,
        help="WiFi TX power in dBm (0 keeps the board default)",
    ),
}


class NetworkConfig(Config):
    """Fixed-schema device-global WiFi/AP provisioning settings."""

    _GLOBAL = True
    _FIXED_FIELDS = _NETWORK_FIELDS


_POWER_FIELDS = {
    "wifi_auto_stop": Bool(
        False,
        help="allow WiFi to stop after the idle session window (CPU and BLE settings are independent)",
    ),
    "cpu_max_mhz": Int(240, min=80, max=240, help="maximum CPU frequency in MHz (80, 160 or 240)"),
    "cpu_min_mhz": Int(240, min=80, max=240, help="minimum CPU frequency in MHz (80, 160 or 240)"),
    "cpu_light_sleep": Bool(
        False,
        help="enable ESP-IDF automatic tickless light sleep between events",
    ),
    "idle_tick_ms": Int(5, min=1, max=1000, help="device loop idle tick in ms"),
    "ble_adv_ms": Int(100, min=20, max=10240, help="BLE advertising interval in ms"),
    "ble_tx_dbm": Int(3, min=-12, max=9, help="BLE advertising/default TX power in dBm"),
    "ble_conn_ms": Int(0, min=0, max=2000, help="BLE idle connection interval in ms (0 = phone decides)"),
    "ble_lat": Int(0, min=0, max=9, help="BLE idle connection latency"),
    "ble_sync_ms": Int(0, min=0, max=1000, help="BLE fast sync connection interval in ms (0 = never switch)"),
    "ble_quiet_s": Int(2, min=1, max=3600, help="BLE idle seconds before dropping sync params"),
    "ble_sleep": Bool(
        False,
        help="enable Bluetooth controller modem sleep",
    ),
}


class PowerConfig(Config):
    """Fixed-schema device-global power tuning settings."""

    _GLOBAL = True
    _FIXED_FIELDS = _POWER_FIELDS


_MANAGER_FIELDS = {
    "password_salt": Str("", max_len=64, secret=True, help="shared web password salt"),
    "password_hash": Str("", max_len=64, secret=True, help="shared web password hash"),
}


class ManagerConfig(Config):
    """Fixed-schema device-global manager-mode settings."""

    _GLOBAL = True
    _FIXED_FIELDS = _MANAGER_FIELDS
