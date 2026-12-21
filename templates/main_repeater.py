# Copy to /main.py. Adverts are sent automatically (zero-hop every 120 s,
# flood every 47 hours). Default admin password is "password"; change it.
import mcmpy as mesh

rpt = mesh.Repeater("repeater")

mesh.run()
