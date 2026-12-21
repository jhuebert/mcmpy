# Basic MeshCore BLE companion starter.
# Copy to /main.py. The BLE server starts automatically from Companion(...);
# no boot handler or manual server setup is needed.
#
# RadioConfig defaults (869.618 MHz, BW 62.5 kHz, SF 8, CR 5, 22 dBm,
# automatic preamble) are used until changed by a client or
# /config/radio/config.json.
# Advert type is Chat with no forwarding; companions never advertise
# automatically (clients can request an advert or app code can call
# comp.send_advert() explicitly when desired).
import mcmpy as mesh

comp = mesh.Companion("companion", ble=True)

mesh.run()
