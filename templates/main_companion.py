# TCP/BLE companion starter template (ESP32 connected image).
# Copy to /main.py and set WIFI_SSID/WIFI_PASSWORD for your network.
import mcmpy as mesh
from mcmpy import net, radio

WIFI_SSID = ""
WIFI_PASSWORD = ""
COMPANION_PORT = 5000
BLE_ENABLED = False       # at most one BLE-enabled companion per device
COMPANION_ADMIN = False   # True enables the companion CLI extension

radio.settings(freq_khz=869525, bw_hz=62500, sf=8, cr=5, tx_power=20)

ccfg = mesh.CompanionConfig("companion")
comp = mesh.Companion(ccfg, port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
if ccfg.is_empty():
    comp.name("companion")
    # comp.private_key(bytes.fromhex("..."))  # omit to auto-generate + persist
    # comp.add_channel("#test")               # hashtag key derived from name
    # comp.add_channel("home", psk=bytes.fromhex("..."))  # private channel


@mesh.boot
async def network_up():
    if WIFI_SSID:
        await net.connect_wifi(WIFI_SSID, WIFI_PASSWORD, hostname="mcmpy-node")


@mesh.every(seconds=300)
def advertise():
    comp.send_advert()


if __name__ == "__main__":
    mesh.run()
