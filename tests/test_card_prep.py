"""Card preparation in the laptop app (motor/app/froggy_card.py) against fake boot partitions: which Pi a card
belongs to, refusal of anything that is not a Froggy card, the one-time hook, backups, undo and redo, idempotence,
and no secret where it does not belong. No real card is touched. Runs on Windows too (pure Python)."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "motor" / "app"))
sys.path.insert(0, str(ROOT / "motor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakecard  # noqa: E402
import froggy_card as fc  # noqa: E402
import froggy_sshkey as sk  # noqa: E402


@pytest.fixture
def data(tmp_path):
    return str(tmp_path / "appdata")


def _snapshot(d):
    out = {}
    for p in sorted(Path(d).rglob("*")):
        if p.is_file():
            out[str(p.relative_to(d))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_tells_motor_and_camera_cards_apart(tmp_path):
    m = fakecard.make(str(tmp_path / "m"), "motor")
    c = fakecard.make(str(tmp_path / "c"), "camera")
    im, ic = fc.inspect_card(m), fc.inspect_card(c)
    assert im["ok"] and im["froggy"] and im["role"] == "motor" and im["arch"] == "64-bit" and im["state"] == "fresh"
    assert ic["ok"] and ic["froggy"] and ic["role"] == "camera" and ic["arch"] == "32-bit"
    assert "motor Pi" in fc.card_summary(im) and "camera Pi" in fc.card_summary(ic)


@pytest.mark.parametrize("make", [
    lambda d: open(os.path.join(d, "holiday.jpg"), "w").write("x"),                   # a camera's photo card
    lambda d: open(os.path.join(d, "cmdline.txt"), "w").write("root=/dev/sda1\n"),   # cmdline.txt alone
])
def test_refuses_foreign_drives_and_never_writes(tmp_path, data, make):
    d = tmp_path / "usb"
    d.mkdir()
    make(str(d))
    before = _snapshot(d)
    info = fc.inspect_card(str(d))
    assert not info["pi"] and not info["ok"] and "not a Raspberry Pi card" in info["why"]
    with pytest.raises(fc.CardError):
        fc.prepare_card(str(d), data_dir=data)
    assert _snapshot(d) == before


def test_plain_pi_card_needs_a_confirm(tmp_path, data):
    d = fakecard.make(str(tmp_path / "other"), "motor", plain=True)
    before = _snapshot(d)
    info = fc.inspect_card(d)
    assert info["pi"] and info["ok"] and not info["froggy"]
    with pytest.raises(fc.CardError, match="no Froggy mark"):
        fc.prepare_card(d, data_dir=data)
    assert _snapshot(d) == before
    rec = fc.prepare_card(d, data_dir=data, confirm=True)
    assert rec["role"] == "motor"


def test_refuses_conflicting_marks_old_systems_and_foreign_hooks(tmp_path, data):
    d = fakecard.make(str(tmp_path / "mix"), "motor")
    for n in ("froggy-wifi-diag.txt", "froggy-net.log"):                               # camera name, 64-bit system
        open(os.path.join(d, n), "w").write("host=froggy-zero\n")
    assert not fc.inspect_card(d)["ok"] and "belongs in the motor Pi" in fc.inspect_card(d)["why"]
    old = fakecard.make(str(tmp_path / "old"), "camera", issue_date="2022-09-22")
    assert not fc.inspect_card(old)["ok"] and "older" in fc.inspect_card(old)["why"]
    hk = fakecard.make(str(tmp_path / "hook"), "motor")
    with open(os.path.join(hk, "cmdline.txt"), "w") as f:
        f.write(fakecard.CMDLINE + " systemd.run=/boot/firmware/firstrun.sh systemd.unit=kernel-command-line.target\n")
    before = _snapshot(hk)
    with pytest.raises(fc.CardError, match="another first-boot setup"):
        fc.prepare_card(hk, data_dir=data)
    assert _snapshot(hk) == before
    with pytest.raises(fc.CardError, match="camera Pi's card"):
        fc.prepare_card(fakecard.make(str(tmp_path / "cam"), "camera"), role="motor", data_dir=data)


def test_prepare_motor_card(tmp_path, data):
    d = fakecard.make(str(tmp_path / "m"), "motor", leftovers=True)
    rec = fc.prepare_card(d, data_dir=data, known_macs=["aa:bb:cc:dd:ee:01", "not-a-mac"])
    assert fakecard.check(d, "motor") == 0
    s = Path(d) / "froggy-setup"
    line = (Path(d) / "cmdline.txt").read_text()
    assert line == fakecard.CMDLINE + " " + " ".join(fc.HOOK_TOKENS) + "\n"
    assert (s / "backup" / rec["setup_id"] / "cmdline.txt").read_text() == fakecard.CMDLINE + "\n"
    assert (s / "backup" / "original-cmdline.txt").read_text() == fakecard.CMDLINE + "\n"
    conf = (s / "setup.conf").read_text()
    assert "ROLE=motor" in conf and 'KNOWN_MACS="aa:bb:cc:dd:ee:01"' in conf and "SLOT_S=240" in conf
    # the software: the repo's motor program, no machine settings, no PIN, matching checksum
    tb = (s / "software.tar").read_bytes()
    assert (s / "software.sha256").read_text().split()[0] == hashlib.sha256(tb).hexdigest()
    with tarfile.open(str(s / "software.tar")) as t:
        names = t.getnames()
    for n in ("froggy_motor.py", "motor.defaults.toml", "pi/install.sh", "pi/froggy-motor.service",
              "pi/cardsetup/froggy-link", "ui/index.html", "ui/app.js", "debs/SHA256SUMS"):
        assert n in names, n
    for n in names:
        assert not n.endswith(("motor.toml", "motor.local.toml", ".hotspot-psk", "control-pin.txt")) or \
            n == "motor.defaults.toml", n
        assert "screenshots" not in n and "__pycache__" not in n and not (os.path.basename(n).startswith("test_") and n.endswith(".py"))
    # old secrets off the card, never copied anywhere
    for n in ("campus.nmconnection", "hotspot.nmconnection", "froggy-tailscale-authkey", "froggy-mac.txt"):
        assert not (Path(d) / n).exists() and n in rec["removed_secrets"]
    for p in Path(d).rglob("*"):
        if p.is_file() and p.suffix != ".tar":
            t = p.read_bytes().decode("utf-8", "replace")
            assert fakecard.FAKE_OLD_PSK not in t and fakecard.FAKE_OLD_EAP not in t, p
            assert "tskey-" not in t and "PLACEHOLDERHASH" not in t and "PLACEHOLDERKEY" not in t, p
    ud = (Path(d) / "user-data").read_text()
    assert "hostname: froggy-pi" in ud and "sudo: ALL" in ud and "passwd" not in ud
    assert "wifis" not in (Path(d) / "network-config").read_text()


def test_prepare_camera_card(tmp_path, data):
    d = fakecard.make(str(tmp_path / "c"), "camera")
    fc.prepare_card(d, data_dir=data)
    assert fakecard.check(d, "camera") == 0
    s = Path(d) / "froggy-setup"
    assert not (s / "software.tar").exists() and not (s / "zero_key").exists()
    assert (s / "zero_key.pub").read_text().startswith("ssh-ed25519 ")
    assert "@USER@" in (s / "froggy-cam.service").read_text()                 # filled in on the Pi


def test_secrets_made_once_and_only_where_they_belong(tmp_path, data):
    m = fakecard.make(str(tmp_path / "m"), "motor")
    c = fakecard.make(str(tmp_path / "c"), "camera")
    fc.prepare_card(m, data_dir=data)
    fc.prepare_card(c, data_dir=data)
    sec = fc.rig_secrets(data)
    sec2 = fc.rig_secrets(data)
    assert sec["psk"] == sec2["psk"] and sec["app_pub"] == sec2["app_pub"]       # made once per laptop
    assert len(sec["psk"]) == 12 and sec["psk"].isalnum()
    assert sk.public_line_ok(sec["app_pub"]) and sk.public_line_ok(sec["zero_pub"])
    pem = "BEGIN OPENSSH " + "PRIVATE KEY"
    app_priv = Path(sec["app_key"]).read_text()
    assert pem in app_priv
    if os.name != "nt":
        assert (Path(sec["app_key"]).stat().st_mode & 0o077) == 0
        assert (Path(sec["psk_path"]).stat().st_mode & 0o077) == 0
    for card in (m, c):
        s = Path(card) / "froggy-setup"
        assert (s / "wifi.psk").read_text().strip() == sec["psk"]            # deleted by the Pi at its first boot
        assert (s / "authorized_key.pub").read_text().strip() == sec["app_pub"]
        for p in Path(card).rglob("*"):
            if not p.is_file() or p.suffix == ".tar":
                continue
            t = p.read_bytes().decode("utf-8", "replace")
            if p.name != "wifi.psk":
                assert sec["psk"] not in t, p                                    # the password only in wifi.psk
            assert "".join(app_priv.splitlines()[2:-1]) not in t.replace("\n", ""), p                        # the app's private key never on a card
            if p.name != "zero_key":
                assert pem not in t, p
    # the camera never gets a private key; the motor card gets only the restricted Shut down key
    assert not list(Path(c).rglob("zero_key"))
    assert (Path(m) / "froggy-setup" / "zero_key").read_text() == Path(sec["zero_key"]).read_text()


def test_idempotent_prepare_and_redo(tmp_path, data):
    d = fakecard.make(str(tmp_path / "m"), "motor")
    r1 = fc.prepare_card(d, data_dir=data)
    first = (Path(d) / "cmdline.txt").read_text()
    r2 = fc.prepare_card(d, data_dir=data)
    assert (Path(d) / "cmdline.txt").read_text() == first                      # one hook, same words
    assert r2["previous"] == r1["setup_id"] and r2["setup_id"] != r1["setup_id"]
    assert fc.inspect_card(d)["state"] == "pending"
    tar1 = (Path(d) / "froggy-setup" / "software.sha256").read_text()
    fc.redo_card(d, data_dir=data)
    assert (Path(d) / "froggy-setup" / "software.sha256").read_text() == tar1  # same app, same bytes
    assert (Path(d) / "froggy-setup" / "backup" / "original-cmdline.txt").read_text() == fakecard.CMDLINE + "\n"


def test_undo_puts_the_card_back(tmp_path, data):
    d = fakecard.make(str(tmp_path / "c"), "camera")
    before = _snapshot(d)
    rec = fc.prepare_card(d, data_dir=data)
    fc.undo_card(d)
    after = _snapshot(d)
    for name, h in before.items():
        assert after.get(name) == h, name                                       # every original file as it was
    extra = sorted(n for n in after if n not in before)
    assert all(n.startswith("froggy-setup") for n in extra)
    assert not (Path(d) / "froggy-setup" / "wifi.psk").exists()
    info = fc.inspect_card(d)
    assert info["state"] == "undone" and info["record"]["setup_id"] == rec["setup_id"]
    with pytest.raises(fc.CardError):
        fc.undo_card(d)                                                         # nothing pending any more
    fc.redo_card(d, data_dir=data)
    assert fc.inspect_card(d)["state"] == "pending"


def test_state_after_the_pi_ran_it(tmp_path, data):
    d = fakecard.make(str(tmp_path / "m"), "motor")
    fc.prepare_card(d, data_dir=data)
    s = Path(d) / "froggy-setup"
    # what run.sh and the fix-up leave: the hook gone, the result written
    (Path(d) / "cmdline.txt").write_text(fakecard.CMDLINE + "\n")
    (s / "fixup.json").write_text(json.dumps({"result": "failed", "failed_step": "software"}))
    (s / "status.txt").write_text("Froggy card setup (motor Pi): NOT DONE. First failed step: software (x).\n")
    info = fc.inspect_card(d)
    assert info["state"] == "failed" and "NOT DONE" in info["status"]
    with pytest.raises(fc.CardError, match="already ran"):
        fc.undo_card(d)
    rec = fc.redo_card(d, data_dir=data)
    assert (s / "backup" / rec["setup_id"] / "previous-fixup.json").exists()     # the earlier result is kept
    assert fc.inspect_card(d)["state"] == "pending"
    (Path(d) / "cmdline.txt").write_text(fakecard.CMDLINE + "\n")
    (s / "fixup.json").write_text(json.dumps({"result": "done"}))
    assert fc.inspect_card(d)["state"] == "done"


def test_card_cli_like_the_windows_build_check(tmp_path, data):
    import froggy_detector_app as app
    d = fakecard.make(str(tmp_path / "m"), "motor")
    logs = []
    assert app.main(["--prepare-card", d, "--role", "motor", "--data-dir", data, "--settings",
                     str(tmp_path / "s.json")]) == 0
    assert fakecard.check(d, "motor") == 0
    assert app.main(["--undo-card", d, "--data-dir", data, "--settings", str(tmp_path / "s.json")]) == 0
    foreign = tmp_path / "usb"
    foreign.mkdir()
    assert app.main(["--prepare-card", str(foreign), "--data-dir", data, "--settings", str(tmp_path / "s.json")]) == 2
    assert not logs


def test_software_tar_has_the_card_scripts_and_executable_modes():
    with tarfile.open(fileobj=__import__("io").BytesIO(fc.software_tar())) as t:
        modes = {m.name: m.mode for m in t.getmembers()}
    assert modes["pi/froggy-net"] == 0o755 and modes["pi/install.sh"] == 0o755
    assert modes["froggy_motor.py"] == 0o755 and modes["motor.defaults.toml"] == 0o644
