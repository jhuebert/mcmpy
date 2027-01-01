# Freeze the mcmpy SDK (and asyncio) into the firmware.
# Set MCMPY_SDK_DIR to the absolute path of this repo's sdk/ directory when
# building MicroPython (the helper script does this for you).
#
# Optional environment:
#   MCMPY_BOARD_PROFILE_MODULE  path to generated _mcmpy_board.py profile module
#   MCMPY_PORT                  MicroPython port name (esp32 or unix)
import os
import sys

SDK_DIR = os.getenv("MCMPY_SDK_DIR")
if not SDK_DIR:
    raise Exception("MCMPY_SDK_DIR must point at the mcmpy sdk/ directory")

include("$(MPY_DIR)/extmod/asyncio")

# ESP32 boot/filesystem modules (flashbdev/_boot/inisetup). Without these the
# device boots to an empty root with no LittleFS mount and never runs /main.py.
_PORT = os.getenv("MCMPY_PORT")
if _PORT == "esp32":
    freeze("$(PORT_DIR)/modules")

# The CPython-only ctypes backend is never frozen: device firmware always has
# the compiled _mcmpy module.
_DEVICE_EXCLUDED = frozenset(("_backend_ctypes.py",))
_pkg_dir = os.path.join(SDK_DIR, "mcmpy")
_files = []
for _name in sorted(os.listdir(_pkg_dir)):
    if _name.endswith(".py") and _name not in _DEVICE_EXCLUDED:
        _files.append("mcmpy/" + _name)
freeze(SDK_DIR, _files)

# Manager UI source lives as regular files in manager/ (index.html, style.css,
# app.js). For firmware, generate a frozen asset module in the build tree so
# the UI is available offline over HTTP without shipping a Python source blob.
_repo = os.path.dirname(os.path.abspath(SDK_DIR))
_tools = os.path.join(_repo, "tools")
if _tools not in sys.path:
    sys.path.insert(0, _tools)
import build_manager_page
import build_webui_assets

_build_root = os.getenv("MCMPY_BUILD_ROOT") or os.path.join(_repo, "build", "generated")
_frozen_root = os.path.join(_build_root, "manager-ui")
_frozen_pkg = os.path.join(_frozen_root, "mcmpy")
build_manager_page.write_assets_module(_frozen_pkg, os.path.join(_repo, "manager"))
build_manager_page.write_launcher_assets_module(_frozen_pkg, os.path.join(_repo, "launcher"))
build_webui_assets.write_assets_module(_frozen_pkg, os.path.join(_repo, "webui"))
freeze(_frozen_root, (
    "mcmpy/_manager_assets.py",
    "mcmpy/_launcher_assets.py",
    "mcmpy/_webui_assets.py",
))

# Frozen boot.py provides first-boot manager mode, app switching and the
# failure fallback before MicroPython tries /main.py.
freeze(SDK_DIR, ("boot.py",))

# Standard micropython-lib TLS, HTTP requests and on-device package installer.
require("ssl")
require("requests")
require("mip")

# Hardware image builds freeze the selected board profile as _mcmpy_board so
# the device does not need a /boards/*.json file copied to LittleFS.
BOARD_PROFILE_MODULE = os.getenv("MCMPY_BOARD_PROFILE_MODULE")
if BOARD_PROFILE_MODULE:
    freeze(
        os.path.dirname(BOARD_PROFILE_MODULE),
        os.path.basename(BOARD_PROFILE_MODULE),
    )
