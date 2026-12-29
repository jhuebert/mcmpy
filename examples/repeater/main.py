# mcmpy app: Repeater starter.
# Each app is a standalone package; setup(app) receives the app context and
# registers only its own nodes, timers, listeners and config.
# (zero-hop adverts are off by default). Default admin password is "password";
# change it.
def setup(app):
    app.Repeater("repeater1")
