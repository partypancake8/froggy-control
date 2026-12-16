#!/bin/bash
# deploy.sh: copy the motor code to the bench Pi 3 B+ (froggy-pi3bplus) and make sure pigpio is
# installed and running.
# Idempotent. Works with no internet on the Pi: if apt cannot reach the archive, it installs the
# pigpio .debs vendored in ./debs (Raspberry Pi bookworm arm64, sha256-checked) with dpkg -i.
# The Pi 3 B+ card is Raspberry Pi OS Lite 64-bit trixie; if apt has no pigpio for trixie the
# bookworm debs are used (they only depend on libc6 and python3).
# Host: $FROGGY_HOST, else the first that answers on port 22 of: ~/.config/froggy/pi-host (optional), froggy.local,
# 10.42.0.1 (the machine's own Wi-Fi "froggy"), froggy-pi3bplus, then `froggy-motor --which-host` if that tool is on PATH.
# User: $FROGGY_PI_USER, else pi_user in motor.local.toml (the owner's untracked settings), else froggy. Works from any Mac or Linux machine with ssh, tar and python3; nothing here
# needs the original owner's Mac, Tailscale or campus Wi-Fi.
# Optional: FROGGY_NET_MODE=hotspot|fallback is passed to install.sh --net-mode (hotspot = the appliance for a site
# with no known Wi-Fi). Hotspot password file: $FROGGY_HOTSPOT_PSK_FILE, else ~/.config/froggy/hotspot-psk, else
# pi/hotspot-psk.txt; with none, install.sh keeps the Pi's own (or makes and prints a new one).
# Copies the code, motor.defaults.toml (and motor.local.toml when present), ui/ and pi/ only, into ~/froggy-motor on the Pi. The vendor PDFs and docs stay on the Mac.
# It runs pi/install.sh on the Pi (packages, boot services, froggy.local, hotspot profile, camera Pi key; idempotent;
# it NEVER restarts a running motor service) and, when the code changed, leaves .restart-needed. The running service
# picks the new code up only through `froggy-restart-if-idle` on the Pi, which refuses unless the motor is idle.
# The CL57T-V41 needs nothing new on the Pi: ALM and the encoder tap are plain GPIO inputs
# read through pigpio, and the RS232 tuning port is not used by this code.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
QUIET=""; [[ "${1:-}" == "--quiet" ]] && QUIET=1
say() { [[ -z "$QUIET" ]] && echo "$@"; return 0; }
HOST="${FROGGY_HOST:-}"
PIUSER="${FROGGY_PI_USER:-}"
if [[ -z "$PIUSER" && -f "$HERE/motor.local.toml" ]]; then
  PIUSER="$(sed -n -E 's/^[[:space:]]*pi_user[[:space:]]*=[[:space:]]*"([^"]*)".*/\1/p' "$HERE/motor.local.toml" | head -1)"
fi
PIUSER="${PIUSER:-froggy}"
[[ "$PIUSER" =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo "Invalid FROGGY_PI_USER (or pi_user in motor.local.toml): $PIUSER" >&2; exit 2; }
port22() {   # port22 <host>: true when tcp 22 answers within 3 s (python3: same on macOS and Linux)
  python3 -c 'import socket,sys; socket.create_connection((sys.argv[1], 22), 3).close()' "$1" >/dev/null 2>&1
}
if [[ -z "$HOST" ]]; then
  for h in "$(head -1 ~/.config/froggy/pi-host 2>/dev/null)" froggy.local 10.42.0.1 froggy-pi3bplus; do
    [[ -n "$h" ]] && port22 "$h" && { HOST="$h"; break; }
  done
fi
if [[ -z "$HOST" ]] && command -v froggy-motor >/dev/null 2>&1; then HOST="$(froggy-motor --which-host 2>/dev/null)"; fi
if [[ -z "$HOST" ]]; then
  echo "deploy: motor Pi unreachable (tried ~/.config/froggy/pi-host, froggy.local, 10.42.0.1, froggy-pi3bplus): join its Wi-Fi \"froggy\" or a network it is on, or set FROGGY_HOST" >&2
  exit 1
fi
SSH=(ssh -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -o ControlMaster=auto
     -o "ControlPath=/tmp/froggy-ssh-%C" -o ControlPersist=60 "$PIUSER@$HOST")
SCP=(scp -q -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -o "ControlPath=/tmp/froggy-ssh-%C")
"${SSH[@]}" true 2>/dev/null || { echo "deploy: ssh to $PIUSER@$HOST failed (ConnectTimeout 10)" >&2; exit 1; }
"${SSH[@]}" 'mkdir -p ~/froggy-motor/debs ~/froggy-motor/logs' || exit 1
# code, settings, ui/ (minus screenshots, tests, logs, caches) and pi/ in one tar stream; no temp folders
PARTS=(froggy_motor.py motor.defaults.toml)
[[ -f "$HERE/froggy_snaps.py" ]] && PARTS+=(froggy_snaps.py)     # frog gone pictures (Results view)
[[ -f "$HERE/motor.local.toml" ]] && PARTS+=(motor.local.toml)   # the owner's own settings, never in the repo
[[ -d "$HERE/ui" ]] && PARTS+=(ui)
[[ -d "$HERE/pi" ]] && PARTS+=(pi)
TAROPTS=(--exclude='ui/screenshots' --exclude='ui/test_ui.py' --exclude='ui/.api-server*.log' --exclude='__pycache__')
SHA=(shasum -a 256); command -v shasum >/dev/null 2>&1 || SHA=(sha256sum)
NEWHASH="$(cd "$HERE" && tar -cf - "${TAROPTS[@]}" "${PARTS[@]}" | "${SHA[@]}" | cut -c1-16)"
# macOS bsdtar: leave out Mac extended attributes and ._ files; GNU tar (Linux) has neither flag nor the problem
MACTAR=(); tar --version 2>/dev/null | grep -qi bsdtar && MACTAR=(--no-xattrs --no-mac-metadata)
(cd "$HERE" && COPYFILE_DISABLE=1 tar "${MACTAR[@]}" -cf - "${TAROPTS[@]}" "${PARTS[@]}") | \
  "${SSH[@]}" 'cd ~/froggy-motor && tar -xf - --no-same-owner 2>/dev/null' || { echo "deploy: copy failed" >&2; exit 1; }
# the boot services run the copied code at their next restart: mark it when the code changed
"${SSH[@]}" "cd ~/froggy-motor && if [ \"\$(cat .deployed-hash 2>/dev/null)\" != '$NEWHASH' ]; then echo '$NEWHASH' > .deployed-hash; touch .restart-needed; fi"
# hotspot password (mode 600 on both sides); optional, install.sh keeps or makes one on the Pi
PSKF="${FROGGY_HOTSPOT_PSK_FILE:-}"
[[ -z "$PSKF" && -s ~/.config/froggy/hotspot-psk ]] && PSKF=~/.config/froggy/hotspot-psk
[[ -z "$PSKF" && -s "$HERE/pi/hotspot-psk.txt" ]] && PSKF="$HERE/pi/hotspot-psk.txt"
if [[ -n "$PSKF" && -s "$PSKF" ]]; then
  "${SSH[@]}" 'umask 077; cat > ~/froggy-motor/.hotspot-psk' < "$PSKF" || { echo "deploy: hotspot password copy failed" >&2; exit 1; }
fi
"${SSH[@]}" 'dpkg -s pigpiod python3-pigpio >/dev/null 2>&1' || \
  "${SCP[@]}" "$HERE"/debs/*.deb "$HERE/debs/SHA256SUMS" "$PIUSER@$HOST:froggy-motor/debs/" || { echo "deploy: copy of debs failed" >&2; exit 1; }
say "deploy: code copied to $PIUSER@$HOST:~/froggy-motor/"
"${SSH[@]}" "QUIET='$QUIET' NET_MODE='${FROGGY_NET_MODE:-}' bash -s" <<'REMOTE'
set -u
say() { [[ -z "$QUIET" ]] && echo "$@"; return 0; }
cd ~/froggy-motor || exit 1
# packages (pigpio from apt or the vendored debs, ffmpeg, hotspot DHCP, froggy.local), boot services, hotspot profile,
# camera Pi key. Idempotent. It NEVER restarts a running froggy-motor: froggy-restart-if-idle does, only while idle.
args=(--hotspot-psk-file .hotspot-psk --zero-hostkey-file pi/zero-hostkey.txt)
[[ -n "$NET_MODE" ]] && args+=(--net-mode "$NET_MODE")
out="$(bash pi/install.sh "${args[@]}" 2>&1)"; irc=$?
echo "$out" | grep -E '^(changed|backup|warning|kept|restart needed|not started|hotspot):|install: finished' || true
(( irc == 0 )) || { echo "pi: install.sh reported problems (above)" >&2; exit 1; }
for i in 1 2 3 4 5 6 7 8 9 10; do systemctl is-active --quiet pigpiod && break; sleep 0.5; done
systemctl is-active --quiet pigpiod || { echo "pi: pigpiod not active" >&2; exit 1; }
if [[ -f .restart-needed ]]; then
  say "pi: new code is on the card; the running service uses it after: froggy-restart-if-idle (refuses unless the motor is idle)"
fi
# status prints the driver model and the live ALM / PEND levels, so a wrong alm_active_level
# or an unplugged ALM wire shows up right after a deploy
if [[ -z "$QUIET" ]]; then python3 froggy_motor.py status; fi
REMOTE
rc=$?
(( rc == 0 )) && say "deploy: ok"
exit $rc
