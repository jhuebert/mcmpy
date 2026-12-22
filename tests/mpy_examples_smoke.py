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
python_cli = load_app("examples/python_cli.py", "example_python_cli")
room_server = load_app("apps/room_server/main.py", "app_room_server")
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

# room_server: guest login, client post, auto-ACK, signed post push.
mesh.reset()
mesh.clock.set_unix(1700000000)
mesh.clock._set_now_ms(0)
dev = mesh.get_device()
dev.simulate_air = True
room = room_server["make_room"]()


def make_client(name):
    c = mesh.Companion(name, port=None, ble=False)
    c.add_contact("room", room.pubkey, type=mesh.ADV_TYPE_ROOM)
    return c


c1 = make_client("client1")
c2 = make_client("client2")
dev.start(0)
assert c1.send_login(c1.contact("room"), "hello", sync_since=0)
assert c2.send_login(c2.contact("room"), "hello", sync_since=0)
dev.run_for(1500, step_ms=20)
assert room.contact_find(c1.pubkey) is not None
assert room.contact_find(c2.pubkey) is not None
res = c1.send_message(c1.contact("room"), "hello mpy room", timestamp=12345)
assert res.success
dev.run_for(1000, step_ms=20)
dev.run_for(5000, step_ms=50)
msg = c2.runtime.next_message()
assert msg is not None
assert msg.txt_type == mesh.TXT_TYPE_SIGNED_PLAIN
assert msg.text == "hello mpy room"
assert msg.data == c1.pubkey[:4]
mesh.reset()

print("MicroPython examples smoke test: OK")
