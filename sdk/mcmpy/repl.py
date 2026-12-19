"""REPL integration helpers.

MicroPython always keeps its USB/UART REPL available. On ports with ``_thread``
(ESP32, unix, many others) the mcmpy runtime can run in a background thread so
the standard REPL stays interactive; ports without threads fall back to running
in the foreground and dropping to a maintenance-mode REPL on Ctrl-C.

Stock WebREPL (ESP32 connected images) can be started explicitly with
``start_webrepl(password, port)``; it is off by default because WebREPL grants
full Python access over the network.
"""


def _unwrap(runtime):
    # Accept a fundamental Node (Repeater/Companion/Bot) or a Runtime.
    if runtime is not None and hasattr(runtime, "runtime"):
        return runtime.runtime
    return runtime


def run_background(runtime=None, step_ms=5):
    """Start the runtime in a background thread and return its thread handle."""
    runtime = _unwrap(runtime)
    if runtime is None:
        from . import get_runtime

        runtime = get_runtime()
    return runtime.run_background(step_ms)


def run_with_repl(runtime=None, step_ms=5):
    """Keep the REPL available: background thread if possible, else foreground.

    Returns True when the runtime was started in a background thread, False
    when it ran in the foreground (e.g. interrupted with Ctrl-C to reach a
    maintenance REPL).
    """
    runtime = _unwrap(runtime)
    if runtime is None:
        from . import get_runtime

        runtime = get_runtime()
    try:
        runtime.run_background(step_ms)
        return True
    except ImportError:
        try:
            runtime.run(step_ms)
        except KeyboardInterrupt:
            pass
        return False


def write_webrepl_config(password, path="webrepl_cfg.py"):
    """Write the stock MicroPython WebREPL password config file."""
    if not isinstance(password, str) or not password:
        raise ValueError("WebREPL requires a non-empty password")
    with open(path, "w") as f:
        f.write("PASS = %r\n" % password)
    return path


def start_webrepl(password=None, port=8266, cfg_path="webrepl_cfg.py"):
    """Start stock MicroPython WebREPL (ESP32 connected image).

    If ``password`` is provided it is written to ``cfg_path`` first (standard
    ``webrepl_cfg.py`` format). WebREPL is intentionally off by default in
    mcmpy images/apps.
    """
    import webrepl

    if password is not None:
        write_webrepl_config(password, cfg_path)
    try:
        webrepl.start(port=port)
    except TypeError:
        webrepl.start()
    return webrepl
