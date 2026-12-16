#!/bin/bash
# pi/test_appliance.sh: static and local checks of the appliance path (pi/ and ../deploy.sh). Runs on macOS or Linux
# with stock tools (bash, grep, awk, python3); touches no Pi and no network beyond 127.0.0.1. Exit 0 = all passed.
#   bash pi/test_appliance.sh
# Scratch files go to ${TMPDIR:-/tmp}/froggy-appliance-test/ (overwritten each run, never deleted by this script).
set -u
PI="$(cd "$(dirname "$0")" && pwd)"
TOP="$(cd "$PI/.." && pwd)"
T="${TMPDIR:-/tmp}/froggy-appliance-test"
mkdir -p "$T" || { echo "cannot make $T"; exit 2; }
PASS=0; FAIL=0
ok()  { PASS=$((PASS + 1)); echo "PASS  $*"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL  $*"; }

# ---------------------------------------------------------------- shell syntax
SCRIPTS=("$TOP/deploy.sh")
for f in "$PI"/*; do
  [[ -f "$f" ]] || continue
  case "$f" in *.service|*.py|*.txt|*.conf) continue ;; esac
  head -1 "$f" | grep -qE '^#!.*\b(ba)?sh\b' && SCRIPTS+=("$f")
done
for f in "${SCRIPTS[@]}"; do
  if out="$(bash -n "$f" 2>&1)"; then ok "bash -n $(basename "$f")"; else bad "bash -n $(basename "$f"): $out"; fi
done
(( ${#SCRIPTS[@]} >= 8 )) && ok "found ${#SCRIPTS[@]} shell scripts" || bad "expected at least 8 shell scripts, found ${#SCRIPTS[@]}"
if command -v shellcheck >/dev/null 2>&1; then
  for f in "${SCRIPTS[@]}"; do
    if out="$(shellcheck -S error "$f" 2>&1)"; then ok "shellcheck -S error $(basename "$f")"; else bad "shellcheck $(basename "$f"): $out"; fi
  done
else
  echo "note  shellcheck not installed: skipped"
fi

# ---------------------------------------------------------------- systemd units
UNITS=("$PI"/*.service "$PI"/cardsetup/*.service)
for u in "${UNITS[@]}"; do
  n="$(basename "$u")"
  msg="$(awk '
    BEGIN { sec=""; bad="" }
    /^[ \t]*#/ || /^[ \t]*$/ { next }
    /^\[.*\]$/ { sec=$0; seen[sec]=1; if (sec!="[Unit]" && sec!="[Service]" && sec!="[Install]") bad=bad" unknown section "sec; next }
    {
      if (sec=="") { bad=bad" line before any section: "$0; next }
      if ($0 !~ /^[A-Za-z][A-Za-z0-9]*=/) { bad=bad" not Key=Value: "$0; next }
      k=$0; sub(/=.*/, "", k); v=$0; sub(/^[^=]*=/, "", v); key[k]=v
      if (k ~ /^Exec/) {
        p=v; sub(/^[-@:+!]+/, "", p)
        if (p !~ /^\//) bad=bad" "k" not an absolute path"
        t=v; gsub(/\$\$/, "", t); if (t ~ /\$\(/) bad=bad" "k" has $( (write $$ in a unit)"
      }
      if (k=="Type" && v !~ /^(simple|exec|forking|oneshot|notify|dbus|idle)$/) bad=bad" bad Type "v
      if (k=="Restart" && v !~ /^(no|always|on-success|on-failure|on-abnormal|on-abort|on-watchdog)$/) bad=bad" bad Restart "v
      if (sec=="[Service]" && k=="StartLimitIntervalSec") bad=bad" StartLimitIntervalSec belongs in [Unit]"
    }
    END {
      if (!seen["[Unit]"]) bad=bad" no [Unit]"; if (!seen["[Service]"]) bad=bad" no [Service]"; if (!seen["[Install]"]) bad=bad" no [Install]"
      if (!("ExecStart" in key)) bad=bad" no ExecStart"; if (!("WantedBy" in key)) bad=bad" no WantedBy"
      if (!("Description" in key)) bad=bad" no Description"
      print bad
    }' "$u")"
  if [[ -z "$msg" ]]; then ok "unit syntax $n"; else bad "unit $n:$msg"; fi
  if command -v systemd-analyze >/dev/null 2>&1; then
    if out="$(systemd-analyze verify "$u" 2>&1 | grep -v -E 'not executable|No such file|Failed to|is not an executable|Unit .* not found|Command .* is not' )"; [[ -z "$out" ]]; then ok "systemd-analyze verify $n (missing-binary warnings ignored off the Pi)"; else echo "note  systemd-analyze $n: $out"; fi
  fi
done
(( ${#UNITS[@]} >= 5 )) && ok "found ${#UNITS[@]} units" || bad "expected at least 5 units, found ${#UNITS[@]}"

# ---------------------------------------------------------------- the camera relay
R="$PI/froggy-cam-relay.py"
if [[ -f "$R" ]]; then ok "camera relay source exists: pi/froggy-cam-relay.py"; else bad "pi/froggy-cam-relay.py missing"; fi
if out="$(PYTHONPYCACHEPREFIX="$T/pycache" python3 -m py_compile "$R" 2>&1)"; then ok "python3 -m py_compile froggy-cam-relay.py"; else bad "py_compile relay: $out"; fi
grep -q "RECONSTRUCTION" "$R" && ok "relay marked as a reconstruction" || bad "relay not marked as a reconstruction"
if grep -E '^(import|from) ' "$R" | grep -vqE '^import (collections|os|select|shlex|shutil|signal|socket|subprocess|sys|threading|time)$'; then
  bad "relay imports beyond the standard-library list: $(grep -E '^(import|from) ' "$R" | tr '\n' ' ')"
else ok "relay uses the Python standard library only"; fi
SAMPLE="$TOP/testdata/zero-sample.h264"
if [[ -f "$SAMPLE" ]]; then
  cat > "$T/pacer.py" <<'EOF'
import sys, time
d = open(sys.argv[1], "rb").read()
for _ in range(3):
    for i in range(0, len(d), 4000):
        sys.stdout.buffer.write(d[i:i+4000]); sys.stdout.buffer.flush(); time.sleep(0.018)
time.sleep(30)
EOF
  cat > "$T/relaytest.py" <<'EOF'
# start the relay on 127.0.0.1:18554 fed by the sample stream, connect 3 clients at different times, check each
# gets bytes that start with SPS (NAL type 7), then stop the relay
import os, socket, subprocess, sys, threading, time
relay, pacer, sample = sys.argv[1:4]
env = dict(os.environ, CAM_PORT="18554", CAM_CMD="%s %s %s" % (sys.executable, pacer, sample))
p = subprocess.Popen([sys.executable, "-I", relay], env=env, stderr=subprocess.DEVNULL)
res = {}
def cl(name, delay):
    time.sleep(delay)
    got = b""
    try:
        s = socket.create_connection(("127.0.0.1", 18554), timeout=5); t = time.time()
        while time.time() - t < 2.5:
            c = s.recv(65536)
            if not c: break
            got += c
        s.close()
    except OSError:
        pass
    res[name] = got
ts = [threading.Thread(target=cl, args=(n, d)) for n, d in (("a", 1.0), ("b", 1.7), ("c", 2.9))]
[t.start() for t in ts]; [t.join() for t in ts]
p.terminate(); p.wait(10)
okc = [n for n, g in res.items() if len(g) > 20000 and g[:4] == b"\x00\x00\x00\x01" and g[4] & 31 == 7]
print("%d/3 clients started at SPS with data (%s)" % (len(okc), ", ".join("%s=%d B" % (n, len(res.get(n, b""))) for n in "abc")))
sys.exit(0 if len(okc) == 3 else 1)
EOF
  if out="$(python3 -I "$T/relaytest.py" "$R" "$T/pacer.py" "$SAMPLE" 2>&1)"; then ok "relay serves 3 simultaneous clients, each from a keyframe: $out"; else bad "relay multi-client test: $out"; fi
else
  echo "note  testdata/zero-sample.h264 not found: relay stream test skipped"
fi

# ---------------------------------------------------------------- install scripts
I="$PI/install.sh"; Z="$PI/install-zero.sh"
pkgline="$(grep -E '^for p in .*; do' "$I" | head -1)"
for p in ffmpeg pigpiod python3-pigpio dnsmasq-base avahi-daemon libnss-mdns; do
  [[ "$pkgline" == *" $p "* ]] && ok "install.sh installs $p" || bad "install.sh does not install $p"
done
grep -q 'apt-get install' "$I" && ok "install.sh installs missing packages with apt-get" || bad "install.sh has no apt-get install"
if grep -vE '^\s*#' "$I" "$Z" | grep -qiE 'numpy|opencv'; then bad "install scripts pull detector packages (the detector runs on the laptop)"; else ok "no detector packages on the Pis (numpy/opencv not installed)"; fi
# every unit/helper in pi/ is installed by one of the install scripts, and every pi/ file they install exists
for f in "$PI"/*; do
  b="$(basename "$f")"
  case "$b" in README.txt|test_appliance.sh|install.sh|install-zero.sh|zero-hostkey.txt|hotspot-psk.txt) continue ;; esac
  [[ -d "$f" ]] && continue
  if grep -qF "$b" "$I" "$Z"; then ok "installed by a script: $b"; else bad "$b is not installed by install.sh or install-zero.sh"; fi
done
for ref in $(grep -ohE '\$HERE/[A-Za-z0-9._-]+' "$I" "$Z" | sort -u | sed 's#\$HERE/##'); do
  [[ "$ref" == keys || "$ref" == .. || "$ref" == hotspot-psk.txt ]] && continue
  [[ -e "$PI/$ref" ]] && ok "install script source exists: pi/$ref" || bad "install script refers to missing pi/$ref"
done
# units name no owner account: the installers fill in @USER@ (and @APP@) the way install.sh / install-zero.sh do
for n in froggy-motor.service froggy-cam-hub.service froggy-cam.service; do
  r="$(sed -e "s|@USER@|tester|g" -e "s|@APP@|/srv/froggy-motor|g" "$PI/$n")"
  if grep -q '@USER@' "$PI/$n" && ! grep -q '/home/' "$PI/$n" && [[ "$r" != *@USER@* && "$r" != *@APP@* ]]; then
    ok "unit $n names no account; installers fill in @USER@/@APP@"
  else bad "unit $n: fixed account or unfilled placeholder"; fi
done
grep -q 's|@USER@|$U|g' "$I" && grep -q 's|@APP@|$APP|g' "$I" && grep -q 's|@USER@|$U|g' "$Z" && ok "install.sh and install-zero.sh fill in the unit placeholders" || bad "an installer does not fill in @USER@/@APP@"
grep -q 'froggy-cam-relay.py' "$Z" && grep -q 'froggy-cam.service' "$Z" && ok "install-zero.sh installs the relay and froggy-cam.service" || bad "install-zero.sh does not install the relay"
grep -q -- '--replace-relay' "$Z" && ok "install-zero.sh keeps an existing different relay unless --replace-relay" || bad "install-zero.sh would overwrite the Pi's relay"

# ---------------------------------------------------------------- motor safety: nothing restarts the motor service
if grep -vE '^\s*#' "$I" "$TOP/deploy.sh" "$PI/froggy-net" | grep -qE 'systemctl[^#]*(restart|reload-or-restart|try-restart)[^#]*froggy-motor'; then
  bad "install.sh, deploy.sh or froggy-net restarts froggy-motor"
else ok "install.sh, deploy.sh and froggy-net never restart froggy-motor"; fi
grep -q 'phase.*idle' "$PI/froggy-restart-if-idle" && grep -q 'exit 3' "$PI/froggy-restart-if-idle" && ok "froggy-restart-if-idle refuses unless /api/status phase is idle" || bad "froggy-restart-if-idle has no idle gate"
grep -qE 'start "\$u"' "$I" && grep -q 'is-active --quiet "\$u"' "$I" && ok "install.sh starts only services that are not running" || bad "install.sh start step missing or unguarded"

# ---------------------------------------------------------------- owner independence
OWNER_RE='/Users/|pi-fresh|tskey-|tailscale up|35\.3\.[0-9]+\.[0-9]+|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|MWireless|eduroam|umich'
for f in "$PI"/* "$PI"/cardsetup/* "$TOP/deploy.sh"; do
  [[ -f "$f" ]] || continue
  b="$(basename "$f")"
  [[ "$b" == test_appliance.sh ]] && continue
  if [[ "$b" == README.txt ]]; then hits="$(grep -nE '/Users/|tskey-' "$f")"
  else hits="$(grep -vnE '^\s*#' "$f" | grep -E "$OWNER_RE")"; fi
  if [[ -n "$hits" ]]; then bad "owner-only or campus/Tailscale reference in $b: $(echo "$hits" | head -3 | tr '\n' ' ')"; else ok "no owner/campus/Tailscale dependency in $b"; fi
done
grep -q 'ap-isolation 0' "$I" && ok "hotspot: client isolation off (laptop reaches 10.42.0.2:8554)" || bad "hotspot profile does not turn client isolation off"
grep -q '10.42.0.1/24' "$I" && grep -q '10.42.0.2/24' "$Z" && grep -q 'ipv4.gateway 10.42.0.1' "$Z" && ok "addresses agree: motor Pi 10.42.0.1, camera Pi 10.42.0.2" || bad "hotspot addresses disagree"
grep -q 'autoconnect-priority 100' "$Z" && ok "camera Pi prefers the froggy Wi-Fi (priority 100)" || bad "camera Pi froggy profile is not top priority"
grep -q 'do_wifi_country' "$I" && grep -q 'do_wifi_country' "$Z" && ok "both installers set a Wi-Fi country (fresh cards keep the radio blocked without one)" || bad "Wi-Fi country not set by both installers"
grep -q 'StartLimitIntervalSec=0' "$PI/froggy-motor.service" && grep -q '8888' "$PI/froggy-motor.service" && ok "froggy-motor.service waits for pigpiod and never stops retrying" || bad "froggy-motor.service: pigpiod wait or retry limit missing"
[[ -s "$PI/README.txt" ]] && grep -q 'Raspberry Pi OS Lite' "$PI/README.txt" && ok "README.txt has the fresh-card build steps" || bad "README.txt missing build steps"

# ---------------------------------------------------------------- network helpers against a fake nmcli
cat > "$T/nmcli" <<'EOF'
#!/bin/bash
# fake nmcli: FAKE_STATE="connected MWireless" or "disconnected", FAKE_SCAN="froggy" (SSIDs, one per line)
case "$*" in
  *"device status"*) st="${FAKE_STATE:-disconnected}"; echo "wlan0:${st% *}:$( [[ "$st" == *" "* ]] && echo "${st#* }")"; echo "lo:unmanaged:" ;;
  *"NAME,TYPE,AUTOCONNECT connection show"*) printf 'froggy-hotspot:802-11-wireless:no\nLowWiFi:802-11-wireless:yes\nMWireless:802-11-wireless:yes\nwired:802-3-ethernet:yes\n' ;;
  *"-g 802-11-wireless.mode connection show froggy-hotspot"*) echo ap ;;
  *"-g 802-11-wireless.mode connection show"*) echo infrastructure ;;
  *"-g connection.autoconnect-priority connection show MWireless"*) echo 5 ;;
  *"-g connection.autoconnect-priority connection show"*) echo 0 ;;
  *"connection show"*) printf 'froggy-hotspot\nfroggy\nMWireless\n' ;;
  *"wifi list"*) printf '%s\n' "${FAKE_SCAN:-}" ;;
  *) echo "nmcli $*" >> "${FAKE_LOG:-/dev/null}" ;;
esac
EOF
chmod +x "$T/nmcli"
E=(env FROGGY_NET_NO_DEFAULTS=1 FROGGY_NET_DRY=1 FROGGY_NET_NMCLI="$T/nmcli")
out="$("${E[@]}" FROGGY_NET_MODE=hotspot FAKE_STATE="disconnected" bash "$PI/froggy-net" boot-fallback 2>&1)"
[[ "$out" == *"dry run: $T/nmcli -w 20 connection up froggy-hotspot"* ]] && ok "froggy-net mode hotspot: starts the hotspot at boot at once" || bad "froggy-net hotspot mode: $out"
out="$("${E[@]}" FROGGY_NET_MODE=fallback FROGGY_NET_WAIT_S=3 FAKE_STATE="connected MWireless" bash "$PI/froggy-net" boot-fallback 2>&1)"
[[ "$out" == *"joined a known Wi-Fi"* && "$out" != *"connection up"* ]] && ok "froggy-net mode fallback: no hotspot when a known Wi-Fi is joined" || bad "froggy-net fallback joined: $out"
out="$("${E[@]}" FROGGY_NET_MODE=fallback FROGGY_NET_WAIT_S=1 FAKE_STATE="disconnected" bash "$PI/froggy-net" boot-fallback 2>&1)"
[[ "$out" == *"connection up froggy-hotspot"* ]] && ok "froggy-net mode fallback: hotspot when nothing is joined" || bad "froggy-net fallback alone: $out"
out="$("${E[@]}" FAKE_STATE="disconnected" FAKE_SCAN="froggy" bash "$PI/froggy-zero-net" once 2>&1)"
[[ "$out" == *"connection up froggy"* ]] && ok "froggy-zero-net: joins froggy when it appears" || bad "froggy-zero-net join: $out"
out="$("${E[@]}" FAKE_STATE="disconnected" FAKE_SCAN="other" bash "$PI/froggy-zero-net" once 2>&1)"
[[ "$out" != *"connection up"* ]] && ok "froggy-zero-net: does nothing while froggy is out of range" || bad "froggy-zero-net idle: $out"
out="$("${E[@]}" FAKE_STATE="connected froggy" FAKE_SCAN="froggy" bash "$PI/froggy-zero-net" once 2>&1)"
[[ -z "$out" ]] && ok "froggy-zero-net: stays put when already on froggy" || bad "froggy-zero-net on froggy: $out"
out="$("${E[@]}" FAKE_STATE="connected froggy-hotspot" bash "$PI/froggy-net" revert 2>&1)"
[[ "$out" == *"connection down froggy-hotspot"* && "$out" == *"connection up MWireless"* && "$out" != *"device connect"* && "$out" != *"connection up froggy-hotspot"* ]] \
  && ok "froggy-net revert: hotspot down, then the best saved client Wi-Fi by name (never device connect)" || bad "froggy-net revert: $out"
# froggy-zero-net backoff: a fake nmcli whose join always fails, run in a loop of 4 passes
cat > "$T/nmcli-fail" <<'EOF2'
#!/bin/bash
case "$*" in
  *"device status"*) echo "wlan0:connected:campus" ;;
  *"wifi list"*) echo froggy ;;
  *"connection up"*) echo "nmcli $*" >> "${FAKE_LOG:-/dev/null}"; exit 4 ;;
esac
EOF2
chmod +x "$T/nmcli-fail"; : > "$T/join.log"
out="$(env FROGGY_NET_NMCLI="$T/nmcli-fail" FAKE_LOG="$T/join.log" FROGGY_ZERO_NET_LOG="$T/zero-net.log" FROGGY_ZERO_NET_EVERY_S=0 \
  FROGGY_ZERO_NET_LOOPS=6 FROGGY_ZERO_NET_SCAN_EVERY_S=0 bash "$PI/froggy-zero-net" run 2>&1)"
n="$(grep -c 'connection up' "$T/join.log")"
[[ "$n" == 3 && "$out" == *"failed 3 times in a row: leaving it alone for 300 s"* ]] \
  && ok "froggy-zero-net: after 3 failed joins it leaves froggy alone for 5 minutes" || bad "froggy-zero-net backoff: $n joins, $out"
grep -q "leaving it alone" "$T/zero-net.log" && ok "froggy-zero-net: its lines also go to a log file that survives power loss" || bad "froggy-zero-net log file not written"
# froggy-zero-net join: the froggy network in wpa_supplicant is narrowed to WPA-PSK (the Zero W rejects PSK-SHA256)
cat > "$T/nmcli-ok" <<'EOF2'
#!/bin/bash
case "$*" in
  *"device status"*) echo "wlan0:disconnected:" ;;
  *"wifi list"*) echo froggy ;;
  *"connection up"*) echo "nmcli $*" >> "${FAKE_LOG:-/dev/null}"; sleep 1 ;;
esac
EOF2
cat > "$T/wpa_cli" <<'EOF2'
#!/bin/bash
case "$*" in
  *list_networks*) printf 'network id / ssid / bssid / flags\n0\tfroggy\tany\t[CURRENT]\n' ;;
  *"get_network 0 key_mgmt"*) echo "WPA-PSK WPA-PSK-SHA256 FT-PSK" ;;
  *"set_network 0 key_mgmt WPA-PSK"*) echo "wpa_cli $*" >> "${FAKE_LOG:-/dev/null}"; echo OK ;;
  *) echo FAIL ;;
esac
EOF2
chmod +x "$T/nmcli-ok" "$T/wpa_cli"; : > "$T/join2.log"
out="$(env FROGGY_NET_NMCLI="$T/nmcli-ok" FROGGY_NET_WPACLI="$T/wpa_cli" FAKE_LOG="$T/join2.log" FROGGY_ZERO_NET_LOG="$T/zero-net.log" \
  bash "$PI/froggy-zero-net" once 2>&1)"
grep -q "set_network 0 key_mgmt WPA-PSK" "$T/join2.log" && grep -q "connection up froggy" "$T/join2.log" && [[ "$out" == *"narrowed"* && "$out" == *"joined froggy"* ]] \
  && ok "froggy-zero-net: the join narrows the froggy key types to WPA-PSK (Zero W firmware rejects PSK-SHA256)" || bad "froggy-zero-net narrow: $out $(cat "$T/join2.log")"
grep -q 'con-name froggy ssid froggy autoconnect no' "$Z" && grep -q 'connection.autoconnect no' "$Z" \
  && ok "camera Pi froggy profile does not autoconnect (NetworkManager's own join is rejected by the Zero W)" || bad "install-zero.sh: froggy profile still autoconnects"
# froggy-restart-if-idle: the verdict for status samples, against a tiny local status server
cat > "$T/status.py" <<'EOF2'
import http.server, json, sys
body = json.dumps(json.loads(sys.argv[1])).encode()
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
s = http.server.HTTPServer(("127.0.0.1", 0), H); print(s.server_port, flush=True); s.handle_request(); s.handle_request()
EOF2
verdict() {
  local port pid out
  python3 "$T/status.py" "$1" > "$T/port.txt" & pid=$!
  for _ in 1 2 3 4 5 6 7 8 9 10; do [[ -s "$T/port.txt" ]] && break; sleep 0.2; done
  port="$(head -1 "$T/port.txt")"
  out="$(FROGGY_STATUS_URL="http://127.0.0.1:$port/api/status" FROGGY_RESTART_FORCE_SERVICE=1 bash "$PI/froggy-restart-if-idle" --check 2>&1)"
  kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; : > "$T/port.txt"
  echo "$out"
}
v="$(verdict '{"phase":"estop","rpm_cmd":0,"step_hz":0,"enabled":false,"ena_wired":true}')"
[[ "$v" == *"a restart is allowed"* ]] && ok "froggy-restart-if-idle: a latched e-stop at zero speed with the driver off may restart" || bad "restart-if-idle latched e-stop: $v"
v="$(verdict '{"phase":"estop","rpm_cmd":120.5,"step_hz":4000,"enabled":true,"ena_wired":true}')"
[[ "$v" == *REFUSED* ]] && ok "froggy-restart-if-idle: refuses during the e-stop ramp down" || bad "restart-if-idle e-stop ramp: $v"
v="$(verdict '{"phase":"hold","rpm_cmd":300,"step_hz":9000,"enabled":true,"ena_wired":true}')"
[[ "$v" == *REFUSED* ]] && ok "froggy-restart-if-idle: refuses while spinning" || bad "restart-if-idle spinning: $v"

# ---------------------------------------------------------------- card setup (pi/cardsetup: written to a card by the app)
C="$PI/cardsetup"
for f in froggy-setup-run froggy-fixup froggy-link; do
  if [[ ! -f "$C/$f" ]]; then bad "cardsetup/$f missing"; continue; fi
  if out="$(bash -n "$C/$f" 2>&1)"; then ok "bash -n cardsetup/$f"; else bad "bash -n cardsetup/$f: $out"; fi
  if command -v shellcheck >/dev/null 2>&1; then
    if out="$(shellcheck -S error "$C/$f" 2>&1)"; then ok "shellcheck -S error cardsetup/$f"; else bad "shellcheck cardsetup/$f: $out"; fi
  fi
done
grep -q 'systemd.run=/boot/firmware/froggy-setup/run.sh' "$C/froggy-setup-run" \
  && grep -q 'systemd.run=/boot/firmware/froggy-setup/run.sh' "$TOP/app/froggy_card.py" \
  && ok "the app's cmdline.txt hook and run.sh agree on the path" || bad "cmdline.txt hook path differs between the app and run.sh"
# run.sh takes the hook out BEFORE the fix-up runs, and always exits 0 (systemd then reboots into the normal system)
hl="$(grep -n 'strip_hook "\$BOOT/cmdline.txt"' "$C/froggy-setup-run" | head -1 | cut -d: -f1)"
fl="$(grep -n 'fixup.sh' "$C/froggy-setup-run" | grep -v '^[0-9]*:#' | head -1 | cut -d: -f1)"
[[ -n "$hl" && -n "$fl" && "$hl" -lt "$fl" ]] && ok "run.sh removes the hook before the fix-up runs" || bad "run.sh: hook removal is not before the fix-up"
[[ "$(grep -vE '^\s*#' "$C/froggy-setup-run" | grep -cE '^exit 0$')" == 1 ]] && ok "run.sh always exits 0" || bad "run.sh does not end with exit 0"
# no secret ever printed or logged: the password variable never goes to log/echo/step
hits="$(grep -nE '^\s*(log|echo|step)\b[^#]*\$\{?PSK' "$C/froggy-fixup" "$C/froggy-link")"
[[ -z "$hits" ]] && ok "the Wi-Fi password is never logged by the card setup" || bad "a log line prints the password: $hits"
grep -q 'line="${line//"$PSK"/\[hidden\]}"' "$C/froggy-link" && ok "froggy-link hides the password in any log line" || bad "froggy-link log has no password filter"
# the three ways: plain WPA2-PSK, CCMP, PMF off (the Zero W rejects PSK-SHA256), then open
grep -q 'pmf=1' "$C/froggy-fixup" && grep -q 'key-mgmt=wpa-psk' "$C/froggy-fixup" && grep -q 'pairwise=ccmp;' "$C/froggy-fixup" \
  && ok "way 1: hotspot profile plain WPA2-PSK, CCMP, PMF off" || bad "way 1 profile is not plain WPA2-PSK"
grep -q 'key_mgmt=WPA-PSK\\n  proto=RSN\\n  pairwise=CCMP\\n  group=CCMP\\n  ieee80211w=0' "$C/froggy-link" \
  && ok "way 2: own access point key_mgmt WPA-PSK only, RSN, CCMP, ieee80211w=0" || bad "way 2 settings changed"
grep -q 'key_mgmt=NONE' "$C/froggy-link" && grep -q 'dhcp-host=' "$C/froggy-link" && ok "way 3: open network with known laptops first" || bad "way 3 missing"
grep -q 'set_network "\$id" key_mgmt WPA-PSK' "$C/froggy-link" && ok "PSK-SHA256 narrowed with wpa_cli for way 1 joins" || bad "no key type narrowing"
# the shared timetable: both roles compute the same way for the same uptime
printf 'ROLE=motor\nT0_S=60\nSLOT_S=240\nCYCLES=2\n' > "$T/link-motor.conf"
printf 'ROLE=camera\nT0_S=60\nSLOT_S=240\nCYCLES=2\n' > "$T/link-camera.conf"
mkdir -p "$T/link-state-m" "$T/link-state-c" "$T/link-run"
seq_m=""; seq_c=""
for u in 0 61 300 540 780 1020 1260 1500 2000; do
  seq_m="$seq_m $(FROGGY_LINK_CONF="$T/link-motor.conf" FROGGY_LINK_STATE="$T/link-state-m" FROGGY_LINK_RUN="$T/link-run" FROGGY_BOOT="$T/noboot" bash "$C/froggy-link" schedule "$u" | cut -d' ' -f1)"
  seq_c="$seq_c $(FROGGY_LINK_CONF="$T/link-camera.conf" FROGGY_LINK_STATE="$T/link-state-c" FROGGY_LINK_RUN="$T/link-run" FROGGY_BOOT="$T/noboot" bash "$C/froggy-link" schedule "$u" | cut -d' ' -f1)"
done
[[ "$seq_m" == " 1 1 2 3 1 2 3 1 1" && "$seq_c" == "$seq_m" ]] && ok "shared timetable: both Pis walk ways 1 2 3 1 2 3 on the same slots" || bad "timetable: motor$seq_m camera$seq_c"
# the removals are generic (no network names): every Wi-Fi profile, Tailscale, the phone-home, old keys, passwords
grep -q "type=(wifi|802-11-wireless)" "$C/froggy-fixup" && ok "fix-up removes every Wi-Fi profile by type, not by name" || bad "Wi-Fi removal not generic"
grep -q 'tailscaled.service' "$C/froggy-fixup" && grep -q 'var/lib/tailscale' "$C/froggy-fixup" && ok "fix-up turns Tailscale off and deletes its state" || bad "Tailscale removal missing"
grep -q -- '-L "\$name"' "$C/froggy-fixup" && ok "fix-up locks every login password (usermod -L)" || bad "password lock missing"
grep -q 'froggy-motor.bak-\|APP.bak-' "$C/froggy-fixup" && ok "fix-up keeps the old motor folder as a dated backup" || bad "no backup of the old motor folder"
grep -vE '^\s*#' "$C/froggy-fixup" | grep -qE 'restart[^#]*froggy-motor' && bad "fix-up restarts froggy-motor" || ok "fix-up never restarts froggy-motor (it runs before the services start)"
for u in froggy-link.service froggy-setup-www.service; do
  grep -q "$u" "$C/froggy-fixup" && ok "fix-up installs $u" || bad "fix-up does not install $u"
done
grep -q 'directory /var/lib/froggy-setup/public' "$C/froggy-setup-www.service" && grep -q 'User=nobody' "$C/froggy-setup-www.service" \
  && ok "status page serves only the public folder, as nobody" || bad "status page serves more than the public folder"

echo
echo "test_appliance: $PASS passed, $FAIL failed"
(( FAIL == 0 ))
