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

ROOT = "/tmp/mcmpy-mpy-examples"
config_mod._CONFIG_ROOT = ROOT
try:
    for name in os.listdir(ROOT):
        target = ROOT + "/" + name
        try:
            for child in os.listdir(target):
                os.remove(target + "/" + child)
            os.rmdir(target)
        except OSError:
            try:
                os.remove(target)
            except OSError:
                pass
except OSError:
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

# bbs: persistent post storage + admin CLI commands.
mesh.reset()
bot = bbs["make_bbs"](posts_path=ROOT + "/bbs_posts.json")
assert bot.run_command("bbs.post hello", role="admin") == "posted #1"
assert bot.run_command("bbs.clear", role="admin") == "cleared"

mesh.reset()

print("MicroPython examples smoke test: OK")
