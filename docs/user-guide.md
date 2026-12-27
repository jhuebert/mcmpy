# mcmpy user guide

This guide covers flashing a supported ESP32 board, using the built-in
manager, installing and switching apps, configuring WiFi, backing up data, and
updating the device. No command line is needed for normal use after flashing.

## What is manager mode?

mcmpy firmware for ESP32 boards includes a built-in **manager** that runs when
no app is active or when recovery is needed. Manager mode owns files, apps and
shared WiFi settings while it is running. Only one app runs at a time, and the
manager never runs at the same time as an installed app.

The manager has four sections:

- **Apps**: install app zips, activate one app, back up and restore apps, roll
  back to a previous version, or uninstall an app.
- **Files**: browse the device filesystem starting at `/`. Installed apps live
  under `/apps/<id>/`, app configs under `/config/apps/<id>/`, shared device
  settings under `/config/`, and app logs under `/logs/<id>/`.
- **Developer**: create an app from a manifest form with a generated starter
  entry file, and configure app logging.
- **Device**: board, flash and RAM specs, software details, storage and heap
  usage, firmware OTA install and rollback, manager password, shared WiFi
  settings and reboot.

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

On first visit the manager asks you to create a password. Use at least 8
characters and keep it somewhere safe; the same password gates every file and
app operation. You can change it later on the **Device** page.

The manager works entirely offline. Its HTML, CSS and JavaScript are served
from the device firmware, not from the internet.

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
2. Review the app name, version and file count, then click **Install**.
3. Click **Activate** on the app you want to run, then click **Reboot device
   now** in the banner that appears.
4. The device boots into the active app. To switch apps or manage files, use
   the app's **Return to manager** action if it has one. From the manager,
   click **Reboot into app** on the Apps page or **Reboot device** on the
   Device page to boot back into the active app.

The WebUI app includes **Return to manager** in its sidebar, account menu and
Configure -> Power and manager section. If an app has no in-app manager
action, restart the board and hold the boot button during startup to select
manager mode. Manager mode also takes over automatically when an app fails to
start or hits repeated failed boots.

The WebUI app serves on port `8080`: open `http://<device-ip>:8080/` after
activating it. When a WebUI password is configured, sign in on the formatted
sign-in screen; the session lasts 12 hours of inactivity and ends on sign-out
or restart. With no password set, the console opens directly and marks open
access on Home and in Configure -> Security. Fresh WebUI state starts with the
repeater disabled and no companions. First-run setup offers enabling the
repeater (restart, then set its identity) or adding a companion. Other apps
have their own interfaces or run headless, such as the room server, DM BBS and
companion starters.

## Create and debug an app

Open the **Developer** tab to create a starter app without preparing a zip on
a computer.

1. Fill in **App id**, **Name**, **Version**, **Description** and **Entry**.
   The entry is extensionless; `main` creates `main.py`. The manifest API
   version and file list are filled in automatically.
2. Click **Create app**. The manager validates and installs
   `/apps/<id>/app.json` and the starter entry file.
3. Use **Edit manifest** or **Edit entry file** to open them in the Files
   editor, or **View logs** to open `/logs/<id>/` in Files.
4. Click **Run app** to activate the new app, then click **Reboot device now**
   in the banner. Running does not reboot by itself.

The generated starter prints a start message, logs it when app logging is
enabled, and returns to manager after 30 seconds so you can inspect logs
without holding the boot button. Remove the `@mesh.after(30)` timer once the
app is ready to stay running.

App logging is off by default. Under **App logging** in Developer, enable it
and choose the minimum level (`debug`, `info`, `warn` or `error`). The setting
applies the next time an app starts. While an app runs, calls to `mcmpy.log`
write to `/logs/<id>/current.log`; the older segment is kept in
`previous.log`, with two rotating 16 KB files per app (32 KB total). Uncaught
boot exceptions and runtime handler errors are recorded automatically. Log
writes never raise into app code; a write failure disables logging for that
run. Inspect logs in Files, clear them by deleting the files, or uninstall the
app to remove its logs.

## Manage apps and backups

Each app card offers actions for the selected app:

- **Activate**: make this the app that runs on the next boot.
- **Details**: view app id, version, SDK API version, entry module and size.
- **Backup**: download one zip containing the app files plus everything under
  `/config/apps/<id>/`. Backups include node keys, channel PSKs, admin
  password hashes and other credentials, so store them securely. App logs
  under `/logs/<id>/` are not included.
- **Rollback**: swap back to the previous installed version of the app. The
  current version becomes the rollback copy.
- **Uninstall**: remove the app from `/apps/<id>/` and its logs from
  `/logs/<id>/`. You can choose whether to also delete `/config/apps/<id>/`.

**Restore backup** accepts an app backup zip or an app bundle zip. Restoring a
backup replaces both the installed app and its `/config/apps/<id>/` config
directory after a warning.

App updates are safe to install over an existing app: app configs are kept,
and the previous version stays available for rollback. Device-wide settings
such as WiFi and radio configuration are not part of app backups.

## Use the Files tab

The **Files** tab opens at the device filesystem root `/`. Installed apps live
under `/apps`, configs and shared settings live under `/config`, and app logs
live under `/logs`.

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
Device page. In AP + STA mode the setup AP stays available; in AP-only mode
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
mode. The recovery gesture window is short on some boards because buttons
share boot strapping pins. Booting into manager mode clears the boot failure
record.

**I forgot the manager password.**
There is no password reset in the manager UI. Reflash the firmware with flash
erasure (factory reset) and set a new password, which clears apps and configs
on the device. If you still need data from the device, back it up before
erasing.

**The device changed IP address.**
Check your router's client list, or connect to the setup AP when it is active
and open the Device page. Use the new `http://<device-ip>/` address for the
manager and `http://<device-ip>:8080/` for the WebUI app.

## Security notes

- Change the default setup AP passphrase and set a manager password on every
  device you deploy.
- Change the default repeater admin password (`password`) in the repeater app
  or through a MeshCore client.
- Change the default companion BLE pairing PIN (`123456`) if you use BLE
  companion access on a crowded device.
- App backups contain secrets. Treat backup zips like passwords.
- Manager mode and installed apps are owner-controlled code on your device.
  Firmware OTA uses the manager password for uploads and verifies the package
  board id, size and SHA-256, but packages are not cryptographically signed.
  Only install apps and firmware from sources you trust.

For technical details, app development, the SDK and building from source, see
the [README](../README.md), [docs/quickstart.md](quickstart.md) and
[docs/api.md](api.md).
