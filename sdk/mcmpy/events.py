"""Typed events, listener subscriptions, contexts and decision records.

Events observe things that happened. They never decide protocol behavior.
Handlers receive an :class:`EventContext`, not a mutated source object, and
request effects through explicit methods on the context.
"""

from . import filtering as flt
from ._model import Packet
from .util import (
    _drain_coro_queue,
    _is_coroutine_like,
    _launch_coro,
)

_NOARG = object()


class _HandlerDispatch:
    """Shared handler invocation and async-coroutine scheduling."""

    def _init_dispatch(self, defer=False):
        self._pending_coros = []
        self._defer_coros = defer

    def _invoke(self, fn, arg=_NOARG):
        try:
            res = fn() if arg is _NOARG else fn(arg)
        except Exception as exc:
            self._log_error(getattr(fn, "__name__", "handler"), exc)
            return None
        if _is_coroutine_like(res):
            self._schedule_coro(res)
        return res

    def _schedule_coro(self, coro):
        if getattr(self, "_defer_coros", False):
            self._pending_coros.append(coro)
            return
        _launch_coro(coro, self._pending_coros)

    def _drain_pending(self):
        _drain_coro_queue(self._pending_coros)


def validate_condition(event, when):
    if when is None:
        return
    if not hasattr(when, "evaluate"):
        raise TypeError("when must be a filter condition")
    if hasattr(when, "validate_for"):
        when.validate_for(event)


class Subscription:
    """Handle for one registered listener."""

    __slots__ = ("owner", "event", "handler", "when", "active", "name")

    def __init__(self, owner, event, handler, when=None, name=None):
        if not callable(handler):
            raise TypeError("listener handler must be callable")
        flt.event_descriptor(event)
        validate_condition(event, when)
        self.owner = owner
        self.event = event
        self.handler = handler
        self.when = when
        self.active = True
        self.name = name or getattr(handler, "__name__", "listener")

    def close(self):
        if not self.active:
            return False
        self.active = False
        self.owner._remove_subscription(self)
        return True

    def __call__(self, *args):
        return self.handler(*args)


class CommandSubscription:
    """Handle for one registered CLI command."""

    __slots__ = ("owner", "name_", "handler", "when", "required", "active")

    def __init__(self, owner, name, handler, when=None, required=None):
        if not callable(handler):
            raise TypeError("command handler must be callable")
        validate_condition(flt.Events.COMMAND, when)
        self.owner = owner
        self.name_ = name
        self.handler = handler
        self.when = when
        self.required = set(required) if required else None
        self.active = True

    def close(self):
        if not self.active:
            return False
        if not self.owner._remove_command(self.name_, sub=self):
            return False
        self.active = False
        return True

    def __call__(self, *args):
        return self.handler(*args)


class CommandRequest:
    """Source object passed to command handlers."""

    __slots__ = ("name", "args", "role")

    def __init__(self, name, args="", role=None):
        self.name = name
        self.args = args
        self.role = role

    def __repr__(self):
        return "<Command %s %r>" % (self.name, self.args)


class EventContext:
    """Read-only view of one matched event delivery.

    The original immutable object is in ``source``. ``facts`` are the values
    used for matching and ``captures`` contains named regex match objects from
    successful positive branches.
    """

    __slots__ = (
        "event", "node", "device", "source", "facts", "captures",
        "subscription", "_claimed", "_replies",
    )

    def __init__(
        self,
        event,
        source,
        facts,
        node=None,
        device=None,
        captures=None,
        subscription=None,
    ):
        self.event = event
        self.node = node
        self.device = device
        self.source = source
        self.facts = facts
        self.captures = captures or {}
        self.subscription = subscription
        self._claimed = False
        self._replies = []

    @property
    def claimed(self):
        return self._claimed

    @property
    def replies(self):
        return list(self._replies)

    def _check_effect(self, effect):
        desc = flt.event_descriptor(self.event)
        if not desc.allows(effect):
            raise ValueError(
                "effect %s is not available on %s"
                % (flt.ActionKind.NAMES[effect], desc.name)
            )

    def claim(self):
        """Claim ownership of a protocol request (synchronous only)."""
        self._check_effect(flt.ActionKind.CLAIM)
        self._claimed = True
        return self

    def reply(self, text, sender_name=None):
        """Request a reply for this event. Applied by the owning service."""
        self._check_effect(flt.ActionKind.REPLY)
        if not isinstance(text, str):
            raise TypeError("reply text must be a string")
        self._replies.append((text, sender_name))
        return self

    @property
    def packet(self):
        return self.source if isinstance(self.source, Packet) else None

    @property
    def message(self):
        from .messaging import Message
        return self.source if isinstance(self.source, Message) else None


def listener_fields(subscriptions, event):
    fields = set()
    for sub in subscriptions:
        if sub.active and sub.event == event and sub.when is not None:
            try:
                fields.update(flt.condition_fields(sub.when))
            except Exception:
                pass
    return fields


def active_subscriptions(subscriptions, event=None):
    return [
        sub for sub in list(subscriptions)
        if sub.active and (event is None or sub.event == event)
    ]


def remove_subscription(subscriptions, sub):
    try:
        subscriptions.remove(sub)
        return True
    except ValueError:
        return False


def register_lifecycle(lifecycle, event, fn=None):
    if event not in ("boot", "shutdown"):
        raise ValueError("lifecycle event must be boot or shutdown")
    if fn is None:
        return lambda f: register_lifecycle(lifecycle, event, f)
    if (event, fn) not in lifecycle:
        lifecycle.append((event, fn))
    return fn


def remove_lifecycle(lifecycle, event, fn):
    try:
        lifecycle.remove((event, fn))
        return True
    except ValueError:
        return False


def add_provider(providers, event, fields, fn=None, name=None, scope=None):
    if isinstance(fields, int):
        fields = (fields,)
    if fn is None:
        return lambda f: add_provider(
            providers, event, fields, f, name=name, scope=scope
        )
    if scope is not None and flt.event_descriptor(event).scope != scope:
        raise ValueError("%s provider requires a %s event" % (scope, scope))
    provider = FactProvider(event, fields, fn, name=name)
    providers.append(provider)
    return provider


def remove_provider(providers, provider):
    if getattr(provider, "active", True):
        try:
            provider.active = False
        except Exception:
            pass
    try:
        providers.remove(provider)
        return True
    except ValueError:
        return False


def apply_provider_value(provider, value, facts):
    if isinstance(value, dict):
        for field, val in value.items():
            if field in provider.fields:
                facts.set(field, val)
    elif len(provider.fields) == 1:
        facts.set(provider.fields[0], value)


def dispatch_providers(providers, event, source, facts, needed_fn=None, on_error=None):
    needed = None
    for provider in list(providers):
        if not provider.active or provider.event != event:
            continue
        if needed is None and needed_fn is not None:
            needed = needed_fn()
        if needed is not None and not any(f in needed for f in provider.fields):
            continue
        try:
            value = provider.fn(source)
        except Exception as exc:
            if on_error is not None:
                on_error("provider", exc)
            continue
        try:
            apply_provider_value(provider, value, facts)
        except Exception as exc:
            if on_error is not None:
                on_error("provider_value", exc)
    return facts


def dispatch_subscriptions(
    subscriptions,
    event,
    source,
    facts,
    node=None,
    device=None,
    on_error=None,
    schedule=None,
    on_delivery=None,
):
    claimed = False
    for sub in list(subscriptions):
        if not sub.active or sub.event != event:
            continue
        captures = {}
        if sub.when is not None:
            try:
                outcome = sub.when.evaluate(facts)
            except Exception as exc:
                if on_error is not None:
                    on_error("filter", exc)
                continue
            if outcome.result != flt.MatchResult.TRUE:
                continue
            captures = outcome.captures
        ctx = EventContext(
            event,
            source,
            facts.copy(),
            node=node,
            device=device,
            captures=captures,
            subscription=sub,
        )
        try:
            result = sub.handler(ctx)
        except Exception as exc:
            if on_error is not None:
                on_error(getattr(sub.handler, "__name__", "listener"), exc)
            continue
        if _is_coroutine_like(result):
            if schedule is not None:
                schedule(result)
            continue
        if ctx.claimed:
            claimed = True
        if on_delivery is not None:
            on_delivery(ctx)
    return claimed


class CommandContext(EventContext):
    """Context passed to a registered CLI command handler."""

    __slots__ = ("name", "args", "role")

    def __init__(self, node, command, facts, captures=None, role=None):
        EventContext.__init__(
            self,
            flt.Events.COMMAND,
            command,
            facts,
            node=node,
            device=getattr(node, "device", None) if node is not None else None,
            captures=captures,
        )
        self.name = command.name
        self.args = command.args
        self.role = role

    def reply(self, text):
        self._check_effect(flt.ActionKind.REPLY)
        if not isinstance(text, str):
            text = str(text)
        self._replies.append((text, None))
        return self

    @property
    def response(self):
        return self._replies[-1][0] if self._replies else None


class DecisionRecord:
    """Local diagnostic record for one stage decision."""

    __slots__ = (
        "timestamp_ms", "stage", "source", "rule_id", "verdict", "kind",
        "reason", "enforce", "adaptive_exempt", "time_us", "errors",
    )

    def __init__(self, decision=None, timestamp_ms=0):
        self.timestamp_ms = int(timestamp_ms)
        stage = getattr(decision, "stage", None)
        self.stage = flt.Stages.NAMES.get(stage, stage)
        self.source = getattr(decision, "source", None)
        self.rule_id = getattr(decision, "rule_id", None)
        verdict = getattr(decision, "verdict", None)
        self.verdict = "drop" if verdict == flt.Verdict.DROP else "pass"
        kind = getattr(decision, "kind", None)
        self.kind = flt.ActionKind.NAMES.get(kind, kind)
        self.reason = getattr(decision, "reason", "") or ""
        self.enforce = bool(getattr(decision, "enforce", True))
        self.adaptive_exempt = bool(getattr(decision, "adaptive_exempt", False))
        self.time_us = int(getattr(decision, "time_us", 0) or 0)
        self.errors = list(getattr(decision, "errors", []) or [])

    def to_dict(self):
        return {
            "time_ms": self.timestamp_ms,
            "stage": self.stage,
            "source": self.source,
            "rule_id": self.rule_id,
            "verdict": self.verdict,
            "kind": self.kind,
            "reason": self.reason,
            "enforce": self.enforce,
            "adaptive_exempt": self.adaptive_exempt,
            "time_us": self.time_us,
            "errors": self.errors,
        }


class StageHandle:
    """Handle for an installed stage policy revision."""

    __slots__ = ("owner", "stage", "revision", "active")

    def __init__(self, owner, stage, revision):
        self.owner = owner
        self.stage = stage
        self.revision = revision
        self.active = True

    def replace(self, policy):
        """Compile and atomically install a new policy revision."""
        handle = self.owner.set_policy(self.stage, policy)
        self.active = False
        return handle

    def close(self):
        if not self.active:
            return False
        self.active = False
        return self.owner.remove_policy(self.stage, revision=self.revision)


class ResponderHandle:
    """Handle for one installed responder policy."""

    __slots__ = ("owner", "record", "name")

    def __init__(self, owner, record, name):
        self.owner = owner
        self.record = record
        self.name = name

    def close(self):
        return self.owner.remove_responder(self.record)


class FactProvider:
    """Read-only app supplier for extra facts on one event or stage."""

    __slots__ = ("event", "fields", "fn", "name", "active")

    def __init__(self, event, fields, fn, name=None):
        if event not in flt.EVENT_DESCRIPTORS and event not in flt.STAGE_DESCRIPTORS:
            raise ValueError("unknown event or stage: %r" % (event,))
        if not callable(fn):
            raise TypeError("fact provider must be callable")
        if not fields:
            raise ValueError("fact provider must declare at least one field")
        for field in tuple(fields):
            if not flt.DEFAULT_FIELDS.has(field):
                raise ValueError("unknown field id: %r" % (field,))
        self.event = event
        self.fields = tuple(fields)
        self.fn = fn
        self.name = name or getattr(fn, "__name__", "provider")
        self.active = True

    def close(self):
        self.active = False
