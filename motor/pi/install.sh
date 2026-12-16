#!/bin/bash
# pi/install.sh: make the motor Pi (Raspberry Pi 3 B+) a plug-in appliance.
# Run ON the motor Pi as its normal login account (any name; deploy.sh puts the code in ~/froggy-motor), from the
# copied code folder. The services run as that account from that folder:
#   bash pi/install.sh [--hotspot-psk-file F] [--net-mode fallback|hotspot] [--wifi-country CC]
#                      [--zero-hostkey-file F | --zero-hostkey-scan HOST] [--no-start]
# Safe to re-run: every step checks first and changes only what is missing or different. Every system file it
# replaces is backed up once to <file>.bak-2026-12-02. Each change is printed as "changed: <what> | undo: <how>".
#
# MOTOR SAFETY RULE: this script NEVER restarts froggy-motor.service. It installs and enables the units; a unit that
# is not running at all is started (nothing can be driving the motor then), unless --no-start. A RUNNING service is
# left alone even when its code or unit changed: pi/froggy-restart-if-idle restarts it, and only while the page's
# /api/status says the motor is idle. deploy.sh leaves .restart-needed for that.
#
# Network: it never switches Wi-Fi now. The hotspot profile (SSID froggy, 10.42.0.1/24, no client isolation) has
# autoconnect off and is only turned on by froggy-net at boot (mode in /etc/default/froggy-net) or by the page's test.
# Existing Wi-Fi profiles and Tailscale are not touched; neither is needed.
# Hotspot password: --hotspot-psk-file, else the kept copy in <code folder>/.hotspot-psk, else a new random
# one is made, saved there (mode 600) and printed: write it on the machine's label, the camera Pi needs it too.
#
# Packages (apt, or the vendored pigpio .debs in ../debs when there is no internet): pigpio, ffmpeg (the camera hub),
# dnsmasq-base (hotspot DHCP), avahi-daemon + libnss-mdns (froggy.local), openssh-client.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$(cd "$HERE/.." && pwd)"      # the code folder (froggy_motor.py, motor.defaults.toml, pi/)
U="$(id -un)"
UHOME="$(getent passwd "$U" 2>/dev/null | cut -d: -f6)"; UHOME="${UHOME:-$HOME}"
BAK=.bak-2026-12-02
PSK_FILE=""; ZHK_FILE=""; ZHK_SCAN=""; NET_MODE=""; COUNTRY=""; START=1
while (( $# )); do
  case "$1" in
    --hotspot-psk-file) PSK_FILE="${2:-}"; shift 2 ;;
    --zero-hostkey-file) ZHK_FILE="${2:-}"; shift 2 ;;
    --zero-hostkey-scan) ZHK_SCAN="${2:-}"; shift 2 ;;
    --net-mode) NET_MODE="${2:-}"; shift 2 ;;
    --wifi-country) COUNTRY="${2:-}"; shift 2 ;;
    --no-start) START=""; shift ;;
    *) echo "install: unknown argument $1" >&2; exit 2 ;;
  esac
done
changed() { echo "changed: $1 | undo: $2"; }
fail() { echo "install: $*" >&2; exit 1; }
PROBLEMS=""
problem() { echo "warning: $*"; PROBLEMS="$PROBLEMS
  - $*"; }
[[ -z "$NET_MODE" || "$NET_MODE" == fallback || "$NET_MODE" == hotspot ]] || fail "--net-mode is fallback or hotspot"
[[ -z "$COUNTRY" || "$COUNTRY" =~ ^[A-Z]{2}$ ]] || fail "--wifi-country is two capital letters, e.g. US"
[[ "$U" != root ]] || fail "run as the normal login account, not root (the services run as that account)"
[[ -f "$APP/froggy_motor.py" ]] || fail "froggy_motor.py not found in $APP (run pi/install.sh from inside the copied code folder)"
sudo -n true 2>/dev/null || fail "needs passwordless sudo for $U (Raspberry Pi Imager gives the first user that)"

backup() {   # backup <system file>: once, before the first change
  if [[ -e "$1" && ! -e "$1$BAK" ]]; then sudo -n cp -p "$1" "$1$BAK" && echo "backup: $1 -> $1$BAK"; fi
}

UNITS_CHANGED=""
put() {      # put <src> <dst> <mode>: install when missing or different
  local src="$1" dst="$2" mode="$3"
  [[ -f "$src" ]] || fail "missing $src"
  if [[ -f "$dst" ]] && cmp -s "$src" "$dst"; then return 0; fi
  local was=new; [[ -f "$dst" ]] && { backup "$dst"; was=updated; }
  sudo -n install -D -m "$mode" -o root -g root "$src" "$dst" || fail "could not install $dst"
  if [[ "$was" == new ]]; then changed "$dst (new)" "sudo rm $dst"; else changed "$dst (updated)" "sudo cp -p $dst$BAK $dst"; fi
  UNITS_CHANGED=1
}

# 1. packages. apt only for what is missing; pigpio falls back to the vendored .debs when apt cannot reach the archive.
missing=()
for p in pigpiod python3-pigpio ffmpeg dnsmasq-base avahi-daemon libnss-mdns openssh-client; do
  dpkg -s "$p" >/dev/null 2>&1 || missing+=("$p")
done
if (( ${#missing[@]} )); then
  echo "install: installing ${missing[*]}"
  if ! sudo -n env DEBIAN_FRONTEND=noninteractive timeout 900 apt-get install -y --no-install-recommends "${missing[@]}" >/dev/null 2>&1; then
    sudo -n timeout 300 apt-get update >/dev/null 2>&1
    sudo -n env DEBIAN_FRONTEND=noninteractive timeout 900 apt-get install -y --no-install-recommends "${missing[@]}" >/dev/null 2>&1 || true
  fi
  if ! dpkg -s pigpiod python3-pigpio >/dev/null 2>&1 && [[ -f "$HERE/../debs/SHA256SUMS" ]]; then
    echo "install: no apt for pigpio, installing the vendored debs with dpkg -i"
    if (cd "$HERE/../debs" && sha256sum -c --quiet SHA256SUMS); then
      (cd "$HERE/../debs" && sudo -n dpkg -i libpigpio1_*.deb pigpiod_*.deb pigpio-tools_*.deb python3-pigpio_*.deb >/dev/null) || true
    else
      problem "vendored pigpio deb checksum mismatch"
    fi
  fi
  for p in "${missing[@]}"; do
    if dpkg -s "$p" >/dev/null 2>&1; then changed "package $p" "sudo apt-get remove $p"; else problem "package $p is not installed (no internet? join a network with internet and run install.sh again)"; fi
  done
fi
if dpkg -s pigpiod >/dev/null 2>&1 && ! { systemctl is-enabled --quiet pigpiod && systemctl is-active --quiet pigpiod; }; then
  # starting pigpiod never moves the motor: it only opens the GPIO daemon
  sudo -n systemctl enable --now pigpiod >/dev/null 2>&1 && changed "pigpiod enabled and running" "sudo systemctl disable --now pigpiod" \
    || problem "could not start pigpiod"
fi

# 2. services, helpers and hotspot names
# the two app units name the account and the code folder: fill in @USER@ and @APP@ first
RD="$UHOME/.froggy-units"; mkdir -p "$RD" || fail "could not make $RD"
for n in froggy-motor.service froggy-cam-hub.service; do
  sed -e "s|@USER@|$U|g" -e "s|@APP@|$APP|g" "$HERE/$n" > "$RD/$n" || fail "could not fill in $n"
done
put "$RD/froggy-motor.service" /etc/systemd/system/froggy-motor.service 644
put "$RD/froggy-cam-hub.service" /etc/systemd/system/froggy-cam-hub.service 644
put "$HERE/froggy-net-fallback.service" /etc/systemd/system/froggy-net-fallback.service 644
put "$HERE/froggy-net" /usr/local/sbin/froggy-net 755
put "$HERE/froggy-restart-if-idle" /usr/local/sbin/froggy-restart-if-idle 755
put "$HERE/froggy-dnsmasq.conf" /etc/NetworkManager/dnsmasq-shared.d/froggy.conf 644
[[ -n "$UNITS_CHANGED" ]] && sudo -n systemctl daemon-reload

# 3. network mode for boot: fallback (wait 45 s for a known Wi-Fi) or hotspot (always the froggy Wi-Fi)
NF=/etc/default/froggy-net
cur_mode="$(sed -n 's/^FROGGY_NET_MODE=//p' "$NF" 2>/dev/null | head -1)"
want_mode="${NET_MODE:-${cur_mode:-fallback}}"
if [[ "$cur_mode" != "$want_mode" || ! -f "$NF" ]]; then
  backup "$NF"
  printf '# froggy-net boot mode: fallback (hotspot only when no known Wi-Fi joins in 45 s) or hotspot (always)\nFROGGY_NET_MODE=%s\nFROGGY_NET_WAIT_S=45\n' "$want_mode" \
    | sudo -n tee "$NF" >/dev/null || fail "could not write $NF"
  changed "$NF FROGGY_NET_MODE=$want_mode (takes effect at the next boot)" "sudo cp -p $NF$BAK $NF (or edit the mode)"
fi

for u in froggy-motor froggy-cam-hub froggy-net-fallback; do
  if [[ "$(systemctl is-enabled "$u" 2>/dev/null)" != "enabled" ]]; then
    sudo -n systemctl enable "$u" >/dev/null 2>&1 || fail "could not enable $u"
    changed "systemctl enable $u (starts at boot)" "sudo systemctl disable $u"
  fi
done

# 4. Wi-Fi country: without one a fresh card keeps the radio soft-blocked and the hotspot cannot start
if command -v raspi-config >/dev/null 2>&1; then
  have="$(sudo -n raspi-config nonint get_wifi_country 2>/dev/null)"
  if [[ -n "$COUNTRY" && "$have" != "$COUNTRY" ]] || [[ -z "$have" ]]; then
    c="${COUNTRY:-US}"
    sudo -n raspi-config nonint do_wifi_country "$c" >/dev/null 2>&1 \
      && changed "Wi-Fi country $c (was ${have:-unset})" "sudo raspi-config nonint do_wifi_country ${have:-US}" \
      || problem "could not set the Wi-Fi country to $c"
  fi
else
  problem "raspi-config missing: set the Wi-Fi country by hand or the hotspot may not start"
fi

# 5. the name froggy.local (avahi host name; the machine's own hostname stays as it is)
AV=/etc/avahi/avahi-daemon.conf
if [[ -f "$AV" ]] && ! grep -qx 'host-name=froggy' "$AV"; then
  backup "$AV"
  if grep -qE '^#?host-name=' "$AV"; then
    sudo -n sed -i -E 's/^#?host-name=.*/host-name=froggy/' "$AV"
  else
    sudo -n sed -i -E 's/^\[server\]$/[server]\nhost-name=froggy/' "$AV"
  fi
  grep -qx 'host-name=froggy' "$AV" || fail "could not set host-name=froggy in $AV"
  # avahi only answers names; restarting it never touches the motor
  sudo -n systemctl restart avahi-daemon || problem "avahi-daemon restart failed"
  changed "$AV host-name=froggy (advertises froggy.local)" "sudo cp -p $AV$BAK $AV && sudo systemctl restart avahi-daemon"
fi

# 6. the hotspot profile (autoconnect off: only froggy-net turns it on)
KEPT="$APP/.hotspot-psk"
if [[ -n "$PSK_FILE" && -s "$PSK_FILE" && "$PSK_FILE" != "$KEPT" ]] && ! cmp -s "$PSK_FILE" "$KEPT"; then
  (umask 077; head -1 "$PSK_FILE" > "$KEPT") && changed "$KEPT (hotspot password kept for re-runs)" "rm $KEPT"
fi
if [[ ! -s "$KEPT" ]] && ! nmcli -t -f NAME connection show 2>/dev/null | grep -qx froggy-hotspot; then
  NEWPSK="froggy-$(tr -dc 'a-km-z2-9' </dev/urandom | head -c 8)"
  (umask 077; echo "$NEWPSK" > "$KEPT") || fail "could not write $KEPT"
  changed "$KEPT (NEW hotspot password: $NEWPSK , write it on the machine's label)" "rm $KEPT"
fi
if ! nmcli -t -f NAME connection show 2>/dev/null | grep -qx froggy-hotspot; then
  PSK="$(head -1 "$KEPT")"
  (( ${#PSK} >= 8 && ${#PSK} <= 63 )) || fail "the hotspot password must be 8 to 63 characters"
  sudo -n nmcli connection add type wifi ifname wlan0 con-name froggy-hotspot autoconnect no ssid froggy \
    802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel 6 802-11-wireless.ap-isolation 0 \
    ipv4.method shared ipv4.addresses 10.42.0.1/24 ipv6.method disabled \
    wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp wifi-sec.pmf 1 \
    wifi-sec.psk "$PSK" >/dev/null || fail "could not create the froggy-hotspot profile"
  unset PSK
  changed "NetworkManager profile froggy-hotspot (SSID froggy, WPA2, 10.42.0.1/24 shared, no client isolation, autoconnect no)" "sudo nmcli connection delete froggy-hotspot"
else
  # an older profile: make sure laptops may reach the camera Pi through it and that it never autoconnects
  iso="$(nmcli -g 802-11-wireless.ap-isolation connection show froggy-hotspot 2>/dev/null)"
  ac="$(nmcli -g connection.autoconnect connection show froggy-hotspot 2>/dev/null)"
  if [[ "$iso" != "0" && "$iso" != "no" ]]; then
    sudo -n nmcli connection modify froggy-hotspot 802-11-wireless.ap-isolation 0 \
      && changed "froggy-hotspot: client isolation off (was ${iso:-unset}; takes effect next time the hotspot starts)" "sudo nmcli connection modify froggy-hotspot 802-11-wireless.ap-isolation -1" \
      || problem "could not turn client isolation off on froggy-hotspot"
  fi
  if [[ "$ac" == "yes" ]]; then
    sudo -n nmcli connection modify froggy-hotspot connection.autoconnect no && changed "froggy-hotspot autoconnect no" "sudo nmcli connection modify froggy-hotspot connection.autoconnect yes"
  fi
fi

# 7. optional: the key that may only ping, set the clock on, or power off the camera Pi (page's Shut down button)
KEY="$UHOME/.ssh/froggy_zero_ed25519"
if [[ ! -f "$KEY" ]]; then
  mkdir -p "$UHOME/.ssh" && chmod 700 "$UHOME/.ssh"
  if [[ -f "$HERE/keys/froggy_zero_ed25519" ]]; then
    install -m 600 "$HERE/keys/froggy_zero_ed25519" "$KEY" && install -m 644 "$HERE/keys/froggy_zero_ed25519.pub" "$KEY.pub" \
      || fail "could not install the pre-made camera Pi key"
    changed "$KEY from pi/keys/ (pre-made pair)" "rm $KEY $KEY.pub"
  else
    ssh-keygen -q -t ed25519 -N "" -C froggy-motor-pi -f "$KEY" || fail "ssh-keygen failed"
    changed "$KEY and $KEY.pub (new key for the camera Pi's restricted command)" "rm $KEY $KEY.pub"
  fi
fi
KH="$UHOME/.ssh/known_hosts_froggy_zero"
if [[ -n "$ZHK_SCAN" ]]; then
  line="$(ssh-keyscan -T 5 -t ed25519 "$ZHK_SCAN" 2>/dev/null | awk '$2=="ssh-ed25519"{print "froggy-zero "$2" "$3; exit}')"
  if [[ -n "$line" ]]; then
    echo "$line" > "$APP/.zero-hostkey-scan.txt"; ZHK_FILE="$APP/.zero-hostkey-scan.txt"
  else
    problem "no ed25519 host key from $ZHK_SCAN (is the camera Pi on the froggy Wi-Fi?)"
  fi
fi
if [[ -n "$ZHK_FILE" && -s "$ZHK_FILE" ]] && ! cmp -s "$ZHK_FILE" "$KH"; then
  install -m 600 "$ZHK_FILE" "$KH" || fail "could not write $KH"
  changed "$KH (camera Pi host key as froggy-zero)" "rm $KH"
fi

# 8. trial video folder
if [[ ! -d "$APP/trials/video" ]]; then
  mkdir -p "$APP/trials/video" && changed "$APP/trials/video (new folder)" "rmdir $APP/trials/video (when empty)"
fi

# 9. start what is not running (never restart what is): a stopped motor service cannot be driving the motor
if [[ -n "$START" ]]; then
  if pgrep -u "$U" -f 'froggy_motor\.py (ui|ramp|speed|cl-test)' >/dev/null 2>&1 && ! systemctl is-active --quiet froggy-motor; then
    echo "not started: a froggy_motor.py started by hand is running; the services start at the next boot"
  else
    for u in froggy-motor froggy-cam-hub; do
      if ! systemctl is-active --quiet "$u"; then
        sudo -n systemctl start "$u" && changed "started $u (it was not running)" "sudo systemctl stop $u" || problem "could not start $u"
        # a service that was just started from stopped already runs the new code
        [[ "$u" == froggy-motor ]] && rm -f "$APP/.restart-needed"
      fi
    done
  fi
fi
if systemctl is-active --quiet froggy-motor && [[ -n "$UNITS_CHANGED" || -f "$APP/.restart-needed" ]]; then
  echo "restart needed: run froggy-restart-if-idle (it restarts only while the motor is idle)"
fi

# 10. checks the boot path needs (all from the card, none from the internet)
for b in /usr/bin/ffmpeg /usr/bin/python3 /usr/bin/nmcli; do [[ -x "$b" ]] || problem "$b missing"; done
systemctl is-enabled --quiet pigpiod 2>/dev/null || problem "pigpiod is not enabled at boot"
[[ -n "$(nmcli -t -f NAME connection show 2>/dev/null | grep -x froggy-hotspot)" ]] || problem "no froggy-hotspot profile"
if [[ -s "$KEPT" ]]; then echo "hotspot: SSID froggy, password in $KEPT, page at http://10.42.0.1/"; fi
# no control PIN by default: the page asks for one only when control_pin is set in motor.local.toml. A systemd
# drop-in under /etc/systemd/system/froggy-motor.service.d/ (e.g. Environment=FROGGY_CONTROL_PIN=) is never touched.
if grep -qE '^[[:space:]]*control_pin[[:space:]]*=[[:space:]]*"[^"]+"' "$APP/motor.local.toml" 2>/dev/null; then
  echo "control PIN: on (control_pin in $APP/motor.local.toml)"
else
  echo "control PIN: none (no control_pin set)"
fi
if [[ -n "$PROBLEMS" ]]; then echo "install: finished WITH PROBLEMS:$PROBLEMS" >&2; exit 1; fi
echo "install: done (boot network mode: $want_mode)"
