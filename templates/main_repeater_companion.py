# Repeater + companion sharing one radio. Copy to /main.py.
import mcmpy as mesh

r = mesh.Repeater("repeater")

c1 = mesh.Companion("companion1", ble=True)
c2 = mesh.Companion("companion2")

mesh.run()
