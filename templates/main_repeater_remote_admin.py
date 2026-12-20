# Repeater with simple remote commands over RF direct messages.
# A MeshCore client connected to a (different) companion adds this repeater as
# a contact, then sends encrypted direct text: "<password> status", etc.
import mcmpy as mesh
from mcmpy import battery, radio

radio.settings(freq_khz=869618, bw_hz=62500, sf=8, cr=5, tx_power=22)

rcfg = mesh.RepeaterConfig("repeater")
rpt = mesh.Repeater(rcfg)
if rcfg.is_empty():
    rpt.name("repeater")
    rpt.admin_password("change-me")
    # rpt.add_region("#your-region")


@rpt.on("message", kind="contact")
def direct_admin(msg):
    text = (msg.text or "").strip()
    if " " not in text:
        return
    password, command = text.split(None, 1)
    if not rpt.check_admin_password(password):
        return  # ignore unauthorized direct messages
    command = command.strip().lower()
    if command == "ping":
        msg.reply("pong")
    elif command == "status" or command == "stats":
        st = rpt.stats()
        msg.reply(
            "name=%s bat=%s mV rx=%d tx=%d fwd=%d"
            % (
                rpt.name(),
                battery.voltage_mv(),
                st["rx_total"],
                st["tx_total"],
                st["rx_forwarded"],
            )
        )
    elif command == "advert":
        rpt.send_advert()
        msg.reply("advert sent")
    else:
        msg.reply("unknown command")


# The Repeater core runs periodic adverts automatically; the "advert" command
# above sends one explicitly when an operator requests it.

if __name__ == "__main__":
    mesh.run()
