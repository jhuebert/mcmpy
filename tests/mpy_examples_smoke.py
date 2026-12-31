# MicroPython unix-port smoke test for the runnable examples.
import os
import sys

sys.path.insert(0, "sdk")
sys.path.insert(0, "examples")

import mcmpy as mesh
from mcmpy import _config as config_mod


def load_app(path, name):
    ns = {"__name__": name}
    with open(path, "r") as f:
        source = f.read()
    exec(compile(source, path, "exec"), ns)
    return ns


_orig_run = mesh.run
mesh.run = lambda *a, **k: None
bbs = load_app("apps/bbs/main.py", "app_bbs")
python_cli = load_app("examples/python_cli/main.py", "example_python_cli")
mesh.run = _orig_run
mesh.reset()

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-examples-" + _suffix
config_mod._CONFIG_ROOT = ROOT
try:
    os.mkdir(ROOT)
except OSError:
    pass

# python_cli: persistent eval/exec, print capture, errors, role gate.
mesh.reset()
node = python_cli["make_python_cli"](port=None)
assert node.run_command("py 1 + 2") == "3"
assert node.run_command("py x = 5") == "ok"
assert node.run_command("py x * 3") == "15"
assert node.run_command('py print("hello", 1)') == "hello 1"
assert node.run_command("py 1/0").startswith("error: ZeroDivisionError:")
assert node.runtime.run_command("py 1 + 1", role="client") == "error: admin required"
assert node.runtime.run_command("py 1 + 1", role="admin") == "2"

# bbs: DM registration, room post and reading with persistent storage.
mesh.reset()
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)
bbs_mgr = bbs["make_bbs"](data_dir=ROOT + "/bbs_data")
bbs_node = bbs_mgr.node
dev = mesh.get_device()
dev.simulate_air = True
alice = mesh.Companion("alice", port=None, ble=False)
bbs_node.add_contact("alice", alice.pubkey)
alice.add_contact("bbs", bbs_node.pubkey)
dev.start(0)


def bbs_ask(text):
    alice.runtime.messaging.clear_inbox()
    alice.send_dm("bbs", text)
    dev.run_for(3000, step_ms=20)
    out = []
    while True:
        msg = alice.runtime.next_message()
        if msg is None:
            break
        out.append(msg.text)
    return "\n".join(out)


assert "Welcome, alice." in bbs_ask("REGISTER alice pass1234")
assert "Type . to send, C to cancel" in bbs_ask("E hello from mpy")
assert "Message posted." in bbs_ask(".")
assert "#1 alice: hello from mpy" in bbs_ask("N")

mesh.reset()

print("MicroPython examples smoke test: OK")
