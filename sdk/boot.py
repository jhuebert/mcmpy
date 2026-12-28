"""Frozen boot hook for ESP32 images.

Manager mode fallback, multi-app package loading, rollback and per-app
boot-failure tracking live in mcmpy._apps. boot_entry() always exits into
manager mode or the enabled shared app loop; there is no /main.py boot path.
"""

from mcmpy import _apps

_apps.boot_entry()
