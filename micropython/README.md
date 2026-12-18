# MicroPython integration

The C module lives in `micropython/mcmpy/` and provides both build entry points:

- `micropython/mcmpy/micropython.mk` — make-based ports (unix, rp2, etc.)
- `micropython/mcmpy/micropython.cmake` — CMake-based ports (ESP32, etc.)

Set `USER_C_MODULES` to this `micropython/` directory and
`FROZEN_MANIFEST` to `micropython/manifest.py`. The manifest needs
`MCMPY_SDK_DIR` in the environment pointing at the absolute path of `sdk/`
(the unix helper `tools/build_mpy_unix.sh` does this automatically).

```bash
# Unix port (used by tests)
tools/build_mpy_unix.sh
build/micropython tests/mpy_smoke.py
```

For an ESP32 build, set the same two variables in the ESP-IDF/CMake build
environment:

```
USER_C_MODULES=/abs/path/to/mcmpy/micropython
FROZEN_MANIFEST=/abs/path/to/mcmpy/micropython/manifest.py
MCMPY_SDK_DIR=/abs/path/to/mcmpy/sdk
```

Hardware board images and the SX1262 radio HAL are v0.2 work; see
`boards/README.md` for the image flavors and target families.
