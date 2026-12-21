# Freeze the mcmpy SDK (and asyncio) into the firmware.
# Set MCMPY_SDK_DIR to the absolute path of this repo's sdk/ directory when
# building MicroPython (the helper script does this for you).
#
# Optional environment:
#   MCMPY_BOARD_PROFILE_MODULE  path to generated _mcmpy_board.py profile module
#   MCMPY_IMAGE                 kernel | connected | full (default: full)
import os

SDK_DIR = os.getenv("MCMPY_SDK_DIR")
if not SDK_DIR:
    raise Exception("MCMPY_SDK_DIR must point at the mcmpy sdk/ directory")
IMAGE = os.getenv("MCMPY_IMAGE", "full")
if not IMAGE:
    IMAGE = "full"

include("$(MPY_DIR)/extmod/asyncio")

# Port-specific boot/filesystem modules (ESP32 flashbdev/_boot/inisetup, RP2
# boot helpers, nRF boot script). Without these the device boots to an empty
# root with no LittleFS mount and never runs /main.py.
_PORT = os.getenv("MCMPY_PORT")
if _PORT in ("esp32", "rp2"):
    freeze("$(PORT_DIR)/modules")
elif _PORT == "nrf":
    module("_boot.py", base_path="$(PORT_DIR)/modules/scripts", opt=3)

# Optional advanced/development modules are omitted from small kernel images;
# user apps can copy them to LittleFS if needed. Connected/full images freeze
# the SDK otherwise. The CPython-only ctypes backend is never frozen: device
# firmware always has the compiled _mcmpy module.
_KERNEL_OPTIONAL = frozenset(
    (
        "ble_companion.py",
        "meshcore_companion.py",
    )
)
_DEVICE_EXCLUDED = frozenset(("_backend_ctypes.py",))
_excluded = set(_DEVICE_EXCLUDED)
if IMAGE == "kernel":
    _excluded.update(_KERNEL_OPTIONAL)
_pkg_dir = os.path.join(SDK_DIR, "mcmpy")
_files = []
for _name in sorted(os.listdir(_pkg_dir)):
    if _name.endswith(".py") and _name not in _excluded:
        _files.append("mcmpy/" + _name)
freeze(SDK_DIR, _files)

# Connected images get the standard micropython-lib networking modules frozen
# (umqtt, ntptime, webrepl, requests/urequests, mip, ssl helpers) when the port
# has a socket/network stack.  nRF52840 connected images are BLE-only.
_NETWORK_MODULES = os.getenv("MCMPY_NETWORK_MODULES")
if _NETWORK_MODULES is None:
    _NETWORK_MODULES = "1" if IMAGE == "connected" else "0"
if IMAGE == "connected" and _NETWORK_MODULES == "1":
    require("bundle-networking")
    require("umqtt.simple")
    require("umqtt.robust")

# Hardware image builds freeze the selected board profile as _mcmpy_board so
# the device does not need a /boards/*.json file copied to LittleFS.
BOARD_PROFILE_MODULE = os.getenv("MCMPY_BOARD_PROFILE_MODULE")
if BOARD_PROFILE_MODULE:
    freeze(
        os.path.dirname(BOARD_PROFILE_MODULE),
        os.path.basename(BOARD_PROFILE_MODULE),
    )
