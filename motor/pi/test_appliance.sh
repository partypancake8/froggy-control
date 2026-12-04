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
UNITS=("$PI"/*.service)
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
for f in "$PI"/* "$TOP/deploy.sh"; do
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

echo
echo "test_appliance: $PASS passed, $FAIL failed"
(( FAIL == 0 ))
