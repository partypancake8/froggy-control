"""The card setup's boot-time scripts (motor/pi/cardsetup) against a fake Pi: a folder standing for the root file
system, another for the boot partition, and fake systemctl, usermod, nmcli, wpa_cli, wpa_supplicant, ip, dnsmasq,
iw and ss. No Pi, no card, no radio. Needs bash (Linux, macOS, Git Bash)."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
CS = ROOT / "motor" / "pi" / "cardsetup"
sys.path.insert(0, str(ROOT / "motor" / "app"))
sys.path.insert(0, str(ROOT / "motor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakecard  # noqa: E402
import froggy_card as fc  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="needs bash on a POSIX system")

MAC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOLDMACKEYOLDMACKEYOLDMACKEYOLDMACKEYOLDMA owner@mac"
MOTOR_RESTRICTED = ('restrict,command="/usr/local/bin/froggy-zero-remote" ssh-ed25519 '
                    'AAAAC3NzaC1lZDI1NTE5AAAAIOLDMOTORKEYOLDMOTORKEYOLDMOTORKEYOLDMOTORK froggy-motor-pi')


def _tool(d, name, body):
    p = d / name
    p.write_text("#!/bin/bash\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(p)


@pytest.fixture
def pi(tmp_path):
    """A fake Pi: root/ (system files), boot/ (the FAT partition), bin/ (fake tools logging to calls.log)."""
    r, b, t = tmp_path / "root", tmp_path / "boot", tmp_path / "bin"
    for d in (r, b, t):
        d.mkdir()
    calls = tmp_path / "calls.log"
    log = 'echo "$(basename "$0") $*" >> "%s"' % calls
    env = dict(os.environ, FROGGY_ROOT=str(r), FROGGY_BOOT=str(b), FROGGY_TIMEOUT="no-such-timeout-tool",
               FROGGY_SYSTEMCTL=_tool(t, "systemctl", log + "\nexit 0"),
               FROGGY_USERMOD=_tool(t, "usermod", log + "\nexit 0"),
               FROGGY_CHOWN=_tool(t, "chown", "exit 0"),
               FROGGY_DPKG=_tool(t, "dpkg", log + '\n[[ "$*" == *"-s pigpiod"* ]] && exit 0\nexit 1'))
    (r / "proc").mkdir()
    (r / "proc" / "uptime").write_text("42.17 80.0\n")
    (r / "etc").mkdir()
    (r / "etc" / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n"
                                      "swyr:x:1000:1000:,,,:/home/swyr:/bin/bash\n"
                                      "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n")
    (r / "etc" / "hostname").write_text("froggy-test\n")
    nm = r / "etc" / "NetworkManager" / "system-connections"
    nm.mkdir(parents=True)
    (nm / "campus.nmconnection").write_text("[connection]\nid=campus\ntype=wifi\n[802-1x]\npassword=PLACEHOLDERPW\n")
    (nm / "phone.nmconnection").write_text("[connection]\nid=phone\ntype=802-11-wireless\n[wifi-security]\npsk=x1234567\n")
    (nm / "Wired.nmconnection").write_text("[connection]\nid=Wired\ntype=ethernet\n")
    (r / "etc" / "netplan").mkdir()
    (r / "etc" / "netplan" / "50-cloud-init.yaml").write_text("network:\n  wifis:\n    wlan0:\n      access-points: {}\n")
    (r / "etc" / "cloud").mkdir()
    inst = r / "var" / "lib" / "cloud" / "instances" / "abc"
    inst.mkdir(parents=True)
    (inst / "user-data.txt").write_text("passwd: $6$PLACEHOLDER\n")
    ts = r / "var" / "lib" / "tailscale"
    ts.mkdir(parents=True)
    (ts / "tailscaled.state").write_text("{\"secret\": 1}\n")
    sysd = r / "etc" / "systemd" / "system"
    (sysd / "multi-user.target.wants").mkdir(parents=True)
    (sysd / "timers.target.wants").mkdir(parents=True)
    for u in ("froggy-tailscale.service", "froggy-phonehome.service", "froggy-phonehome.timer"):
        (sysd / u).write_text("[Unit]\n")
    os.symlink(str(sysd / "froggy-phonehome.timer"), str(sysd / "timers.target.wants" / "froggy-phonehome.timer"))
    os.symlink(str(sysd / "froggy-tailscale.service"), str(sysd / "multi-user.target.wants" / "froggy-tailscale.service"))
    (r / "usr" / "local" / "bin").mkdir(parents=True)
    (r / "usr" / "local" / "bin" / "froggy-phonehome").write_text("#!/bin/sh\n")
    home = r / "home" / "swyr"
    (home / ".ssh").mkdir(parents=True)
    (home / ".bash_history").write_text("sudo tailscale up --authkey tskey-PLACEHOLDER\n")
    (r / "etc" / "avahi").mkdir()
    (r / "etc" / "avahi" / "avahi-daemon.conf").write_text("[server]\n#host-name=foo\nuse-ipv4=yes\n")
    (r / "var" / "lib" / "systemd" / "rfkill").mkdir(parents=True)
    (r / "var" / "lib" / "systemd" / "rfkill" / "platform-3f300000.mmcnr:wlan").write_text("1\n")

    class P:
        pass
    p = P()
    p.root, p.boot, p.bin, p.calls, p.env, p.tmp, p.home, p.sysd, p.nm = r, b, t, calls, env, tmp_path, home, sysd, nm
    return p


def _prepare(pi, role, data):
    fakecard.make(str(pi.boot), role, leftovers=True)
    return fc.prepare_card(str(pi.boot), role=role, data_dir=str(data), known_macs=["aa:bb:cc:dd:ee:01"])


def _run_setup(pi):
    r = subprocess.run(["bash", str(pi.boot / "froggy-setup" / "run.sh")], env=pi.env, capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads((pi.boot / "froggy-setup" / "fixup.json").read_text())


def _all_text(folder):
    out = []
    for p in Path(folder).rglob("*"):
        if p.is_file() and not p.name.endswith(".tar"):
            out.append((p, p.read_bytes().decode("utf-8", "replace")))
    return out


def _motor_old_folder(pi):
    app = pi.home / "froggy-motor"
    (app / "trials" / "video").mkdir(parents=True)
    (app / "trials" / "t1.json").write_text("{}")
    (app / "motor.toml").write_text('control_pin = "PLACEHOLDER-PIN"\n')
    (app / "froggy_motor.py").write_text("# old\n")
    (pi.home / ".ssh" / "authorized_keys").write_text(MAC_KEY + "\n")
    (pi.sysd / "froggy-motor.service.d").mkdir()
    (pi.sysd / "froggy-motor.service.d" / "pin.conf").write_text("[Service]\nEnvironment=FROGGY_CONTROL_PIN=PLACEHOLDER\n")


def test_motor_fixup_end_to_end(pi):
    data = pi.tmp / "appdata"
    _motor_old_folder(pi)
    rec = _prepare(pi, "motor", data)
    sec = fc.rig_secrets(str(data))
    st = _run_setup(pi)
    assert st["result"] == "done", st
    assert st["role"] == "motor" and st["setup_id"] == rec["setup_id"]
    names = [s["name"] for s in st["steps"]]
    for n in ("config", "user", "wifi-profiles-removed", "tailscale-removed", "phonehome-removed", "ssh-keys",
              "passwords-locked", "wifi-country", "software", "units", "network-profiles", "avahi", "link-service",
              "status-server", "secrets-off-card"):
        assert n in names, n
    # the hook is gone, the rest of cmdline.txt kept, the Wi-Fi country there once
    cl = (pi.boot / "cmdline.txt").read_text().split()
    assert not [t for t in cl if t.startswith("systemd.")]
    assert cl[:4] == fakecard.CMDLINE.split()[:4] and cl.count("cfg80211.ieee80211_regdom=US") == 1
    # removals: every Wi-Fi profile but ours, Tailscale, phone-home, the old key, cloud-init copies, history
    left = sorted(p.name for p in pi.nm.iterdir())
    assert left == ["Wired.nmconnection", "froggy-eth.nmconnection", "froggy-hotspot.nmconnection"]
    assert not list((pi.root / "var" / "lib" / "tailscale").iterdir())
    assert os.readlink(str(pi.sysd / "tailscaled.service")) == "/dev/null"
    assert not (pi.sysd / "froggy-tailscale.service").exists()
    assert not (pi.sysd / "timers.target.wants" / "froggy-phonehome.timer").exists()
    assert not (pi.root / "usr" / "local" / "bin" / "froggy-phonehome").exists()
    assert not (pi.root / "etc" / "netplan" / "50-cloud-init.yaml").exists()
    assert (pi.root / "etc" / "cloud" / "cloud-init.disabled").exists()
    assert not (pi.root / "var" / "lib" / "cloud" / "instances" / "abc" / "user-data.txt").exists()
    assert (pi.home / ".bash_history").read_text() == ""
    ak = (pi.home / ".ssh" / "authorized_keys").read_text().splitlines()
    assert ak == [" ".join(sec["app_pub"].split()[:2]) + " froggy-app"]
    assert "usermod -R %s -L swyr" % pi.root in pi.calls.read_text()
    assert (pi.root / "etc" / "ssh" / "sshd_config.d" / "10-froggy.conf").read_text().count("PasswordAuthentication no")
    # the hotspot: plain WPA2-PSK, CCMP, PMF off, root only
    hs = pi.nm / "froggy-hotspot.nmconnection"
    t = hs.read_text()
    for line in ("key-mgmt=wpa-psk", "proto=rsn;", "pairwise=ccmp;", "group=ccmp;", "pmf=1", "ssid=froggy",
                 "autoconnect=false", "address1=10.42.0.1/24"):
        assert line in t.splitlines(), line
    assert "sha256" not in t.lower() and "psk=" + sec["psk"] in t
    assert stat.S_IMODE(hs.stat().st_mode) == 0o600
    assert "method=link-local" in (pi.nm / "froggy-eth.nmconnection").read_text()
    assert "host-name=froggy" in (pi.root / "etc" / "avahi" / "avahi-daemon.conf").read_text().splitlines()
    # the software: new folder from the repo, the old one kept beside it, trials moved over, no PIN anywhere
    app = pi.home / "froggy-motor"
    assert (app / "froggy_motor.py").read_text() != "# old\n" and (app / "motor.defaults.toml").exists()
    baks = [p for p in pi.home.iterdir() if p.name.startswith("froggy-motor.bak-")]
    assert len(baks) == 1 and (baks[0] / "motor.toml").exists()
    assert (app / "trials" / "t1.json").exists()
    assert not (app / "motor.toml").exists() and "control_pin" not in (app / "motor.local.toml").read_text()
    assert 'drum_camera = ["tcp://10.42.0.2:8554"]' in (app / "motor.local.toml").read_text()
    assert not (pi.sysd / "froggy-motor.service.d" / "pin.conf").exists()
    unit = (pi.sysd / "froggy-motor.service").read_text()
    assert "User=swyr" in unit and "@APP@" not in unit and str(app).replace(str(pi.root), "") in unit
    assert (pi.sysd / "multi-user.target.wants" / "froggy-motor.service").is_symlink()
    assert (pi.sysd / "multi-user.target.wants" / "froggy-link.service").is_symlink()
    assert (pi.sysd / "multi-user.target.wants" / "froggy-setup-www.service").is_symlink()
    assert (pi.home / ".ssh" / "froggy_zero_ed25519").exists()
    # the password: in root-only files on the Pi, nowhere on the boot partition or in the public status folder
    lk = pi.root / "var" / "lib" / "froggy-setup" / "link.conf"
    assert stat.S_IMODE(lk.stat().st_mode) == 0o600 and "PSK=" + sec["psk"] in lk.read_text()
    assert not (pi.boot / "froggy-setup" / "wifi.psk").exists() and not (pi.boot / "froggy-setup" / "zero_key").exists()
    for folder in (pi.boot, pi.root / "var" / "lib" / "froggy-setup" / "public"):
        for p, text in _all_text(folder):
            assert sec["psk"] not in text, p
            assert "BEGIN OPENSSH " + "PRIVATE" not in text, p
    status = (pi.boot / "froggy-setup" / "status.txt").read_text()
    assert status.startswith("Froggy card setup (motor Pi): DONE")
    assert json.loads((pi.root / "var" / "lib" / "froggy-setup" / "public" / "fixup.json").read_text())["result"] == "done"
    log = (pi.boot / "froggy-setup" / "log.txt").read_text()
    assert "hook removed from cmdline.txt" in log and "STEP software: ok" in log


def test_camera_fixup_keeps_the_motor_pis_shutdown_key(pi):
    data = pi.tmp / "appdata"
    (pi.home / ".ssh" / "authorized_keys").write_text(MAC_KEY + "\n" + MOTOR_RESTRICTED + "\n")
    _prepare(pi, "camera", data)
    sec = fc.rig_secrets(str(data))
    st = _run_setup(pi)
    assert st["result"] == "done", st
    ak = (pi.home / ".ssh" / "authorized_keys").read_text()
    assert MAC_KEY.split()[1] not in ak
    assert MOTOR_RESTRICTED in ak                                    # the existing Shut down key stays
    assert sec["zero_pub"].split()[1] in ak                          # and the new one from this setup
    assert ak.count('command="/usr/local/bin/froggy-zero-remote"') == 2
    assert sorted(p.name for p in pi.nm.iterdir()) == ["Wired.nmconnection", "froggy-open.nmconnection",
                                                       "froggy.nmconnection"]
    cli = (pi.nm / "froggy.nmconnection").read_text()
    assert "address1=10.42.0.2/24,10.42.0.1" in cli and "pmf=1" in cli and "autoconnect=false" in cli
    assert "wifi-security" not in (pi.nm / "froggy-open.nmconnection").read_text()
    assert (pi.root / "usr" / "local" / "bin" / "froggy-cam-relay.py").exists()
    unit = (pi.sysd / "froggy-cam.service").read_text()
    assert "User=swyr" in unit and "@USER@" not in unit
    assert (pi.sysd / "multi-user.target.wants" / "froggy-cam.service").is_symlink()
    assert not (pi.boot / "froggy-setup" / "wifi.psk").exists()


def test_fixup_reports_the_failed_step_and_never_leaves_the_password(pi):
    data = pi.tmp / "appdata"
    _motor_old_folder(pi)
    _prepare(pi, "motor", data)
    with open(pi.boot / "froggy-setup" / "software.tar", "ab") as f:      # a damaged copy on the card
        f.write(b"x")
    st = _run_setup(pi)
    assert st["result"] == "failed" and st["failed_step"] == "software"
    assert "checksum" in st["failed_detail"]
    assert (pi.home / "froggy-motor" / "froggy_motor.py").read_text() == "# old\n"    # the old software untouched
    assert "NOT DONE" in (pi.boot / "froggy-setup" / "status.txt").read_text()
    assert not (pi.boot / "froggy-setup" / "wifi.psk").exists()


def test_fixup_without_settings_fails_cleanly(pi):
    fakecard.make(str(pi.boot), "motor")
    s = pi.boot / "froggy-setup"
    s.mkdir()
    for dst, name in fc.PAYLOAD.items():
        shutil.copy(str(CS / name), str(s / dst))
    r = subprocess.run(["bash", str(s / "fixup.sh")], env=pi.env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0
    st = json.loads((s / "fixup.json").read_text())
    assert st["result"] == "failed" and st["failed_step"] == "config"
    assert (pi.nm / "campus.nmconnection").exists()          # nothing removed before the settings were good


def test_run_sh_strips_only_its_own_words(tmp_path):
    b = tmp_path / "boot"
    (b / "froggy-setup").mkdir(parents=True)
    (b / "cmdline.txt").write_text("console=tty1 root=PARTUUID=x-02 rootwait quiet " + " ".join(fc.HOOK_TOKENS) + "\n")
    (b / "froggy-setup" / "fixup.sh").write_text("echo fixup ran; exit 3\n")
    shutil.copy(str(CS / "froggy-setup-run"), str(b / "froggy-setup" / "run.sh"))
    env = dict(os.environ, FROGGY_BOOT=str(b), FROGGY_TIMEOUT="no-such-tool")
    r = subprocess.run(["bash", str(b / "froggy-setup" / "run.sh")], env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0
    assert (b / "cmdline.txt").read_text() == "console=tty1 root=PARTUUID=x-02 rootwait quiet\n"
    log = (b / "froggy-setup" / "log.txt").read_text()
    assert "fixup ran" in log and "fix-up exit 3" in log


# ------------------------------------------------------------------ froggy-link: the three ways and the timetable
@pytest.fixture
def link(tmp_path):
    t = tmp_path / "bin"
    t.mkdir()
    st = tmp_path / "state"
    st.mkdir()
    run = tmp_path / "run"
    calls = tmp_path / "calls.log"
    up = tmp_path / "uptime"
    up.write_text("10.0 1.0\n")
    log = 'echo "$(basename "$0") $*" >> "%s"' % calls
    conf = st / "link.conf"

    def env(role, **kw):
        conf.write_text("ROLE=%s\nSSID=froggy\nCHANNEL=6\nCOUNTRY=US\nMOTOR_IP=10.42.0.1\nCAMERA_IP=10.42.0.2\n"
                        "T0_S=60\nSLOT_S=240\nCYCLES=2\nKNOWN_MACS=\"aa:bb:cc:dd:ee:01\"\nSETUP_ID=t1\nPSK=abcdefgh2345\n" % role)
        e = dict(os.environ, FROGGY_LINK_CONF=str(conf), FROGGY_LINK_STATE=str(st), FROGGY_LINK_RUN=str(run),
                 FROGGY_BOOT=str(tmp_path / "boot"), FROGGY_LINK_UPTIME_FILE=str(up), FROGGY_LINK_LOOPS="1",
                 FROGGY_LINK_POLL_S="5",
                 FROGGY_NET_NMCLI=_tool(t, "nmcli", log + '\ncase "$*" in\n *"device wifi list"*) echo "${FAKE_SCAN:-}" ;;\n'
                                        ' *"--active"*) echo froggy-hotspot ;;\nesac\nexit 0'),
                 FROGGY_NET_WPACLI=_tool(t, "wpa_cli", log + '\ncase "$*" in\n *list_networks*) printf "id\\tssid\\n0\\tfroggy\\tany\\n" ;;\n'
                                         ' *get_network*) echo "WPA-PSK WPA-PSK-SHA256" ;;\n *set_network*) echo OK ;;\n'
                                         ' *status*) echo wpa_state=COMPLETED ;;\nesac\nexit 0'),
                 FROGGY_LINK_WPASUP=_tool(t, "wpa_supplicant", log + "\nexit 0"),
                 FROGGY_LINK_IP=_tool(t, "ip", log + '\n[[ "$*" == *"addr show dev wlan0"* ]] && echo "3: wlan0 inet ${FAKE_WLAN_IP:-10.42.0.1}/24 brd x"\nexit 0'),
                 FROGGY_LINK_DNSMASQ=_tool(t, "dnsmasq", log + "\nexit 0"),
                 FROGGY_LINK_IW=_tool(t, "iw", log + '\necho "Connected to 11:22:33:44:55:66 (on wlan0)"\necho "	SSID: froggy"'),
                 FROGGY_LINK_SS=_tool(t, "ss", log + '\n[[ -n "${FAKE_LINKED:-}" ]] && echo "ESTAB 0 0 10.42.0.2:8554 10.42.0.1:51234"\nexit 0'),
                 FROGGY_LINK_SLEEP=_tool(t, "sleep", 'u=$(cut -d. -f1 "%s"); echo "$((u + 5)).0 1.0" > "%s"' % (up, up)),
                 FROGGY_LINK_VIDEO_CMD="test -f %s" % (tmp_path / "video"))
        e.update(kw)
        return e

    class L:
        pass
    x = L()
    x.env, x.calls, x.up, x.state, x.run, x.tmp = env, calls, up, st, run, tmp_path

    def go(role, uptime=None, **kw):
        if uptime is not None:
            up.write_text("%d.0 1.0\n" % uptime)
        if calls.exists():
            calls.unlink()
        r = subprocess.run(["bash", str(CS / "froggy-link"), "run"], env=env(role, **kw), capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return calls.read_text() if calls.exists() else ""
    x.go = go
    return x


def test_timetable_is_the_same_on_both_pis(link):
    for role in ("motor", "camera"):
        e = link.env(role)
        got = []
        for u in (0, 59, 60, 299, 300, 540, 780, 1020, 1260, 1500, 1800):
            r = subprocess.run(["bash", str(CS / "froggy-link"), "schedule", str(u)], env=e, capture_output=True,
                               text=True, timeout=30)
            got.append(r.stdout.split()[0])
        assert got == ["1", "1", "1", "1", "2", "3", "1", "2", "3", "1", "1"], (role, got)
    (link.state / "way").write_text("3\n")                 # a remembered way goes first, then the full ladder
    r = subprocess.run(["bash", str(CS / "froggy-link"), "schedule", "70"], env=link.env("motor"),
                       capture_output=True, text=True, timeout=30)
    assert r.stdout.split()[0] == "3"


def test_motor_ladder_ways(link):
    c = link.go("motor", uptime=30)
    assert "nmcli -w 30 connection up froggy-hotspot" in c
    assert "wpa_cli -i wlan0 set_network 0 key_mgmt WPA-PSK" in c            # PSK-SHA256 narrowed away
    c = link.go("motor", uptime=60 + 240)
    assert "nmcli device set wlan0 managed no" in c and "wpa_supplicant -B -i wlan0 -D nl80211" in c
    conf = (link.run / "wpa.conf").read_text()
    assert "mode=2" in conf and "key_mgmt=WPA-PSK\n" in conf and "ieee80211w=0" in conf and "SHA256" not in conf
    assert stat.S_IMODE((link.run / "wpa.conf").stat().st_mode) == 0o600
    assert "--dhcp-range=10.42.0.10,10.42.0.250" in c
    c = link.go("motor", uptime=60 + 480)
    conf = (link.run / "wpa.conf").read_text()
    assert "key_mgmt=NONE" in conf and "psk=" not in conf
    assert "--dhcp-range=10.42.0.10,10.42.0.14" in c and "--dhcp-host=aa:bb:cc:dd:ee:01,10.42.0.20" in c
    st = json.loads((link.state / "public" / "status.json").read_text())
    assert st["link"]["way"] == "3" and st["link"]["state"] == "trying"
    for p in (link.state / "public").iterdir():
        assert "abcdefgh2345" not in p.read_text()
    assert "abcdefgh2345" not in (link.state / "link.log").read_text()


def test_motor_remembers_the_way_that_carries_video(link):
    (link.tmp / "video").write_text("1")
    link.go("motor", uptime=60 + 240, FROGGY_LINK_LOOPS="4")
    assert (link.state / "way").read_text().strip() == "2"
    st = json.loads((link.state / "public" / "status.json").read_text())
    assert st["link"]["state"] == "connected" and st["link"]["video"] is True
    c = link.go("motor", uptime=5)                       # next boot: the remembered way first
    assert "wpa_supplicant -B" in c and "connection up froggy-hotspot" not in c


def test_motor_stays_on_one_way_when_the_list_runs_out(link):
    c = link.go("motor", uptime=60 + 240 * 7)
    assert "connection up froggy-hotspot" in c
    st = json.loads((link.state / "public" / "status.json").read_text())
    assert st["link"]["state"] == "no_video" and "all three ways" in st["link"]["detail"]


def test_camera_joins_and_remembers(link):
    c = link.go("camera", uptime=30, FAKE_SCAN="froggy:WPA2", FAKE_WLAN_IP="10.42.0.2")
    assert "nmcli -w 30 connection up froggy" in c
    assert "set_network 0 key_mgmt WPA-PSK" in c
    c = link.go("camera", uptime=30, FAKE_SCAN="froggy:WPA2", FAKE_WLAN_IP="10.42.0.2", FAKE_LINKED="1",
                FROGGY_LINK_LOOPS="6")
    assert (link.state / "way").read_text().strip() == "1"
    st = json.loads((link.state / "public" / "status.json").read_text())
    assert st["link"]["state"] == "linked" and st["role"] == "camera"


def test_camera_takes_the_open_way_and_the_own_supplicant(link):
    c = link.go("camera", uptime=30, FAKE_SCAN="froggy:", FAKE_WLAN_IP="10.42.0.2")
    assert "connection up froggy-open" in c
    c = link.go("camera", uptime=60 + 240, FAKE_SCAN="froggy:WPA2", FAKE_WLAN_IP="10.42.0.2")
    assert "wpa_supplicant -B -i wlan0" in c
    conf = (link.run / "wpa.conf").read_text()
    assert "mode=2" not in conf and "key_mgmt=WPA-PSK\n" in conf and "ieee80211w=0" in conf


def test_appliance_shell_test_covers_cardsetup():
    text = (ROOT / "motor" / "pi" / "test_appliance.sh").read_text()
    assert "cardsetup" in text
