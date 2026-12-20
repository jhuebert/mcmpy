# MicroPython unix-port smoke test for the app supervisor.
import os
import mcmpy as mesh
from mcmpy.supervisor import Supervisor

base = "/tmp/opencode/mcmpy_mpy_apps_smoke"
apps = base + "/apps"
app_dir = apps + "/hello"
state = base + "/state.bin"

# Best-effort cleanup from previous runs.
for p in (app_dir + "/main.py", app_dir + "/app.json", state):
    try:
        os.remove(p)
    except OSError:
        pass
for p in (base, apps, app_dir):
    try:
        os.mkdir(p)
    except OSError:
        pass

with open(app_dir + "/app.json", "w") as f:
    f.write('{"name":"hello","version":"1.0.0","capabilities":["radio","commands"],"channels":["home"]}')
with open(app_dir + "/main.py", "w") as f:
    f.write(
        "import mcmpy as mesh\n"
        "CONFIG = mesh.Config('helloapp', who=mesh.Str('world'))\n"
        "@mesh.command('hello')\n"
        "def hello(args):\n"
        "    return 'hello ' + CONFIG.who.get()\n"
        "@mesh.on('rx', types=mesh.RAW_CUSTOM)\n"
        "def on_raw(pkt):\n"
        "    mesh.kv_set('hello.seen', pkt.payload)\n"
    )

rt = mesh.Runtime(name="mpy-supervisor")
rt.add_channel("home", psk=b"secret")
sup = Supervisor(rt, apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
records = sup.load_all()
assert len(records) == 1 and records[0].status == "loaded", records[0].error
rt.start(0)
assert rt.run_command("get helloapp.who") == "world"
assert rt.run_command("hello") == "hello world"
rt.backend.inject_rx(mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"abc"), 0, -50, 0)
rt.step(0)
assert rt.kv_get("hello.seen") == b"abc"

assert rt.run_command("app reload hello") == "reloaded hello"
rt.backend.inject_rx(mesh.build_packet(mesh.FLOOD, mesh.RAW_CUSTOM, b"def"), 0, -50, 1)
rt.step(1)
assert rt.kv_get("hello.seen") == b"def"
assert rt.run_command("app disable hello") == "disabled hello"
assert "unknown command" in rt.run_command("hello")
assert rt.run_command("app enable hello") == "enabled hello"
assert rt.run_command("hello") == "hello world"
assert "safe_mode=False" in rt.run_command("supervisor")

# Boot counter persistence -> safe mode on second unhealthy boot.
rt2 = mesh.Runtime(name="mpy-supervisor")
sup2 = Supervisor(rt2, apps, state_path=state, safe_mode_threshold=2, settle_seconds=0)
recs2 = sup2.load_all()
assert sup2.safe_mode is True
assert recs2[0].status == "blocked"
assert "safe_mode=True" in rt2.run_command("supervisor")
assert "cleared" in rt2.run_command("supervisor reset")

# Cleanup best-effort.
for p in (app_dir + "/main.py", app_dir + "/app.json", state):
    try:
        os.remove(p)
    except OSError:
        pass
for p in (base, apps, app_dir):
    try:
        os.rmdir(p)
    except OSError:
        pass
print("MicroPython supervisor smoke test: OK")
