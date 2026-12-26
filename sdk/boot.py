"""Frozen boot hook for ESP32 images.

Manager mode fallback, app launch and boot-failure tracking live in
mcmpy._apps; this file runs where the frozen module is present before /main.py.
Legacy CLI-deployed /main.py devices still boot normally because boot_entry()
returns for that decision.
"""

from mcmpy import _apps

_apps.boot_entry()
