"""BLE companion endpoint app (MeshCore companion frame protocol).

Exposes the MeshCore/NUS GATT service over MicroPython's ``ubluetooth`` and
reuses the same companion session/protocol as the TCP endpoint. Disabled by
default. Enable with `set ble.enabled true`; `ble.admin true` enables admin
CLI commands. Only one companion connection exists at a time across all
transports: while a TCP companion is connected this service stays dormant
(it does not advertise) until the TCP client disconnects. On ESP32/nRF52840
this requires the `connected` image. See docs/companion.md.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "ble",
    enabled=mesh.Bool(False, help="enable BLE companion service"),
    name=mesh.Str("mcmpy", help="BLE advertising name"),
    admin=mesh.Bool(False, help="allow admin commands over BLE"),
)

_service = None


@mesh.on("boot")
async def start_ble_companion():
    global _service
    if not CONFIG.enabled.get():
        return
    from mcmpy.ble_companion import BleByteTransport, BleCompanionService

    transport = BleByteTransport(name=CONFIG.name.get())
    _service = BleCompanionService(mesh.current_runtime(), transport, admin=CONFIG.admin.get())
    await _service.run()


@mesh.command("ble")
def ble_status(args):
    if _service is None:
        return "stopped"
    return "advertising name=%s sessions=%d admin=%s" % (
        CONFIG.name.get(),
        _service.sessions,
        CONFIG.admin.get(),
    )
