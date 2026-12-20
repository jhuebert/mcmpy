"""Core-scheduled heartbeat packet. Shows @mesh.every + config + CLI."""
import mcmpy as mesh

CONFIG = mesh.Config(
    "scheduler",
    heartbeat_seconds=mesh.Int(60, min=1, max=86400, help="seconds between heartbeats"),
    payload=mesh.Str("heartbeat", help="raw payload sent on each tick"),
)

_ticks = 0


@mesh.every(seconds=CONFIG.heartbeat_seconds.get())
def heartbeat():
    global _ticks
    _ticks += 1
    mesh.send(CONFIG.payload.get().encode(), payload_type=mesh.RAW_CUSTOM)


@mesh.command("heartbeat")
def heartbeat_status(args):
    return "ticks=%d every=%ds" % (_ticks, CONFIG.heartbeat_seconds.get())
