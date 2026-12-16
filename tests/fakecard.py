"""Fake Raspberry Pi boot partitions (the small FAT drive of a Froggy Pi's card) for the hardware-free tests and the
Windows build check. No real card, no real Pi.

    python tests/fakecard.py make DIR motor|camera [--plain] [--leftovers]
    python tests/fakecard.py check DIR motor|camera      exit 0 when DIR was prepared by the app for that Pi
"""
import json
import os
import sys

CMDLINE = "console=serial0,115200 console=tty1 root=PARTUUID=1234abcd-02 rootfstype=ext4 fsck.repair=yes rootwait " \
          "cfg80211.ieee80211_regdom=US"
# placeholder values only: these stand for the kinds of secrets an old card carried
FAKE_OLD_PSK = "oldhotspotpw1"
FAKE_OLD_EAP = "uniq-PLACEHOLDER-pw"


def make(d, role, plain=False, leftovers=False, issue_date="2026-10-06"):
    """A boot partition like the cards in the machine: firmware files, the right kernels for the Pi's system
    (motor: 64-bit, camera: 32-bit), and unless plain, the Froggy marks earlier setups left."""
    os.makedirs(d, exist_ok=True)

    def w(name, text):
        with open(os.path.join(d, name), "w", newline="\n") as f:
            f.write(text)

    for n in ("bootcode.bin", "start.elf", "fixup.dat", "bcm2710-rpi-3-b-plus.dtb"):
        w(n, "firmware\n")
    if role == "camera":
        for n in ("kernel.img", "kernel7.img", "kernel7l.img", "kernel8.img", "bcm2708-rpi-zero-w.dtb"):
            w(n, "kernel\n")
    else:
        for n in ("kernel8.img", "kernel_2712.img"):
            w(n, "kernel\n")
    w("cmdline.txt", CMDLINE + "\n")
    w("config.txt", "dtparam=audio=on\ncamera_auto_detect=1\n[all]\n")
    w("issue.txt", "Raspberry Pi reference %s\nGenerated using pi-gen\n" % issue_date)
    if not plain:
        host = "froggy-zero" if role == "camera" else "froggy-pi3bplus"
        w("froggy-wifi-diag.txt", "== boot\nhost=%s\nwlan0 up\n" % host)
        w("froggy-net.log", "first boot done on %s\n" % host)
    if leftovers:
        w("campus.nmconnection", "[connection]\nid=campus\ntype=wifi\n[802-1x]\npassword=%s\n" % FAKE_OLD_EAP)
        w("hotspot.nmconnection", "[wifi-security]\npsk=%s\n" % FAKE_OLD_PSK)
        w("froggy-tailscale-authkey", "tskey-auth-PLACEHOLDER0000\n")
        w("froggy-mac.txt", "100.64.0.9:8767\n")
        w("user-data", "#cloud-config\nhostname: %s\nusers:\n  - name: swyr\n    passwd: $6$abcdefgh$PLACEHOLDERHASH\n"
          "    ssh_authorized_keys:\n      - ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPLACEHOLDERKEYPLACEHOLDERKEYPLACEHOLD mac\n"
          "    sudo: ALL=(ALL) NOPASSWD:ALL\n" % ("froggy-zero" if role == "camera" else "froggy-pi"))
        w("network-config", "network:\n  version: 2\n  wifis:\n    wlan0:\n      access-points:\n        campus:\n"
          "          password: \"%s\"\n      dhcp4: true\n" % FAKE_OLD_PSK)
    return d


def check(d, role):
    problems = []
    line = open(os.path.join(d, "cmdline.txt")).read().split()
    if line.count("systemd.run=/boot/firmware/froggy-setup/run.sh") != 1:
        problems.append("cmdline.txt does not have exactly one card setup hook: %s" % line)
    if not " ".join(line).startswith(CMDLINE):
        problems.append("cmdline.txt lost its own words")
    s = os.path.join(d, "froggy-setup")
    need = ["run.sh", "fixup.sh", "link.sh", "setup.conf", "wifi.psk", "authorized_key.pub", "setup.json"]
    need += ["software.tar", "software.sha256", "zero_key"] if role == "motor" else ["froggy-cam-relay.py", "zero_key.pub"]
    for n in need:
        if not os.path.isfile(os.path.join(s, n)):
            problems.append("missing froggy-setup/%s" % n)
    if os.path.isfile(os.path.join(s, "setup.json")):
        rec = json.load(open(os.path.join(s, "setup.json")))
        if rec.get("role") != role:
            problems.append("record says %s" % rec.get("role"))
    for p in problems:
        print("FAIL:", p)
    print("card check %s: %s" % (role, "PASSED" if not problems else "FAILED"))
    return 0 if not problems else 1


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) >= 3 and a[0] == "make":
        make(a[1], a[2], plain="--plain" in a, leftovers="--leftovers" in a)
        print("fake %s card in %s" % (a[2], a[1]))
        sys.exit(0)
    if len(a) == 3 and a[0] == "check":
        sys.exit(check(a[1], a[2]))
    print(__doc__)
    sys.exit(2)
