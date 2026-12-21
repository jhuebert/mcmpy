# MicroPython unix-port smoke test for examples/repeater_fork.py.
# Separate process from mpy_examples_smoke: the _mcmpy kernel pool is 8
# handles per process and handles are never freed.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "examples")

import mcmpy as mesh
from mcmpy import _config as config_mod

_orig_run = mesh.run
mesh.run = lambda *a, **k: None
import repeater_fork

mesh.run = _orig_run
mesh.reset()

ROOT = "/tmp/mcmpy-mpy-fork"
config_mod._CONFIG_ROOT = ROOT
try:
    os.mkdir(ROOT)
except OSError:
    pass

mesh.reset()
assert repeater_fork.TinyPattern(r"^Bot[0-9]+$").match("Bot42")
assert not repeater_fork.TinyPattern(r"^Bot[0-9]+$").match("Botx")
assert repeater_fork.TinyPattern(r"^Alice$|^Bob$").match("Bob")
fork_node = repeater_fork.make_fork_repeater(
    "forkrpt", features_path=ROOT + "/fork_features.json"
)
assert fork_node.run_command("filter add chan=#memes") == "OK - rule 0 added"
assert fork_node.run_command("filter list") == "0: drop chan=#memes"
assert fork_node.run_command("battery 3300") == "OK - gate on; suspend <3300mV; resume >=3500mV"
assert fork_node.run_command("bot").startswith("bot: off")
assert fork_node.run_command("ham") == "off - all packets use normal tx power"
assert "mode=mesh" in fork_node.run_command("clock mesh")
assert fork_node.run_command("fleet").startswith("off, chan -")
assert fork_node.runtime.airtime_ms(100) > 0
mesh.reset()

print("MicroPython repeater_fork smoke test: OK")
