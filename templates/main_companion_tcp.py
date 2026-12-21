# Basic MeshCore TCP companion starter.
# Copy to /main.py. The TCP server starts automatically from Companion(...);
# no boot handler or manual server setup is needed.
#
# RadioConfig defaults (869.618 MHz, BW 62.5 kHz, SF 8, CR 5, 22 dBm,
# automatic preamble) are used until changed by a client or
# /config/radio/config.json.
# Advert type is Chat with no forwarding; companions never advertise
# automatically (clients can request an advert or app code can call
# comp.send_advert() explicitly when desired).
import mcmpy as mesh
from mcmpy import net

WIFI_SSID = ""
WIFI_PASSWORD = ""
AP_SSID = ""              # e.g. "mcmpy-node" to enable SoftAP
AP_PASSWORD = ""          # empty = open AP; WPA needs >= 8 characters

COMPANION_PORT = 5000     # None disables TCP
COMPANION_ADMIN = False   # True enables the companion CLI extension

# WiFi STA, AP, or both at once (ESP32 supports AP+STA coexistence); starts
# automatically with mesh.run(). Empty SSIDs leave that mode disabled.
net.configure(
    sta_ssid=WIFI_SSID,
    sta_password=WIFI_PASSWORD,
    sta_hostname="mcmpy-node",
    ap_ssid=AP_SSID,
    ap_password=AP_PASSWORD,
)

comp = mesh.Companion("companion", port=COMPANION_PORT)

mesh.run()
