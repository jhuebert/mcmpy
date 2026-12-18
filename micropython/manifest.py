# Freeze the mcmpy SDK (and asyncio) into the firmware.
# Set MCMPY_SDK_DIR to the absolute path of this repo's sdk/ directory when
# building MicroPython (the helper script does this for you).
import os

SDK_DIR = os.getenv("MCMPY_SDK_DIR")
if not SDK_DIR:
    raise Exception("MCMPY_SDK_DIR must point at the mcmpy sdk/ directory")
include("$(MPY_DIR)/extmod/asyncio")
freeze(SDK_DIR, "mcmpy")
