# AGENTS.md: the Froggy Turntable, for AI agents and helpers

Read this before changing anything on the machine or in this repo. The person you are helping is a scientist, not a
programmer: give short, safe steps, one at a time, and never ask them to type a password into a chat.

## What the machine is

A drum that spins a tree frog until it slips, filmed from the drum. Two Raspberry Pi computers:

| Pi | Hardware | Host name | Address on `froggy` | Runs |
| --- | --- | --- | --- | --- |
| Motor Pi | Raspberry Pi 3 B+ in the electronics box, 64-bit Raspberry Pi OS Lite (Bookworm) | froggy-pi3bplus (also `froggy.local`) | 10.42.0.1 | `froggy-motor` (control page, ports 80 and 7895), `froggy-cam-hub` (reads the camera, port 7885), `pigpiod`, `froggy-link`, `froggy-setup-www` (port 7899) |
| Camera Pi | Raspberry Pi Zero W inside the drum (own battery), 32-bit Raspberry Pi OS Lite | froggy-zero | 10.42.0.2 (fixed) | `froggy-cam` (H.264 on tcp 8554), `froggy-link`, `froggy-setup-www` (port 7899) |

Reaching the cards and the battery: the motor Pi's micro SD card is in the **electronics box**. The camera Pi, its
card and its **battery switch** are inside the drum, under the clear acrylic top: undo the two screws that hold the
top to the internal standoffs, then lift the acrylic off. Put it back with both screws before the drum turns. The
camera battery must be charged (charge it the day before a first setup). Its charging socket can only be reached
with the clear acrylic tube off as well: top off, lift the tube out of its groove in the base, plug in the charger
with the battery switch on I, then tube and top back. The charger is a separate 12.6 V lithium-ion charger (round
5.5 x 2.1 mm plug, centre positive) and does not come with the rig.

The motor software lives in `~/froggy-motor` on the motor Pi (code from `motor/` here). The laptop app
(`motor/app`, released as `FroggyDetector-windows.exe`) shows the control page, watches the video and detects the frog.
The control page has only Off and Demo for the detector, calls the thing on the drum "the frog", and asks for no PIN.

## Card setup (how a new owner takes over)

The cards came from a developer's setup with his campus Wi-Fi, remote access and keys on them. The card setup removes
all of that and gives the new owner's laptop the only key. Order:

1. Machine off and unplugged, camera battery off. Motor Pi card (electronics box) into the laptop, open the app: it says "motor Pi" and prepares the card in seconds
   (`motor/app/froggy_card.py`). Card back. Same for the camera card.
2. What the app writes on the card's boot partition (the small FAT drive): folder `froggy-setup/` (scripts from
   `motor/pi/cardsetup/`, `setup.conf`, the Wi-Fi password `wifi.psk`, the app's public key, on the motor card the
   motor software `software.tar` and the restricted Shut down key), plus one hook at the end of `cmdline.txt`:
   `systemd.run=/boot/firmware/froggy-setup/run.sh systemd.run_success_action=reboot systemd.run_failure_action=reboot systemd.unit=kernel-command-line.target`
   (the same mechanism Raspberry Pi Imager uses for `firstrun.sh`). A copy of every boot file it changes goes to
   `froggy-setup/backup/<setup id>/`; the first `cmdline.txt` ever seen is kept as `froggy-setup/backup/original-cmdline.txt`.
   Old files that held a password or an address are deleted, not copied (listed by name in `froggy-setup/setup.json`).
3. Power on. Each Pi runs `run.sh` once as root: it removes the hook from `cmdline.txt` first, then runs `fixup.sh`
   (at most 25 minutes) and reboots into the normal system. The fix-up: removes every saved Wi-Fi profile, Tailscale
   (service masked, state deleted), the old phone-home timer and cloud-init's stored copies; makes the app's key the
   only ssh login (the camera Pi also keeps the motor Pi's restricted Shut down key); locks all login passwords;
   sets the Wi-Fi country; motor Pi: installs the repo's motor software into `~/froggy-motor` (the old folder stays as
   `~/froggy-motor.bak-<date>`, its `trials/` move over), its services, the hotspot profile and the Ethernet door;
   camera Pi: the camera service on at boot and the `froggy` client profiles. It deletes `wifi.psk` from the card.
4. `froggy-link` (both Pis, every boot) brings up the Wi-Fi `froggy`, three ways on a shared timetable (slot k starts
   at uptime 60 + 240 k seconds; the way of slot k is the k-th of [remembered way] + [1 2 3] x 2, the same on both
   Pis, no talking needed):
   - way 1: NetworkManager hotspot `froggy-hotspot` forced to plain WPA2-PSK, CCMP, PMF off; PSK-SHA256 narrowed away
     with `wpa_cli` (the Zero W's chip rejects it: that was the original failure).
   - way 2: an access point outside NetworkManager (`wpa_supplicant` AP mode, `key_mgmt=WPA-PSK`, `ieee80211w=0`)
     plus `dnsmasq` for laptops.
   - way 3: the same access point open (no password), DHCP limited to 5 addresses plus the laptops the app knew.
   The motor Pi judges a way by real video frames at its camera hub (`http://127.0.0.1:7885/stats`: camera_found and
   in_fps > 0); the camera Pi by the motor Pi reading its stream. The working way is remembered in
   `/var/lib/froggy-setup/way` and tried first at every later boot. When all slots ran out without video the motor
   Pi stays on one way (laptops can still reach the page) and reports `no_video`.
5. The app joins `froggy` by itself on Windows (`netsh wlan` profile, manual connect), shows "Camera warming up" until
   video arrives, then the usual pages. A network cable from the laptop to the motor Pi's jack is a second door:
   link-local address plus `froggy.local` (avahi); the app looks there too.

## Where the logs and status are

| What | Where |
| --- | --- |
| Fix-up result, one line | `froggy-setup/status.txt` on the card's boot partition (readable on Windows), and `http://10.42.0.1:7899/status.txt` |
| Fix-up steps, first failed step | `froggy-setup/fixup.json` on the card; `http://<pi>:7899/fixup.json`; `/var/lib/froggy-setup/fixup.json` |
| Fix-up log | `froggy-setup/log.txt` on the card; `http://<pi>:7899/fixup-log.txt` |
| Wi-Fi link state (way, video) | `http://<pi>:7899/status.json`; `froggy-setup/link.json` and `link-log.txt` on the card; `sudo froggy-link status` |
| The motor program's view | `http://10.42.0.1/api/setup`, Setup and help panel on the control page |
| The app | "Copy help report" (no secrets): explanation, failed step, safe steps, both Pis' logs |

`<pi>` is 10.42.0.1 (motor) or 10.42.0.2 (camera). Nothing served on port 7899 holds a secret.

## How to undo

- Before the Pi has started with the prepared card: put the card in the laptop, open the app, press Undo
  (`FroggyDetector --undo-card E:\` does the same). `cmdline.txt` comes back from the backup; the setup files go.
- After it ran: the old motor software is in `~/froggy-motor.bak-<date>`; the old services and keys are not brought
  back (on purpose: they belonged to the previous owner). Prepare the card again to rerun the setup ("Set it up again").
- Old cards with a pending hook from another tool are refused; boot them once first.

## How to get in (for a helper at the laptop)

The app made the keys once in `%APPDATA%\FroggyDetector\rig\` (Windows): `froggy_app_ed25519` (private, never leaves
the laptop), the Wi-Fi password in `wifi-password.txt`. With the laptop on `froggy`:

    ssh -i "%APPDATA%\FroggyDetector\rig\froggy_app_ed25519" swyr@10.42.0.1     (motor Pi)
    ssh -i "%APPDATA%\FroggyDetector\rig\froggy_app_ed25519" swyr@10.42.0.2     (camera Pi)

The login name is the one the cards were made with (`swyr` on these cards; the fix-up log's `STEP user` line names it).
Password login is off; `sudo` works without a password for that login.

## Never

- Never wipe, format or re-flash a card: the lab's trials and videos are on the motor card.
- Never spin the drum unattended, and never start a run from a script while nobody is at the machine. Shut down works
  only while the drum is at rest; it never stops a spinning drum by itself.
- Never restart `froggy-motor` while it runs a trial (`pi/froggy-restart-if-idle` only restarts it when idle).
- Never put a secret in this repo or in a release: no Wi-Fi password, key, PIN, `motor.toml`, `motor.local.toml`,
  campus network name or login. The app makes them on the laptop at run time.
- Never paste the private key or the Wi-Fi password into a chat or an issue.

## Developing

- Tests (no hardware): `python -m pytest -q tests motor/test_motor.py motor/test_slip.py` and
  `bash motor/pi/test_appliance.sh`. `tests/test_pi_fixup.py` runs the boot scripts against a fake root and fake
  `nmcli`/`systemctl`; `tests/test_card_prep.py` prepares fake boot partitions (`tests/fakecard.py`).
- Detector settings: the default preset `lab` is the original lab tuning; `demo-2026-12-09` holds the demo-day values
  (`blue_floor` 6, `blue_min` 6.5, `side_min` 14, the top-face hold and the tracking cap). Choose it with
  `FroggyDetector --presence-preset demo-2026-12-09` (remembered).
- The Windows build (`.github/workflows/build-app.yml`) also prepares fake card folders with the built program.
