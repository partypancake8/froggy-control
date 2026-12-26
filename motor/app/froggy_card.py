"""Card setup: get a Froggy Pi's micro SD card ready in seconds on the laptop, with nothing but the app.

The person pulls a card out of the powered-off machine and puts it in the laptop. This module
  1. finds the card's boot partition (the small FAT drive Windows shows, with cmdline.txt on it) and REFUSES anything
     that is not a Raspberry Pi boot partition from the Froggy machine (a USB stick, a camera card, another Pi's card);
  2. tells which Pi it belongs to: the motor Pi (Pi 3 B+, 64-bit system: kernel8.img only) or the camera Pi
     (Pi Zero W, 32-bit system: kernel.img), cross-checked with the Froggy names left on the card;
  3. writes the folder froggy-setup/ (the fix-up scripts, the motor software from this app, the new "froggy" Wi-Fi
     password and the app's public ssh key) and adds a one-time hook to cmdline.txt, the way Raspberry Pi Imager runs
     its first-boot script (systemd.run=... on the kernel command line, run once as root, then a reboot);
  4. keeps a copy of every boot file it changes in froggy-setup/backup/<setup id>/ and a record (setup.json), so
     running it again on the same card offers Undo (put the card back as it was) and Redo (prepare it again);
  5. deletes leftover files on the boot partition that carried an old Wi-Fi password, login or address (they are
     listed by name in the record, never copied).

Secrets: the Wi-Fi password and the ssh key pair are made ONCE on this laptop and kept in the app's own folder
(%APPDATA%\\FroggyDetector\\rig on Windows). Only the public key goes to both cards; the password goes to the cards
in froggy-setup/wifi.psk, which the Pi deletes at its first boot. Nothing secret is in the app or the repo.

Command line (tests and the Windows build check): FroggyDetector --prepare-card PATH [--role motor|camera] [--yes]
"""
from __future__ import annotations

import datetime
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import string
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = getattr(sys, "_MEIPASS", HERE)

HOOK_RUN = "systemd.run=/boot/firmware/froggy-setup/run.sh"
HOOK_TOKENS = [HOOK_RUN, "systemd.run_success_action=reboot", "systemd.run_failure_action=reboot",
               "systemd.unit=kernel-command-line.target"]
SETUP_DIR = "froggy-setup"
RECORD = "setup.json"
SSID = "froggy"
CHANNEL = 6
COUNTRY = "US"
MOTOR_IP = "10.42.0.1"
CAMERA_IP = "10.42.0.2"
T0_S, SLOT_S, CYCLES = 60, 240, 2           # the shared Wi-Fi timetable (see pi/cardsetup/froggy-link)
OLDEST_OS = "2023-10-10"                    # Bookworm: the boot partition is /boot/firmware from this release on

# files a previous setup left on the boot partition that carry a password, a login, a key or the owner's address:
# deleted, never copied (each is named in the record). Every *.nmconnection (a Wi-Fi profile with its password) too.
SECRET_LEFTOVERS = ["wifi.txt", "userconf.txt", "userconf", "wpa_supplicant.conf", "froggy-tailscale-authkey",
                    "froggy-tailscale-url.txt", "froggy-authorized_keys", "froggy-mac.txt", "froggy-ip.txt",
                    "froggy-net-firstboot.sh", "froggy-net-forever.sh", "froggy-net-addprofiles.sh", "froggy-chain.sh",
                    "froggy-net-fixusb.sh", "firstrun.sh", "froggy-phonehome.sh", "froggy-phonehome.service",
                    "froggy-phonehome.timer", "froggy-tailscale.timer"]
# cloud-init files on the boot partition: the lines that carry passwords, keys or Wi-Fi are taken out
SCRUB_FILES = ["user-data", "network-config"]

# the motor software that goes onto the motor card (the same set deploy.sh copies)
SOFTWARE_FILES = ["froggy_motor.py", "motor.defaults.toml", "froggy_snaps.py"]
SOFTWARE_DIRS = ["ui", "pi", "debs"]
SOFTWARE_SKIP = re.compile(r"(^|/)(__pycache__|screenshots|\.pytest_cache)(/|$)|(^|/)test_[^/]*\.py$|\.pyc$|"
                           r"(^|/)(motor\.toml|motor\.local\.toml|control-pin\.txt|\.pin-secret|\.hotspot-psk|"
                           r"hotspot-psk\.txt)$|(^|/)keys(/|$)|\.log$")
CAMERA_FILES = {"froggy-cam-relay.py": "pi/froggy-cam-relay.py", "froggy-cam.service": "pi/froggy-cam.service",
                "froggy-zero-remote": "pi/froggy-zero-remote"}
PAYLOAD = {"run.sh": "froggy-setup-run", "fixup.sh": "froggy-fixup", "link.sh": "froggy-link",
           "froggy-link.service": "froggy-link.service", "froggy-setup-www.service": "froggy-setup-www.service"}


class CardError(Exception):
    """A card this module will not touch, with the reason in plain words."""


# ------------------------------------------------------------------------------------------------------------------
# where things are
# ------------------------------------------------------------------------------------------------------------------
def app_data_dir():
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "FroggyDetector")


def rig_dir():
    """The motor software and the card setup scripts: bundled in the app as rig/, or the source checkout's motor/."""
    for d in (os.path.join(BUNDLE, "rig"), os.path.dirname(HERE)):
        if os.path.isfile(os.path.join(d, "froggy_motor.py")) and os.path.isdir(os.path.join(d, "pi", "cardsetup")):
            return d
    raise CardError("this copy of the app has no motor software inside (rebuild it with app/build_app.py)")


def software_list(src=None):
    """(relative path, absolute path) of every file of the motor software, sorted."""
    src = src or rig_dir()
    out = []
    for f in SOFTWARE_FILES:
        p = os.path.join(src, f)
        if os.path.isfile(p):
            out.append((f, p))
    for d in SOFTWARE_DIRS:
        top = os.path.join(src, d)
        for root, dirs, files in os.walk(top):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(root, f)
                rel = os.path.relpath(p, src).replace(os.sep, "/")
                if not SOFTWARE_SKIP.search(rel):
                    out.append((rel, p))
    return sorted(out)


def stage_rig(dst, src=None):
    """Copy the motor software (software_list) to dst: build_app.py bundles that folder as rig/."""
    src = src or rig_dir()
    for rel, p in software_list(src):
        q = os.path.join(dst, *rel.split("/"))
        os.makedirs(os.path.dirname(q), exist_ok=True)
        shutil.copy2(p, q)
    return dst


def software_tar(src=None):
    """The motor software as one tar (bytes), files in a fixed order with fixed times, so the same app always
    writes the same bytes (and the same checksum) to a card."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as t:
        for rel, p in software_list(src):
            with open(p, "rb") as f:
                data = f.read()
            if rel.endswith((".sh", ".py")) or rel.startswith("pi/") and "." not in os.path.basename(rel):
                mode = 0o755
            else:
                mode = 0o644
            ti = tarfile.TarInfo(rel)
            ti.size, ti.mode, ti.mtime, ti.uname, ti.gname = len(data), mode, 1765000000, "root", "root"
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


# ------------------------------------------------------------------------------------------------------------------
# the laptop's own secrets (made once)
# ------------------------------------------------------------------------------------------------------------------
def rig_secrets(data_dir=None):
    """The "froggy" Wi-Fi password and the two key pairs, made once and kept in the app's folder:
       rig/wifi-password.txt      the Wi-Fi password (letters and digits, 12 long: easy to type from the label)
       rig/froggy_app_ed25519     the app's ssh key: the only key that may log in to either Pi afterwards
       rig/froggy_zero_ed25519    the motor Pi's key for the camera Pi's Shut down command (restricted there)
    Returns a dict with the paths, the public lines and the password (the password is never logged)."""
    import froggy_sshkey as sk
    d = os.path.join(data_dir or app_data_dir(), "rig")
    os.makedirs(d, exist_ok=True)
    pw_path = os.path.join(d, "wifi-password.txt")
    psk = ""
    if os.path.isfile(pw_path):
        with open(pw_path) as f:
            psk = f.readline().strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8,63}", psk or ""):
        alphabet = "".join(c for c in string.ascii_lowercase + string.digits if c not in "l1o0")
        psk = "".join(secrets.choice(alphabet) for _ in range(12))
        fd = os.open(pw_path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", newline="\n") as f:
            f.write(psk + "\n")
        os.replace(pw_path + ".tmp", pw_path)
    app_priv, app_pub = sk.write_keypair(d, "froggy_app_ed25519", "froggy-app")
    zero_priv, zero_pub = sk.write_keypair(d, "froggy_zero_ed25519", "froggy-motor-pi")
    return {"dir": d, "psk": psk, "psk_path": pw_path, "app_key": app_priv, "app_pub": app_pub,
            "zero_key": zero_priv, "zero_pub": zero_pub}


# ------------------------------------------------------------------------------------------------------------------
# what is this card?
# ------------------------------------------------------------------------------------------------------------------
def _read(path, limit=200000):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def cmdline_tokens(root):
    text = _read(os.path.join(root, "cmdline.txt"))
    line = text.splitlines()[0] if text.strip() else ""
    return line.split()


def strip_hook(tokens):
    """cmdline.txt words without our own hook words (everything else kept, in order)."""
    ours = {"systemd.run=/boot/firmware/froggy-setup/run.sh", "systemd.run=/boot/froggy-setup/run.sh",
            "systemd.unit=kernel-command-line.target"}
    return [t for t in tokens if t not in ours and not t.startswith(("systemd.run_success_action=",
                                                                    "systemd.run_failure_action="))]


def _hostnames(root):
    """Froggy host names written on the card by earlier setups (Imager's user-data, firstrun.sh, the diag file)."""
    names = []
    for f in ("user-data", "firstrun.sh", "froggy-wifi-diag.txt", "froggy-net.log", "network-config"):
        for m in re.finditer(r"\b(froggy-(?:zero|pi3bplus|pi3|pi)[a-z0-9-]*)\b", _read(os.path.join(root, f))):
            names.append(m.group(1))
    return names


def _role_of_name(n):
    return "camera" if "zero" in n else "motor"


def inspect_card(root):
    """What the drive at root is. Never writes. Returns a dict:
      pi         True for a Raspberry Pi boot partition
      froggy     True when the card carries a Froggy mark (our setup folder, froggy-* files, a froggy host name)
      role       "motor" | "camera" | None
      ok         True when prepare_card may write to it (confirm needed when froggy is False)
      why        the plain reason when not ok
      state      "fresh" | "pending" (prepared, not booted yet) | "done" | "failed" | "undone"
      status     the fix-up's own summary line when it ran
      record     the last setup record (setup.json) or None"""
    info = {"path": root, "pi": False, "froggy": False, "role": None, "ok": False, "why": "", "state": "fresh",
            "status": "", "record": None, "marks": [], "arch": None, "os_date": None, "hook": "none"}
    if not root or not os.path.isdir(root):
        info["why"] = "no such drive or folder"
        return info
    names = set(os.listdir(root))
    firmware = names & {"bootcode.bin", "start.elf", "start4.elf", "fixup.dat"}
    kernels = names & {"kernel.img", "kernel7.img", "kernel7l.img", "kernel8.img", "kernel_2712.img"}
    if not ({"cmdline.txt", "config.txt"} <= names and firmware and kernels):
        info["why"] = "this is not a Raspberry Pi card (no cmdline.txt, config.txt and Pi start files on it)"
        return info
    info["pi"] = True
    info["arch"] = "32-bit" if "kernel.img" in names else "64-bit"
    arch_role = "camera" if "kernel.img" in names else "motor"
    m = re.search(r"(\d{4}-\d{2}-\d{2})", _read(os.path.join(root, "issue.txt")))
    info["os_date"] = m.group(1) if m else None
    rec = None
    if os.path.isfile(os.path.join(root, SETUP_DIR, RECORD)):
        try:
            rec = json.loads(_read(os.path.join(root, SETUP_DIR, RECORD)))
        except ValueError:
            rec = None
    info["record"] = rec
    marks = []
    if rec:
        marks.append("an earlier Froggy card setup (%s)" % rec.get("setup_id", "?"))
    marks += ["file %s" % n for n in sorted(names) if n.startswith("froggy-") and n != SETUP_DIR]
    hosts = _hostnames(root)
    marks += ["host name %s" % h for h in sorted(set(hosts))]
    info["marks"] = marks
    info["froggy"] = bool(marks)
    roles = {_role_of_name(h) for h in hosts}
    if rec and rec.get("role") in ("motor", "camera"):
        roles.add(rec["role"])
    if len(roles) > 1:
        info["why"] = ("this card has both motor and camera names on it (%s): it cannot be told apart safely"
                       % ", ".join(sorted(set(hosts))))
        return info
    if roles and roles != {arch_role}:
        info["why"] = ("the names on this card say the %s Pi, but its system is %s, which belongs in the %s Pi"
                       % (roles.pop(), info["arch"], arch_role))
        return info
    info["role"] = arch_role
    if info["os_date"] and info["os_date"] < OLDEST_OS:
        info["why"] = "the system on this card is from %s, older than this setup supports (Bookworm, late 2023)" % \
            info["os_date"]
        return info
    toks = cmdline_tokens(root)
    runs = [t for t in toks if t.startswith("systemd.run=")]
    if any(t != HOOK_RUN for t in runs):
        info["hook"] = "foreign"
        info["why"] = ("this card is in the middle of another first-boot setup (%s): put it back, start the Pi once, "
                       "then try again" % ", ".join(runs))
        return info
    info["hook"] = "ours" if HOOK_RUN in toks else "none"
    fj = os.path.join(root, SETUP_DIR, "fixup.json")
    if info["hook"] == "ours":
        info["state"] = "pending"
    elif rec and rec.get("undone"):
        info["state"] = "undone"
    elif os.path.isfile(fj):
        try:
            res = json.loads(_read(fj)).get("result")
        except ValueError:
            res = None
        info["state"] = "done" if res == "done" else "failed"
        info["status"] = _read(os.path.join(root, SETUP_DIR, "status.txt")).strip()[:400]
    elif rec:
        info["state"] = "failed"
        info["status"] = "the card was prepared but the Pi never ran the setup (no fixup.json on the card)"
    info["ok"] = True
    return info


def find_cards():
    """Mounted drives that look like a Raspberry Pi boot partition (cmdline.txt at the top)."""
    found = []
    if sys.platform.startswith("win"):
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if letter in "AB" or not mask & (1 << i):
                continue
            root = letter + ":\\"
            kind = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
            if kind in (2, 3) and os.path.isfile(os.path.join(root, "cmdline.txt")):   # removable or fixed reader
                found.append(root)
    else:
        for base in ("/Volumes", "/media/" + os.environ.get("USER", ""), "/run/media/" + os.environ.get("USER", "")):
            if os.path.isdir(base):
                for n in sorted(os.listdir(base)):
                    p = os.path.join(base, n)
                    if os.path.isfile(os.path.join(p, "cmdline.txt")):
                        found.append(p)
    return found


# ------------------------------------------------------------------------------------------------------------------
# prepare, undo
# ------------------------------------------------------------------------------------------------------------------
def _write(path, data, mode=None):
    """Write a file on the card and push it to the card before returning (a card pulled right after is complete)."""
    tmp = path + ".froggy-tmp"
    with open(tmp, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _scrub_cloud_init(text):
    """user-data / network-config without the lines that carry passwords, keys or Wi-Fi networks (YAML by indent)."""
    out, skip_indent = [], None
    for line in text.splitlines():
        ind = len(line) - len(line.lstrip(" "))
        key = line.strip().split(":", 1)[0].lstrip("- ").strip()
        if skip_indent is not None:
            if line.strip() == "" or ind > skip_indent or (ind == skip_indent and line.lstrip().startswith("- ")):
                continue
            skip_indent = None
        if key in ("wifis", "ssh_authorized_keys", "access-points", "chpasswd"):
            skip_indent = ind
            continue
        if key in ("passwd", "hashed_passwd", "plain_text_passwd", "password", "psk", "ssh_pwauth"):
            continue
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _setup_conf(role, setup_id, known_macs):
    lines = ["# Froggy card setup %s (%s Pi). Read by froggy-setup/fixup.sh at the next boot. No secrets here." %
             (setup_id, role),
             "ROLE=%s" % role, "SETUP_ID=%s" % setup_id, "SSID=%s" % SSID, "CHANNEL=%d" % CHANNEL,
             "COUNTRY=%s" % COUNTRY, "MOTOR_IP=%s" % MOTOR_IP, "CAMERA_IP=%s" % CAMERA_IP,
             "T0_S=%d" % T0_S, "SLOT_S=%d" % SLOT_S, "CYCLES=%d" % CYCLES,
             'KNOWN_MACS="%s"' % " ".join(m for m in known_macs if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", m)),
             "APP_VERSION=%s" % os.environ.get("FROGGY_APP_VERSION", "")]
    return "\n".join(lines) + "\n"


def _new_setup_id():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def prepare_card(root, role=None, confirm=False, data_dir=None, known_macs=(), log=None):
    """Make the card at root run the Froggy card setup at its next boot. Idempotent: a second run on a card that is
    already prepared writes a fresh setup (new id) over the old one, with the same single hook in cmdline.txt.
    role: refuse unless the card is this Pi's (None: whatever the card says). confirm: needed for a Raspberry Pi
    card without any Froggy mark ("this card came out of the Froggy machine"). Returns the new record."""
    log = log or (lambda m: None)
    info = inspect_card(root)
    if not info["pi"] or not info["ok"]:
        raise CardError(info["why"] or "this card cannot be used")
    if role and role != info["role"]:
        raise CardError("this is the %s Pi's card, not the %s Pi's" % (info["role"], role))
    if not info["froggy"] and not confirm:
        raise CardError("this Raspberry Pi card has no Froggy mark on it: only go on if it came out of the Froggy "
                        "machine (confirm needed)")
    role = info["role"]
    src = rig_dir()
    sec = rig_secrets(data_dir)
    sdir = os.path.join(root, SETUP_DIR)
    tarb = software_tar(src) if role == "motor" else b""
    need = len(tarb) + 2_000_000
    free = shutil.disk_usage(root).free
    if free < need:
        raise CardError("the card's small drive is full (%.1f MB free, %.1f MB needed)" % (free / 1e6, need / 1e6))
    sid = _new_setup_id()
    os.makedirs(os.path.join(sdir, "backup", sid), exist_ok=True)
    bdir = os.path.join(sdir, "backup", sid)
    rec = {"setup_id": sid, "role": role, "time": datetime.datetime.now().isoformat(timespec="seconds"),
           "app_version": os.environ.get("FROGGY_APP_VERSION", ""), "backed_up": [], "removed_secrets": [],
           "scrubbed": [], "written": [], "undone": False, "previous": None}
    old = info.get("record")
    if old:
        rec["previous"] = old.get("setup_id")
    # 1. earlier results move into the backup (the new run writes its own)
    for f in ("fixup.json", "status.txt", "log.txt", "link.json", "link-log.txt"):
        p = os.path.join(sdir, f)
        if os.path.isfile(p):
            shutil.move(p, os.path.join(bdir, "previous-" + f))
    # 2. a copy of every boot file this changes
    for f in ["cmdline.txt"] + [n for n in SCRUB_FILES if os.path.isfile(os.path.join(root, n))]:
        shutil.copy2(os.path.join(root, f), os.path.join(bdir, f))
        rec["backed_up"].append(f)
    if not os.path.isfile(os.path.join(sdir, "backup", "original-cmdline.txt")):
        shutil.copy2(os.path.join(root, "cmdline.txt"), os.path.join(sdir, "backup", "original-cmdline.txt"))
    # 3. the payload
    cs = os.path.join(src, "pi", "cardsetup")
    for dst, name in PAYLOAD.items():
        with open(os.path.join(cs, name), "rb") as f:
            _write(os.path.join(sdir, dst), f.read().replace(b"\r\n", b"\n"))
        rec["written"].append(SETUP_DIR + "/" + dst)
    if role == "motor":
        _write(os.path.join(sdir, "software.tar"), tarb)
        _write(os.path.join(sdir, "software.sha256"), hashlib.sha256(tarb).hexdigest() + "  software.tar\n")
        with open(sec["zero_key"], "rb") as f:
            _write(os.path.join(sdir, "zero_key"), f.read())
        rec["written"] += [SETUP_DIR + "/software.tar", SETUP_DIR + "/software.sha256", SETUP_DIR + "/zero_key"]
    else:
        for dst, rel in CAMERA_FILES.items():
            with open(os.path.join(src, *rel.split("/")), "rb") as f:
                _write(os.path.join(sdir, dst), f.read().replace(b"\r\n", b"\n"))
            rec["written"].append(SETUP_DIR + "/" + dst)
        _write(os.path.join(sdir, "zero_key.pub"), sec["zero_pub"] + "\n")
        rec["written"].append(SETUP_DIR + "/zero_key.pub")
    _write(os.path.join(sdir, "setup.conf"), _setup_conf(role, sid, known_macs))
    _write(os.path.join(sdir, "authorized_key.pub"), sec["app_pub"] + "\n")
    _write(os.path.join(sdir, "wifi.psk"), sec["psk"] + "\n")
    rec["written"] += [SETUP_DIR + "/setup.conf", SETUP_DIR + "/authorized_key.pub", SETUP_DIR + "/wifi.psk"]
    _write(os.path.join(sdir, "README.txt"),
           "Froggy card setup %s (%s Pi).\r\nAt the next start the Pi runs run.sh once, writes log.txt and status.txt "
           "here, and starts normally.\r\nThe Froggy Detector app reads this folder; it can also undo the setup "
           "before the Pi has started.\r\n" % (sid, role))
    # 4. old secrets off the card (named in the record, never copied)
    for n in SECRET_LEFTOVERS + sorted(x for x in os.listdir(root) if x.lower().endswith(".nmconnection")):
        p = os.path.join(root, n)
        if os.path.isfile(p):
            os.remove(p)
            rec["removed_secrets"].append(n)
    for n in SCRUB_FILES:
        p = os.path.join(root, n)
        if os.path.isfile(p):
            text = _read(p, 2_000_000)
            new = _scrub_cloud_init(text)
            if new != text:
                _write(p, new)
                rec["scrubbed"].append(n)
                # the copy in the backup must not keep what was scrubbed either
                _write(os.path.join(bdir, n), new)
    # 5. the hook, last: a card pulled before this line is simply not prepared
    toks = strip_hook(cmdline_tokens(root))
    if not toks:
        raise CardError("cmdline.txt on this card is empty: it would not start; nothing was changed in it")
    _write(os.path.join(root, "cmdline.txt"), " ".join(toks + HOOK_TOKENS) + "\n")
    _write(os.path.join(sdir, RECORD), json.dumps(rec, indent=1))
    _write(os.path.join(bdir, RECORD), json.dumps(rec, indent=1))
    log("card prepared for the %s Pi (setup %s)" % (role, sid))
    return rec


def undo_card(root, log=None):
    """Put the card back the way it was before the last prepare (only while the Pi has not run the setup yet):
    cmdline.txt from the backup, the setup files removed. The backups and the record stay."""
    log = log or (lambda m: None)
    info = inspect_card(root)
    if not info["pi"] or not info["ok"]:
        raise CardError(info["why"] or "this card cannot be used")
    rec = info.get("record")
    if not rec:
        raise CardError("this card was never prepared by the app: nothing to undo")
    if info["state"] != "pending":
        raise CardError("the Pi already ran this setup (%s): use Redo to prepare it again" % info["state"])
    sdir = os.path.join(root, SETUP_DIR)
    bdir = os.path.join(sdir, "backup", rec["setup_id"])
    saved = os.path.join(bdir, "cmdline.txt")
    toks = strip_hook(cmdline_tokens(saved and os.path.dirname(saved)) if os.path.isfile(saved) else [])
    if not toks:
        toks = strip_hook(cmdline_tokens(root))
    _write(os.path.join(root, "cmdline.txt"), " ".join(toks) + "\n")
    for rel in rec.get("written") or []:
        p = os.path.join(root, *rel.split("/"))
        if os.path.isfile(p):
            os.remove(p)
    rec["undone"] = True
    rec["undone_time"] = datetime.datetime.now().isoformat(timespec="seconds")
    _write(os.path.join(sdir, RECORD), json.dumps(rec, indent=1))
    log("card setup %s undone" % rec["setup_id"])
    return rec


def redo_card(root, **kw):
    """Prepare the card again (after a run that failed, or to start over)."""
    return prepare_card(root, **kw)


def card_summary(info):
    """One plain sentence for the page."""
    who = {"motor": "the motor Pi (in the electronics box)", "camera": "the camera Pi (inside the drum)"}.get(info["role"])
    if not info["pi"]:
        return info["why"]
    if not info["ok"]:
        return "This card is not used: " + info["why"] + "."
    s = {"fresh": "This is the card of %s. It has not been set up yet." % who,
         "pending": "This is the card of %s. It is ready: put it back." % who,
         "done": "This is the card of %s. Its setup finished." % who,
         "failed": "This is the card of %s. Its setup did not finish." % who,
         "undone": "This is the card of %s. Its setup was undone." % who}[info["state"]]
    return s
