#!/bin/bash
# pi/install-zero.sh: camera Pi (Pi Zero W, hostname froggy-zero) side of the appliance.
# Run ON the camera Pi as its normal login account (any name), from a copy of this pi/ folder:
#   bash install-zero.sh [--hotspot-psk-file F] [--motor-pubkey-file F] [--wifi-country CC] [--replace-relay]
# Safe to re-run: each step checks first and changes only what is missing or different; prints
# "changed: <what> | undo: <how>". No motor here, so starting or restarting the camera is always safe.
#   1. the drum camera: froggy-cam-relay.py + froggy-cam.service (raw H.264 on tcp 8554, many clients), started now
#      and at every boot. The relay in this folder is a RECONSTRUCTION (2026-12-04): if the Pi already has a
#      different /usr/local/bin/froggy-cam-relay.py or froggy-cam.service, they are KEPT and the diff command is
#      printed; --replace-relay installs this folder's copies (the old ones are backed up first).
#   2. the "froggy" Wi-Fi profile (the motor Pi's hotspot) at fixed address 10.42.0.2 and HIGHEST priority, plus
#      froggy-zero-net, which joins it within about 10 s of it appearing (it appears 45 s or more after power-on).
#      Other Wi-Fi profiles and Tailscale are not touched. Nothing is switched now.
#   3. Wi-Fi country (a fresh card without one keeps the radio blocked).
#   4. optional: the restricted command for the motor Pi's key (ping, poweroff, settime only) and this Pi's host key
#      line for the motor Pi (printed, and written to ~/zero-hostkey.txt).
# Hotspot password: --hotspot-psk-file, else pi/hotspot-psk.txt next to this script. The same password as the motor
# Pi's froggy-motor/.hotspot-psk.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
BAK=.bak-2026-12-02
PUB=""; PSK_FILE=""; COUNTRY=""; REPLACE=""
while (( $# )); do
  case "$1" in
    --motor-pubkey-file) PUB="${2:-}"; shift 2 ;;
    --hotspot-psk-file) PSK_FILE="${2:-}"; shift 2 ;;
    --wifi-country) COUNTRY="${2:-}"; shift 2 ;;
    --replace-relay) REPLACE=1; shift ;;
    *) echo "install-zero: unknown argument $1" >&2; exit 2 ;;
  esac
done
[[ -z "$PSK_FILE" && -s "$HERE/hotspot-psk.txt" ]] && PSK_FILE="$HERE/hotspot-psk.txt"
[[ -z "$PUB" && -s "$HERE/keys/froggy_zero_ed25519.pub" ]] && PUB="$HERE/keys/froggy_zero_ed25519.pub"
[[ -z "$COUNTRY" || "$COUNTRY" =~ ^[A-Z]{2}$ ]] || { echo "install-zero: --wifi-country is two capital letters" >&2; exit 2; }
changed() { echo "changed: $1 | undo: $2"; }
fail() { echo "install-zero: $*" >&2; exit 1; }
PROBLEMS=""
problem() { echo "warning: $*"; PROBLEMS="$PROBLEMS
  - $*"; }
U="$(id -un)"
UHOME="$(getent passwd "$U" 2>/dev/null | cut -d: -f6)"; UHOME="${UHOME:-$HOME}"
[[ "$U" != root ]] || fail "run as the normal login account, not root"
sudo -n true 2>/dev/null || fail "needs passwordless sudo for $U (Raspberry Pi Imager gives the first user that)"
backup() { if [[ -e "$1" && ! -e "$1$BAK" ]]; then sudo -n cp -p "$1" "$1$BAK" && echo "backup: $1 -> $1$BAK"; fi; }

# 0. the camera program (in Raspberry Pi OS Lite already; apt only if missing)
if ! command -v rpicam-vid >/dev/null 2>&1 && ! command -v libcamera-vid >/dev/null 2>&1; then
  sudo -n env DEBIAN_FRONTEND=noninteractive timeout 900 apt-get install -y --no-install-recommends rpicam-apps-lite >/dev/null 2>&1 \
    && changed "package rpicam-apps-lite" "sudo apt-get remove rpicam-apps-lite" \
    || problem "rpicam-vid missing and apt could not install rpicam-apps-lite (needs internet once)"
fi

# 1. the drum camera relay and its unit
RELAY=/usr/local/bin/froggy-cam-relay.py
UNIT=/etc/systemd/system/froggy-cam.service
CAM_CHANGED=""
for pair in "froggy-cam-relay.py:$RELAY:755" "froggy-cam.service:$UNIT:644"; do
  src="$HERE/${pair%%:*}"; rest="${pair#*:}"; dst="${rest%%:*}"; mode="${rest##*:}"
  [[ -f "$src" ]] || fail "missing $src"
  if [[ "$src" == *.service ]]; then   # the unit names the login account: fill in @USER@ first
    RD="$UHOME/.froggy-units"; mkdir -p "$RD" || fail "could not make $RD"
    sed -e "s|@USER@|$U|g" "$src" > "$RD/froggy-cam.service" || fail "could not fill in froggy-cam.service"
    src="$RD/froggy-cam.service"
  fi
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then continue; fi
  if [[ -f "$dst" && -z "$REPLACE" ]]; then
    echo "kept: the Pi's own $dst differs from the reconstruction; compare with: diff $dst $src ; then re-run with --replace-relay if wanted"
    continue
  fi
  was=new; [[ -f "$dst" ]] && { backup "$dst"; was=updated; }
  sudo -n install -m "$mode" -o root -g root "$src" "$dst" || fail "could not install $dst"
  if [[ "$was" == new ]]; then changed "$dst (new)" "sudo rm $dst"; else changed "$dst (replaced by the reconstruction)" "sudo cp -p $dst$BAK $dst"; fi
  CAM_CHANGED=1
done
DF=/etc/default/froggy-cam
if [[ ! -f "$DF" ]]; then
  printf '# froggy-cam.service settings (froggy-cam-relay.py reads these)\nCAM_W=640\nCAM_H=480\nCAM_FPS=30\nCAM_BITRATE=1800000\nCAM_INTRA=15\nCAM_PORT=8554\n' \
    | sudo -n tee "$DF" >/dev/null && changed "$DF (640x480, 30 fps, 1.8 Mbit/s, IDR every 15, port 8554)" "sudo rm $DF"
fi
[[ -n "$CAM_CHANGED" ]] && sudo -n systemctl daemon-reload
if [[ -f "$UNIT" ]]; then
  if [[ "$(systemctl is-enabled froggy-cam 2>/dev/null)" != enabled ]]; then
    sudo -n systemctl enable froggy-cam >/dev/null 2>&1 && changed "systemctl enable froggy-cam (starts at boot)" "sudo systemctl disable froggy-cam" \
      || problem "could not enable froggy-cam"
  fi
  if ! systemctl is-active --quiet froggy-cam; then
    sudo -n systemctl start froggy-cam && changed "started froggy-cam" "sudo systemctl stop froggy-cam" || problem "could not start froggy-cam"
  elif [[ -n "$CAM_CHANGED" ]]; then
    sudo -n systemctl restart froggy-cam && changed "restarted froggy-cam (new relay or unit; the camera Pi drives no motor)" "-" \
      || problem "could not restart froggy-cam"
  fi
fi

# 2. the "froggy" Wi-Fi: highest priority, fixed address, retried forever, and the watcher that joins it fast
if ! nmcli -t -f NAME connection show 2>/dev/null | grep -qx froggy; then
  if [[ -n "$PSK_FILE" && -s "$PSK_FILE" ]]; then
    PSK="$(head -1 "$PSK_FILE")"
    (( ${#PSK} >= 8 && ${#PSK} <= 63 )) || fail "the hotspot password must be 8 to 63 characters"
    sudo -n nmcli connection add type wifi ifname wlan0 con-name froggy ssid froggy autoconnect no \
      connection.autoconnect-priority 100 connection.autoconnect-retries 0 wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PSK" \
      ipv4.method manual ipv4.addresses 10.42.0.2/24 ipv4.gateway 10.42.0.1 ipv4.dns 10.42.0.1 \
      ipv6.method disabled >/dev/null || fail "could not add the froggy profile"
    unset PSK
    changed "NetworkManager profile froggy (10.42.0.2/24, joined only by froggy-zero-net)" "sudo nmcli connection delete froggy"
  else
    problem "no froggy Wi-Fi profile: give --hotspot-psk-file (the motor Pi's froggy-motor/.hotspot-psk) or put it in pi/hotspot-psk.txt"
  fi
else
  ac="$(nmcli -g connection.autoconnect connection show froggy 2>/dev/null)"
  if [[ "$ac" != no ]]; then
    # NetworkManager's own join offers PSK-SHA256, which the Zero W firmware rejects (status_code=16) and each failed
    # try drops the working Wi-Fi: only froggy-zero-net joins it (it narrows the key types first)
    sudo -n nmcli connection modify froggy connection.autoconnect no \
      && changed "profile froggy: autoconnect off (froggy-zero-net joins it; was ${ac:-?})" "sudo nmcli connection modify froggy connection.autoconnect yes" \
      || problem "could not turn autoconnect off on the froggy profile"
  fi
  pr="$(nmcli -g connection.autoconnect-priority connection show froggy 2>/dev/null)"
  rt="$(nmcli -g connection.autoconnect-retries connection show froggy 2>/dev/null)"
  if [[ "$pr" != 100 || "$rt" != 0 ]]; then
    sudo -n nmcli connection modify froggy connection.autoconnect-priority 100 connection.autoconnect-retries 0 \
      && changed "profile froggy: priority 100 (was ${pr:-?}), retries forever (was ${rt:-?})" "sudo nmcli connection modify froggy connection.autoconnect-priority ${pr:-0} connection.autoconnect-retries ${rt:--1}" \
      || problem "could not raise the froggy profile priority"
  fi
fi
while IFS=: read -r cname ctype; do
  [[ "$ctype" == 802-11-wireless && "$cname" != froggy ]] || continue
  [[ "$(nmcli -g 802-11-wireless.ssid connection show "$cname" 2>/dev/null)" == froggy ]] || continue
  [[ "$(nmcli -g 802-11-wireless.mode connection show "$cname" 2>/dev/null)" == ap ]] && continue
  [[ "$(nmcli -g connection.autoconnect connection show "$cname" 2>/dev/null)" == no ]] && continue
  sudo -n nmcli connection modify "$cname" connection.autoconnect no \
    && changed "profile $cname (also SSID froggy): autoconnect off, froggy-zero-net joins froggy" "sudo nmcli connection modify '$cname' connection.autoconnect yes" \
    || problem "could not turn autoconnect off on the profile $cname"
done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null)
ZN_CHANGED=""
for pair in "froggy-zero-net:/usr/local/sbin/froggy-zero-net:755" "froggy-zero-net.service:/etc/systemd/system/froggy-zero-net.service:644"; do
  src="$HERE/${pair%%:*}"; rest="${pair#*:}"; dst="${rest%%:*}"; mode="${rest##*:}"
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then continue; fi
  was=new; [[ -f "$dst" ]] && { backup "$dst"; was=updated; }
  sudo -n install -m "$mode" -o root -g root "$src" "$dst" || fail "could not install $dst"
  changed "$dst ($was)" "sudo rm $dst"
  ZN_CHANGED=1
done
[[ -n "$ZN_CHANGED" ]] && sudo -n systemctl daemon-reload
if [[ "$(systemctl is-enabled froggy-zero-net 2>/dev/null)" != enabled ]]; then
  sudo -n systemctl enable froggy-zero-net >/dev/null 2>&1 && changed "systemctl enable froggy-zero-net" "sudo systemctl disable froggy-zero-net"
fi
# started at the next boot, not now: on a known Wi-Fi with the hotspot in range it would switch the network under
# whoever is logged in over ssh. (sudo systemctl start froggy-zero-net is safe when that does not matter.)
# An already running copy is restarted when its program changed, so the new join takes effect without a reboot.
if [[ -n "$ZN_CHANGED" ]] && systemctl is-active --quiet froggy-zero-net; then
  sudo -n systemctl restart froggy-zero-net && changed "restarted froggy-zero-net (new program)" "-" \
    || problem "could not restart froggy-zero-net"
fi

# 3. Wi-Fi country
if command -v raspi-config >/dev/null 2>&1; then
  have="$(sudo -n raspi-config nonint get_wifi_country 2>/dev/null)"
  if [[ -n "$COUNTRY" && "$have" != "$COUNTRY" ]] || [[ -z "$have" ]]; then
    c="${COUNTRY:-US}"
    sudo -n raspi-config nonint do_wifi_country "$c" >/dev/null 2>&1 \
      && changed "Wi-Fi country $c (was ${have:-unset})" "sudo raspi-config nonint do_wifi_country ${have:-US}" \
      || problem "could not set the Wi-Fi country to $c"
  fi
fi

# 4. optional remote commands from the motor Pi (Shut down button, clock)
R=/usr/local/bin/froggy-zero-remote
if ! { [[ -f "$R" ]] && cmp -s "$HERE/froggy-zero-remote" "$R"; }; then
  sudo -n install -m 755 -o root -g root "$HERE/froggy-zero-remote" "$R" || fail "could not install $R"
  changed "$R (new)" "sudo rm $R"
fi
if [[ -n "$PUB" && -s "$PUB" ]]; then
  AK="$UHOME/.ssh/authorized_keys"
  mkdir -p "$UHOME/.ssh" && chmod 700 "$UHOME/.ssh"
  KEYTXT="$(awk '{print $1" "$2}' "$PUB")"
  if ! grep -qF "$KEYTXT" "$AK" 2>/dev/null; then
    [[ -f "$AK" && ! -f "$AK$BAK" ]] && cp -p "$AK" "$AK$BAK" && echo "backup: $AK -> $AK$BAK"
    echo "restrict,command=\"$R\" $KEYTXT froggy-motor-pi" >> "$AK"
    chmod 600 "$AK"
    changed "$AK: one restricted line for the motor Pi key (ping, poweroff, settime only)" "delete the line ending froggy-motor-pi in $AK"
  fi
else
  echo "skipped: motor Pi key (optional; --motor-pubkey-file /path/froggy_zero_ed25519.pub enables Shut down for this Pi)"
fi
if ! systemctl is-enabled --quiet ssh 2>/dev/null; then
  sudo -n systemctl enable --now ssh >/dev/null 2>&1 && changed "ssh enabled (the motor Pi's restricted key needs it)" "sudo systemctl disable --now ssh"
fi
if [[ -s /etc/ssh/ssh_host_ed25519_key.pub ]]; then
  HK="froggy-zero $(awk '{print $1" "$2}' /etc/ssh/ssh_host_ed25519_key.pub)"
  echo "$HK" > "$UHOME/zero-hostkey.txt"
  echo "host key for the motor Pi (pi/zero-hostkey.txt, install.sh --zero-hostkey-file): $HK"
fi

for u in froggy-cam froggy-zero-net; do echo "check: $u is $(systemctl is-enabled "$u" 2>/dev/null || echo missing)"; done
if [[ -n "$PROBLEMS" ]]; then echo "install-zero: finished WITH PROBLEMS:$PROBLEMS" >&2; exit 1; fi
echo "install-zero: done"
