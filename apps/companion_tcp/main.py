# mcmpy app: TCP Companion starter using the shared device WiFi settings.
# Each app is a standalone package; setup(app) receives the app context.
from mcmpy import net

COMPANION_PORT = 5000  # None disables TCP


def setup(app):
    app.Companion("companion1", port=COMPANION_PORT)

    @app.boot
    async def start_network():
        try:
            await net.ensure_started(hostname="mcmpy-node", timeout_ms=20000)
        except Exception as exc:
            print("mcmpy TCP companion: WiFi start failed (%s)" % (exc,))
