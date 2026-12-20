"""Small generic utilities (not MeshCore-specific).

Kept separate from the ``mesh`` namespace: rate limiters, hysteresis switches,
bounded queues, median and jitter helpers are broadly useful in user apps.
All mutable state is RAM-only and dynamically allocated.
"""

import time

try:
    import random
except ImportError:  # pragma: no cover
    random = None


def _now_ms():
    # Device clock if running, else platform monotonic/ticks.
    try:
        from . import clock

        return clock.now_ms()
    except Exception:
        if hasattr(time, "ticks_ms"):
            return time.ticks_ms()
        return int(time.monotonic() * 1000)


def _elapsed(start, end):
    if hasattr(time, "ticks_diff"):
        try:
            return time.ticks_diff(end, start)
        except Exception:
            pass
    return end - start


class RateLimiter:
    """Allow at most one event per ``interval_s``.

    ``limiter.allow()`` is a single global gate.  ``limiter.allow(key)`` keeps
    independent per-key windows (RAM-only, bounded by ``max_keys`` when set).
    """

    __slots__ = ("interval_ms", "max_keys", "_last", "_last_ms", "_keyed")

    def __init__(self, interval_s, max_keys=None):
        if interval_s < 0:
            raise ValueError("interval must be >= 0")
        self.interval_ms = int(interval_s * 1000)
        self.max_keys = max_keys
        self._last = None
        self._last_ms = None
        self._keyed = {}

    def allow(self, key=None):
        now = _now_ms()
        if key is None:
            if self._last_ms is not None and _elapsed(self._last_ms, now) < self.interval_ms:
                return False
            self._last_ms = now
            return True
        last = self._keyed.get(key)
        if last is not None and _elapsed(last, now) < self.interval_ms:
            return False
        self._keyed[key] = now
        self._prune(now)
        return True

    def _prune(self, now):
        if self.max_keys is not None and len(self._keyed) > self.max_keys:
            # Remove stale entries first; if still over the cap drop oldest.
            stale = [k for k, t in self._keyed.items() if _elapsed(t, now) >= self.interval_ms]
            for k in stale:
                try:
                    del self._keyed[k]
                except KeyError:
                    pass
            while len(self._keyed) > self.max_keys:
                oldest_key = None
                oldest_val = None
                for k, t in self._keyed.items():
                    if oldest_val is None or _elapsed(t, now) > _elapsed(oldest_val, now):
                        oldest_key, oldest_val = k, t
                if oldest_key is None:
                    break
                del self._keyed[oldest_key]

    def reset(self, key=None):
        if key is None:
            self._last_ms = None
            self._keyed.clear()
        else:
            self._keyed.pop(key, None)


class Hysteresis:
    """Debounced two-threshold switch.

    ``active`` becomes True after ``samples`` consecutive values below
    ``low`` and False after ``samples`` consecutive values at/above ``high``.
    ``update(value)`` returns True only on a state transition.
    """

    __slots__ = ("low", "high", "samples", "active", "value", "_low_count", "_high_count")

    def __init__(self, low, high, samples=3):
        if high <= low:
            raise ValueError("high threshold must be greater than low")
        if samples < 1:
            raise ValueError("samples must be >= 1")
        self.low = low
        self.high = high
        self.samples = int(samples)
        self.active = False
        self.value = None
        self._low_count = 0
        self._high_count = 0

    def update(self, value):
        self.value = value
        if self.active:
            if value >= self.high:
                self._high_count += 1
                if self._high_count >= self.samples:
                    self.active = False
                    self._high_count = 0
                    self._low_count = 0
                    return True
            else:
                self._high_count = 0
        else:
            if value < self.low:
                self._low_count += 1
                if self._low_count >= self.samples:
                    self.active = True
                    self._low_count = 0
                    self._high_count = 0
                    return True
            else:
                self._low_count = 0
        return False

    def reset(self):
        self.active = False
        self._low_count = 0
        self._high_count = 0


class Queue:
    """Bounded FIFO queue: pushes beyond ``limit`` drop the oldest item."""

    __slots__ = ("limit", "_items")

    def __init__(self, limit=8):
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = int(limit)
        self._items = []

    def push(self, item):
        if len(self._items) >= self.limit:
            self._items.pop(0)
        self._items.append(item)

    append = push

    def pop(self):
        if not self._items:
            return None
        return self._items.pop(0)

    def peek(self):
        return self._items[0] if self._items else None

    def clear(self):
        self._items = []

    def empty(self):
        return not self._items

    def __len__(self):
        return len(self._items)


def median(values):
    """Median of a non-empty sequence; even counts use the upper-middle value."""
    values = list(values)
    if not values:
        return None
    values.sort()
    return values[len(values) // 2]


def jitter_ms(lo, hi):
    if random is None:
        return lo
    return random.randint(int(lo), int(hi))
