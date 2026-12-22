# mcmpy app template: TCP Companion
# Copy this folder as a starting point for your own app, then edit
# app.json (id, name, version, description, features) and main.py.
# Zip the folder contents (app.json at the zip root) and upload the
# zip in manager mode, or package it with tools/package_app.py.
#
import mcmpy as mesh
from mcmpy import net

COMPANION_PORT = 5000     # None disables TCP

# Shared device network settings (set in manager mode -> Device -> WiFi).
net.configure(**net.saved_config())

c = mesh.Companion("companion1", port=COMPANION_PORT)

mesh.run()
