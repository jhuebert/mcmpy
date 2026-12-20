# Repeater + companion sharing one radio (ESP32 connected image).
# The repeater relays MeshCore traffic; the companion exposes TCP (and
# optionally BLE) for a client app while sharing the same SX1262 radio.
import mcmpy as mesh
from mcmpy import net, radio

WIFI_SSID = ""
WIFI_PASSWORD = ""
COMPANION_PORT = 5000
BLE_ENABLED = False
COMPANION_ADMIN = False

radio.settings(freq_khz=869525, bw_hz=62500, sf=8, cr=5, tx_power=20)

rcfg = mesh.RepeaterConfig("repeater")
rpt = mesh.Repeater(rcfg)
if rcfg.is_empty():
    rpt.name("repeater")
    # rpt.set_position(45.5, -122.5)
    # rpt.add_region("#your-region")

ccfg = mesh.CompanionConfig("companion")
comp = mesh.Companion(ccfg, port=COMPANION_PORT, ble=BLE_ENABLED, admin=COMPANION_ADMIN)
if ccfg.is_empty():
    comp.name("companion")
    # comp.add_channel("#test")

# Optional forwarding policy: drop weak packets, relay everything else.
# @rpt.gate("forward")
# def weak_filter(pkt):
#     return mesh.DROP if pkt.snr < -15.0 else mesh.PASS


@mesh.boot
async def network_up():
    if WIFI_SSID:
        await net.connect_wifi(WIFI_SSID, WIFI_PASSWORD, hostname="mcmpy-node")


@mesh.every(seconds=300)
def advertise():
    rpt.send_advert()
    comp.send_advert()


if __name__ == "__main__":
    mesh.run()
