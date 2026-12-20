"""Tiny MeshCore bot app: answers !ping and optionally echoes raw payloads.

Real group-text decryption will arrive with the protocol crypto layer; this
example works with raw-custom payloads and the virtual mesh today.
"""
import mcmpy as mesh

CONFIG = mesh.Config(
    "bot",
    trigger=mesh.Str("!ping", help="payload that gets a pong"),
    echo=mesh.Bool(False, help="echo other raw payloads with prefix"),
    prefix=mesh.Str("echo: ", help="prefix for echoed payloads"),
)


@mesh.on("rx", types=mesh.RAW_CUSTOM)
def on_raw(pkt):
    if pkt.payload == CONFIG.trigger.get().encode():
        mesh.reply(pkt, b"pong")
    elif CONFIG.echo.get():
        mesh.reply(pkt, CONFIG.prefix.get().encode() + pkt.payload)
