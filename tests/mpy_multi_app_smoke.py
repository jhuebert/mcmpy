# MicroPython unix-port smoke test for standalone multi-app boot and failure cleanup.
import asyncio
import json
import os
import sys

sys.path.insert(0, "sdk")

import mcmpy as mesh
from mcmpy import _apps
from mcmpy import _config as config_mod

try:
    _suffix = bytes(os.urandom(4)).hex()
except Exception:
    import time

    _suffix = "%d" % int(time.time())
ROOT = "/tmp/mcmpy-mpy-multi-" + _suffix
config_mod._CONFIG_ROOT = ROOT + "/config"
apps_dir = ROOT + "/apps"


def mkdirs(path):
    cur = ""
    for part in path.split("/"):
        if not part:
            continue
        cur += "/" + part
        try:
            os.mkdir(cur)
        except OSError:
            pass


mkdirs(apps_dir)


def write_app(app_id, source, helper=None):
    app_dir = apps_dir + "/" + app_id
    mkdirs(app_dir)
    manifest = {
        "id": app_id, "name": app_id, "version": "1.0.0", "api_version": 1,
        "entry": "main", "files": [
            {"path": "__init__.py"}, {"path": "main.py"},
        ],
    }
    if helper is not None:
        manifest["files"].append({"path": "helper.py"})
    with open(app_dir + "/app.json", "w") as f:
        json.dump(manifest, f)
    with open(app_dir + "/__init__.py", "w") as f:
        f.write("")
    with open(app_dir + "/main.py", "w") as f:
        f.write(source)
    if helper is not None:
        with open(app_dir + "/helper.py", "w") as f:
            f.write(helper)


write_app(
    "alpha",
    "import mcmpy as mesh\n"
    "from alpha import helper\n"
    "def setup(app):\n"
    "    app.value = helper.VALUE\n"
    "    app.cfg = app.config('settings', label=mesh.Str('x'))\n"
    "    app.cfg.label.set('alpha')\n"
    "    app.Companion('alpha_bot')\n"
    "    @app.boot\n"
    "    async def start():\n"
    "        app.started = helper.VALUE\n",
    "VALUE = 'alpha-helper'\n",
)
write_app(
    "beta",
    "import mcmpy as mesh\n"
    "from beta import helper\n"
    "def setup(app):\n"
    "    app.value = helper.VALUE\n"
    "    app.Companion('beta_bot')\n"
    "    @app.every(1)\n"
    "    def tick():\n"
    "        pass\n",
    "VALUE = 'beta-helper'\n",
)
write_app(
    "broken",
    "import mcmpy as mesh\n"
    "def setup(app):\n"
    "    app.Companion('broken_bot')\n"
    "    @app.every(1)\n"
    "    def tick():\n"
    "        pass\n"
    "    @app.boot\n"
    "    async def fail():\n"
    "        raise RuntimeError('broken start')\n",
)
for app_id in ("alpha", "beta", "broken"):
    _apps.set_app_enabled(app_id, True, apps_dir)

dec = _apps.boot_decision(apps_dir=apps_dir, check_button=False)
assert dec["mode"] == "apps"
assert [item["app"] for item in dec["apps"]] == ["alpha", "beta", "broken"]
loaded = _apps.load_boot_apps(dec)
assert [ctx.id for ctx, _manifest in loaded] == ["alpha", "beta", "broken"]
alpha, beta, broken = loaded[0][0], loaded[1][0], loaded[2][0]
assert alpha.value == "alpha-helper" and beta.value == "beta-helper"
assert alpha.cfg.path == ROOT + "/config/apps/alpha/settings/"
assert alpha.cfg.label.get() == "alpha"


async def start():
    return await _apps.start_loaded_apps(loaded)


started = asyncio.run(start())
assert [ctx.id for ctx in started] == ["alpha", "beta"]
assert alpha.started == "alpha-helper"
assert [n.name() for n in mesh.get_device().nodes] == ["alpha_bot", "beta_bot"]
assert mesh.get_device()._timers and mesh.get_device()._subscriptions == []
state = _apps.app_boot_state("broken")
assert state["failures"] == 1 and not state["faulted"]
assert "broken start" in state["error"]
# Failed app cleanup removes its node and timer-only registrations.
assert broken._nodes == []
alpha.dispose()
beta.dispose()
assert mesh.get_device().nodes == []
assert mesh.get_device()._timers == {}
mesh.reset()
print("MicroPython multi-app smoke test: OK")
