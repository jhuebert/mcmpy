# mcmpy app: BLE Companion starter.
# Each app is a standalone package; setup(app) receives the app context.
def setup(app):
    app.Companion("companion1", ble=True)
