"""Small generic utilities (not MeshCore-specific).

Kept separate from the ``mesh`` namespace: rate limiters, hysteresis switches,
bounded queues, median and jitter helpers are broadly useful in user apps.
All mutable state is RAM-only and dynamically allocated.
"""

import os
import sys
import time

try:
    import asyncio
except ImportError:  # pragma: no cover
    asyncio = None

try:
    import random
except ImportError:  # pragma: no cover
    random = None


def mono_ms():
    """Return monotonic milliseconds (ticks_ms on MicroPython)."""
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def random_seed_32():
    """Return 32 bytes from os.urandom, rejecting a failed or stuck RNG."""
    last_error = None
    for _ in range(2):
        try:
            raw = bytes(os.urandom(64))
        except Exception as exc:
            last_error = exc
            continue
        if len(raw) != 64:
            last_error = ValueError("short RNG draw")
            continue
        if len(set(raw)) >= 32:
            return raw[:32]
        last_error = ValueError("stuck RNG output")
    raise RuntimeError("no usable entropy source for identity seed") from last_error


def elapsed_ms(start, now=None):
    """Return elapsed milliseconds since ``start`` (defaulting to now)."""
    if now is None:
        now = mono_ms()
    return _elapsed(start, now)


def _mono_ms():
    return mono_ms()


def _now_ms():
    # Device clock if running, else platform monotonic/ticks.
    try:
        from . import clock

        return clock.now_ms()
    except Exception:
        return _mono_ms()


def _elapsed(start, end):
    if hasattr(time, "ticks_diff"):
        try:
            return time.ticks_diff(end, start)
        except Exception:
            pass
    return end - start


async def sleep_ms(ms):
    """Await an asyncio millisecond delay in a port-compatible way."""
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


async def _sleep_ms(ms):
    await sleep_ms(ms)


async def _yield():
    if asyncio is None:
        return
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(0)
    else:
        await asyncio.sleep(0)


def _spawn(coro):
    if asyncio is None:
        return None
    try:
        return asyncio.create_task(coro)
    except AttributeError:
        try:
            return asyncio.ensure_future(coro)
        except Exception:
            return None


def _add_listener(listeners, fn):
    if fn not in listeners:
        listeners.append(fn)
    return fn


def _remove_listener(listeners, fn):
    try:
        listeners.remove(fn)
        return True
    except ValueError:
        return False


def _is_coroutine_like(value):
    return value is not None and hasattr(value, "send") and not isinstance(
        value, (bytes, bytearray, str, int, float, bool, tuple, list, dict)
    )


def _launch_coro(coro, pending):
    if asyncio is not None:
        try:
            asyncio.get_running_loop()
        except Exception:
            pass
        else:
            task = _spawn(coro)
            if task is not None:
                return task
    pending.append(coro)
    return None


def _drain_coro_queue(pending):
    if not pending or asyncio is None:
        return
    queued = list(pending)
    del pending[:]
    for coro in queued:
        _spawn(coro)


def _run_until_complete(coro):
    try:
        return asyncio.run(coro)
    except AttributeError:
        return asyncio.get_event_loop().run_until_complete(coro)


def _run_background(target, step_ms):
    import _thread

    target._running = True

    def _worker():
        try:
            target.run(step_ms)
        except Exception as exc:
            target._log_error("background", exc)
        finally:
            target._running = False

    try:
        handle = _thread.start_new_thread(_worker, ())
    except Exception:
        target._running = False
        raise
    return handle


def _record_error(errors, where, exc, limit=16, prefix="mcmpy error"):
    errors.append((where, repr(exc)))
    if len(errors) > limit:
        errors.pop(0)
    try:
        sys.print_exception(exc)
    except Exception:
        try:
            print("%s in %s: %r" % (prefix, where, exc))
        except Exception:
            pass


def hex_value(value):
    """Return uppercase hex text for bytes, or an empty string on error."""
    try:
        return bytes(value or b"").hex().upper()
    except Exception:
        return ""


def hex_bytes(value, label, length=None, allow_empty=False, error=None, clean=False):
    """Parse a hex string into bytes with optional length/empty validation."""
    text = str(value or "").strip()
    if clean:
        text = text.replace(" ", "").replace(":", "")
    if not text and allow_empty:
        return b""
    try:
        raw = bytes.fromhex(text)
    except Exception:
        raise ValueError(error or ("%s must be valid hex" % label))
    if length is not None and len(raw) != length:
        raise ValueError(error or ("%s must be %d bytes" % (label, length)))
    return raw


def ring_append(items, item, limit):
    """Append to a bounded list, dropping the oldest items past ``limit``."""
    items.append(item)
    while len(items) > limit:
        items.pop(0)


def _b64e(data):
    import binascii

    return binascii.b2a_base64(bytes(data)).decode().strip()


class RateLimiter:
    """Allow at most one event per ``interval_s``.

    ``limiter.allow()`` is a single global gate.  ``limiter.allow(key)`` keeps
    independent per-key windows (RAM-only, bounded by ``max_keys`` when set).
    """

    __slots__ = ("interval_ms", "max_keys", "_last_ms", "_keyed")

    def __init__(self, interval_s, max_keys=None):
        if interval_s < 0:
            raise ValueError("interval must be >= 0")
        self.interval_ms = int(interval_s * 1000)
        self.max_keys = max_keys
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


class EventLog:
    """Bounded RAM-only event ring with monotonically increasing sequence."""

    __slots__ = ("limit", "seq", "_events", "_time_fn")

    def __init__(self, limit=64, time_fn=None):
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = int(limit)
        self.seq = 0
        self._events = []
        self._time_fn = time_fn

    def emit(self, kind, data):
        self.seq += 1
        event = {"seq": self.seq, "type": kind}
        if self._time_fn is not None:
            event["time"] = self._time_fn()
        event["data"] = data
        self._events.append(event)
        while len(self._events) > self.limit:
            self._events.pop(0)
        return event

    def after(self, since=0, limit=64, latest=False):
        since = int(since or 0)
        out = []
        for event in self._events:
            if int(event.get("seq", 0)) <= since:
                continue
            out.append(event)
            if not latest and limit and len(out) >= int(limit):
                break
        if latest and limit:
            out = out[-int(limit):]
        return out

    def snapshot(self, limit=None):
        if limit is None:
            return list(self._events)
        return list(self._events[-int(limit):])

    def clear(self):
        self._events = []

    def __getitem__(self, index):
        return self._events[index]

    def __iter__(self):
        return iter(self._events)

    def __len__(self):
        return len(self._events)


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


def average(values):
    """Arithmetic mean of a sequence; returns None for an empty sequence."""
    values = list(values)
    if not values:
        return None
    return sum(values) / len(values)


def jitter_ms(lo, hi):
    if random is None:
        return lo
    return random.randint(int(lo), int(hi))
