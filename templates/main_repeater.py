# Basic MeshCore repeater starter (matches upstream MeshCore firmware defaults).
# Copy to /main.py: tools/deploy.sh <board> --main templates/main_repeater.py
#
# Upstream MeshCore defaults mirrored here:
#   869.618 MHz, BW 62.5 kHz, SF 8, CR 5, TX power 22 dBm (EU/default build)
#   preamble automatic by SF (32 symbols for SF<=8, 16 for SF>8)
#   advert type Repeater, zero-hop advert on boot + every 2 minutes,
#   flood advert every 47 hours, admin password "password"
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


@mesh.boot
def boot_advert():
    # Upstream sends the initial advert zero-hop after ~16 s.
    rpt.send_advert(flood=False, delay_ms=16000)


@mesh.every(seconds=120)
def local_advert():
    rpt.send_advert(flood=False)


@mesh.every(seconds=47 * 60 * 60)
def flood_advert():
    rpt.send_advert(flood=True)


if __name__ == "__main__":
    mesh.run()
