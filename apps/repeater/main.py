# mcmpy app template: Repeater
# Copy this folder as a starting point for your own app, then edit
# app.json (id, name, version, description, features) and main.py.
# Zip the folder contents (app.json at the zip root) and upload the
# zip in manager mode, or package it with tools/package_app.py.
#
# (zero-hop adverts are off by default). Default admin password is "password";
# change it.
import mcmpy as mesh

r = mesh.Repeater("repeater1")

mesh.run()
