"""TCP companion endpoint app (native JSON-lines protocol).

Disabled by default. Enable with `set companion.enabled true` and optionally
`set companion.admin true` for snapshot/restore/admin CLI commands. On the
connected image this runs on the asyncio loop started by mcmpy.run().

For MeshCore companion binary protocol compatibility, a second front-end can
share the same session/transport layer later; see docs/companion.md.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "companion",
    enabled=mesh.Bool(False, help="enable TCP companion listener"),
    host=mesh.Str("0.0.0.0", help="bind address"),
    port=mesh.Int(5000, min=1, max=65535, help="TCP port"),
    admin=mesh.Bool(False, help="allow admin commands and state snapshot/restore"),
)

_server = None


@mesh.on("boot")
async def start_companion():
    global _server
    if not CONFIG.enabled:
        return
    from mcmpy.companion import start_tcp_server

    _server = await start_tcp_server(
        mesh.current_runtime(), CONFIG.host, CONFIG.port, admin=CONFIG.admin
    )


@mesh.command("companion")
def companion_status(args):
    if _server is None:
        return "stopped"
    return "listening on %s:%d admin=%s" % (CONFIG.host, CONFIG.port, CONFIG.admin)
