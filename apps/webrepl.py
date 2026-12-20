"""Stock MicroPython WebREPL app (ESP32 connected image, off by default).

Enable with `set webrepl.enabled true` and set a non-empty password with
`set webrepl.password <secret>`. WebREPL grants full Python REPL access over
the network; prefer the USB/UART REPL or run the runtime in a background
thread (`mcmpy.repl.run_background()`) unless remote Python access is needed.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "webrepl",
    enabled=mesh.Bool(False, help="start stock MicroPython WebREPL"),
    password=mesh.Str("", help="WebREPL password (written to webrepl_cfg.py)"),
    port=mesh.Int(8266, min=1, max=65535, help="WebREPL TCP port")
)

_module = None


@mesh.on("boot")
def start_webrepl_app():
    global _module
    if not CONFIG.enabled.get():
        return
    if not CONFIG.password.get():
        raise ValueError("webrepl.password must be set before enabling WebREPL")
    from mcmpy.repl import start_webrepl

    _module = start_webrepl(CONFIG.password.get(), CONFIG.port.get())


@mesh.command("webrepl")
def webrepl_status(args):
    if _module is None:
        return "stopped"
    return "webrepl listening on port %d" % CONFIG.port.get()
