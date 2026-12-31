import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "sdk"))

import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy import events as evmod
from mcmpy._runtime import Runtime
from tests.virtual_mesh import VirtualMesh

LIB = os.environ.get("MCMPY_LIB", os.path.join(ROOT, "build", "libmcmpy.so"))


class EventTests(unittest.TestCase):
    def test_explicit_and_decorator_listeners_return_handles(self):
        rt = Runtime(name="events", lib_path=LIB)
        seen = []

        def explicit(ctx):
            seen.append(("explicit", ctx.source.text))

        h1 = rt.listen(flt.Events.MESSAGE, explicit)
        self.assertIsInstance(h1, evmod.Subscription)
        self.assertIs(h1.handler, explicit)

        @rt.listen(flt.Events.MESSAGE)
        def decorated(ctx):
            seen.append(("decorated", ctx.source.text))

        self.assertIsInstance(decorated, evmod.Subscription)
        self.assertTrue(h1.close())
        self.assertFalse(h1.close())
        self.assertEqual(rt.subscriptions(flt.Events.MESSAGE), [decorated])
        decorated.close()
        self.assertEqual(rt.subscriptions(), [])

    def test_conditions_validate_and_providers_are_lazy(self):
        rt = Runtime(name="providers", lib_path=LIB)
        calls = []
        custom = flt.DEFAULT_FIELDS.define("sensor.temp", flt.ValueType.NUMBER)

        def provide(source):
            calls.append("called")
            return {custom: 22}

        provider = rt.add_provider(flt.Events.MESSAGE, (custom,), provide)
        seen = []
        # No listener references the field yet; provider must not run.
        rt._dispatch_listeners(flt.Events.MESSAGE, object())
        self.assertEqual(calls, [])
        sub = rt.listen(
            flt.Events.MESSAGE,
            lambda ctx: seen.append(ctx.facts.get(custom)),
            when=flt.ValueMatch(custom, flt.Operator.INTERVAL, [20, 25]),
        )
        # Unknown field in a message source leaves values unset and provider
        # still runs for the referenced field.
        from mcmpy.messaging import Message
        msg = Message("channel", text="hi", channel_name="#x")
        rt._dispatch_listeners(flt.Events.MESSAGE, msg)
        self.assertEqual(seen, [22])
        self.assertEqual(calls, ["called"])
        provider.close()
        with self.assertRaises(ValueError):
            rt.listen(
                flt.Events.RX,
                lambda ctx: None,
                when=flt.ValueMatch(flt.Field.COMMAND_NAME, flt.Operator.IS, "x"),
            )

    def test_provider_failure_leaves_field_unknown(self):
        rt = Runtime(name="provider-fail", lib_path=LIB)
        custom = flt.DEFAULT_FIELDS.define("sensor.bad", flt.ValueType.NUMBER)

        def bad(source):
            raise RuntimeError("sensor offline")

        rt.add_provider(flt.Events.MESSAGE, [custom], bad)
        seen = []
        rt.listen(
            flt.Events.MESSAGE,
            lambda ctx: seen.append("matched"),
            when=flt.ValueMatch(custom, flt.Operator.IS, 1),
        )
        from mcmpy.messaging import Message
        rt._dispatch_listeners(flt.Events.MESSAGE, Message("channel", text="x"))
        self.assertEqual(seen, [])
        self.assertTrue(any(e[0] == "provider" for e in rt.errors()))

    def test_captures_and_context_reply(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        for n in (a, b):
            n.add_channel("#help", psk=b"0123456789abcdef")
        seen = []

        @b.listen(
            flt.Events.MESSAGE,
            when=flt.All([
                flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#help"),
                flt.ValueMatch(
                    flt.Field.TEXT, flt.Operator.REGEX, r"^cmd (\w+)$", capture="arg"
                ),
                flt.Not(flt.ValueMatch(
                    flt.Field.TEXT, flt.Operator.REGEX, r"secret", capture="hidden"
                )),
            ]),
        )
        def on_cmd(ctx):
            self.assertNotIn("hidden", ctx.captures)
            seen.append(ctx.captures["arg"].group(1))
            ctx.reply("ok " + ctx.captures["arg"].group(1))

        a.send_channel_message("#help", "cmd test", timestamp=1)
        sim.run_for(2000, step_ms=10)
        self.assertEqual(seen, ["test"])
        self.assertTrue(any(m.text == "ok test" for m in a.messaging.inbox))

    def test_request_claim_and_return_values_ignored(self):
        rt = Runtime(name="claim", lib_path=LIB)
        seen = []

        @rt.listen(flt.Events.REQUEST, when=flt.ValueMatch(flt.Field.REQUEST_ANON, flt.Operator.IS, True))
        def claimer(ctx):
            seen.append("claim")
            ctx.claim()
            return True

        req = {"anon": True, "data": bytes((3, 0)), "peer": b"\x01" * 32, "tag": 1}
        claimed = rt._dispatch_listeners(flt.Events.REQUEST, req)
        self.assertTrue(claimed)
        self.assertEqual(seen, ["claim"])

        @rt.listen(flt.Events.MESSAGE)
        def bad_claim(ctx):
            ctx.claim()

        from mcmpy.messaging import Message
        # Effect not permitted on message is discarded; handler error recorded.
        rt._dispatch_listeners(flt.Events.MESSAGE, Message("channel", text="x"))
        self.assertTrue(any(e[0] == "bad_claim" for e in rt.errors()))

    def test_decision_event_and_diagnostics(self):
        rt = Runtime(name="decision", lib_path=LIB)
        decisions = []

        @rt.listen(flt.Events.DECISION)
        def on_decision(ctx):
            decisions.append((
                ctx.facts.get(flt.Field.DECISION_RULE),
                ctx.facts.get(flt.Field.DECISION_VERDICT),
                ctx.facts.get(flt.Field.DECISION_STAGE),
                ctx.facts.get(flt.Field.DECISION_ENFORCE),
            ))

        rt.set_policy(
            flt.Stages.ADMIT,
            flt.AdmissionPolicy(
                operator=("user", flt.FilterPolicy(rules=[
                    flt.Rule(
                        "drop-raw",
                        flt.ValueMatch(
                            flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.RAW_CUSTOM
                        ),
                        flt.Action(flt.ActionKind.DROP, reason="test drop"),
                    )
                ]))
            ),
        )
        raw = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"x")
        self.assertEqual(rt.backend.inject_rx(raw, -20, -50, 10), mesh.RX_DROPPED_GATE)
        self.assertEqual(decisions, [("drop-raw", "drop", "admit", True)])
        rec = rt.decision_records()[-1]
        self.assertEqual(rec.reason, "test drop")
        d = rec.to_dict()
        self.assertEqual(d["rule_id"], "drop-raw")
        rt.clear_decisions()
        self.assertEqual(rt.decision_records(), [])

    def test_command_context_condition_and_roles(self):
        rt = Runtime(name="cmd", lib_path=LIB)
        seen = []

        @rt.command(
            "echo",
            role="admin",
            when=flt.ValueMatch(
                flt.Field.COMMAND_ARGS, flt.Operator.REGEX, r"^hi (\w+)$", capture="who"
            ),
        )
        def echo(ctx):
            seen.append((ctx.name, ctx.args, ctx.role, ctx.captures["who"].group(1)))
            ctx.reply("hello " + ctx.captures["who"].group(1))
            return "ignored"

        self.assertEqual(rt.run_command("echo hi bob", role="admin"), "hello bob")
        self.assertEqual(seen, [("echo", "hi bob", "admin", "bob")])
        self.assertEqual(rt.run_command("echo nope", role="admin"), "error: unknown command 'echo'")
        self.assertEqual(rt.run_command("echo hi bob"), "error: admin required")


class ResponderTests(unittest.TestCase):
    def _pair(self):
        sim = VirtualMesh()
        a = sim.add_node("alice")
        b = sim.add_node("bob")
        for n in (a, b):
            n.add_channel("#help", psk=b"0123456789abcdef")
        return sim, a, b

    def _help_policy(self, label="reply", cooldown_s=0, capture=True):
        condition = flt.All([
            flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IS, "#help"),
            flt.ValueMatch(
                flt.Field.TEXT, flt.Operator.REGEX, r"^bot (\w+)$", capture="arg"
            ),
        ])
        parts = [flt.TemplatePart.literal(label + " ")]
        if capture:
            parts.append(flt.TemplatePart.capture("arg", 1))
        return flt.FilterPolicy(rules=[
            flt.Rule(
                "help",
                condition,
                flt.Action(
                    flt.ActionKind.REPLY,
                    reply=flt.ReplyTemplate(parts, cooldown_s=cooldown_s),
                ),
            )
        ])

    def test_responder_arbitration_cooldown_and_captures(self):
        sim, a, b = self._pair()
        h1 = b.add_responder("first", self._help_policy("one", cooldown_s=5))
        h2 = b.add_responder("second", self._help_policy("two"))
        self.assertEqual(len(b.responders()), 2)
        a.send_channel_message("#help", "bot alpha", timestamp=1)
        sim.run_for(1500, step_ms=10)
        texts = [m.text for m in a.messaging.inbox if m.kind == "channel"]
        self.assertEqual(texts, ["one alpha"])
        # Cooldown suppresses this responder without falling through.
        a.send_channel_message("#help", "bot beta", timestamp=2)
        sim.run_for(1500, step_ms=10)
        texts = [m.text for m in a.messaging.inbox if m.kind == "channel"]
        self.assertEqual(texts, ["one alpha"])
        # After cooldown expires it answers again.
        sim.run_for(6000, step_ms=100)
        a.send_channel_message("#help", "bot gamma", timestamp=3)
        sim.run_for(1500, step_ms=10)
        texts = [m.text for m in a.messaging.inbox if m.kind == "channel"]
        self.assertEqual(texts, ["one alpha", "one gamma"])
        h1.close()
        # Removing first lets second own the next response.
        a.send_channel_message("#help", "bot delta", timestamp=4)
        sim.run_for(1500, step_ms=10)
        texts = [m.text for m in a.messaging.inbox if m.kind == "channel"]
        self.assertEqual(texts, ["one alpha", "one gamma", "two delta"])
        h2.close()
        self.assertEqual(b.responders(), [])

    def test_responder_template_state_and_missing_value(self):
        sim, a, b = self._pair()
        custom = flt.DEFAULT_STATES.define("custom_state")
        b.add_state_provider(custom, lambda: 42)
        template = flt.ReplyTemplate([
            flt.TemplatePart.literal("value "),
            flt.TemplatePart.node_state(custom),
        ])
        b.add_responder("state", flt.FilterPolicy(rules=[
            flt.Rule(
                "state",
                flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "state"),
                flt.Action(flt.ActionKind.REPLY, reply=template),
            )
        ]))
        a.send_channel_message("#help", "state", timestamp=1)
        sim.run_for(1500, step_ms=10)
        self.assertIn("value 42", [m.text for m in a.messaging.inbox])
        # A missing state value fails the whole reply.
        b._state_fns.pop(custom, None)
        a.send_channel_message("#help", "state", timestamp=2)
        sim.run_for(1500, step_ms=10)
        self.assertEqual([m.text for m in a.messaging.inbox].count("value 42"), 1)

    def test_responder_only_reply_actions_allowed(self):
        rt = Runtime(name="resp", lib_path=LIB)
        with self.assertRaises(ValueError):
            rt.add_responder("bad", flt.FilterPolicy(rules=[
                flt.Rule(
                    "drop",
                    flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x"),
                    flt.Action(flt.ActionKind.DROP),
                )
            ]))


if __name__ == "__main__":
    unittest.main()
