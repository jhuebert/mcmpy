# mcmpy app: Repeater + Companion sharing one radio.
# Each app is a standalone package; setup(app) receives the app context.
def setup(app):
    app.Repeater("repeater")
    app.Companion("companion1", ble=True)
    app.Companion("companion2")
