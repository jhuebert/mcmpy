# mcmpy user guide

This guide covers flashing a supported board, using the built-in manager,
installing and switching apps, configuring WiFi, backing up data, and updating
the device. No command line is needed for normal use after flashing.

## What is manager mode?

mcmpy firmware for WiFi and BLE boards includes a built-in **manager** that
runs when no app is active or when recovery is needed. Manager mode owns files,
apps and shared WiFi settings while it is running. Only one app runs at a
time, and the manager never runs at the same time as an installed app.

The manager has three sections:

- **Apps**: install app zips, activate one app, back up and restore apps, roll
  back to a previous version, or uninstall an app.
- **Files**: browse the device filesystem starting at `/`. Installed apps live
  under `/apps/<id>/`, app configs under `/config/apps/<id>/`, and shared
  device settings under `/config/`.
- **Device**: board, flash and RAM specs, software details, storage and heap
  usage, manager password, shared WiFi settings and reboot.

<p align="center">
  <img src="images/manager/apps.png" alt="mcmpy manager Apps page with installed apps" width="760">
</p>

## Before you start

You need:

- A supported board with a `connected` image: XIAO S3 WIO, Heltec V3/V4 family
  or T1000-E. The Waveshare RP2040 LoRa image is a kernel development image
  without manager mode.
- A USB cable that supports data.
- A phone, tablet or computer with Chrome, Edge, Safari or Firefox for WiFi
  boards. BLE-only boards need Chrome or Edge on desktop or Android, or Bluefy
  on iOS.
- Release files from the GitHub releases page: the firmware image for your
  board and the app zip bundles you want.

## Flash the firmware

Download the release image matching your board. Normal updates preserve
`/config` and installed apps. Use an erase only when you want a factory reset.

### ESP32 boards

ESP32 boards flash over USB serial. The easiest path from a source checkout is
`tools/deploy.sh`, which finds a prebuilt image in `dist/` or builds one:

```bash
tools/deploy.sh xiao_s3_wio --port /dev/ttyACM0
tools/deploy.sh heltec_v42 --port /dev/ttyUSB0
```

You can also use `esptool.py` with a downloaded release binary:

```bash
esptool.py --chip esp32s3 --port /dev/ttyACM0 write_flash 0x0 mcmpy-xiao_s3_wio-connected.bin
```

Most ESP32-S3 boards use native USB-CDC on `/dev/ttyACM0`. Heltec V3 uses its
CP2102 bridge on `/dev/ttyUSB0`. XIAO ESP32-S3 images use the USB
Serial/JTAG console and reset automatically into download mode, so no BOOT
button press is required. If the board does not appear, hold BOOT while
plugging USB, flash it, then release BOOT.

To erase all data including apps and settings, add `--erase` to
`tools/deploy.sh` or run `esptool.py --chip esp32s3 --port PORT erase_flash`
before writing the image.

### T1000-E

The T1000-E uses its UF2 bootloader and a drive labelled `T1000-E`. Enter the
bootloader, then copy the release `.uf2` file to the drive, or run:

```bash
tools/deploy.sh t1000e
```

The UF2 layout preserves the factory SoftDevice and bootloader. If the
SoftDevice region was erased, restore S140 7.3.0 before flashing the app.

## Open the manager

### WiFi boards

WiFi boards start a setup access point by default, and in STA-only mode it
returns whenever the home network is unavailable:

| Setting | Default |
|---|---|
| Setup AP name | `mcmpy-manager` |
| Setup AP passphrase | `mcmpy-setup` |
| Manager URL | `http://192.168.4.1/` |

Connect your phone or computer to `mcmpy-manager` using the default passphrase,
then open `http://192.168.4.1/` in a browser.

On first visit the manager asks you to create a password. Use at least 8
characters and keep it somewhere safe; the same password gates every file and
app operation. You can change it later on the **Device** page.

The manager works entirely offline. Its HTML, CSS and JavaScript are served
from the device firmware, not from the internet.

### BLE-only boards

BLE-only boards such as the T1000-E cannot serve an HTML page to a browser.
Download the local single-file manager page from the release
(`mcmpy-manager.html`, also built by `tools/build_app_bundles.py`) and open it
in Chrome or Edge on desktop or Android:

1. Click **Connect via Bluetooth**.
2. Choose the `mcmpy-manager` device.
3. If pairing asks for a PIN, enter `123456`. The default is stored in
   `/config/manager/config.json`.
4. Enter the manager password you created. On a fresh device, create one first.

No internet connection is needed once the local HTML file is on your device.
iOS Safari does not support Web Bluetooth; use Bluefy or a desktop/Android
browser for BLE-only boards.

## Connect to your home WiFi

While connected to the setup AP, open the **Device** tab and scroll to
**WiFi**.

<p align="center">
  <img src="images/manager/device-wifi.png" alt="mcmpy manager Device page WiFi settings" width="760">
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
list or on the manager Device page. Open `http://<device-ip>/` from any device
on the same network. In STA-only mode, if the home network is unavailable
(including after moving the device to another location), the setup access
point comes back automatically at `http://192.168.4.1/`. Connect to it to set a
new home network; the device keeps retrying the saved network in the
background and turns the fallback AP off again after it joins.

## Install and switch apps

Open the **Apps** tab. From here you can install, activate, back up, roll back
or uninstall apps.

1. Click **Install app** and choose an app zip from the release.
2. Review the app name, version, file count and required features, then click
   **Install**.
3. Click **Activate** on the app you want to run, then click **Reboot device
   now** in the banner that appears.
4. The device boots into the active app. To switch apps or manage files, use
   the app's **Return to manager** action if it has one. From the manager,
   click **Reboot into app** on the Apps page or **Reboot device** on the
   Device page to boot back into the active app.

The WebUI app includes **Return to manager** in its sidebar, account menu and
Configure -> Power and manager section. If an app has no in-app manager
action, restart the board and hold the boot button during startup to select
manager mode, or run `mcmpy manager boot` from the companion or repeater CLI
with admin access and then reboot. Manager mode also takes over automatically
when an app fails to start or hits repeated failed boots.

The WebUI app serves on port `8080`: open `http://<device-ip>:8080/` after
activating it. When a WebUI password is configured, sign in on the formatted
sign-in screen; the session lasts 12 hours of inactivity and ends on sign-out
or restart. With no password set, the console opens directly and marks open
access on Home and in Configure -> Security. Fresh WebUI state starts with the
repeater disabled and no companions. First-run setup offers enabling the
repeater (restart, then set its identity) or adding a companion. Other apps
have their own interfaces or run headless, such as the room server, DM BBS and
companion starters.

## Manage apps and backups

Each app card offers actions for the selected app:

- **Activate**: make this the app that runs on the next boot.
- **Details**: view app id, version, SDK API version, entry module, features
  and size.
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
such as WiFi and radio configuration are not part of app backups.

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
editor is possible, but the **Device** page and app UIs are safer for normal
changes.

## Update apps and firmware

### Update an app

Install a newer zip with the same app id from **Apps**. The manager shows a
warning that the installed version will be replaced while its configs are
kept. Activate the app if it is not active, then reboot. If the update causes a
problem, use **Rollback** to swap back to the previous version. Take a backup
before large updates when the app holds important data.

### Update manager and firmware

The manager UI and boot hook are part of the firmware. To update them, flash a
newer firmware image over USB as described in **Flash the firmware**. A normal
flash without erasing preserves `/config`, your manager password, shared WiFi
settings and installed apps.

- On WiFi boards, reload `http://<device-ip>/` after flashing to get the new
  manager UI.
- On BLE-only boards, download and replace `mcmpy-manager.html` with the new
  release version.
- Firmware updates currently require USB; there is no browser-based OTA
  update in this release.

## Recovery and troubleshooting

**The device is not reachable on my home WiFi.**
In STA-only mode the setup AP returns automatically while the home network
is unreachable. Connect to the `mcmpy-manager` setup AP, open
`http://192.168.4.1/`, and check or re-enter the home WiFi settings on the
Device page. In AP + STA mode the setup AP stays available; in AP-only mode
select STA-only or AP + STA after connecting to the setup AP.

**My app will not start.**
Manager mode returns automatically after an app startup failure or repeated
failed boots. Use **Apps** to activate another app, roll back, or edit files
under `/apps/<id>/`.

**I need to leave a working app without a manager button.**
Restart the board and hold the boot button during startup to enter manager
mode. The recovery gesture window is short on some boards because buttons
share boot strapping pins. Booting into manager mode clears the boot failure
record.

**I forgot the manager password.**
There is no password reset in the manager UI. Reflash the firmware with flash
erasure (factory reset) and set a new password, which clears apps and configs
on the device. If you still need data from the device, back it up before
erasing.

**The local BLE page does not find Bluetooth.**
Use Chrome or Edge on desktop or Android. iOS Safari does not implement Web
Bluetooth; Bluefy is an alternative. Make sure the board is in manager mode
and advertising as `mcmpy-manager`.

**The device changed IP address.**
Check your router's client list, or connect to the setup AP when it is active
and open the Device page. Use the new `http://<device-ip>/` address for the
manager and `http://<device-ip>:8080/` for the WebUI app.

## Security notes

- Change the default setup AP passphrase and set a manager password on every
  device you deploy.
- Change the default repeater admin password (`password`) in the repeater app
  or through a MeshCore client.
- Change the default BLE pairing PIN (`123456`) if you use BLE companion or
  manager access on a crowded device.
- App backups contain secrets. Treat backup zips like passwords.
- Manager mode and installed apps are owner-controlled code on your device.
  Only install apps and firmware you trust.

For technical details, app development, the SDK and building from source, see
the [README](../README.md), [docs/quickstart.md](quickstart.md) and
[docs/api.md](api.md).
