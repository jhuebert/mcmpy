# Repeater starter template (kernel or connected image).
# Copy to /main.py with: tools/deploy.sh <board> --main templates/main_repeater.py
import mcmpy as mesh
from mcmpy import radio

radio.settings(freq_khz=869525, bw_hz=62500, sf=8, cr=5, tx_power=20)

rcfg = mesh.RepeaterConfig("repeater")
rpt = mesh.Repeater(rcfg)
if rcfg.is_empty():
    rpt.name("repeater")
    # rpt.private_key(bytes.fromhex("..."))  # omit to auto-generate + persist
    # rpt.set_position(45.5, -122.5)
    # rpt.add_region("#your-region")
    # rpt.add_channel("#test")


@mesh.every(seconds=300)
def advertise():
    rpt.send_advert()


if __name__ == "__main__":
    mesh.run()
