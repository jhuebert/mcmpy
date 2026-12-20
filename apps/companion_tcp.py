"""TCP companion endpoint app (MeshCore companion frame protocol).

Speaks the same binary framing and command/response codes as MeshCore companion
TCP devices and OpenHop: inbound '<' + u16 LE length + payload, outbound '>' +
u16 LE length + payload. Disabled by default. Enable with
`set companion.enabled true`; `companion.admin true` enables the meshcore_py
CLI command extension. Optional TLS uses `companion.tls_cert` +
`companion.tls_key` (PEM files). Per-session ACLs are controlled by
`companion.read_only`, `companion.allow_secrets` and `companion.allow_writes`;
`companion.idle_timeout_s` bounds idle connections. Only one companion
connection exists at a time across all transports (this TCP listener or BLE,
never both). On the connected image this runs on the asyncio loop started by
mcmpy.run(). See docs/companion.md.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "companion",
    enabled=mesh.Bool(False, help="enable TCP companion listener"),
    port=mesh.Int(5000, min=1, max=65535, help="TCP port"),
    admin=mesh.Bool(False, help="allow admin commands and state snapshot/restore"),
    read_only=mesh.Bool(False, help="deny mutating commands and sends"),
    allow_secrets=mesh.Bool(True, help="return channel secrets from GET_CHANNEL"),
    allow_writes=mesh.Bool(True, help="allow contacts/channels/radio/config writes"),
    idle_timeout_s=mesh.Int(0, min=0, max=86400, help="disconnect idle clients after N seconds (0 = off)"),
    tls_cert=mesh.Str("", help="PEM certificate path (enables TLS with tls_key)"),
    tls_key=mesh.Str("", help="PEM private key path"),
)

_server = None
_tls = False


@mesh.on("boot")
async def start_companion():
    global _server, _tls
    if not CONFIG.enabled.get():
        return
    from mcmpy.meshcore_companion import (
        SessionACL,
        create_tls_context,
        start_meshcore_tcp_server,
    )

    acl = SessionACL(
        admin=CONFIG.admin.get(),
        read_only=CONFIG.read_only.get(),
        allow_secrets=CONFIG.allow_secrets.get(),
        allow_writes=CONFIG.allow_writes.get(),
    )
    ssl_ctx = None
    if CONFIG.tls_cert.get() or CONFIG.tls_key.get():
        if not (CONFIG.tls_cert.get() and CONFIG.tls_key.get()):
            raise ValueError("companion TLS requires both tls_cert and tls_key")
        ssl_ctx = create_tls_context(CONFIG.tls_cert.get(), CONFIG.tls_key.get())
        _tls = True
    else:
        _tls = False
    _server = await start_meshcore_tcp_server(
        mesh.current_runtime(),
        "0.0.0.0",
        CONFIG.port.get(),
        admin=CONFIG.admin.get(),
        idle_timeout=CONFIG.idle_timeout_s.get() or None,
        acl=acl,
        ssl=ssl_ctx,
    )


@mesh.command("companion")
def companion_status(args):
    if _server is None:
        return "stopped"
    return "listening on 0.0.0.0:%d admin=%s tls=%s read_only=%s clients=%d rejected=%d" % (
        CONFIG.port.get(),
        CONFIG.admin.get(),
        _tls,
        CONFIG.read_only.get(),
        _server.active_count(),
        _server.rejected,
    )
