# mcmpy user guide

This guide covers flashing a supported ESP32 board, using the built-in
manager, installing and enabling apps, configuring WiFi, backing up data, and
updating the device. No command line is needed for normal use after flashing.

## What is manager mode?

mcmpy firmware for ESP32 boards includes a built-in **manager** that runs when
no app is enabled or when recovery is needed. Manager mode owns files, apps,
shared WiFi and shared LoRa radio settings while it is running. Several
standalone apps can be enabled and run together on one device; the manager
never runs at the same time as enabled apps.

The manager has six sections in the left navigation:

- **Apps**: install app zips, enable or disable any number of apps, back up and
  restore apps, roll back to a previous version, or uninstall an app.
- **Files**: browse the device filesystem starting at `/`. Installed apps live
  under `/apps/<id>/`, app configs under `/config/apps/<id>/`, and shared
  device settings under `/config/`.
- **Device**: board, flash and RAM specs, software details, storage and heap
  usage, firmware OTA install and rollback, manager password and reboot.
- **WiFi**: shared WiFi mode, setup access point and home network settings.
- **LoRa**: shared radio tuning, TX power, preamble, TX duty cycle, CAD/LBT
  and RX power saving. Changes apply live to the radio hardware and to every
  node started by apps.
- **Power**: device-wide power saving for apps. See Power saving below.

<p align="center">
  <img src="images/manager/apps.png" alt="mcmpy manager Apps page with installed apps" width="760">
</p>

## Before you start

You need:

- A supported ESP32 board: XIAO S3 WIO or a Heltec V3/V4 family board.
- A USB cable that supports data.
- A phone, tablet or computer with a browser.
- Release files from the GitHub releases page: the firmware files for your
  board (USB `.bin` and OTA `.ota`) and the app zip bundles you want.

## Flash the firmware

Download the release image matching your board. Normal USB updates preserve
`/config` and installed apps. Use an erase when you want a factory reset, and
once when moving a device from an older single-slot layout to the OTA partition
table. Back up apps and configs first in that case, then flash with erase and
restore them after the new layout boots. Later USB and OTA updates preserve
LittleFS.

ESP32 boards flash over USB serial. The easiest path from a source checkout is
`tools/deploy.sh`, which finds a prebuilt image in `dist/` or builds one:

```bash
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
tools/deploy.sh heltec_v42 --port /dev/ttyUSB0
```

You can also use `esptool.py` with a downloaded release binary:

```bash
esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash 0x0 mcmpy-xiao_s3_wio.bin
```

Most ESP32-S3 boards use native USB-CDC on `/dev/ttyACM0`. Heltec V3 uses its
CP2102 bridge on `/dev/ttyUSB0`. XIAO ESP32-S3 images use the USB
Serial/JTAG console and reset automatically into download mode, so no BOOT
button press is required. If the board does not appear, hold BOOT while
plugging USB, flash it, then release BOOT.

To erase all data including apps and settings, add `--erase` to
`tools/deploy.sh` or run `esptool.py --chip esp32s3 --port PORT erase_flash`
before writing the image.

## Open the manager

Firmware starts a setup access point by default, and in STA-only mode it
returns whenever the home network is unavailable:

| Setting | Default |
|---|---|
| Setup AP name | `mcmpy-manager` |
| Setup AP passphrase | `mcmpy-setup` |
| Manager URL | `http://192.168.4.1/` |

Connect your phone or computer to `mcmpy-manager` using the default passphrase,
then open `http://192.168.4.1/` in a browser.

On first visit the manager asks you to create a shared web password. Use at
least 8 characters and keep it somewhere safe; the same manager-owned password
gates manager file and app operations and signs you in to every enabled web app
on the same host. You can change it later on the **Device** page. Changing the
password invalidates existing app sessions. The manager stores only a salted
SHA-256 hash; an older plaintext manager password is reset on update.

The manager works entirely offline. Its HTML, CSS and JavaScript are served
from the device firmware, not from the internet.

## Connect to your home WiFi

While connected to the setup AP, open **WiFi** in the left navigation.

<p align="center">
  <img src="images/manager/wifi.png" alt="mcmpy manager WiFi settings" width="760">
</p>

1. Under **WiFi mode**, choose **AP only**, **STA only (fallback AP)**, or
   **AP + STA**.
   - **AP only** runs just the setup access point and ignores saved home
     network settings.
   - **STA only (fallback AP)** joins the home network and keeps the setup
     access point available while the home network is disconnected. The setup
     access point turns off after joining and comes back automatically if the
     connection is lost.
   - **AP + STA** runs the setup access point and joins the home network at the
     same time.
2. Under **Setup access point**, set the AP name and passphrase. These are
   used for AP mode and STA-only fallback; use at least 8 characters for the
   passphrase.
3. Under **Home network (station)**, enter your network name and password. The
   network name is required in STA-only mode. You can leave the hostname as
   `mcmpy-manager` or choose your own.
4. Click **Save network settings**, then click **Reboot device now** when the
   reboot banner appears.

After reboot, the device applies the selected WiFi mode. Saved station and AP
credentials are retained when you switch modes, so changing modes does not
require re-entering them. Find the device IP address in your router's client
list or on the manager WiFi page. Open `http://<device-ip>/` from any device
on the same network. In STA-only mode, if the home network is unavailable
(including after moving the device to another location), the setup access
point comes back automatically at `http://192.168.4.1/`. Connect to it to set a
new home network; the device keeps retrying the saved network in the
background and turns the fallback AP off again after it joins.

## Configure LoRa radio settings

Open **LoRa** in the left navigation. All nodes share this device-global radio
configuration; apps do not expose separate radio editors.

<p align="center">
  <img src="images/manager/lora.png" alt="mcmpy manager LoRa settings" width="760">
</p>

- **Frequency (MHz)** and **Bandwidth (kHz)** set the shared LoRa channel;
  **SF** and **CR** set the modem parameters.
- **TX power** sets dBm (-9 to 22, capped by the board profile).
- **Preamble** uses `0` for automatic by SF (32 symbols for SF <= 8, 16 for
  SF > 8) or an explicit symbol count.
- **TX duty cycle** is the device-wide regional transmit budget (default 50%);
  lower it for limits such as EU 868 MHz.
- **CAD/LBT before TX** enables hardware channel activity detection for every
  node.
- **Interference threshold (dB)** sets the RSSI margin above the sampled noise
  floor used for interference detection (`0` disables it).
- **AGC reset interval (s)** sets the periodic SX1262 AGC reset interval (`0`
  disables it; the CLI rounds values down to a multiple of 4 seconds).
- **RX power saving** offers safe guarded presets: `off` (continuous RX),
  `conservative`, `balanced` and `max`. Their awake/asleep periods are derived
  from SF, bandwidth and the configured preamble, and the card shows the
  calculated timing as a hint. The guarded presets are designed to preserve
  preamble capture geometry; real-hardware and on-air validation remains
  empirical.

Click **Save LoRa settings**. Manager applies the settings to the SX1262
immediately; if hardware initialization or apply fails, the card shows a
warning and the saved config is used at the next boot. Repeater CLI and
companion radio commands update the same global configuration and affect every
node on the device.

## Power saving

The **Power** view has one device-wide **Enable power saving in apps** switch.
It is saved in `/config/power/config.json` and is off by default. Manager mode
itself never sleeps and keeps its WiFi up; the setting applies when apps run.

When power saving is on:

- The ESP32-S3 CPU is capped at 80 MHz while an app runs.
- WiFi comes up for 120 seconds after an app boot from the saved mode and
  credentials, and stays up while web pages, SSE streams or companion TCP
  sessions are active. After 120 seconds with no activity it stops.
- The device enters bounded light sleep once the radio is idle, waking on the
  SX1262 DIO1 interrupt or for scheduled work. A USB console host, an active
  BLE companion or WiFi activity holds sleep off.
- Network-required apps (Observer) cannot be enabled together with power
  saving. The Apps view marks them **Requires network** and the toggle is
  refused with the conflicting app named.
- RX power saving remains a separate setting in the LoRa view and is never
  changed by this switch.

To use an app web UI later while power saving is on, start a WiFi session from
an admin repeater or companion CLI:

```
set wifi.enabled on
```

WiFi stays up while the browser is active and stops again 120 seconds after
the last request or stream closes. `set wifi.enabled off` stops it immediately.
The same admin CLI can configure the network without WiFi:

```
set wifi.mode sta
set wifi.ssid FieldNet
set wifi.pwd field-secret
set wifi.hostname solar-repeater
set wifi.ap.ssid mcmpy-field
set wifi.ap.pwd field-ap-secret
```

`set wifi.mode` accepts `ap`, `sta` or `sta_ap`; password reads are masked
unless secret access is allowed. `get wifi.status` and `get wifi.ip` report
live state. Manager mode ignores power saving while it runs, so a remote
repeater can enter manager mode for firmware OTA with:

```
mcmpy manager boot
reboot
```

Manager comes up with the saved WiFi mode and stays reachable through the OTA
upload; rebooting back into the app resumes power saving with WiFi off.

## Install and enable apps

Open the **Apps** tab. From here you can install, enable, disable, back up, roll
back or uninstall apps.

1. Click **Install app** and choose an app zip from the release.
2. Review the app name, version and file count, then click **Install**.
3. Click **Enable** on every app you want to run, then click **Reboot device
   now** in the banner that appears. Enabling or disabling takes effect on the
   next boot.
4. The device boots all enabled apps together. To switch apps or manage files,
   use an app's **Return to manager** action if it has one. From the manager,
   click **Reboot into apps** on the Apps page or **Reboot device** on the
   Device page to boot back into enabled apps.

Apps are standalone packages: one app never depends on another, each has its
own config directory under `/config/apps/<id>/`, and each owns only the nodes
it creates. Shared hardware limits still apply, such as one repeater and one
BLE companion per device; an app that conflicts is skipped while others keep
running. A failed enabled app is also skipped and shown as faulted after
repeated failed starts; enable, reinstall or roll back it to clear the fault.
Manager mode starts only when no runnable app remains.

The Repeater, Companions, Bots, BBS, Observer and Stats apps include **Return
to manager** in their interface. If another app has no in-app manager action,
restart the board and hold the boot button during startup to select manager
mode, or run `mcmpy manager boot` from the admin repeater or companion CLI and
then reboot. Manager mode also takes over automatically when no enabled app can
start.

Each web app gets its own 100-port block:

| App | URL |
|---|---|
| Repeater | `http://<device-ip>:8000/` |
| Companions | `http://<device-ip>:8100/` |
| Bots | `http://<device-ip>:8200/` |
| BBS | `http://<device-ip>:8300/` |
| Observer | `http://<device-ip>:8400/` |
| Stats | `http://<device-ip>:8500/` |

Apps use the shared manager-owned password and single sign-on cookie. Sign in
once on the same hostname or IP and manager plus all enabled apps accept the
session; signing out clears the cookie for every app in that browser. With no
password set, apps open directly and mark open access. Sessions last 12 hours
of inactivity, slide on use and end when the password changes. Fresh state
starts with the single Repeater node in the Repeater app, an empty companion
list in the Companions app, and no BBS or Bot nodes beyond their own defaults.
Existing WebUI data under `/config/apps/webui/` is not migrated.

The Companions app manages multiple companions, messaging, BLE selection and
TCP endpoints in `8101-8199`. The Repeater app covers repeater identity,
forwarding, filters/policies and traffic diagnostics. Shared LoRa radio
settings are managed only in manager mode and apply to nodes from all apps.
The Bots app runs named local channel bots with ordered regex rules, reply substitutions, pacing
and a live activity feed. The BBS app answers MeshCore direct messages with
accounts, rooms, Mail, blocking and moderation commands, and provides an
operator web console on `:8300/` for accounts, rooms, public messages, policy,
sessions and activity. Mail contents stay hidden from the console. The
Observer app captures radio frames without relaying and publishes packets,
status and passively heard neighbours to up to six custom MQTT or WebSocket
brokers. Its UI configures brokers, identity, region and intervals. No
broker is enabled initially, and shared WiFi and LoRa settings remain managed
in manager mode.
The Stats app is a read-only diagnostics dashboard for board and firmware
details, heap, flash and filesystem usage, radio and WiFi state, aggregate
kernel resource usage and counters, observed device traffic and device errors.
It owns no node and has no reset actions; refresh reloads the page manually.
Repeater and Companions keep only the stats directly related to their own
operations, and manager mode remains the standalone place for device settings.
Focused starter example packages live under `examples/`.

## Manage apps and backups

Each app card offers actions for the selected app:

- **Enable / Disable**: add or remove this app from the set that starts on the
  next boot. Re-enabling a faulted app clears its failure state.
- **Details**: view app id, version, SDK API version, entry module, enabled
  state and fault information.
- **Backup**: download one zip containing the app files plus everything under
  `/config/apps/<id>/`. Backups include node keys, channel PSKs, admin
  password hashes and other credentials, so store them securely.
- **Rollback**: swap back to the previous installed version of the app. The
  current version becomes the rollback copy.
- **Uninstall**: remove the app from `/apps/<id>/`. You can choose whether to
  also delete `/config/apps/<id>/`.

**Restore backup** accepts an app backup zip or an app bundle zip. Restoring a
backup replaces both the installed app and its `/config/apps/<id>/` config
directory after a warning.

App updates are safe to install over an existing app: app configs are kept,
and the previous version stays available for rollback. Device-wide settings
such as WiFi and LoRa radio configuration are not part of app backups.

Enabled apps and their failure state live in `/config/manager/apps.json`.

## Use the Files tab

The **Files** tab opens at the device filesystem root `/`. Installed apps live
under `/apps`, and configs and shared settings live under `/config`.

<p align="center">
  <img src="images/manager/files.png" alt="mcmpy manager Files page at the device root showing apps and config folders" width="760">
</p>

You can:

- Open folders by clicking their names.
- Upload one or more files, or upload a whole folder.
- Create new files with **New file**, which creates the file and opens it in the
  editor, or create folders and extract uploaded zip archives.
- Rename items with the rename button beside the filename.
- Download individual files, bulk-download selected items as a zip, or extract
  an uploaded zip into the current folder.
- Edit text files in the built-in editor and save them directly to the device.
- Select multiple items to copy, move or delete in bulk.

Changing files under `/apps/<id>/` takes effect the next time that app starts.
Changing `/config/network/config.json` or `/config/radio/config.json` from the
editor is possible, but the **WiFi** and **LoRa** pages are safer for normal
changes.

## Update apps and firmware

### Update an app

Install a newer zip with the same app id from **Apps**. The manager shows a
warning that the installed version will be replaced while its configs are
kept. Activate the app if it is not active, then reboot. If the update causes a
problem, use **Rollback** to swap back to the previous version. Take a backup
before large updates when the app holds important data.

### Update manager and firmware over OTA

The manager UI and boot hook are part of the firmware. Boot the device into
manager mode, open **Device**, and find the **Firmware** card.

1. Download the `.ota` file matching your board from the release page.
2. In **Firmware**, click **Install firmware** and choose the `.ota` file.
3. Review the board, target version and image size, then confirm. Keep power
   connected during the upload.
4. Wait for the upload and SHA-256 verification to finish, then click
   **Reboot device now** in the banner. The device boots into the new firmware
   and confirms it during startup.
5. If the new firmware does not reach the boot hook, the ESP32 bootloader
   automatically returns to the previous slot on the next boot. If the update
   booted but you want to switch back, use **Roll back firmware** in
   **Firmware** and reboot. Apps and configs on LittleFS stay unchanged.

An update writes the inactive slot and overwrites the previous rollback copy,
so rollback returns to the firmware that was running before the update. USB
flashing of the `.bin` image still works as described in **Flash the firmware**
and preserves `/config`, your manager password, shared WiFi settings and
installed apps. Reload `http://<device-ip>/` after a firmware change to get
the new manager UI.

## Recovery and troubleshooting

**The device is not reachable on my home WiFi.**
In STA-only mode the setup AP returns automatically while the home network
is unreachable. Connect to the `mcmpy-manager` setup AP, open
`http://192.168.4.1/`, and check or re-enter the home WiFi settings on the
WiFi page. In AP + STA mode the setup AP stays available; in AP-only mode
select STA-only or AP + STA after connecting to the setup AP.

**My app will not start.**
Manager mode returns automatically after an app startup failure or repeated
failed boots. Use **Apps** to activate another app, roll back, or edit files
under `/apps/<id>/`.

**A firmware update did not boot.**
The ESP32 bootloader returns to the previous OTA slot if a newly installed
firmware fails before confirming startup. Check the **Firmware** card for the
last failed version and current slot. If the device is stuck, flash the USB
`.bin` image over serial as described in **Flash the firmware**; use erase
only if you also want to wipe `/config` and apps.

**I need to leave a working app without a manager button.**
Restart the board and hold the boot button during startup to enter manager
mode, or send `mcmpy manager boot` from the admin repeater or companion CLI and
then `reboot`. The recovery gesture window is short on some boards because
buttons share boot strapping pins. Booting into manager mode clears the boot
failure record.

**I forgot the manager password.**
There is no password reset in the manager UI. Reflash the firmware with flash
erasure (factory reset) and set a new password, which clears apps and configs
on the device. If you still need data from the device, back it up before
erasing.

**The device changed IP address.**
Check your router's client list, or connect to the setup AP when it is active
and open the WiFi page. Use the new `http://<device-ip>/` address for the
manager, `http://<device-ip>:8000/` for the Repeater app, `:8100/` for the
Companions app, `:8200/` for the Bots app, `:8300/` for the BBS app, `:8400/`
for the Observer app and `:8500/` for the Stats app. Sign in again because
cookies are scoped to the host.

## Security notes

- Change the default setup AP passphrase and set a manager password on every
  device you deploy.
- Change the default repeater admin password (`password`) in the Repeater app
  or through a MeshCore client.
- Change the default companion BLE pairing PIN (`123456`) if you use BLE
  companion access on a crowded device.
- App backups contain secrets. Treat backup zips like passwords.
- Manager mode, the shared web password and installed apps are owner-controlled
  code on your device.
  Firmware OTA uses the manager password for uploads and verifies the package
  board id, size and SHA-256, but packages are not cryptographically signed.
  Only install apps and firmware from sources you trust.

For technical details, app development, the SDK and building from source, see
the [README](../README.md), [docs/quickstart.md](quickstart.md) and
[docs/api.md](api.md).
