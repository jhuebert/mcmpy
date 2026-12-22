"""Frozen boot hook for connected images.

Manager mode fallback, app launch and boot-failure tracking live in
mcmpy._apps; this file only runs on connected images where the frozen module
is present before /main.py. Legacy CLI-deployed /main.py devices still boot
normally because boot_entry() returns for that decision.
"""

from mcmpy import _apps

_apps.boot_entry()
