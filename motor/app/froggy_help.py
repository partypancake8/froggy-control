"""The "Copy help report": one text to paste into ChatGPT (or send to a helper) when the machine setup did not work.

It explains the machine and this setup for a chatbot, names the step that failed, lists safe things to try in
order, and adds the logs, with every secret taken out (scrub): the Wi-Fi password, any key, password or token,
the laptop user's name in paths. Nothing in it lets anyone log in.
"""
from __future__ import annotations

import json
import platform
import re
import time

INTRO = """\
FROGGY MACHINE HELP REPORT (paste all of this into ChatGPT and ask: "What should I do next? Simple steps please.")

What the machine is: the Froggy Turntable, a lab machine that spins a frog on a drum and films it. It has two small
Raspberry Pi computers. The MOTOR PI (a Raspberry Pi 3 B+ in the electronics box) runs the control page. The
CAMERA PI (a Raspberry Pi Zero W inside the drum, on its own battery) films the drum and sends the video to the motor Pi over a small private
Wi-Fi called "froggy" that the motor Pi makes. The laptop app "Froggy Detector" joins that Wi-Fi, shows the control
page and detects the frog. Nothing needs the internet or a campus network.

What the card setup did: the user put each Pi's micro SD card into the laptop once; the app wrote a one-time setup
to each card (folder froggy-setup on the card). At the next power-on each Pi ran it once as administrator, removed
old Wi-Fi logins and remote access, set a new Wi-Fi password and login key (kept only on this laptop), and then the
two Pis tried up to three ways to make the "froggy" Wi-Fi work between them, about 4 minutes each:
  way 1: the motor Pi's normal hotspot with plain WPA2 security
  way 2: the same Wi-Fi made a second way (outside the normal network manager)
  way 3: an open Wi-Fi without a password (last resort, only for this machine)
The way that carries video is remembered for every later start. A cable from the laptop to the motor Pi's network
jack is a second door: the app finds the machine there too (name froggy.local).

Rules for any advice: never erase or re-flash a card (all the lab's trials are on it); never let the drum spin
without a person watching; do not type passwords or keys into a chat; the drum must be at rest before Shut down.
"""

SAFE_STEPS = {
    "default": [
        "Close the app. Switch the machine off at the power switch, wait 10 seconds, switch it on, wait 5 minutes "
        "with the drum at rest, then open the app again.",
        "Make sure the camera Pi has power: its battery switch is under the clear top of the drum (undo the two "
        "screws on the standoffs, lift the top off). Its small green light blinks at start.",
        "Put the laptop within 3 metres of the machine.",
        "If the app still cannot reach the machine: connect a network cable from the laptop to the motor Pi's network "
        "jack in the electronics box and open the app again (it looks there too).",
        "Still failing: in the app, press Copy help report again after the next try and paste it into a new chat.",
    ],
    "camera-video": [
        "Check the camera Pi on the drum has power and its ribbon cable sits straight in both ends.",
        "Switch the whole machine off, wait 10 seconds, on again, and wait 15 minutes with the drum at rest: the two "
        "Pis try all three Wi-Fi ways (4 minutes each) and keep the first one that works.",
        "Move the laptop and any phone hotspots away from the machine during that time.",
        "If it still has no video: power off, take the camera Pi's card out (it is inside the drum, under the clear "
        "top), put it in the laptop, open the app, and choose Set it up again. Put it back and start again.",
    ],
    "card": [
        "Power the machine off before taking a card out or putting it in.",
        "Open the app with the card in the laptop: it says which Pi the card belongs to. Choose Set it up again "
        "(or Redo), then put the card back into that Pi.",
        "If the app says the card is not a Froggy card: do not force it. It may be another card.",
    ],
}

_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[private key removed]"),
    (re.compile(r"(?i)\b(psk|password|passwd|pass|secret|token|authkey|auth_key|keymaterial|key-material|"
                r"hashed_passwd|plain_text_passwd|control_pin|pin)\b(\"?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,}]+)"),
     r"\1\2[hidden]"),
    (re.compile(r"(?i)(key content\s*:\s*)\S+"), r"\1[hidden]"),
    (re.compile(r"<keyMaterial>.*?</keyMaterial>", re.S | re.I), "<keyMaterial>[hidden]</keyMaterial>"),
    (re.compile(r"\btskey-[A-Za-z0-9_-]+"), "[tailscale key removed]"),
    (re.compile(r"\b(ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp\d+)\s+[A-Za-z0-9+/=]{20,}"), r"\1 [key]"),
    (re.compile(r"\$[0-9a-z]{1,2}\$[^\s:]{8,}"), "[password hash removed]"),
    (re.compile(r"(?i)([A-Z]:\\Users\\)[^\\\s]+"), r"\1[user]"),
    (re.compile(r"(/(?:Users|home)/)[^/\s]+"), r"\1[user]"),
]


def scrub(text, secrets=()):
    """text with every known secret value and every secret-looking field taken out."""
    if not text:
        return ""
    out = str(text)
    for s in secrets:
        if s and len(s) >= 4:
            out = out.replace(s, "[hidden]")
    for rx, rep in _SECRET_PATTERNS:
        out = rx.sub(rep, out)
    return out


def _steps_for(failed):
    f = (failed or "").lower()
    if not f:
        return SAFE_STEPS["default"]
    if "video" in f or "camera" in f or "link" in f or "wifi" in f:
        return SAFE_STEPS["camera-video"] + SAFE_STEPS["default"][3:]
    if f in ("config", "software", "user", "identity") or "card" in f:
        return SAFE_STEPS["card"] + SAFE_STEPS["default"]
    return SAFE_STEPS["default"]


def build_report(ctx, secrets=()):
    """ctx: {"app": version, "progress": {"stage", "line", "step", "detail"}, "motor": status json or None,
    "camera": status json or None, "logs": {name: text}, "cards": [card records], "machine": {...}, "laptop": {...}}.
    Returns the report text, scrubbed."""
    prog = ctx.get("progress") or {}
    failed = prog.get("step") or ""
    lines = [INTRO, "=" * 70,
             "WHEN: %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
             "APP: %s on %s %s" % (ctx.get("app", "?"), platform.system(), platform.release()),
             "WHERE IT IS: %s" % (prog.get("line") or "unknown"),
             "FAILED STEP: %s%s" % (failed or "none reported",
                                    (" (%s)" % prog.get("detail")) if prog.get("detail") else ""),
             "", "SAFE THINGS TO TRY, IN ORDER:"]
    for i, s in enumerate(_steps_for(failed), 1):
        lines.append("  %d. %s" % (i, s))
    lines += ["", "=" * 70, "DETAILS FOR A HELPER (logs, no passwords or keys):", ""]
    lines.append("machine page: %s" % json.dumps(ctx.get("machine") or {}, sort_keys=True))
    lines.append("laptop network: %s" % json.dumps(ctx.get("laptop") or {}, sort_keys=True))
    for c in ctx.get("cards") or []:
        lines.append("card prepared: %s" % json.dumps({k: c.get(k) for k in ("setup_id", "role", "time",
                                                                            "removed_secrets", "scrubbed", "undone")},
                                                       sort_keys=True))
    for who in ("motor", "camera"):
        lines += ["", "--- %s Pi status (port 7899) ---" % who,
                  json.dumps(ctx.get(who), indent=1, sort_keys=True) if ctx.get(who) else "not reachable"]
    for name, text in (ctx.get("logs") or {}).items():
        tail = "\n".join((text or "").splitlines()[-200:])
        lines += ["", "--- %s (last lines) ---" % name, tail or "(empty)"]
    return scrub("\n".join(lines) + "\n", secrets)
