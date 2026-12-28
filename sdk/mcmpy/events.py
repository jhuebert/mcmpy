"""Typed events, listener subscriptions, contexts and decision records.

Events observe things that happened. They never decide protocol behavior.
Handlers receive an :class:`EventContext`, not a mutated source object, and
request effects through explicit methods on the context.
"""

import time

from . import filtering as flt


def _now_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


class Subscription:
    """Handle for one registered listener."""

    __slots__ = ("owner", "event", "handler", "when", "active", "name")

    def __init__(self, owner, event, handler, when=None, name=None):
        if not callable(handler):
            raise TypeError("listener handler must be callable")
        flt.event_descriptor(event)
        if when is not None:
            if not hasattr(when, "evaluate"):
                raise TypeError("when must be a filter condition")
            if hasattr(when, "validate_for"):
                when.validate_for(event)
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
        if when is not None:
            if not hasattr(when, "evaluate"):
                raise TypeError("when must be a filter condition")
            if hasattr(when, "validate_for"):
                when.validate_for(flt.Events.COMMAND)
        self.owner = owner
        self.name_ = name
        self.handler = handler
        self.when = when
        self.required = set(required) if required else None
        self.active = True

    def close(self):
        if not self.active:
            return False
        self.active = False
        self.owner._remove_command(self.name_)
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
        "rule", "source_name", "decision", "subscription", "_claimed",
        "_replies", "_apply_replies",
    )

    def __init__(
        self,
        event,
        source,
        facts,
        node=None,
        device=None,
        captures=None,
        rule=None,
        source_name=None,
        decision=None,
        subscription=None,
        apply_replies=True,
    ):
        self.event = event
        self.node = node
        self.device = device
        self.source = source
        self.facts = facts
        self.captures = captures or {}
        self.rule = rule
        self.source_name = source_name
        self.decision = decision
        self.subscription = subscription
        self._claimed = False
        self._replies = []
        self._apply_replies = apply_replies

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
        return self.source if isinstance(self.source, flt_source_packet()) else None

    @property
    def message(self):
        from .messaging import Message
        return self.source if isinstance(self.source, Message) else None


def flt_source_packet():
    # Imported lazily to avoid a module cycle during SDK import.
    from ._model import Packet
    return Packet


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
            apply_replies=False,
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
        self.event = event
        self.fields = tuple(fields)
        self.fn = fn
        self.name = name or getattr(fn, "__name__", "provider")
        self.active = True

    def close(self):
        self.active = False
