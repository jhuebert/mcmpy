# mcmpy app template: BLE Companion
# Copy this folder as a starting point for your own app, then edit
# app.json (id, name, version, description, features) and main.py.
# Zip the folder contents (app.json at the zip root) and upload the
# zip in manager mode, or package it with tools/package_app.py.
#
import mcmpy as mesh

c = mesh.Companion("companion1", ble=True)

mesh.run()
