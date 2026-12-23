# MicroPython unix-port smoke test for launching installed app entries.
import os
import sys

sys.path.insert(0, "sdk")

from mcmpy import _apps
from mcmpy import _config as config_mod

apps_dir = sys.argv[1]
marker = sys.argv[2]
config_root = sys.argv[3]
kind = sys.argv[4]

config_mod._CONFIG_ROOT = config_root
config_mod._set_app_id(None)
_apps.run_app_manifest("demo", apps_dir)

with open(marker) as f:
    text = f.read()
parts = text.split("|")
assert parts[1] == "42", text
if kind == "mpy":
    assert parts[0] == "main", text
    assert parts[2].endswith("/main.mpy"), text
else:
    assert parts[0] == "__main__", text
    assert parts[2].endswith("/main.py"), text
print("MicroPython app entry smoke test: OK")
