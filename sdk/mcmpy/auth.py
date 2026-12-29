"""Device-wide web authentication service.

Manager mode owns the single shared web password. Installed apps use the
read-only verification and session helpers here, so every web surface on the
device accepts the same password and SSO cookie without coupling apps to the
manager implementation or to each other.

The stored credential is a salted SHA-256 hash in the global manager config.
Session tokens are stateless HMAC-SHA256 signed values carrying an expiry. The
signing key is derived from the stored credential, so changing the password
invalidates every existing cookie. Sign-out is local to the browser by
clearing the shared cookie.
"""

import binascii
import hashlib
import os

from . import clock as _clock
from ._config import ManagerConfig

COOKIE_NAME = "mcmpy_session"
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 64
SESSION_TTL_S = 12 * 60 * 60
TOKEN_VERSION = "v1"
_HASH_CONTEXT = b"mcmpy-auth:"
_SIGN_CONTEXT = b"mcmpy-session:"


def _hex(data):
    return binascii.hexlify(bytes(data)).decode()


def _const_eq(a, b):
    if len(a) != len(b):
        return False
    diff = 0
    for i in range(len(a)):
        diff |= ord(a[i]) ^ ord(b[i])
    return diff == 0


def _hmac_sha256(key, data):
    key = bytes(key)
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    if len(key) < 64:
        key = key + b"\x00" * (64 - len(key))
    inner = bytearray(key)
    outer = bytearray(key)
    for i in range(64):
        inner[i] ^= 0x36
        outer[i] ^= 0x5C
    digest = hashlib.sha256(bytes(inner) + bytes(data)).digest()
    return hashlib.sha256(bytes(outer) + digest).digest()


def _random_hex(n):
    try:
        return _hex(os.urandom(n))
    except Exception:
        return "%08x%08x%08x%08x" % (
            int(_clock.now_ms()) & 0xFFFFFFFF,
            int(_clock.now_seconds()) & 0xFFFFFFFF,
            n & 0xFFFFFFFF,
            (n * 2654435761) & 0xFFFFFFFF,
        )


class AuthService:
    """Single device-wide shared web password and session token service."""

    cookie_name = COOKIE_NAME
    session_ttl_s = SESSION_TTL_S
    min_password_len = MIN_PASSWORD_LEN
    max_password_len = MAX_PASSWORD_LEN

    def __init__(self):
        self._cfg = None
        self._root = None

    def _config(self):
        from . import _config

        root = _config._CONFIG_ROOT
        if self._cfg is None or self._root != root:
            self._cfg = ManagerConfig("manager")
            self._root = root
        return self._cfg

    def _salt(self):
        return self._config().password_salt.get() or ""

    def _hash(self):
        return self._config().password_hash.get() or ""

    def _password_hash(self, password, salt_hex):
        raw = _HASH_CONTEXT + bytes.fromhex(salt_hex) + password.encode("utf-8")
        return _hex(hashlib.sha256(raw).digest())

    def password_set(self):
        return bool(self._salt() and self._hash())

    def required(self):
        return self.password_set()

    def verify_password(self, password):
        if not self.password_set():
            return True
        if not isinstance(password, str):
            return False
        salt = self._salt()
        expected = self._hash()
        try:
            computed = self._password_hash(password, salt)
        except Exception:
            return False
        return _const_eq(computed, expected)

    def set_password(self, password):
        if not isinstance(password, str):
            raise ValueError("password must be a string")
        if len(password) > MAX_PASSWORD_LEN:
            raise ValueError("password is too long (max %d characters)" % MAX_PASSWORD_LEN)
        if password and len(password) < MIN_PASSWORD_LEN:
            raise ValueError("password must be at least %d characters" % MIN_PASSWORD_LEN)
        cfg = self._config()
        if password:
            salt = _random_hex(16)
            cfg.password_salt.set(salt)
            cfg.password_hash.set(self._password_hash(password, salt))
        else:
            cfg.password_salt.set("")
            cfg.password_hash.set("")
        cfg.save()
        return bool(password)

    def clear_password(self):
        return self.set_password("")

    def _signing_key(self):
        salt = self._salt()
        hashed = self._hash()
        if not salt or not hashed:
            return None
        return hashlib.sha256(
            _SIGN_CONTEXT + salt.encode() + b":" + hashed.encode()
        ).digest()

    def issue_session(self, now_s=None):
        """Return a signed session token, or an empty string without a password."""
        if not self.password_set():
            return ""
        now = int(_clock.now_seconds() if now_s is None else now_s)
        expiry = now + SESSION_TTL_S
        payload = "%s.%d.%s" % (TOKEN_VERSION, expiry, _random_hex(8))
        key = self._signing_key()
        mac = _hmac_sha256(key, payload.encode())
        return payload + "." + _hex(mac)

    def _verify(self, token, now_s=None):
        if not token or not isinstance(token, str):
            return None
        key = self._signing_key()
        if key is None:
            return None
        parts = token.split(".")
        if len(parts) != 4 or parts[0] != TOKEN_VERSION:
            return None
        payload = ".".join(parts[:3])
        expected = _hex(_hmac_sha256(key, payload.encode()))
        if not _const_eq(expected, parts[3]):
            return None
        try:
            expiry = int(parts[1])
        except Exception:
            return None
        now = int(_clock.now_seconds() if now_s is None else now_s)
        if expiry <= now:
            return None
        return expiry

    def verify_session(self, token, now_s=None):
        return self._verify(token, now_s=now_s) is not None

    def remaining_s(self, token, now_s=None):
        expiry = self._verify(token, now_s=now_s)
        if expiry is None:
            return 0
        now = int(_clock.now_seconds() if now_s is None else now_s)
        return max(0, expiry - now)

    def refresh_session(self, token, now_s=None):
        """Return a refreshed token for a valid sliding session, else None."""
        remaining = self.remaining_s(token, now_s=now_s)
        if remaining <= 0:
            return None
        if remaining > SESSION_TTL_S // 2:
            return None
        return self.issue_session(now_s=now_s)

    def status(self):
        required = self.password_set()
        return {
            "auth_required": required,
            "password_set": required,
            "open_access": not required,
            "manager_managed": True,
            "expires_in_s": SESSION_TTL_S if required else 0,
        }


auth = AuthService()
# Module-level service surface, matching radio/clock/battery usage as mesh.auth.
cookie_name = COOKIE_NAME
session_ttl_s = SESSION_TTL_S
min_password_len = MIN_PASSWORD_LEN
max_password_len = MAX_PASSWORD_LEN


def password_set():
    return auth.password_set()


def required():
    return auth.required()


def verify_password(password):
    return auth.verify_password(password)


def set_password(password):
    return auth.set_password(password)


def clear_password():
    return auth.clear_password()


def issue_session(now_s=None):
    return auth.issue_session(now_s=now_s)


def verify_session(token, now_s=None):
    return auth.verify_session(token, now_s=now_s)


def remaining_s(token, now_s=None):
    return auth.remaining_s(token, now_s=now_s)


def refresh_session(token, now_s=None):
    return auth.refresh_session(token, now_s=now_s)


def status():
    return auth.status()
