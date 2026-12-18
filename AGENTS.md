# mcmpy repo notes

Personal repo (`jhuebert/mcmpy`); commit directly.

- `make test` runs C kernel tests, CPython SDK/simulator tests, and the
  MicroPython unix-port smoke test (clones MicroPython into `build/` on first
  run).
- `make test-c test-py` are fast; use them while iterating.
- C kernel lives in `src/` + `include/mcmpy.h`; keep protocol state and hot
  paths there. Python SDK is frozen from `sdk/mcmpy/`.
- MicroPython module is `micropython/mcmpy/` (`micropython.mk` + `.cmake`);
  build files reference the SDK via `MCMPY_SDK_DIR`.
- Update `docs/api.md` when the SDK surface changes and `docs/roadmap.md` when
  scope moves.
