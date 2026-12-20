# Basic MeshCore repeater starter (matches upstream MeshCore firmware defaults).
# Copy to /main.py: tools/deploy.sh <board> --main templates/main_repeater.py
#
# Upstream MeshCore defaults mirrored here:
#   869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm (EU/default build)
#   preamble automatic by SF (32 symbols for SF<=8, 16 for SF>8)
#   advert type Repeater, admin password "password"
# The Repeater core owns periodic adverts automatically:
#   zero-hop/local every 120 s, flood every 47 hours, no advert on boot.
# Change frequency/region and the password for your deployment.
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

rcfg = mesh.RepeaterConfig("repeater")
rpt = mesh.Repeater(rcfg)
if rcfg.is_empty():
    rpt.name("repeater")
    rpt.admin_password("password")
    # rpt.private_key(bytes.fromhex("..."))  # omit to auto-generate + persist
    # rpt.set_position(45.5, -122.5)
    # rpt.add_region("#your-region")
    # rpt.add_channel("#test")
    # rpt.multi_acks(True)                    # send two ACKs for DMs (multipart + final)

# Core advert schedule defaults are 120 s (zero-hop) and 47 h (flood):
#   rpt.advert_interval(120)          # 0 disables zero-hop adverts
#   rpt.flood_advert_interval(47*3600)  # 0 disables flood adverts

if __name__ == "__main__":
    mesh.run()
