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

Firmware also includes a built-in **launcher** that runs with enabled apps on
the same port as manager (`80`). It is the station home page: its
**Applications** view lists the running applications and links to the ones
with a web UI, and its **Station** view shows a read-only board, firmware,
uptime and network summary. The launcher offers the shared profile menu for
**Restart station**, **Return to manager** and **Sign out**.
When manager reboots into enabled apps, the browser opens the launcher at
`http://<device-ip>/`. Manager mode remains the fallback when no runnable app
remains.

The manager has six sections in the left navigation:

- **Apps**: install app zips, enable or disable any number of apps, back up and
  restore apps, or uninstall an app. An app manifest can declare its optional
  web UI `port`; the launcher uses it to link to the running app. Apps without
  a port are headless and appear without an Open link.
- **Files**: browse the device filesystem starting at `/`. Installed apps live
  under `/apps/<id>/`, app configs under `/config/apps/<id>/`, and shared
  device settings under `/config/`.
- **Device**: board, flash and RAM specs, software details, storage and heap
  usage, firmware OTA install and rollback, manager password and reboot.
- **WiFi**: shared WiFi mode, setup access point, home network settings, STA
  modem sleep and WiFi TX power.
- **LoRa**: shared radio tuning, TX power, preamble, TX duty cycle, CAD/LBT,
  RX power saving and RX boosted gain. Changes apply live to the radio
  hardware and to every node started by apps.
- **Power**: device-wide CPU, light sleep, idle tick, BLE timing and WiFi-stop
  settings. See Power tuning and saving below.

<p align="center">
  <img src="images/manager/apps.png" alt="mcmpy manager Apps page with installed apps" width="760">
</p>

<p align="center">
  <img src="images/launcher/home.png" alt="mcmpy launcher showing running applications" width="760">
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
4. **STA modem sleep** selects the WiFi station modem-sleep mode; the default
   is **Min modem sleep** for a good power and latency balance, with `None`
   (full power), `Max modem sleep` and `Board default` also available. **WiFi
   TX power (dBm)** sets 0 for the board default or 0..20 dBm. Both apply live
   when saved.
5. Click **Save network settings**, then click **Reboot device now** when the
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
- **RX power saving** offers safe guarded presets: `off` (continuous RX),
  `conservative`, `balanced` and `max`. Their awake/asleep periods are derived
  from SF, bandwidth and the configured preamble, and the card shows the
  calculated timing as a hint. The guarded presets are designed to preserve
  preamble capture geometry; real-hardware and on-air validation remains
  empirical.
- **Boosted RX gain** is on by default. Turning it off saves roughly 0.5 mA
  with 1 to 2 dB less RX sensitivity; keep it on for repeaters where range is
  more important than idle current.

Click **Save LoRa settings**. Manager applies the settings to the SX1262
immediately; if hardware initialization or apply fails, the card shows a
warning and the saved config is used at the next boot. Repeater CLI and
companion radio commands update the same global configuration and affect every
node on the device.

## Power tuning and saving

The **Power** view holds device-wide settings saved in
`/config/power/config.json`. The **Allow WiFi to stop after the idle session
window** switch (`wifi_auto_stop`) only controls that WiFi behavior; CPU, light
sleep and BLE settings apply regardless. Manager mode
keeps its WiFi up, applies the CPU and BLE tuning live, and uses a 200 ms idle
loop that switches to 10 ms for two seconds after manager requests so UI and
OTA uploads stay responsive.

The **Preset** dropdown offers recommended profiles covering every field on
the Power screen:

| Preset | WiFi-stop switch | CPU | Idle tick | BLE |
|---|---|---|---|---|
| **Plugged in** | off (WiFi stays up) | 80/80 MHz, light sleep on | 100 ms | adv 1000, TX 3 dBm, conn 60, lat 1, sync 15, quiet 2, modem sleep on |
| **Battery** | on | 80/80 MHz, light sleep on | 500 ms | adv 1000, conn 60, lat 1, sync 15, quiet 2, TX 3 dBm, modem sleep on |
| **Minimum power** | on | 80/80 MHz, light sleep on | 1000 ms | adv 2000, conn 60, lat 3, sync 15, quiet 2, TX 3 dBm, modem sleep on |
| **Fast response** | off | 160/80 MHz, light sleep on | 20 ms | adv 200, conn 30, lat 0, sync 15, quiet 2, TX 3 dBm, modem sleep on |
| **Max performance** | off | 240/240 MHz, light sleep on | 10 ms | adv 200, conn 30, lat 0, sync 15, quiet 2, TX 3 dBm, modem sleep on |

**Plugged in** keeps WiFi up and uses short idle ticks for snappy local UI and
OTA work with low heat. **Battery** stops WiFi after the 120 second idle
session and sleeps at 500 ms; the first request can wait up to about half a
second, then the loop boosts to 10 ms for two seconds after HTTP, companion or
BLE activity and returns to the slow tick when quiet. **Minimum power** uses a
1 second idle tick and slower BLE advertising for the lowest idle drain.
**Fast response** uses a higher CPU ceiling and fast BLE timing for maximum
responsiveness and higher active power. **Max performance** locks the CPU at
240 MHz with a 10 ms tick and fast BLE timing for heavy multi-app load, while
keeping tickless CPU light sleep and Bluetooth modem sleep enabled. Selecting
any preset fills the fields; changing a field so the values no longer match a
preset switches the dropdown to **Custom**. Presets cover only the Power screen
fields: WiFi modem sleep/TX power stay in the WiFi view and RX power saving/RX
gain stay in the LoRa view.

Bench idle draw on XIAO S3 WIO with a jittery meter, in STA mode with
`wifi_pm=max_modem`, RX power saving set to `max`, RX boosted gain off, TX
power 22 dBm, MQTT brokers disabled and no HTTP traffic during the reading.
These values were recorded without an active BLE client, before the adaptive
connected timing update; connected-link draw depends on the phone's negotiated
interval. Values are average mA with observed min-max in parentheses:

| Preset | Observer (WiFi held up + radio RX) | Companions (BLE + radio) | Repeater (radio) |
|---|---|---|---|
| **Plugged in** | 18 (4-57) | 29 (14-69) | 14 (4-46) (WiFi up) |
| **Battery** | 8 (1-51) | 8 (4-16) (WiFi stopped) | 4 (1-11) (WiFi stopped) |
| **Minimum power** | 8 (1-51) | 6 (4-21) (WiFi stopped) | 4 (1-11) (WiFi stopped) |
| **Fast response** | 33 (26-62) | 36 (29-64) | 33 (28-51) (WiFi up) |
| **Max performance** | 39 (36-62) | 48 (39-74) | 44 (38-61) (WiFi up) |

Observer and AI Chat declare `network: "required"`, so they hold WiFi up for
every preset.
Companions and Repeater have optional network: Plugged in, Fast response and
Max performance keep WiFi up because `wifi_auto_stop` is off, while Battery and
Minimum power stop WiFi after the 120 second idle window. Each reading was
taken after 20 seconds of settle for WiFi-up cases or 130 seconds after app
boot when WiFi was expected to stop. The meter is jittery: spikes from radio,
WiFi beacon timing and meter sampling are included in the min-max range, so
treat the averages as approximate. Battery and Minimum power are similar for
radio-only and WiFi-held workloads; Minimum power mainly helps BLE companion
idle, where slower advertising dropped the average from about 8 mA to 6 mA.
Plugged in keeps its 100 ms tick and WiFi up for responsive local use; Fast
response adds CPU speed and fast BLE timing for about 33-36 mA; Max
performance adds the 240 MHz ceiling and 10 ms tick for about 39-48 mA.

On Repeater + Max performance, disabling WiFi modem sleep (`none`) raised
idle draw from about 44 mA to about 95-96 mA; `min_modem` and `max_modem` both
averaged about 44 mA. Explicit 20 dBm WiFi TX power made no measurable idle
difference in STA mode, and median authenticated API latency stayed around
120-133 ms across sleep modes. The NetworkConfig defaults are now
`wifi_pm=min_modem` and board-default TX power.

Tunable fields:

- **CPU max/min MHz**: 80, 160 or 240 MHz; min cannot exceed max. Legacy
  invalid saved values clamp to 80 MHz at boot.
- **Automatic CPU light sleep (tickless)**: enables ESP-IDF automatic light
  sleep when FreeRTOS tasks are idle. The asyncio scheduler idle wait uses the
  native tickless helper on ESP32 instead of polling every millisecond.
- **Idle tick (ms)**: device loop cadence; 1 to 1000 ms. A BLE link in its
  fast profile uses a 10 ms cadence while the app is syncing.
- **BLE advertising interval, TX power, idle interval, idle latency, fast sync
  interval, quiet timeout and Bluetooth controller modem sleep**: control BLE
  advertising, connected timing and controller sleep. Connected parameter
  updates start on the fast profile after encryption and authentication, retry
  failed requests, and return to the idle profile after the quiet timeout. `0`
  leaves the idle connection interval to the phone or disables fast/slow
  switching. Multi-frame and queued responses such as simultaneous channel
  list frames use shorter burst notification spacing than separate responses.

When **Allow WiFi to stop after the idle session window** is on:

- WiFi comes up for 120 seconds after an app boot from the saved mode and
  credentials, and stays up while web pages, SSE streams or companion TCP
  sessions are active. After 120 seconds with no activity it stops. The
  launcher uses the same on-demand startup in app mode.
- Apps whose manifest declares `network: "required"` (Observer and AI Chat)
  hold WiFi up for as long as they run, including under power saving.
- Light sleep, CPU frequency, BLE timing and RX gain/power-saving settings keep
  applying when WiFi is stopped.
- RX power saving and RX gain remain separate LoRa view settings and are never
  changed by this switch.

With the WiFi switch off, WiFi stays up after it starts. To use an app web UI
later while the switch is on, start a WiFi session from an admin repeater or
companion CLI:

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
upload; rebooting back into the app resumes the saved power configuration.

## Install and enable apps

Open the **Apps** tab. From here you can install, enable, disable, back up, roll
back or uninstall apps.

1. Click **Install app** and choose an app zip from the release.
2. Review the app name, version and file count, then click **Install**.
3. Click **Enable** on every app you want to run, then click **Reboot device
   now** in the banner that appears. Enabling or disabling takes effect on the
   next boot.
4. The device boots all enabled apps together and opens the **launcher** at
   `http://<device-ip>/`. The launcher lists the running applications and opens
   each app web UI in one click. Every app also has **Open launcher** in its
   profile menu. To switch apps or manage files, use an app's **Return to
   manager** action in the profile menu; the browser redirects to manager mode
   after the reboot. From the manager, click **Reboot into apps** on the Apps
   page or **Reboot device** on the Device page to boot back into the enabled
   apps; the browser then opens the launcher automatically.

Apps are standalone packages: one app never depends on another, each has its
own config directory under `/config/apps/<id>/`, and each owns only the nodes
it creates. Shared hardware limits still apply, such as one repeater and one
BLE companion per device; an app that conflicts is skipped while others keep
running. A failed enabled app is also skipped and shown as faulted after
repeated failed starts; enable, reinstall or roll back it to clear the fault.
Manager mode starts only when no runnable app remains.

The launcher and every built-in app include **Return to manager** in their
profile menu. The launcher and apps can also be left with **Restart station**;
the profile menu remembers the restart-needed state. If another app has no
in-app manager action, restart the board and hold the boot button during
startup to select manager mode, or run `mcmpy manager boot` from the admin
repeater or companion CLI and then reboot. Manager mode also takes over
automatically when no enabled app can start.

The launcher and manager share port `80` and never run together: manager in
manager mode, launcher while enabled apps run. Each web app gets its own
100-port block:

| App | URL |
|---|---|
| Launcher | `http://<device-ip>/` (with enabled apps) |
| Repeater | `http://<device-ip>:8000/` |
| Companions | `http://<device-ip>:8100/` |
| Bots | `http://<device-ip>:8200/` |
| BBS | `http://<device-ip>:8300/` |
| Observer | `http://<device-ip>:8400/` |
| Stats | `http://<device-ip>:8500/` |
| AI Chat | `http://<device-ip>:8600/` |

Apps use the shared manager-owned password and single sign-on cookie. Sign in
once on the same hostname or IP and manager, the launcher and all enabled apps
accept the session; signing out clears the cookie for every app in that browser. With no
password set, apps open directly. Sessions last 12 hours
of inactivity, slide on use and end when the password changes. Fresh state
starts with the single Repeater node in the Repeater app, an empty companion
list in the Companions app, and no BBS, Bot or AI Chat state beyond each app's
own defaults. Existing WebUI data under `/config/apps/webui/` is not migrated.

The Companions app manages multiple companions, BLE selection, TCP endpoints
in `8101-8199` and manual adverts. Complete app backup and restore live in
manager mode. Day-to-day companion
use belongs in a MeshCore client connected over TCP or BLE. The Repeater app
covers basic station setup (name, public key, admin password and manual
adverts) plus relay filter rules, automatic protections, filter channel keys
and a bounded packet outcome log. Other repeater configuration belongs in a
MeshCore client. Shared LoRa radio settings are managed only in manager mode
and apply to nodes from all apps.
The Bots app runs named local channel bots with ordered regex rules, reply substitutions, pacing
and a live activity feed. Its shared headless station disables contact auto-add,
ignores direct and RF request traffic, and defaults to 2-byte path hashes. The BBS app answers MeshCore direct messages with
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
The AI Chat app runs a headless channel companion on one configured channel,
using an OpenAI-compatible model with tool calling. It decides when to speak,
posts at most one short message per response under the bot name with automatic
`@[Sender]` mentions, retries once for a shorter reply before safely
truncating, keeps bounded recent context and model-maintained private notes,
supports relative wake-ups and exposes only configuration, read-only status,
pause and forget controls on `:8600/`. Its station defaults to 2-byte path
hashes, accepts an optional public region for outgoing responses, disables
contact auto-add and ignores built-in RF requests.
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
- **Uninstall**: remove the app from `/apps/<id>/`. You can choose whether to
  also delete `/config/apps/<id>/`.

**Restore backup** accepts an app backup zip or an app bundle zip. Restoring a
backup replaces both the installed app and its `/config/apps/<id>/` config
directory after a warning.

App updates are safe to install over an existing app: app configs are kept
and replaced app files are removed. Take a backup before updating if you may
need to restore the older app files and configs. Device-wide settings such as
WiFi and LoRa radio configuration are not part of app backups.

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
  Use **Wrap** to toggle line wrapping and **Format JSON** to pretty-print a
  `.json` file before saving.
- Select multiple items to copy, move or delete in bulk.

Changing files under `/apps/<id>/` takes effect the next time that app starts.
Changing `/config/network/config.json` or `/config/radio/config.json` from the
editor is possible, but the **WiFi** and **LoRa** pages are safer for normal
changes.

## Update apps and firmware

### Update an app

Install a newer zip with the same app id from **Apps**. The manager shows a
warning that the installed version will be replaced while its configs are
kept. Activate the app if it is not active, then reboot. Take a manager backup
before updates when the app holds important data so you can restore the backup
if the update causes a problem.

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
Open the launcher at `http://<device-ip>/` and choose **Return to manager** in
the profile menu, restart the board and hold the boot button during startup to
enter manager mode, or send `mcmpy manager boot` from the admin repeater or
companion CLI and then `reboot`. The recovery gesture window is short on some
boards because buttons share boot strapping pins. Booting into manager mode
clears the boot failure record.

**I forgot the manager password.**
There is no password reset in the manager UI. Reflash the firmware with flash
erasure (factory reset) and set a new password, which clears apps and configs
on the device. If you still need data from the device, back it up before
erasing.

**The device changed IP address.**
Check your router's client list, or connect to the setup AP when it is active
and open the WiFi page. Use the new `http://<device-ip>/` address for the
manager or launcher, `http://<device-ip>:8000/` for the Repeater app, `:8100/`
for the Companions app, `:8200/` for the Bots app, `:8300/` for the BBS app,
`:8400/` for the Observer app, `:8500/` for the Stats app and `:8600/` for the
AI Chat app. Sign in again because cookies are scoped to the host.

## Security notes

- Change the default setup AP passphrase and set a manager password on every
  device you deploy.
- Change the default repeater admin password (`password`) on the Repeater
  page or through a MeshCore client.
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
