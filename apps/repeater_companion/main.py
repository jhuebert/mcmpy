# mcmpy app template: Repeater + Companion
# Copy this folder as a starting point for your own app, then edit
# app.json (id, name, version, description, features) and main.py.
# Zip the folder contents (app.json at the zip root) and upload the
# zip in manager mode, or package it with tools/package_app.py.
#
# Repeater + companion sharing one radio. Copy to /main.py.
import mcmpy as mesh

r = mesh.Repeater("repeater")

c1 = mesh.Companion("companion1", ble=True)
c2 = mesh.Companion("companion2")

mesh.run()
