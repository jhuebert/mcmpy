# Basic MeshCore repeater starter (matches upstream MeshCore firmware defaults).
# Copy to /main.py: tools/deploy.sh <board> --main templates/main_repeater.py
#
# RadioConfig defaults match upstream MeshCore defaults:
#   869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm (EU/default build)
#   preamble automatic by SF (32 symbols for SF<=8, 16 for SF>8)
#   advert type Repeater, admin password "password"
# The Repeater core owns periodic adverts automatically:
#   zero-hop/local every 120 s, flood every 47 hours, no advert on boot.
# Change region, radio tuning (client/CLI/config) and password for deployment.
import mcmpy as mesh

rpt = mesh.Repeater("repeater")

mesh.run()
