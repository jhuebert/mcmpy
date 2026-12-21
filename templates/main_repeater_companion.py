# Repeater + companion sharing one radio. Copy to /main.py.
import mcmpy as mesh

rpt = mesh.Repeater("repeater")

comp = mesh.Companion("companion", ble=True)

mesh.run()
