FROGGY TURNTABLE: THE TWO RASPBERRY PIS AS A PLUG-IN APPLIANCE
(pi/ folder of the motor software; updated 2026-12-04)

WHAT THE OPERATOR DOES
  1. Plug in the motor Pi (Raspberry Pi 3 B+) and the camera Pi (Pi Zero W on the drum). Wait about 2 minutes.
  2. On a laptop or phone, join the Wi-Fi "froggy" with the password on the machine's label.
     The device will say "no internet"; that is expected. Stay connected. (Android: answer "keep Wi-Fi
     connection" / turn mobile data off while using the machine.)
  3. Open http://10.42.0.1/ (also http://froggy.local/ or http://froggy/ on most devices).
  4. Run trials on the page, mark slip, download CSV/PDF and trial videos from the page.
  5. Finish with the page's Shut down button, wait 30 s, then unplug. (Cutting power while it runs is survivable,
     but the SD cards are safest after a clean shut down.)
  No terminal, no SSH key, no Tailscale, no campus Wi-Fi is needed for any of this.

THE NETWORK
  Motor Pi   10.42.0.1  makes the Wi-Fi "froggy" (WPA2, 2.4 GHz channel 6, no client isolation).
                        Page on port 80 and 7895, camera hub picture on 7885.
  Camera Pi  10.42.0.2  fixed address on "froggy"; raw H.264 on tcp 8554 (any laptop on "froggy" may read it too,
                        e.g. the slip-detector app; about 4 readers at once is the comfortable limit).
  Boot mode of the motor Pi (/etc/default/froggy-net, set with install.sh --net-mode):
    hotspot   always make "froggy" at boot (use this for any site without a known Wi-Fi, i.e. the handoff)
    fallback  wait 45 s for a known Wi-Fi first, make "froggy" only if none joins (owner's lab use)
  The camera Pi always prefers "froggy" when it is in range (froggy-zero-net rescans every 10 s). Only
  froggy-zero-net joins "froggy": the Pi Zero W's Wi-Fi firmware rejects the key type NetworkManager picks by
  itself for this hotspot (PSK-SHA256: "ASSOC-REJECT ... status_code=16" in the log, laptops are not affected), so
  froggy-zero-net narrows it to plain WPA2-PSK during each join. After 3 failed joins in a row it leaves "froggy"
  alone for 5 minutes. Its lines survive power loss in /var/log/froggy-zero-net.log.

FILES IN THIS FOLDER
  install.sh                motor Pi installer (packages, units, hotspot profile, froggy.local, Wi-Fi country)
  install-zero.sh           camera Pi installer (relay + unit, "froggy" profile at 10.42.0.2, Wi-Fi country)
  froggy-motor.service      the page and motor program (boot; waits for pigpiod; restarts after a crash)
  froggy-cam-hub.service    camera hub on the motor Pi (picture for the page, per-trial video)
  froggy-net-fallback.service + froggy-net   the hotspot at boot (mode above) and the page's 5-minute hotspot test
  froggy-dnsmasq.conf       hotspot names froggy, froggy.lan, froggy-cam.lan, and the "is there internet" check names
  froggy-restart-if-idle    the ONLY thing that restarts the motor service, and only while the motor is idle
  froggy-cam-relay.py + froggy-cam.service   camera Pi stream (RECONSTRUCTION, see "Camera relay" below)
  froggy-zero-net + froggy-zero-net.service  camera Pi joins "froggy" fast when it appears
  froggy-zero-remote        optional: what the motor Pi's key may do on the camera Pi (ping, poweroff, settime)
  zero-hostkey.txt          optional: the current camera Pi's ssh host key (for the Shut down button)
  test_appliance.sh         static and local checks; run on any Mac/Linux: bash pi/test_appliance.sh
  Not shipped, made by you: hotspot-psk.txt (the Wi-Fi password, one line, 8 to 63 characters),
  keys/froggy_zero_ed25519{,.pub} (optional pre-made motor-to-camera key pair).

BUILD A FRESH PAIR OF SD CARDS (from this motor/ folder plus stock Raspberry Pi OS Lite only)
  You need: a computer with Raspberry Pi Imager, ssh and scp (macOS, Linux or Windows 10+), two SD cards (16 GB+),
  and for the motor Pi ONE time internet access (Wi-Fi with internet or an Ethernet cable) to install ffmpeg.
  The camera Pi needs no internet (Raspberry Pi OS Lite already has rpicam-vid and python3).

  0. Choose the hotspot password and save it as pi/hotspot-psk.txt (one line). Write it on the machine's label.
     Optional, for the Shut down button to also power off the camera Pi:
       mkdir -p pi/keys && ssh-keygen -t ed25519 -N "" -C froggy-motor-pi -f pi/keys/froggy_zero_ed25519

  1. Motor Pi card. Raspberry Pi Imager: device Raspberry Pi 3, OS "Raspberry Pi OS Lite (64-bit)" (trixie).
     Customisation: hostname froggy-pi3bplus, username froggy (any name works: the services run as
     the account that runs install.sh; the examples below use froggy) with a password
     you choose, Wi-Fi = any network WITH internet you can use for setup (or leave it empty and use Ethernet),
     Wi-Fi country = your country (US), SSH enabled (password login is fine).
  2. Boot it on that network, find it (ssh froggy@froggy-pi3bplus.local, or its address from your router), then from
     this motor/ folder on your computer:
       FROGGY_HOST=froggy-pi3bplus.local FROGGY_PI_USER=froggy FROGGY_NET_MODE=hotspot bash deploy.sh
     (deploy.sh copies froggy_motor.py, motor.defaults.toml, ui/ and pi/ to ~/froggy-motor and runs pi/install.sh.
      Without deploy.sh, the same by hand: scp -r froggy_motor.py motor.defaults.toml ui pi debs froggy@HOST:froggy-motor/
      then on the Pi: cd ~/froggy-motor && bash pi/install.sh --hotspot-psk-file pi/hotspot-psk.txt --net-mode hotspot)
     install.sh must end with "install: done". It prints every change and the hotspot password it used.
     No control PIN by default (set control_pin in motor.local.toml to require one). Label the Wi-Fi password.
  3. Camera Pi card. Imager: device Raspberry Pi Zero, OS "Raspberry Pi OS Lite (32-bit)" (the Zero W is ARMv6),
     hostname froggy-zero, username froggy + password, Wi-Fi country (US), SSH enabled. Wi-Fi SSID: NOT "froggy"
     (a plain NetworkManager profile for "froggy" is rejected by the Zero W, see THE NETWORK); give it a WPA2 Wi-Fi
     your computer can also join for setup, e.g. a phone hotspot. Ribbon camera connected before power-on.
  4. Power the camera Pi; it joins that setup Wi-Fi. Keep the motor Pi's "froggy" off for now (or out of range).
  5. With your computer on the same setup Wi-Fi:
       scp -r pi froggy@froggy-zero.local:
       ssh froggy@froggy-zero.local 'bash pi/install-zero.sh --hotspot-psk-file pi/hotspot-psk.txt'
     It installs the camera relay, sets the fixed address 10.42.0.2 (used from the next time it joins), and
     prints a line "froggy-zero ssh-ed25519 ...". Put that one line into pi/zero-hostkey.txt on your computer
     (replace the old line: every later deploy.sh installs this file on the motor Pi, so a stale line there
     breaks the Shut down button's reach to the camera Pi again). Then ssh froggy@froggy-zero.local 'sudo reboot'
     and reboot the motor Pi (sudo reboot): in hotspot mode it makes "froggy" about 30 s after boot, and the camera
     Pi's froggy-zero-net moves it onto "froggy" at 10.42.0.2 within about 20 s of that.
  6. Optional (Shut down button reaches the camera Pi): run bash deploy.sh again from this motor/ folder (it installs
     the new pi/zero-hostkey.txt), or on the motor Pi:
       bash ~/froggy-motor/pi/install.sh --zero-hostkey-scan 10.42.0.2
     and, if you did NOT pre-make pi/keys/ in step 0, copy ~/.ssh/froggy_zero_ed25519.pub from the motor
     Pi to the camera Pi and run install-zero.sh again with --motor-pubkey-file <that file>.
  7. Check: power both off, power both on, wait 2 minutes, join "froggy", open http://10.42.0.1/ and see the
     drum picture. Or run on your computer: bash pi/test_appliance.sh (static checks only).

UPDATE THE CODE ON A RUNNING MACHINE
  From this motor/ folder: bash deploy.sh   (finds the Pi at froggy.local, 10.42.0.1 or froggy-pi3bplus).
  deploy.sh and install.sh never restart a running motor service. When deploy says new code is on the card, run
  on the motor Pi:  froggy-restart-if-idle   It reads http://127.0.0.1:7895/api/status twice, 1 s apart, and
  restarts froggy-motor and froggy-cam-hub only when phase is "idle" with zero speed; otherwise it says REFUSED
  and exits 3. "froggy-restart-if-idle --check" only reports.

CAMERA RELAY: COMPARE BEFORE REPLACING
  froggy-cam-relay.py and froggy-cam.service here were reconstructed on 2026-12-04 because the originals only ever
  existed on the camera Pi's card. On a camera Pi that already has them, install-zero.sh keeps the Pi's own copies
  and prints a diff command. To compare (from your computer, on a network with the camera Pi):
    ssh froggy@froggy-zero.local 'systemctl cat froggy-cam; cat /etc/default/froggy-cam' > /tmp/zero-unit.txt
    scp froggy@froggy-zero.local:/usr/local/bin/froggy-cam-relay.py /tmp/zero-relay.py
    diff /tmp/zero-relay.py pi/froggy-cam-relay.py
  Keep the Pi's own copy in pi/ if it works (replace these two files with it), or install the reconstruction with
  install-zero.sh --replace-relay (the old files are backed up as *.bak-2026-12-02).

OPTIONAL OWNER EXTRAS (never required)
  An owner may add his own Wi-Fi profiles, his ssh public key (~/.ssh/authorized_keys) and Tailscale on either Pi;
  nothing in the appliance path uses them. Lab-only settings go in motor.local.toml next to motor.defaults.toml (never
  shipped; deploy.sh copies it when present): e.g. drum_camera with campus or VPN addresses after 10.42.0.2 (the
  hub tries them in order and retries forever), a chosen control_pin, and pi_user (the login deploy.sh uses).
  Before handing the machine over, delete personal Wi-Fi profiles that carry your own login (eduroam!) with
  sudo nmcli connection delete <name> on both Pis: eduroam exists at most universities, and a Pi that joins it
  with your login (fallback mode) makes no "froggy" Wi-Fi. Hotspot mode avoids this, but the login still travels.

TROUBLESHOOTING (needs a keyboard + screen on the Pi, or ssh over "froggy")
  froggy-net status                 motor Pi: hotspot or client, and the boot mode
  journalctl -u froggy-net-fallback -b    why the hotspot did or did not start
  systemctl status froggy-motor froggy-cam-hub pigpiod
  camera Pi: systemctl status froggy-cam froggy-zero-net ; froggy-zero-net status
  No "froggy" Wi-Fi at all: Wi-Fi country unset (rfkill), or no froggy-hotspot profile: re-run install.sh.
  Camera Pi never on "froggy": cat /var/log/froggy-zero-net.log on it ("narrowed" then "joined froggy" is a good
  join; "status_code=16" in journalctl -u wpa_supplicant means the key types were not narrowed).
