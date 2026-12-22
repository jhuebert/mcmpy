# Copy to /main.py. Flood adverts are sent automatically every 47 hours
# (zero-hop adverts are off by default). Default admin password is "password";
# change it.
import mcmpy as mesh

r = mesh.Repeater("repeater1")

mesh.run()
