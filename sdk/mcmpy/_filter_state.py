"""Bounded RAM-only matching state and content helpers for filtering.

All mutable structures are in memory only. Time is supplied where useful so
callers can drive them from the device loop; omitted times use MicroPython
ticks where available and a monotonic fallback under CPython.
"""

import hashlib
import time


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _ticks_diff(start, now):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(now, start)
    return now - start


def _ticks_add(start, delta):
    if hasattr(time, "ticks_add"):
        return time.ticks_add(start, delta)
    return start + delta


def _resolve_now(now_ms):
    return _ticks_ms() if now_ms is None else now_ms


class BoundedTable:
    """Bounded key/value table with optional TTL and explicit eviction.

    Entries hold a value, the tick they were stored and an optional TTL.
    ``evict`` is an optional callable receiving a list of
    ``(key, value, age_ms)`` tuples and returning the key to remove when a
    new key would exceed capacity. The default removes the oldest entry.
    """

    __slots__ = ("max_items", "ttl_ms", "_entries")

    def __init__(self, max_items, ttl_ms=None):
        if max_items < 1:
            raise ValueError("max_items must be >= 1")
        if ttl_ms is not None and ttl_ms < 0:
            raise ValueError("ttl_ms must be >= 0")
        self.max_items = int(max_items)
        self.ttl_ms = ttl_ms
        self._entries = {}

    def _expired(self, record, now):
        ttl = record[2]
        if not ttl:
            return False
        return _ticks_diff(record[1], now) >= ttl

    def expire(self, now_ms=None):
        now = _resolve_now(now_ms)
        removed = 0
        for key in list(self._entries.keys()):
            if self._expired(self._entries[key], now):
                del self._entries[key]
                removed += 1
        return removed

    def entries(self, now_ms=None):
        self.expire(now_ms)
        now = _resolve_now(now_ms)
        out = []
        for key in self._entries:
            value, stamp, _ttl = self._entries[key]
            out.append((key, value, _ticks_diff(stamp, now)))
        return out

    def items(self, now_ms=None):
        self.expire(now_ms)
        return [(key, self._entries[key][0]) for key in self._entries]

    def keys(self, now_ms=None):
        self.expire(now_ms)
        return list(self._entries.keys())

    def get(self, key, default=None, now_ms=None):
        record = self._entries.get(key)
        if record is None:
            return default
        if self._expired(record, _resolve_now(now_ms)):
            del self._entries[key]
            return default
        return record[0]

    def put(self, key, value, now_ms=None, ttl_ms=None, evict=None):
        now = _resolve_now(now_ms)
        self.expire(now)
        ttl = self.ttl_ms if ttl_ms is None else ttl_ms
        if key not in self._entries and len(self._entries) >= self.max_items:
            candidates = self.entries(now)
            if evict is not None:
                victim = evict(candidates)
            else:
                victim = candidates[0][0]
                oldest = candidates[0][2]
                for item in candidates:
                    if item[2] > oldest:
                        oldest = item[2]
                        victim = item[0]
            if victim is None:
                victim = candidates[0][0]
            self._entries.pop(victim, None)
        self._entries[key] = (value, now, ttl)
        return value

    def remove(self, key):
        return self._entries.pop(key, None)

    def clear(self):
        self._entries.clear()

    def __len__(self):
        return len(self._entries)


class BloomFilter:
    """Fixed-size Bloom set. Membership false positives are possible."""

    __slots__ = ("byte_size", "hashes", "_bits")

    def __init__(self, byte_size=256, hashes=3, bits=None):
        if byte_size < 1:
            raise ValueError("byte_size must be >= 1")
        if hashes < 1:
            raise ValueError("hashes must be >= 1")
        self.byte_size = int(byte_size)
        self.hashes = int(hashes)
        if bits is None:
            self._bits = bytearray(self.byte_size)
        else:
            if len(bits) != self.byte_size:
                raise ValueError("bits length must equal byte_size")
            self._bits = bits

    def clear(self):
        for i in range(len(self._bits)):
            self._bits[i] = 0

    def _positions(self, data):
        digest = hashlib.sha256(_as_bytes(data)).digest()
        h1 = (digest[0] << 24) | (digest[1] << 16) | (digest[2] << 8) | digest[3]
        h2 = ((digest[4] << 24) | (digest[5] << 16) | (digest[6] << 8) | digest[7]) | 1
        bits = self.byte_size * 8
        return [(h1 + i * h2) % bits for i in range(self.hashes)]

    def add(self, data):
        for pos in self._positions(data):
            self._bits[pos >> 3] |= 1 << (pos & 7)
        return True

    def contains(self, data):
        for pos in self._positions(data):
            if not (self._bits[pos >> 3] & (1 << (pos & 7))):
                return False
        return True

    def count(self):
        total = 0
        for byte in self._bits:
            while byte:
                total += byte & 1
                byte >>= 1
        return total

    def fill_ratio(self):
        return self.count() / (self.byte_size * 8.0)

    def bits(self):
        return bytes(self._bits)


class RotatingBloom:
    """Several Bloom generations, oldest cleared as each window rotates.

    Membership covers the current and previous generations, so a hit means
    "seen within roughly the window", not an exact minimum interval.
    """

    __slots__ = ("window_ms", "buckets", "_ring", "_current", "_stamp")

    def __init__(self, byte_size=256, hashes=3, window_ms=3600000, buckets=2):
        if window_ms < 1:
            raise ValueError("window_ms must be >= 1")
        if buckets < 2:
            raise ValueError("buckets must be >= 2")
        self.window_ms = int(window_ms)
        self.buckets = int(buckets)
        self._ring = [BloomFilter(byte_size, hashes) for _ in range(self.buckets)]
        self._current = 0
        self._stamp = None

    def _advance(self, now):
        if self._stamp is None:
            self._stamp = now
            return
        elapsed = _ticks_diff(self._stamp, now)
        if elapsed < self.window_ms:
            return
        steps = elapsed // self.window_ms
        if steps >= self.buckets:
            for bloom in self._ring:
                bloom.clear()
            self._current = 0
        else:
            for _ in range(steps):
                self._current = (self._current + 1) % self.buckets
                self._ring[self._current].clear()
        self._stamp = _ticks_add(self._stamp, steps * self.window_ms)

    def add(self, data, now_ms=None):
        self._advance(_resolve_now(now_ms))
        return self._ring[self._current].add(data)

    def contains(self, data, now_ms=None):
        self._advance(_resolve_now(now_ms))
        for bloom in self._ring:
            if bloom.contains(data):
                return True
        return False

    def clear(self):
        for bloom in self._ring:
            bloom.clear()
        self._stamp = None

    def fill_ratio(self):
        total = 0.0
        for bloom in self._ring:
            total += bloom.fill_ratio()
        return total / len(self._ring)


class RateGate:
    """Per-key token bucket. ``probe`` does not consume; ``commit`` does."""

    __slots__ = ("capacity", "interval_ms", "max_keys", "_table")

    def __init__(self, capacity, interval_ms, max_keys=256):
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        if interval_ms < 1:
            raise ValueError("interval_ms must be >= 1")
        self.capacity = float(capacity)
        self.interval_ms = float(interval_ms)
        self.max_keys = int(max_keys)
        self._table = BoundedTable(self.max_keys)

    def _state(self, key, now):
        state = self._table.get(key, now_ms=now)
        if state is None:
            return [self.capacity, now]
        tokens, last = state
        elapsed = _ticks_diff(last, now)
        if elapsed > 0:
            tokens += elapsed * self.capacity / self.interval_ms
            if tokens > self.capacity:
                tokens = self.capacity
        return [tokens, now]

    def probe(self, key=None, now_ms=None):
        now = _resolve_now(now_ms)
        return self._state(key, now)[0] >= 1.0

    def commit(self, key=None, now_ms=None):
        now = _resolve_now(now_ms)
        state = self._state(key, now)
        if state[0] < 1.0:
            return False
        state[0] -= 1.0
        self._table.put(key, state, now_ms=now)
        return True

    def allow(self, key=None, now_ms=None):
        now = _resolve_now(now_ms)
        state = self._state(key, now)
        if state[0] < 1.0:
            return False
        state[0] -= 1.0
        self._table.put(key, state, now_ms=now)
        return True

    def reset(self, key=None):
        if key is None:
            self._table.clear()
        else:
            self._table.remove(key)

    def __len__(self):
        return len(self._table)


class Correlator:
    """Track pending items and consume them when a matching event arrives."""

    __slots__ = ("_table",)

    def __init__(self, max_entries=128, default_ttl_ms=None):
        if default_ttl_ms is not None and default_ttl_ms < 1:
            raise ValueError("default_ttl_ms must be >= 1")
        self._table = BoundedTable(max_entries, default_ttl_ms)

    def open(self, key, item, now_ms=None, ttl_ms=None):
        self._table.put(key, item, now_ms=now_ms, ttl_ms=ttl_ms)
        return item

    def peek(self, key, now_ms=None):
        return self._table.get(key, now_ms=now_ms)

    def take(self, key, now_ms=None):
        value = self._table.get(key, now_ms=now_ms)
        if value is not None:
            self._table.remove(key)
        return value

    def cancel(self, key):
        return self._table.remove(key)

    def expire(self, now_ms=None):
        return self._table.expire(now_ms)

    def items(self, now_ms=None):
        return self._table.items(now_ms)

    def clear(self):
        self._table.clear()

    def __len__(self):
        return len(self._table)


class ScoreResult:
    """Result of one scorer evaluation."""

    __slots__ = ("score", "raw_score", "warming", "contributions")

    def __init__(self, score, raw_score, warming, contributions):
        self.score = score
        self.raw_score = raw_score
        self.warming = warming
        self.contributions = contributions


class Scorer:
    """Weighted additive signals with per-signal caps and warm-up."""

    __slots__ = ("limit", "warmup_ms", "_signals")

    def __init__(self, limit=100, warmup_ms=0):
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if warmup_ms < 0:
            raise ValueError("warmup_ms must be >= 0")
        self.limit = limit
        self.warmup_ms = int(warmup_ms)
        self._signals = []

    def add_signal(self, name, weight, cap=0):
        if not name:
            raise ValueError("signal name is required")
        if weight < 0:
            raise ValueError("weight must be >= 0")
        if cap < 0:
            raise ValueError("cap must be >= 0")
        self._signals.append((name, weight, cap))
        return self

    def score(self, values, now_ms=None, enabled_ms=None):
        total = 0.0
        contributions = []
        for name, weight, cap in self._signals:
            raw = values.get(name, 0)
            points = raw * weight
            if cap and points > cap:
                points = cap
            if points:
                contributions.append((name, points))
                total += points
        warming = False
        if self.warmup_ms and enabled_ms is not None:
            now = _resolve_now(now_ms)
            warming = _ticks_diff(enabled_ms, now) < self.warmup_ms
        capped = total if total < self.limit else self.limit
        return ScoreResult(capped, total, warming, contributions)


def _as_bytes(value):
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    return bytes(value)


def fingerprint(namespace, *parts):
    """Stable digest with length-prefixed parts in a namespace."""
    digest = hashlib.sha256()
    digest.update(_as_bytes(namespace))
    for part in parts:
        raw = _as_bytes(part)
        digest.update(b":")
        digest.update(str(len(raw)).encode())
        digest.update(b":")
        digest.update(raw)
    return digest.digest()


def canonical_text(text):
    """Lowercase and collapse runs of whitespace for matching fingerprints."""
    if text is None:
        return ""
    return " ".join(str(text).lower().split())


def text_fingerprint(text):
    return fingerprint("text", canonical_text(text))


def sender_text_fingerprint(sender, text):
    return fingerprint("sender_text", sender or "", canonical_text(text))


def token_fingerprint(text):
    tokens = canonical_text(text).split()
    tokens.sort()
    return fingerprint("tokens", " ".join(tokens))