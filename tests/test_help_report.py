"""The app's "Copy help report" (motor/app/froggy_help.py and the app around it): what a chatbot needs to help, the
failed step, safe things to try, the logs, and no secret of any kind. Also the setup progress words."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "motor" / "app"))
sys.path.insert(0, str(ROOT / "motor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakecard  # noqa: E402
import froggy_card as fc  # noqa: E402
import froggy_help as fh  # noqa: E402
import froggy_rig as fr  # noqa: E402

PSK = "k7m3pq9xw2ab"
PEM = "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH " + "PRIVATE KEY-----"


def _ctx(failed="software"):
    motor = {"role": "motor", "link": {"state": "trying", "detail": "way 2", "way": "2", "video": False},
             "fixup": {"result": "failed", "failed_step": failed, "failed_detail": "checksum wrong",
                       "steps": [{"name": "config", "result": "ok", "detail": "psk=%s leaked by mistake" % PSK}]}}
    logs = {"motor Pi fixup-log.txt": "\n".join([
        "STEP config: ok - role motor",
        "wrote psk=%s into the profile" % PSK,
        "nmcli said: 802-11-wireless-security.psk: %s" % PSK,
        PEM,
        "authorized ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIN/m+nfB6WnTxuRS0LiNcJc6asiCOz842Hch froggy-app",
        "tailscale tskey-auth-kAbCdEf123-XYZ",
        "user hash $6$rounds=5000$abcdefgh$ZYXWVUT",
        r"opened C:\Users\JuliaB\AppData\Roaming\FroggyDetector\rig",
        "control_pin = \"4821\"",
        "<keyMaterial>%s</keyMaterial>" % PSK,
        "    Key Content            : %s" % PSK,
    ]), "this app": "12:00:01 machine found at http://10.42.0.1"}
    return {"app": "froggy-detector 1.4.0", "progress": fr.describe(motor, None), "motor": motor, "camera": None,
            "logs": logs, "cards": [{"setup_id": "20261216-1", "role": "motor", "removed_secrets": ["wifi.txt"]}],
            "machine": {"state": "found", "url": "http://10.42.0.1"}, "laptop": {"wifi": [{"ssid": "froggy"}]}}


def test_report_explains_the_rig_and_the_failed_step():
    r = fh.build_report(_ctx(), [PSK])
    for words in ("FROGGY MACHINE HELP REPORT", "ChatGPT", "MOTOR PI", "CAMERA PI", "way 1", "way 2", "way 3",
                  "FAILED STEP: software", "checksum wrong", "SAFE THINGS TO TRY, IN ORDER", "1. ",
                  "never erase or re-flash a card", "without a person watching", "motor Pi status",
                  "camera Pi status", "not reachable", "machine found at"):
        assert words in r, words
    assert "Redo" in r                                          # a card problem: redo the card


def test_report_has_no_secrets():
    r = fh.build_report(_ctx(), [PSK])
    assert PSK not in r
    assert "BEGIN OPENSSH" not in r and "b3BlbnNzaC1rZXktdjEAAAAA" not in r
    assert "AAAAC3NzaC1lZDI1NTE5AAAAIN" not in r and "ssh-ed25519 [key]" in r
    assert "tskey-" not in r and "$6$" not in r and "4821" not in r and "JuliaB" not in r
    assert r"C:\Users\[user]" in r


def test_scrub_without_the_known_secret_still_hides_fields():
    out = fh.scrub("psk=hunter2abc\npassword: swordfish99\n{\"psk\": \"zz9zz9zz\"}\nKey Content : abc12345", [])
    for s in ("hunter2abc", "swordfish99", "zz9zz9zz", "abc12345"):
        assert s not in out
    keep = fh.scrub("STEP passwords-locked: ok - password login locked for: swyr", [])
    assert "swyr" in keep                                      # ordinary log words survive


def test_video_failure_gets_wifi_steps_first():
    motor = {"link": {"state": "no_video", "detail": "all three ways tried", "video": False}, "fixup": {"result": "done"}}
    p = fr.describe(motor, None)
    assert p["stage"] == "failed" and p["step"] == "camera-video"
    r = fh.build_report({"progress": p, "motor": motor}, [])
    steps = r.split("SAFE THINGS TO TRY, IN ORDER:")[1]
    assert steps.index("ribbon cable") < steps.index("network cable")


def test_progress_words():
    assert fr.describe(None, None)["stage"] == "waiting"
    assert fr.describe({"link": {"state": "trying", "detail": "way 1"}, "fixup": {"result": "done"}}, None)["line"] \
        .startswith("Camera warming up")
    ok = fr.describe({"link": {"state": "connected", "video": True, "way_name": "way 1: x"}, "fixup": {"result": "done"}},
                     {"link": {"state": "linked"}})
    assert ok["stage"] == "video"
    cam = fr.describe({"link": {"state": "trying"}}, {"fixup": {"result": "failed", "failed_step": "camera-service"}})
    assert cam["stage"] == "failed" and "camera" in cam["line"]


def test_windows_wifi_profile_is_manual_and_escaped():
    x = fr.wlan_profile_xml("froggy", "a<b&c12345")
    assert "<connectionMode>manual</connectionMode>" in x and "WPA2PSK" in x and "AES" in x
    assert "a&lt;b&amp;c12345" in x and "<hex>66726F676779</hex>" in x
    o = fr.wlan_profile_xml("froggy", None, "froggy-open")
    assert "<authentication>open</authentication>" in o and "keyMaterial" not in o and "<name>froggy-open</name>" in o


def test_mdns_answer_parser():
    import socket
    import struct
    name = b"\x06froggy\x05local\x00"
    pkt = struct.pack(">HHHHHH", 0, 0x8400, 0, 1, 0, 0) + name + struct.pack(">HHIH", 1, 0x8001, 120, 4) + \
        socket.inet_aton("169.254.10.20")
    assert fr._parse_a_records(pkt, "froggy.local") == ["169.254.10.20"]
    assert fr._parse_a_records(b"\x00" * 5, "froggy.local") == []


def test_app_report_end_to_end_has_no_secret(tmp_path):
    """The app's own report: secrets made by a real card preparation, logs from a fake machine status."""
    import froggy_detector_app as app
    data = tmp_path / "appdata"
    d = fakecard.make(str(tmp_path / "card"), "motor")
    st = app.Settings(str(data / "settings.json"))
    core = app.Core(st, log=lambda m: None)
    core.watch_cards = False
    e = core.card_action("prepare", d)
    assert e["message"].startswith("Card ready") and e["info"]["state"] == "pending"
    sec = fc.rig_secrets(str(data))
    core.rig["motor"] = {"link": {"state": "trying"}, "fixup": {"result": "done", "note": "psk=" + sec["psk"]}}
    app.LOG_RING.append("12:00 joined with " + sec["psk"])
    r = core.help_report()
    assert sec["psk"] not in r and "FROGGY MACHINE HELP REPORT" in r
    assert "BEGIN OPENSSH" not in r
    # the page state carries the card and the setup words, never a secret
    s = json.dumps(core.state())
    assert sec["psk"] not in s and "card" in s and "pending" in s


def test_presence_presets_lab_is_the_original():
    import froggy_presence as fp
    lab = fp.merge_params()
    assert lab == fp.merge_params(preset="lab")
    # the true original lab values (old-1209-edgeskip, the version before the 2026-12-09 demo day)
    assert (lab["blue_floor"], lab["blue_min"], lab["side_min"], lab["blue_rel"], lab["side_hold_rel"]) == \
        (8.0, 11.0, 30.0, 0.45, 0.3)
    assert fp.DEFAULT_PRESET == "lab"
    demo = fp.merge_params(preset="demo-2026-12-09")
    assert (demo["blue_floor"], demo["blue_min"], demo["side_min"]) == (6.0, 6.5, 14.0)
    assert lab["top_hold"] == 0.0 and lab["blue_track_cap"] == 0.0               # demo tracking off by default
    assert demo["top_hold"] > 0 and demo["blue_track_cap"] > 0
    assert fp.merge_params({"side_min": 9.0}, preset="demo-2026-12-09")["side_min"] == 9.0
