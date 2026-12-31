# MicroPython unix-port smoke test for filtering rules and state helpers.
import os
import mcmpy as mesh
from mcmpy import filtering as flt
from mcmpy import storage
from mcmpy._runtime import Runtime

BASE = "/tmp/opencode/mcmpy_mpy_filtering_smoke"
for suffix in ("", ".tmp", ".bak"):
    try:
        os.remove(BASE + "/rules.json" + suffix)
    except OSError:
        pass

policy = flt.FilterPolicy(
    enabled=True,
    default=flt.DefaultAction.FORWARD,
    rules=[
        flt.Rule(
            "drop-sales",
            flt.All([
                flt.ValueMatch(flt.Field.PAYLOAD_TYPE, flt.Operator.IS, mesh.PacketType.GRP_TXT),
                flt.ValueMatch(flt.Field.CHANNEL, flt.Operator.IN, ["#trade", "#ads"]),
                flt.Any([
                    flt.ValueMatch(flt.Field.SENDER, flt.Operator.REGEX, "^(Bot|Promo)", capture="who"),
                    flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, "(cheap|sale|promo)"),
                ]),
                flt.Not(flt.ValueMatch(flt.Field.SENDER, flt.Operator.IS, "Alice")),
            ]),
            flt.Action(flt.ActionKind.DROP, reason="sales spam"),
        ),
        flt.Rule(
            "answer-help",
            flt.All([
                flt.ValueMatch(flt.Field.TEXT, flt.Operator.REGEX, "^cmd ([a-z]+)$", capture="arg"),
            ]),
            flt.Action(
                flt.ActionKind.REPLY,
                reply=flt.ReplyTemplate([
                    flt.TemplatePart.literal("Hi "),
                    flt.TemplatePart.message(flt.Field.SENDER),
                    flt.TemplatePart.literal(" / "),
                    flt.TemplatePart.capture("arg", 1),
                    flt.TemplatePart.literal(" / "),
                    flt.TemplatePart.node_state(flt.NodeField.BATTERY_MV),
                ], 30),
            ),
        ),
    ],
)

store = flt.FilterFile(BASE + "/rules.json", "filters.rules", flt.FilterPolicy)
assert not storage.exists(BASE + "/rules.json") or not store.load().rules
store.save(policy)
assert store.load().to_dict() == policy.to_dict()

facts = flt.Facts()
facts.set(flt.Field.PAYLOAD_TYPE, mesh.PacketType.GRP_TXT)
facts.set(flt.Field.CHANNEL, "#trade")
facts.set(flt.Field.SENDER, "PromoBot")
facts.set(flt.Field.TEXT, "cheap")
decision = policy.evaluate(facts)
assert decision.is_drop()
assert decision.rule_id == "drop-sales"

facts = flt.Facts()
facts.set(flt.Field.TEXT, "cmd status")
facts.set(flt.Field.SENDER, "Alice")
decision = policy.evaluate(facts)
assert decision.matched and decision.rule_id == "answer-help"
assert decision.replies[0].render(
    facts, decision.captures, {flt.NodeField.BATTERY_MV: 3900}
) == "Hi Alice / status / 3900"
assert decision.replies[0].render(facts, decision.captures, {}) is None

missing = flt.Facts()
missing.set(flt.Field.SENDER, "Alice")
assert flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x").evaluate(missing).result == flt.MatchResult.UNKNOWN
assert flt.Not(flt.ValueMatch(flt.Field.TEXT, flt.Operator.IS, "x")).evaluate(missing).result == flt.MatchResult.UNKNOWN

# Registry and state helpers.
table = flt.BoundedTable(2, ttl_ms=100)
table.put("a", 1, now_ms=0)
assert table.get("a", now_ms=50) == 1
assert table.get("a", now_ms=100) is None
bloom = flt.BloomFilter(32, 2)
bloom.add("x")
assert bloom.contains("x")
rotating = flt.RotatingBloom(32, 2, window_ms=100)
rotating.add("y", now_ms=0)
assert rotating.contains("y", now_ms=50)
gate = flt.RateGate(1, 1000)
assert gate.probe("a", now_ms=0)
assert gate.commit("a", now_ms=0)
assert not gate.probe("a", now_ms=10)
corr = flt.Correlator(4, default_ttl_ms=100)
corr.open("pair", 1, now_ms=0)
assert corr.take("pair", now_ms=50) == 1
scorer = flt.Scorer(limit=100, warmup_ms=1000)
scorer.add_signal("repeat", 10, cap=30)
assert scorer.score({"repeat": 5}, now_ms=0, enabled_ms=0).score == 30
assert flt.text_fingerprint(" A  b ") == flt.text_fingerprint("a b")

# A relay stage policy evaluates decoded packet facts and records decisions.
rt = Runtime(name="mpy-filter")
rt.add_channel("#trade", psk=b"trade-secret")
tx = []
rt.set_tx_hook(lambda frame, airtime: tx.append(frame))
plan = flt.RelayPolicy(operator=("user", flt.FilterPolicy(rules=policy.rules[:1])))
rt.set_policy(flt.Stages.RELAY, plan)
seen = []


@rt.listen(flt.Events.DECISION)
def on_decision(ctx):
    seen.append((ctx.source.stage, ctx.source.rule_id, ctx.source.verdict))


rt.start(0)
raw = mesh.build_packet(mesh.Route.FLOOD, mesh.PacketType.RAW_CUSTOM, b"plain")
assert rt.backend.inject_rx(raw, -20, -60, 10) == mesh.RX_OK
rt.step(10)
assert seen and seen[-1][1] is None
print("MicroPython filtering smoke test: OK")