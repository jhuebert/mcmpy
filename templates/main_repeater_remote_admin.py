# Repeater remote commands: send the admin password followed by a command
# (for example "change-me status") as an encrypted direct message.
import mcmpy as mesh
from mcmpy import battery

rpt = mesh.Repeater("repeater")
rpt.admin_password("change-me")


@rpt.on("message", kind="contact")
def direct_admin(msg):
    text = (msg.text or "").strip()
    if " " not in text:
        return
    password, command = text.split(None, 1)
    if not rpt.check_admin_password(password):
        return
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


mesh.run()
