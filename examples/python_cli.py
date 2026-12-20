# Execute MicroPython from the companion/repeater CLI (admin only).
#
# COPY THIS TO /main.py (or import install_python_command from it). With
# Companion(..., admin=True), MeshCore companion clients can send
# RUN_CLI_COMMAND "py ..." over TCP/BLE. Local/console CLI code can call
# node.run_command("py ...", role="admin"); Repeaters can install the same
# command with install_python_command(rpt, "py", "admin").
#
# WARNING: "py" evaluates arbitrary Python with full hardware/filesystem
# access. It is registered only for role="admin" so non-admin companion
# sessions cannot use it, but admin=True endpoints are still remote code
# execution: use only on a trusted LAN or with TLS/ACL controls.
import mcmpy as mesh
from mcmpy import battery, clock, mqtt, net, radio, util

PORT = 5000
ADMIN = True
OUTPUT_LIMIT = 4096


class _Output:
    __slots__ = ("parts", "size")

    def __init__(self):
        self.parts = []
        self.size = 0

    def write(self, text):
        if self.size >= OUTPUT_LIMIT:
            return
        text = str(text)
        room = OUTPUT_LIMIT - self.size
        if len(text) > room:
            text = text[:room]
        self.parts.append(text)
        self.size += len(text)

    def getvalue(self):
        return "".join(self.parts)


def install_python_command(node, name="py", role="admin", namespace=None):
    """Register a persistent Python eval/exec CLI command on a node."""
    ns = {
        "mesh": mesh,
        "node": node,
        "clock": clock,
        "battery": battery,
        "radio": radio,
        "util": util,
        "net": net,
        "mqtt": mqtt,
    }
    if namespace:
        ns.update(namespace)

    default_print = ns.get("print", print)
    output_state = {"out": None}

    def _print(*values, **kwargs):
        sep = kwargs.get("sep", " ")
        if sep is None:
            sep = " "
        end = kwargs.get("end", "\n")
        if end is None:
            end = "\n"
        target = kwargs.get("file") or output_state["out"]
        if target is None:
            default_print(*values, **kwargs)
            return
        target.write(sep.join(str(v) for v in values) + end)

    ns["print"] = _print

    def run_python(args):
        code = (args or "").strip()
        if not code:
            return "usage: %s <expression or statement>" % name
        out = _Output()
        output_state["out"] = out
        try:
            try:
                result = eval(code, ns, ns)
            except SyntaxError:
                exec(code, ns, ns)
                result = None
            if result is not None:
                out.write(repr(result) + "\n")
        except Exception as exc:
            out.write("error: %s: %s" % (type(exc).__name__, exc))
        finally:
            output_state["out"] = None
        return out.getvalue().rstrip() or "ok"

    node.command(name, role=role)(run_python)
    return run_python


def make_python_cli(config_path=None, port=PORT, ble=False, admin=ADMIN):
    cfg = mesh.CompanionConfig("python_cli", path=config_path)
    node = mesh.Companion(cfg, port=port, ble=ble, admin=admin)
    if cfg.is_empty():
        node.name("python-cli")
    install_python_command(node, "py", "admin")
    return node


if __name__ == "__main__":
    make_python_cli()
    mesh.run()
