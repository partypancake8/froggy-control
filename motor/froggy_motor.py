#!/usr/bin/env python3
"""froggy_motor: stepper test software for the Froggy Turntable (ROB 450 Team 03).

Driver: STEPPERONLINE CL57T-V41 closed loop (default since 2026-11-09) or the older open-loop
DM320T. Pick it with [driver] model in motor.defaults.toml. See WIRING-CL57T.md and TEST-PLAN-CL57T.md.

Runs on the bench Pi 3 B+ (froggy-pi3bplus, Raspberry Pi OS Lite 64-bit) with pigpio, and on the Mac
with a fake pigpio (--dry-run, or automatically when `import pigpio` fails off the Pi).

Step generation: pigpio hardware_PWM on GPIO 18 at 50 percent duty, frequency updated
every 10 ms along a trapezoidal velocity profile. Hardware PWM gives jitter-free pulses
from the BCM PWM block, so the step rate does not depend on Linux scheduling. Wave chains
would give exact per-step acceleration and exact step counts, but a centrifuge cares about
speed, not position, and at 32 kHz a wave chain needs thousands of pulses per 10 ms tick
refilled from Python. Hardware PWM is simpler and has no underrun failure mode.

Closed-loop data the Pi reads (CL57T-V41): the ALM fault output on a GPIO, the BRK output if
wired (raw level only), PEND if a driver has one (the CL57T-V41 does not), and an optional
passive tap on the motor encoder's EA+ line for real shaft speed and following error. The
driver's RS232 tuning port protocol is not published, so nothing here talks to it.

Commands: ramp, speed, cl-test, stop, estop-test, index-test, status, ui.  Run with -h for details.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))
PIDFILE = "/tmp/froggy-motor.pid"
LOCKFILE = "/tmp/froggy-motor.lock"   # one process drives the motor at a time (live only)


SECRET_CONFIG_KEYS = ("control_pin",)


def public_config(cfg):
    """The settings as saved with every trial and shown in exports: a plain copy without the control PIN (exports
    need no PIN, so they must never carry it)."""
    c = json.loads(json.dumps(cfg or {}, default=str))
    for k in SECRET_CONFIG_KEYS:
        if k in c:
            c[k] = "(hidden)"
    return c


def stop_via_page(holder, ports=(7895, 80)):
    """`froggy-motor stop` while the page (froggy-motor.service) drives the motor: its EMERGENCY STOP, which never
    needs the PIN. 0 when the page took it."""
    import urllib.request
    for port in ports:
        req = urllib.request.Request("http://127.0.0.1:%d/api/estop" % port, data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=3) as r:
                if json.loads(r.read()).get("ok"):
                    print("stop: EMERGENCY STOP sent to the running page on port %d (%s)" % (port, holder))
                    return 0
        except Exception:
            continue
    print("error: the motor is in use by %s and its page did not answer" % holder, file=sys.stderr)
    return 4


def take_motor_lock():
    """Exclusive, non-blocking. Returns (file, None) on success or (None, holder description)."""
    import fcntl
    f = open(LOCKFILE, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        holder = f.read().strip() or "unknown process"
        f.close()
        return None, holder
    f.seek(0)
    f.truncate()
    f.write("pid %d: %s" % (os.getpid(), " ".join(os.path.basename(x) if i == 0 else x for i, x in enumerate(sys.argv))))
    f.flush()
    return f, None

# ---------------------------------------------------------------------------
# Config. Values here are the defaults; motor.defaults.toml next to this file overrides them.
# ---------------------------------------------------------------------------
CONFIG = {
    "motor": "17HS19-2004D-E1K",   # sets the current note in `status` only
    "steps_per_rev": 200,          # 1.8 degree motor
    "microstep": 16,               # 3200 pulses/rev: CL57T SW1..SW4 or DM320T SW4..SW6; 600 RPM -> 32 kHz
    "max_rpm": 600,
    "max_accel_rpm_per_s": 200,    # normal ramps are clamped to this
    "stop_decel_s": 2.0,          # normal UI Stop, clamped to max acceleration
    "emergency_decel_s": 0.5,      # e-stop and `stop` command: time to rest from any speed
    "tick_s": 0.010,               # control and log period
    "ena_settle_s": 0.20,          # CL57T manual p. 10 (t1): ENA at least 200 ms ahead of DIR
    "ena_enable_level": 0,         # GPIO level on ENA that ENABLES the driver. CL57T direct (Variant A):
                                   # GPIO high lights the ENA opto, which disables the drive (manual p. 12:
                                   # ENA left unconnected = enabled), so low = enabled. Same value as the
                                   # old NPN stage.
    "alm_blocks_start": True,      # True: an active ALM refuses starts and stops a run. False: ALM is only shown and
                                   # logged ("unverified polarity"); set True once the polarity is confirmed.
    "dir_cw_level": 0,             # GPIO level on DIR for "cw"; flip if the drum turns the wrong way
    "estop_open_level": 1,         # NC contact to ground + pull-up: open (pressed) reads 1
    "index_pulses_per_rev": 1,
    "index_stale_revs": 3.0,       # rpm_measured goes NaN after this many expected periods
    # driver outputs read by the Pi. Levels are what the GPIO reads, after the level shift in
    # WIRING-CL57T.md (5 V pull-up + 10 k / 15 k divider, output transistor pulls the pin low).
    "driver": {
        "model": "CL57T-V41",      # or "DM320T"
        "s1": "0",                 # CL57T rotary switch code: 0..3 = 2.8 A peak / 2.0 A RMS
        "loop": "closed",          # SW6 OFF = closed loop, ON = open loop
        "alm_active_level": 0,     # GPIO level that means ALARM. Forum reports say the ALM transistor
                                   # conducts in alarm, which pulls the pin low. Confirm on the bench.
        "pend_active_level": 0,    # only for drivers that have an in-position output
        "enc_ppr": 1000,           # encoder lines per rev; the tap counts EA+ rising edges
        "alm_poll_count": 2,       # consecutive 10 ms polls that confirm ALM without an edge
    },
    # bench wiring from 2026-11-09 (WIRING-CL57T.md, Variant A): PUL, DIR and ENA straight from the
    # GPIOs to PUL+, DIR+, ENA+, the minus terminals to Pi GND. No hall sensor on this bench.
    # None (or "none" / -1 in motor.defaults.toml) means not wired: the code never touches that pin.
    # alm: CL57T ALM output. pend: in-position output (the CL57T-V41 has none). brk: CL57T BRK
    # output, logged raw. enc_a: optional passive tap on the motor encoder EA+ line.
    "pins": {"pul": 18, "dir": 17, "ena": 27, "estop": 25, "index": None,
             "alm": 22, "pend": None, "brk": None, "enc_a": None},
    # the bench Pi 3 B+ has no camera: motor.defaults.toml sets camera = false, and then the ui starts no
    # rpicam-vid, serves no :8889 stream and hides the preview panel. Nothing else uses the camera.
    "camera": True,
    # trial store (trials/<id>.json.gz, one per actuation): oldest deleted first past either limit
    "trials_keep": 500,
    "trials_max_mb": 200,
    "camera_cmd": "rpicam-vid -t 0 -n --codec mjpeg --width 960 --height 540 "
                  "--framerate 20 --rotation 180 -o -",
    # drum camera (Pi Zero W froggy-zero, froggy-cam.service): raw H.264 over TCP. Since 2026-12-02 the camera hub
    # (`froggy_motor.py cam-hub`, froggy-cam-hub.service) runs on the motor Pi: ONE reader of the Zero's stream that
    # feeds the page's MJPEG picture (ffmpeg, rotated) and the per-trial video recorder (H.264 copied, never
    # re-encoded). Sources are tried in order: the fixed address on the machine's own "froggy" hotspot first (no name
    # lookup to wait for), then by name (mDNS). Other addresses (a lab network, a VPN) go in motor.local.toml, which
    # is never shipped. The old Mac relay (`cam-relay`) is kept as a fallback.
    "drum_camera": ["tcp://10.42.0.2:8554", "tcp://froggy-zero.local:8554"],
    "drum_camera_rotate": 180,
    "drum_camera_fps": 30,         # the Zero's encoder rate (froggy-cam.service CAM_FPS)
    "cam_port": 7885,              # camera hub: /stream.mjpg, /stats on this port of the same host as the page
    "drum_camera_hub": False,      # true where the hub runs (motor.defaults.toml on the machine): the page shows its picture
    # per-trial video (raw H.264 from the Zero, remuxed to MP4 with a 180 degree display flag; no re-encode)
    "video": True,
    "video_preroll_s": 2.0,        # seconds kept from before START
    "video_postroll_s": 2.0,       # seconds recorded after the motor is at rest
    "video_keep": 300,             # at most this many trial videos; the oldest is deleted first
    "video_max_mb": 8000,          # and at most this many MB of video
    "video_min_free_mb": 1500,     # never record when the SD card has less free than this (the run still goes)
    # page access: an optional PIN for everything that starts or changes motion (STOP and E-STOP never need it).
    # Empty (the shipped default, since 2026-12-07) means no PIN at all: nothing is asked anywhere. A PIN is only
    # asked for when someone sets one here, in motor.local.toml or in FROGGY_CONTROL_PIN (which overrides both).
    "control_pin": "",
    "pin_max_tries": 5,            # wrong PINs in a row before the lockout
    "pin_lockout_s": 60,
    # camera Pi remote commands (power off, set clock): ssh key restricted to one forced command on froggy-zero.
    # "~" is the home of the account the motor program runs as; zero_user "" means that same account name.
    # The camera Pi's host key is learned on first use (accept-new) and then checked: a rebuilt camera Pi shows
    # "camera Pi host key changed" in the Setup panel until pi/install.sh --zero-hostkey-scan 10.42.0.2 is run.
    "zero_ssh_key": "~/.ssh/froggy_zero_ed25519",
    "zero_known_hosts": "~/.ssh/known_hosts_froggy_zero",
    "zero_user": "",
}

# Files kept on the Pi next to the code, never shipped (all listed in .gitignore):
#   motor.local.toml  this machine's own settings over motor.defaults.toml (lab camera addresses, an optional PIN)
#   control-pin.txt   a random control PIN made by older versions (no longer made or read)
#   .hotspot-psk      the "froggy" Wi-Fi password (pi/install.sh makes or keeps it)
LOCAL_CONFIG_NAME = "motor.local.toml"
HOTSPOT_PSK_PATH = os.path.join(HERE, ".hotspot-psk")
NET_MODE_PATH = "/etc/default/froggy-net"
SETUP_STATUS_PATH = "/var/lib/froggy-setup/public/status.json"     # written by pi/cardsetup/froggy-link

MOTORS = {
    # rated phase current; DM320T peak current is set on SW1..SW3 (see WIRING.md),
    # CL57T peak current on the S1 rotary switch (see WIRING-CL57T.md)
    "17HS08-1004": {"rated_a": 1.0, "dip_current": "1.3 A peak / 0.92 A RMS (SW1 ON, SW2 ON, SW3 OFF)",
                    "cl57t": "too small for the CL57T: its lowest setting is 2.8 A peak"},
    "17HS19-2004": {"rated_a": 2.0, "dip_current": "2.2 A peak / 1.56 A RMS (SW1 OFF, SW2 OFF, SW3 OFF)",
                    "cl57t": "S1 code 0..3 (2.8 A peak / 2.0 A RMS)"},
    "17HS19-2004D-E1K": {"rated_a": 2.0, "dip_current": "2.2 A peak / 1.56 A RMS (SW1 OFF, SW2 OFF, SW3 OFF)",
                         "cl57t": "S1 code 0..3 (2.8 A peak / 2.0 A RMS)"},
}

# CL57T(V4.0) manual p. 6 (section 5.1): code -> (peak A, RMS A, velocity Ki, position Kp, velocity Kp)
CL57T_S1 = {}
for _i, _c in enumerate("0123456789ABCDEF"):
    _amp = (2.8, 2.0) if _i < 4 else (5.6, 4.0) if _i < 10 else (7.0, 5.0)
    _gain = [(0, 25, 25), (0, 50, 15), (16, 25, 25), (16, 50, 15),
             (0, 25, 25), (0, 50, 15), (0, 100, 5), (16, 25, 25), (16, 50, 15), (16, 100, 5),
             (0, 25, 25), (0, 50, 15), (0, 100, 5), (16, 25, 25), (16, 50, 15), (16, 100, 5)][_i]
    CL57T_S1[_c] = _amp + _gain

# CL57T(V4.0) manual p. 7 (section 5.2.1): microstep -> SW1..SW4 (True = on)
CL57T_MICROSTEP = {
    1: "on on on on", 4: "off on on on", 8: "on off on on", 16: "off off on on",
    32: "on on off on", 64: "off on off on", 128: "on off off on", 256: "off off off on",
    5: "on on on off", 10: "off on on off", 20: "on off on off", 25: "off off on off",
    40: "on on off off", 50: "off on off off", 100: "on off off off", 200: "off off off off",
}

DRIVERS = {
    "DM320T": {"closed_loop": False, "max_pulse_hz": 60000,
               "outputs": "no fault or in-position output"},
    "CL57T-V41": {"closed_loop": True, "max_pulse_hz": 500000,
                  "outputs": "ALM, BRK, COM- on P1; no PEND terminal"},
}

OPTIONAL_PINS = ("ena", "index", "alm", "pend", "brk", "enc_a")

LOG_COLUMNS = ["t_s", "rpm_cmd", "step_hz", "rpm_measured", "rpm_encoder", "alm", "estop", "phase"]

# cl-test writes one row every 100 ms with these columns
CL_COLUMNS = ["t_s", "rpm_cmd", "step_hz", "rpm_hall", "rpm_encoder", "cmd_rev", "enc_rev",
              "follow_err_deg", "alm", "pend", "brk", "estop", "phase"]


def local_config_path():
    """motor.local.toml next to the code, or FROGGY_LOCAL_CONFIG (empty = none, used by the tests)."""
    env = os.environ.get("FROGGY_LOCAL_CONFIG")
    if env is not None:
        return env or None
    return os.path.join(HERE, LOCAL_CONFIG_NAME)


def load_config(path=None):
    """CONFIG, then motor.defaults.toml (or path), then, for the default file only, a machine's own motor.toml (older
    deploys kept their settings under that name; it is never in the repo) and motor.local.toml: the owner's own
    settings (lab camera addresses, a chosen control PIN) that are never shipped. Later files win key by key."""
    cfg = json.loads(json.dumps(CONFIG))
    files = [path or os.path.join(HERE, "motor.defaults.toml")]
    if path is None and local_config_path():
        if os.environ.get("FROGGY_LOCAL_CONFIG") is None:
            files.append(os.path.join(HERE, "motor.toml"))
        files.append(local_config_path())
    for fpath in files:
        if not os.path.exists(fpath):
            continue
        import tomllib
        with open(fpath, "rb") as f:
            over = tomllib.load(f)
        pins = over.pop("pins", {})
        drv = over.pop("driver", {})
        cfg.update(over)
        cfg["pins"].update(pins)
        cfg["driver"].update(drv)
    for k in OPTIONAL_PINS:
        if cfg["pins"].get(k) in (None, "", "none", "None", -1, False):
            cfg["pins"][k] = None
    cfg["driver"]["s1"] = str(cfg["driver"].get("s1", "0")).upper()
    return cfg


def ena_wired(cfg):
    return cfg["pins"].get("ena") is not None


def driver_info(cfg):
    return DRIVERS.get(cfg["driver"]["model"], {"closed_loop": False, "max_pulse_hz": 0, "outputs": "unknown driver"})


def closed_loop(cfg):
    return bool(driver_info(cfg)["closed_loop"]) and cfg["driver"].get("loop", "closed") == "closed"


def rpm_to_hz(cfg, rpm):
    return rpm / 60.0 * cfg["steps_per_rev"] * cfg["microstep"]


def on_pi():
    try:
        with open("/proc/device-tree/model") as f:
            return "Raspberry Pi" in f.read()
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Fake pigpio: records what would have happened, simulates the rotor and the hall index.
# ---------------------------------------------------------------------------
class FakeClock:
    """Instant clock for tests and --sim-fast: sleep() advances time."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)


class _FakeCB:
    def __init__(self, pi, gpio, edge, func):
        self.pi, self.gpio, self.edge, self.func = pi, gpio, edge, func
        self.n = 0

    def tally(self):
        return self.n

    def cancel(self):
        if self in self.pi._cbs:
            self.pi._cbs.remove(self)


class FakePi:
    INPUT, OUTPUT, PUD_UP, PUD_DOWN, PUD_OFF = 0, 1, 2, 1, 0
    RISING_EDGE, FALLING_EDGE, EITHER_EDGE = 0, 1, 2

    def __init__(self, cfg, clock=time.monotonic, estop_at=None, stall_rpm=None, alarm_at=None):
        self.cfg = cfg
        self.clock = clock
        self.t0 = clock()
        self.connected = True
        self.levels = {}
        self.modes = {}
        self.pulls = {}
        self.freq = 0
        self.pwm_calls = []        # (t, freq)
        self.writes = []           # (t, gpio, level)
        self.steps = 0.0           # pulses actually emitted, integrated over time
        self.shaft = 0.0           # where the rotor really is, in step units (lags self.steps on a stall)
        self._last_t = self.t0
        self._cbs = []
        self._estop_at = estop_at
        self._alarm_at = alarm_at
        self._lock = threading.RLock()
        # simulated motor limits: above stall_rpm the rotor loses sync. Open loop (DM320T, or SW6 ON)
        # it just stops and whines with no fault, as on the 2026-10-26 bench. Closed loop, the driver
        # sees the following error grow and raises ALM, which frees the shaft until repower().
        self.stall_rpm = stall_rpm
        self.stalled = False
        self.alarm = False
        self.alarm_cause = ""
        self.follow_alarm_rev = 0.25       # simulated driver threshold, not a manual value
        self._closed = closed_loop(cfg)
        p = cfg["pins"]
        self.levels[p["estop"]] = 1 - cfg["estop_open_level"]  # closed contact
        if p.get("index") is not None:
            self.levels[p["index"]] = 1
        if p.get("alm") is not None:
            self.levels[p["alm"]] = 1 - cfg["driver"]["alm_active_level"]
        if p.get("pend") is not None:
            self.levels[p["pend"]] = 1 - cfg["driver"]["pend_active_level"]
        if p.get("brk") is not None:
            self.levels[p["brk"]] = 1
        if p.get("enc_a") is not None:
            self.levels[p["enc_a"]] = 0
        self._spr = cfg["steps_per_rev"] * cfg["microstep"]
        self._steps_per_pulse_rev = self._spr / cfg["index_pulses_per_rev"]
        self._next_index = self._steps_per_pulse_rev * 0.25   # magnet a quarter turn away
        self._steps_per_enc = self._spr / cfg["driver"]["enc_ppr"]
        self._next_enc = self._steps_per_enc * 0.5

    # time and simulation
    def _now(self):
        return self.clock() - self.t0

    def _tick_at(self, t):
        return int(round(t * 1e6)) & 0xFFFFFFFF

    def _advance(self):
        with self._lock:
            self._advance_locked()

    def _advance_locked(self):
        now = self._now()
        if self._estop_at is not None and now >= self._estop_at:
            self._estop_at = None
            self.press_estop(at=now)
        if self._alarm_at is not None and now >= self._alarm_at:
            self._alarm_at = None
            self.raise_alarm("simulated fault", at=now)
        t_prev = self._last_t - self.t0
        dt = now - t_prev
        if dt > 0 and self.freq > 0:
            self.steps += self.freq * dt
            rpm = self.freq / self._spr * 60.0
            if self.stall_rpm is not None and rpm >= self.stall_rpm:
                self.stalled = True
            if not self.stalled and not self.alarm:
                self._turn_shaft(self.freq * dt, t_prev, dt)
            elif self.stalled and self._closed and not self.alarm \
                    and (self.steps - self.shaft) / self._spr > self.follow_alarm_rev:
                self.raise_alarm("position following error", at=now)
        elif self.freq == 0:
            self.stalled = False                   # from rest the rotor pulls back into sync
            self.shaft = self.steps
        self._last_t = self.t0 + now

    def _turn_shaft(self, dsteps, t_prev, dt):
        s0 = self.shaft
        self.shaft += dsteps
        p = self.cfg["pins"]
        while p.get("index") is not None and self.shaft >= self._next_index:
            t_edge = t_prev + (self._next_index - s0) / dsteps * dt
            self._next_index += self._steps_per_pulse_rev
            self._fire(p["index"], 0, t_edge)
            self._fire(p["index"], 1, t_edge + 0.001)
        if p.get("enc_a") is None:
            return
        while self.shaft >= self._next_enc:
            t_edge = t_prev + (self._next_enc - s0) / dsteps * dt
            self._next_enc += self._steps_per_enc
            self._fire(p["enc_a"], 1, t_edge)
            self.levels[p["enc_a"]] = 0

    def raise_alarm(self, cause, at=None):
        """Driver fault: ALM output goes active, the shaft goes free (manual p. 11), latched."""
        self.alarm = True
        self.alarm_cause = cause
        g = self.cfg["pins"].get("alm")
        if g is not None:
            self._fire(g, self.cfg["driver"]["alm_active_level"], self._now() if at is None else at)

    def repower(self):
        """The only reset the manual gives for a CL57T alarm (p. 11)."""
        self.alarm = False
        self.stalled = False
        self.shaft = self.steps
        g = self.cfg["pins"].get("alm")
        if g is not None:
            self._fire(g, 1 - self.cfg["driver"]["alm_active_level"], self._now())

    def _fire(self, gpio, level, t):
        self.levels[gpio] = level
        for cb in list(self._cbs):
            if cb.gpio != gpio:
                continue
            if cb.edge == self.EITHER_EDGE or (cb.edge == self.FALLING_EDGE and level == 0) \
                    or (cb.edge == self.RISING_EDGE and level == 1):
                cb.n += 1
                if cb.func is not None:
                    cb.func(gpio, level, self._tick_at(t))

    def press_estop(self, at=None):
        self._fire(self.cfg["pins"]["estop"], self.cfg["estop_open_level"], self._now() if at is None else at)

    def release_estop(self):
        self._fire(self.cfg["pins"]["estop"], 1 - self.cfg["estop_open_level"], self._now())

    # pigpio API subset
    def set_mode(self, g, m):
        self.modes[g] = m

    def set_pull_up_down(self, g, p):
        self.pulls[g] = p

    def set_glitch_filter(self, g, us):
        pass

    def write(self, g, level):
        self._advance()
        self.levels[g] = level
        self.writes.append((self._now(), g, level))

    def read(self, g):
        self._advance()
        return self.levels.get(g, 0)

    def hardware_PWM(self, g, freq, duty):
        self._advance()
        self.freq = int(freq) if duty else 0
        self.pwm_calls.append((self._now(), self.freq))
        return 0

    def get_PWM_frequency(self, g):
        return self.freq

    def get_current_tick(self):
        self._advance()
        return self._tick_at(self._now())

    def get_pigpio_version(self):
        return "fake"

    def callback(self, g, edge, func=None):
        cb = _FakeCB(self, g, edge, func)
        self._cbs.append(cb)
        return cb

    def stop(self):
        self.connected = False


def connect(cfg, dry_run=False, clock=time.monotonic, estop_at=None, stall_rpm=None, alarm_at=None):
    """Return (pi, backend_name)."""
    if not dry_run:
        try:
            import pigpio  # noqa
        except ImportError:
            if on_pi():
                sys.exit("pigpio is not installed on this Pi: run deploy.sh (it installs the vendored .debs)")
            dry_run = True
    if dry_run:
        return FakePi(cfg, clock=clock, estop_at=estop_at, stall_rpm=stall_rpm,
                      alarm_at=alarm_at), "fake pigpio (dry run)"
    import pigpio
    pi = pigpio.pi()
    if not pi.connected:
        sys.exit("pigpiod is not running: sudo systemctl enable --now pigpiod")
    # pigpio keeps its constants on the module; mirror them on the pi object like FakePi has them
    for k in ("INPUT", "OUTPUT", "PUD_UP", "PUD_DOWN", "PUD_OFF", "RISING_EDGE", "FALLING_EDGE", "EITHER_EDGE"):
        setattr(pi, k, getattr(pigpio, k))
    return pi, "pigpio %s" % pi.get_pigpio_version()


# ---------------------------------------------------------------------------
# Velocity profile
# ---------------------------------------------------------------------------
@dataclass
class Profile:
    segs: list = field(default_factory=list)   # (t0, t1, r0, r1, phase)

    def add(self, dur, r0, r1, phase):
        t0 = self.segs[-1][1] if self.segs else self.start
        self.segs.append((t0, t0 + max(0.0, dur), r0, r1, phase))
        return self

    start: float = 0.0

    @property
    def end(self):
        return self.segs[-1][1] if self.segs else self.start

    def at(self, t):
        """(rpm, phase) at absolute time t."""
        for t0, t1, r0, r1, ph in self.segs:
            if t < t1:
                if t < t0:
                    return r0, ph
                return r0 + (r1 - r0) * (t - t0) / (t1 - t0), ph
        return (self.segs[-1][3], "done") if self.segs else (0.0, "done")

    def area_rev(self):
        """Revolutions under the profile (rpm integrated over time / 60)."""
        return sum((t1 - t0) * (r0 + r1) / 2 for t0, t1, r0, r1, _ in self.segs) / 60.0


def plan_ramp(cfg, rpm, accel_s, hold_s, decel_s, start=0.0, r_now=0.0):
    """Trapezoid from r_now to rpm, hold, then to rest. Accel/decel are clamped to max_accel."""
    amax = cfg["max_accel_rpm_per_s"]
    warn = []
    up = abs(rpm - r_now) / max(rpm, 1e-9) * accel_s
    need_up = abs(rpm - r_now) / amax
    if up < need_up - 1e-9:
        warn.append("accel %.2f s too fast, using %.2f s" % (up, need_up))
        up = need_up
    need_dn = rpm / amax
    if decel_s < need_dn - 1e-9:
        warn.append("decel %.2f s too fast, using %.2f s" % (decel_s, need_dn))
        decel_s = need_dn
    p = Profile(start=start)
    p.add(up, r_now, rpm, "accel").add(hold_s, rpm, rpm, "hold").add(decel_s, rpm, 0.0, "decel")
    return p, warn


def plan_decel(start, r_now, dur, phase):
    return Profile(start=start).add(dur if r_now > 0 else 0.0, r_now, 0.0, phase)


def plan_speed(cfg, rpm, change_s, start=0.0, r_now=0.0):
    """Change speed smoothly, then hold until another command arrives."""
    duration = max(change_s, abs(rpm - r_now) / cfg["max_accel_rpm_per_s"])
    phase = "accel" if rpm >= r_now else "decel"
    return Profile(start=start).add(duration, r_now, rpm, phase).add(math.inf, rpm, rpm, "hold")


# ---------------------------------------------------------------------------
# Hall index
# ---------------------------------------------------------------------------
class Index:
    def __init__(self, cfg, pi, start_tick):
        self.cfg, self.pi, self.start_tick = cfg, pi, start_tick
        self.lock = threading.Lock()
        self.t_us = []          # pulse times, microseconds since controller start

    def on_edge(self, gpio, level, tick):
        with self.lock:
            self.t_us.append((tick - self.start_tick) & 0xFFFFFFFF)
            if len(self.t_us) > 4000:
                del self.t_us[:2000]

    def now_us(self):
        return (self.pi.get_current_tick() - self.start_tick) & 0xFFFFFFFF

    def rpm(self, rpm_cmd=None):
        """Speed from the last full period; NaN when fewer than 2 pulses or the last is stale."""
        with self.lock:
            if len(self.t_us) < 2:
                return math.nan
            a, b = self.t_us[-2], self.t_us[-1]
        per = (b - a) / 1e6
        if per <= 0:
            return math.nan
        since = (self.now_us() - b) / 1e6
        if since > max(self.cfg["index_stale_revs"] * per, 0.2):
            return math.nan
        # a pulse that is late bounds the speed from above, so a slowing drum reads as slowing
        return 60.0 / max(per, since) / self.cfg["index_pulses_per_rev"]

    def rpm_between(self, t0_us, t1_us):
        with self.lock:
            ts = [t for t in self.t_us if t0_us <= t <= t1_us]
        if len(ts) < 2:
            return math.nan
        return 60.0 * (len(ts) - 1) / ((ts[-1] - ts[0]) / 1e6) / self.cfg["index_pulses_per_rev"]

    def count(self):
        with self.lock:
            return len(self.t_us)


class EncoderTap:
    """Counts rising edges on the motor encoder's EA+ line (passive tap, see WIRING-CL57T.md).

    One edge per encoder line, so enc_ppr (1000) edges per shaft rev, 10 kHz at 600 RPM. The edges are
    counted by pigpiod's own callback thread; Python only reads callback.tally() once every WINDOW_S
    (100 ms), so there is no Python work per edge. Speed is the tally change over that interval.
    Direction is not decoded: the run's DIR gives the sign.
    """
    WINDOW_S = 0.1

    def __init__(self, cfg, pi):
        self.cfg, self.pi = cfg, pi
        self.wired = cfg["pins"].get("enc_a") is not None
        self.cb = None
        self.n = 0
        self._t = None
        self._n = 0
        self._rpm = 0.0

    def attach(self, cb):
        self.cb = cb

    def refresh(self):
        if self.cb is not None:
            self.n = self.cb.tally()
        return self.n

    def count(self):
        return self.n

    def sample(self, t):
        """Read the tally if 100 ms passed. True when a new sample was taken."""
        if not self.wired:
            return False
        if self._t is None:
            self._t, self._n = t, self.refresh()
            return True
        if t - self._t < self.WINDOW_S - 1e-9:
            return False
        n = self.refresh()
        self._rpm = (n - self._n) / self.cfg["driver"]["enc_ppr"] / (t - self._t) * 60.0
        self._t, self._n = t, n
        return True

    def rpm(self):
        return self._rpm if self.wired else math.nan


def _num(x, fmt="%.2f"):
    return "nan" if x is None or (isinstance(x, float) and math.isnan(x)) else fmt % x


class ClTest:
    """cl-test: a 100 ms CSV of everything the Pi can see during one ramp, and a verdict line."""

    def __init__(self, ctl, rpm, path):
        self.rpm, self.path = rpm, path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.f = open(path, "w", newline="")
        self.w = csv.writer(self.f)
        self.w.writerow(CL_COLUMNS)
        self.rows = []
        self.alarm_t = None
        self.alarm_rpm = None
        self.verdict = ""

    def add_row(self, t, st):
        """One row from the controller's 100 ms sample (Controller._sample feeds this and the trial)."""
        row = ["%.3f" % t, st["rpm_cmd"], st["step_hz"], st["rpm_hall"], st["rpm_encoder"], st["cmd_rev"],
               st["enc_rev"], st["follow_err_deg"], st["alm"], st["pend"], st["brk"], st["estop"], st["phase"]]
        self.rows.append(dict(zip(CL_COLUMNS, [t] + row[1:])))
        self.w.writerow([_num(v) if isinstance(v, float) else ("na" if v is None else v) for v in row])
        self.f.flush()

    def note_alarm(self, t, rpm):
        if self.alarm_t is None:
            self.alarm_t, self.alarm_rpm = t, rpm

    def finish(self, ctl):
        self.f.close()
        self.verdict = cl_verdict(self.rows, self.rpm, self.alarm_t, self.alarm_rpm, ctl.estop_events, self.path,
                                  closed=closed_loop(ctl.cfg), enc_no_pulses=ctl.enc_no_pulses_run)
        return self.verdict


def cl_verdict(rows, rpm_target, alarm_t, alarm_rpm, estop_events, path, closed=True, enc_no_pulses=False):
    """One line: reached N RPM, tracking error ..., alarms ... (from the 100 ms rows).

    With no encoder tap (the 2026-11 bench before GPIO 5 was wired) the Pi cannot see the shaft, so the
    line says so instead of pretending: commanded RPM, the ALM state over the run, and what a clean
    closed loop run does and does not prove."""
    def ok(v):
        return v is not None and not (isinstance(v, float) and math.isnan(v))
    # hold rows, minus the first 0.2 s: the 100 ms speed window still straddles the end of the ramp there
    hold_all = [r for r in rows if r["phase"] == "hold"]
    hold = hold_all[2:] if len(hold_all) > 4 else hold_all
    src_key, src = None, "commanded only"
    for key, name in (("rpm_encoder", "encoder tap"), ("rpm_hall", "index")):
        if not enc_no_pulses and any(ok(r[key]) for r in (hold or rows)):
            src_key, src = key, name
            break
    peak_cmd = max([r["rpm_cmd"] for r in rows] or [0.0])
    if src_key is None:
        if enc_no_pulses:
            reached = "reached %.0f RPM commanded (Encoder: no pulses, check EA+ wire)" % peak_cmd
        else:
            reached = "reached %.0f RPM commanded (encoder tap not wired, shaft speed not measured)" % peak_cmd
        track = "tracking error unknown"
    else:
        hold_base = [r[src_key] for r in hold if ok(r[src_key])]
        if hold_base:
            meas = sum(hold_base) / len(hold_base)          # mean over the hold
        else:
            meas = max(r[src_key] for r in rows if ok(r[src_key]))   # no hold reached: best seen
        reached = "reached %.1f RPM (%s, %.0f commanded)" % (meas, src, rpm_target)
        errs = [abs(r[src_key] - r["rpm_cmd"]) / r["rpm_cmd"] * 100 for r in hold
                if ok(r[src_key]) and r["rpm_cmd"] > 1]
        if errs:
            track = "tracking error mean %.2f %% max %.2f %% over %.1f s of hold" % (
                sum(errs) / len(errs), max(errs), len(errs) * 0.1)
        else:
            track = "tracking error n/a (no measured hold)"
        fe = [abs(r["follow_err_deg"]) for r in rows if ok(r["follow_err_deg"])]
        if fe:
            end = [r["follow_err_deg"] for r in (hold or rows) if ok(r["follow_err_deg"])]
            track += ", following error %.3f rev at hold end, max %.3f rev" % (
                (end[-1] if end else fe[-1]) / 360.0, max(fe) / 360.0)
    samples = [r.get("alm") for r in rows if r.get("alm") is not None]
    active = sum(1 for a in samples if a)
    if not samples:
        alm_state = "ALM not wired"
    elif active:
        alm_state = "ALM active in %d of %d samples" % (active, len(samples))
    else:
        alm_state = "ALM ok in all %d samples" % len(samples)
    if alarm_t is not None:
        alarms = "alarms: ALM at %.2f s with %.0f rpm commanded (count the red LED blinks, then repower)" % (
            alarm_t, alarm_rpm)
    else:
        alarms = "alarms none"
    if estop_events:
        alarms += ", e-stop events %d" % estop_events
    note = ""
    if src_key is None and alarm_t is None and samples:
        note = ("; closed loop with no fault 7: the driver followed every pulse it received, but pulses missed "
                "at its 3.3 V inputs would not show" if closed else
                "; open loop: a stall or missed pulses would not show")
    return "verdict: %s, %s, %s (%s)%s; log %s" % (reached, track, alarms, alm_state, note, path)


# ---------------------------------------------------------------------------
# Trials: one record per actuation (rest to rest), saved as trials/<id>.json.gz.
# ---------------------------------------------------------------------------
TRIALS_DIR = os.environ.get("FROGGY_TRIALS_DIR") or os.path.join(HERE, "trials")   # Pi: ~/froggy-motor/trials
TRIAL_FORMAT = "froggy-trial-1"
TRIAL_ID_RE = re.compile(r"^\d{8}T\d{6}\.\d{3}Z-[0-9a-f]{6}$")
TRIAL_SAMPLE_S = 0.1
# one row every 100 ms; values are null when a signal is not wired or not measurable
TRIAL_COLUMNS = ["t_s", "rpm_cmd", "rpm_target", "rpm_encoder", "follow_err_rev", "follow_err_pct",
                 "ena", "alm", "estop", "phase"]
_trial_id_lock = threading.Lock()
_trial_last_ms = [0]
_sw_version = []


def new_trial_id(now=None):
    """UTC timestamp to the millisecond plus 6 random hex digits; strictly increasing within a process."""
    import secrets
    ms = int((time.time() if now is None else now) * 1000)
    with _trial_id_lock:
        ms = max(ms, _trial_last_ms[0] + 1)
        _trial_last_ms[0] = ms
    return "%s.%03dZ-%s" % (time.strftime("%Y%m%dT%H%M%S", time.gmtime(ms // 1000)), ms % 1000, secrets.token_hex(3))


def valid_trial_id(tid):
    return isinstance(tid, str) and bool(TRIAL_ID_RE.match(tid))


def software_version():
    """sha256 of this file, first 12 hex digits (the Pi copy is deployed with rsync, no git there)."""
    if not _sw_version:
        import hashlib
        try:
            with open(os.path.abspath(__file__), "rb") as f:
                _sw_version.append("froggy_motor.py sha256:" + hashlib.sha256(f.read()).hexdigest()[:12])
        except OSError:
            _sw_version.append("unknown")
    return _sw_version[0]


_host = []


def _hostname():
    if not _host:
        import socket
        _host.append(socket.gethostname())
    return _host[0]


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch)) + ".%03dZ" % (int(epoch * 1000) % 1000)


def _clean(v, nd=4):
    """JSON-safe number: NaN and inf become null, floats are rounded."""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, float):
        return None if not math.isfinite(v) else round(v, nd)
    return v


class Trial:
    """The open trial: metadata, events and 100 ms samples. Control thread writes, HTTP threads copy."""

    def __init__(self, ctl, mode, rpm, accel_s, hold_s, decel_s, direction, continuous):
        import socket
        self.lock = threading.Lock()
        self.t0 = ctl.t()
        self.epoch0 = time.time()
        self.id = new_trial_id(self.epoch0)
        cfg = ctl.cfg
        self.meta = {
            "id": self.id, "format": TRIAL_FORMAT, "start": _iso(self.epoch0), "start_epoch": round(self.epoch0, 3),
            "end": None, "end_epoch": None, "duration_s": None,
            "mode": mode, "rpm": _clean(float(rpm), 2), "dir": direction,
            "accel_s": _clean(float(accel_s), 3), "hold_s": None if continuous else _clean(float(hold_s), 3),
            "decel_s": None if continuous else _clean(float(decel_s), 3),
            "config": public_config(cfg),
            "driver_settings": driver_switch_text(cfg), "software": software_version(),
            "hostname": socket.gethostname(), "dry_run": isinstance(ctl.pi, FakePi),
            "stop_cause": None, "cl_verdict": None, "summary": None,
            "sample_period_s": TRIAL_SAMPLE_S, "columns": TRIAL_COLUMNS,
        }
        self.events = []
        self.samples = []
        self.cause = None
        # laptop detector app (froggy_detector_app): sampled every 100 ms with the trial samples
        self.det = {"samples": 0, "connected": 0, "modes": {}, "first": None, "was": None, "disconnects": 0,
                    "lost_t_s": None, "app": None}
        self.event(ctl, "start", mode=mode, rpm=self.meta["rpm"], dir=direction, accel_s=self.meta["accel_s"],
                   hold_s=self.meta["hold_s"], decel_s=self.meta["decel_s"])

    def rel(self, ctl):
        return round(ctl.t() - self.t0, 3)

    def event(self, ctl, kind, **detail):
        ev = {"t_s": self.rel(ctl), "kind": kind}
        ev.update({k: _clean(v, 3) for k, v in detail.items()})
        with self.lock:
            self.events.append(ev)

    CAUSE_RANK = {"complete": 0, "stop": 1, "estop": 2, "exit": 2, "fault": 2, "alarm": 3}

    def set_cause(self, cause):
        """The most severe cause wins (alarm, then estop / exit / fault, then stop); the first among equals."""
        rank = self.CAUSE_RANK.get
        if self.cause is None or rank(cause, 1) > rank(self.cause, 1):
            self.cause = cause

    def add_sample(self, ctl, t, st):
        row = [round(t - self.t0, 3), _clean(st["rpm_cmd"], 2), _clean(float(ctl.target_rpm), 2),
               _clean(st["rpm_encoder"], 2),
               _clean(st["follow_err_deg"] / 360.0 if st["follow_err_deg"] is not None else None, 4),
               _clean(ctl._follow_pct, 2), ctl._ena_level, st["alm"], st["estop"], st["phase"]]
        with self.lock:
            self.samples.append(row)

    def note_detector(self, t_rel, snap):
        """One 100 ms look at the detector app link (control thread)."""
        d = self.det
        on = bool(snap.get("connected"))
        d["samples"] += 1
        if d["first"] is None:
            d["first"] = on
        if on:
            d["connected"] += 1
            m = str(snap.get("mode") or "?")
            d["modes"][m] = d["modes"].get(m, 0) + 1
            d["app"] = snap.get("app")
        elif d["was"]:
            d["disconnects"] += 1
            d["lost_t_s"] = round(t_rel, 2)
        d["was"] = on

    def detector_summary(self):
        d = self.det
        n = d["samples"]
        return {"connected_fraction": round(d["connected"] / n, 3) if n else 0.0,
                "connected_at_start": bool(d["first"]), "connected_at_end": bool(d["was"]),
                "modes": {k: round(v * TRIAL_SAMPLE_S, 1) for k, v in d["modes"].items()},
                "disconnects": d["disconnects"], "last_lost_t_s": d["lost_t_s"], "app": d["app"],
                "note": "seconds of the trial in each detector mode; disconnects never stop the motor"}

    def snapshot(self):
        """Copy for /api/trials/current (any thread)."""
        with self.lock:
            return {"meta": dict(self.meta), "events": list(self.events), "samples": list(self.samples)}

    def close(self, ctl, cause, cl_verdict=None):
        self.set_cause(cause)
        dur = round(ctl.t() - self.t0, 3)
        self.event(ctl, "end", cause=self.cause)
        idx = {c: i for i, c in enumerate(TRIAL_COLUMNS)}
        with self.lock:
            s = self.samples
            enc = [r[idx["rpm_encoder"]] for r in s if r[idx["rpm_encoder"]] is not None]
            fe = [abs(r[idx["follow_err_rev"]]) for r in s if r[idx["follow_err_rev"]] is not None]
            lab = self.meta.get("lab")
            if isinstance(lab, dict) and lab.get("outcome") is None and self.cause in ("estop", "alarm", "fault", "exit"):
                lab["outcome"] = "aborted"
            self.meta["detector"] = self.detector_summary()
            self.meta.update({
                "end_epoch": round(self.epoch0 + dur, 3), "end": _iso(self.epoch0 + dur), "duration_s": dur,
                "stop_cause": self.cause, "cl_verdict": cl_verdict,
                "summary": {
                    "max_rpm_cmd": max([r[idx["rpm_cmd"]] or 0.0 for r in s] or [0.0]),
                    "max_rpm_encoder": max(enc) if enc else None,
                    "follow_err_rev_mean": round(sum(fe) / len(fe), 4) if fe else None,
                    "follow_err_rev_max": max(fe) if fe else None,
                    "alarm_edges": sum(1 for e in self.events if e["kind"] in ("alarm", "alm_edge")),
                    "estop_events": sum(1 for e in self.events if e["kind"] == "estop"),
                    "samples": len(s), "duration_s": dur,
                },
            })
            return {"meta": self.meta, "events": self.events, "samples": self.samples}


class TrialStore:
    """trials/<id>.json.gz, gzip level 6; oldest deleted first past trials_keep or trials_max_mb."""

    def __init__(self, path=None, keep=500, max_mb=200.0):
        self.path = path or TRIALS_DIR
        self.keep, self.max_mb = int(keep), float(max_mb)
        self.lock = threading.Lock()
        self.wlock = threading.Lock()   # load-change-save of one saved trial (SAVE TRIAL, detector trace upload)
        self._meta = {}          # file name -> (mtime, size, metadata): list calls do not re-read every file

    @classmethod
    def from_config(cls, cfg, path=None):
        return cls(path or TRIALS_DIR, cfg.get("trials_keep", 500), cfg.get("trials_max_mb", 200))

    def file(self, tid):
        if not valid_trial_id(tid):
            raise ValueError("bad trial id %r" % (tid,))
        return os.path.join(self.path, tid + ".json.gz")

    def save(self, rec):
        import gzip
        os.makedirs(self.path, exist_ok=True)
        final = self.file(rec["meta"]["id"])
        tmp = final + ".tmp"
        data = json.dumps(rec, separators=(",", ":"), allow_nan=False).encode()
        with open(tmp, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, compresslevel=6, mtime=0) as gz:
                gz.write(data)
        os.replace(tmp, final)
        self.prune()
        return final

    def load(self, tid):
        import gzip
        with gzip.open(self.file(tid), "rb") as f:
            return json.loads(f.read())

    def _names(self):
        try:
            names = os.listdir(self.path)
        except OSError:
            return []
        return sorted(n for n in names if n.endswith(".json.gz") and valid_trial_id(n[:-len(".json.gz")]))

    def list(self):
        """Metadata of every saved trial, newest first, without samples, events or the config snapshot."""
        return [trial_list_entry(m, size) for m, size in self.metas()]

    def metas(self):
        """(full meta, file size) of every saved trial, newest first (cached by mtime and size)."""
        out = []
        with self.lock:
            names = self._names()
            for n in names:
                p = os.path.join(self.path, n)
                try:
                    stt = os.stat(p)
                except OSError:
                    continue
                hit = self._meta.get(n)
                if hit is None or hit[0] != stt.st_mtime or hit[1] != stt.st_size:
                    try:
                        m = self.load(n[:-len(".json.gz")])["meta"]
                    except Exception:
                        continue          # half-written or corrupt file: skip it, never crash a list
                    hit = (stt.st_mtime, stt.st_size, m)
                    self._meta[n] = hit
                out.append((hit[2], stt.st_size))
            for n in list(self._meta):
                if n not in names:
                    del self._meta[n]
        out.sort(key=lambda e: e[0]["id"], reverse=True)
        return out

    def update_lab(self, tid, changes):
        """Merge changes into meta["lab"] of a saved trial and rewrite its file. KeyError if it has no lab block."""
        with self.wlock:
            rec = self.load(tid)
            lab = rec["meta"].get("lab")
            if not isinstance(lab, dict):
                raise KeyError("trial %s has no lab block (started from the Motor view)" % tid)
            lab.update(changes)
            self.save(rec)
        with self.lock:
            self._meta.pop(tid + ".json.gz", None)
        return lab

    def put_detector_trace(self, tid, trace):
        """The detector app's per-trial upload (settings, box, the slip it saw, per-frame trace): kept at the top
        level of the record, outside meta, so trial lists stay small. OSError when the trial is not saved."""
        with self.wlock:
            rec = self.load(tid)
            rec["detector_trace"] = trace
            self.save(rec)
        with self.lock:
            self._meta.pop(tid + ".json.gz", None)

    def prune(self):
        """Delete oldest first while more than trials_keep files or more than trials_max_mb on disk."""
        removed = []
        with self.lock:
            names = self._names()
            sizes = {}
            for n in names:
                try:
                    sizes[n] = os.path.getsize(os.path.join(self.path, n))
                except OSError:
                    sizes[n] = 0
            total = sum(sizes.values())
            limit = self.max_mb * 1024 * 1024
            while names and (len(names) > self.keep or total > limit):
                n = names.pop(0)
                try:
                    os.remove(os.path.join(self.path, n))
                except OSError:
                    pass
                total -= sizes[n]
                self._meta.pop(n, None)
                removed.append(n[:-len(".json.gz")])
        return removed


def trial_demo(m):
    """A Demo run: started in Demo, a demo lab trial, or stopped by the frog watcher (older files say only that)."""
    a = m.get("auto_slip") if isinstance(m.get("auto_slip"), dict) else {}
    lab = m.get("lab") if isinstance(m.get("lab"), dict) else {}
    return bool(m.get("demo") or lab.get("demo") or a.get("detector") == "presence" or a.get("reason") == "object gone")


def trial_stop_label(m):
    """What stopped the run, for a person: "frog gone" (the Demo frog watcher stopped the drum), "slip" (the slip
    detector stopped it), else the saved stop cause ("stop" for the STOP button, "estop", "complete", ...)."""
    a = m.get("auto_slip") if isinstance(m.get("auto_slip"), dict) else {}
    if a.get("acted"):
        return "frog gone" if a.get("detector") == "presence" or a.get("reason") == "object gone" else "slip"
    return m.get("stop_cause")


def trial_list_entry(m, size):
    s = m.get("summary") or {}
    return {"id": m["id"], "start": m.get("start"), "start_epoch": m.get("start_epoch"),
            "duration_s": m.get("duration_s"), "mode": m.get("mode"), "rpm": m.get("rpm"), "dir": m.get("dir"),
            "stop_cause": m.get("stop_cause"), "stop_label": trial_stop_label(m), "demo": trial_demo(m),
            "max_rpm_cmd": s.get("max_rpm_cmd"),
            "max_rpm_encoder": s.get("max_rpm_encoder"), "dry_run": m.get("dry_run"), "size_bytes": size,
            **({"lab": lab_summary(m["lab"])} if isinstance(m.get("lab"), dict) else {})}


# ---------------------------------------------------------------------------
# Lab view: frog trial metadata lives in meta["lab"] of the same per-trial record.
# Trials started from the Motor view have no lab block and stay out of the lab log.
# ---------------------------------------------------------------------------
LAB_TEXT = {"species": 120, "frog_id": 60, "operator": 80, "surface": 120, "notes": 2000}
LAB_NUM = {"mass_g": "Mass (g)", "svl_mm": "Snout-vent length (mm)", "temp_c": "Temperature (C)",
           "humidity_pct": "Humidity (%)", "radius_mm": "Radius from axis (mm)"}
LAB_SEX = ("unknown", "female", "male")
# required before a Lab view trial may start (the page marks the same list with a red asterisk);
# Target RPM and Ramp time are checked with the start request itself
LAB_REQUIRED = (("species", "Species"), ("frog_id", "Frog ID"), ("mass_g", "Mass"), ("operator", "Operator"),
                ("surface", "Surface"), ("temp_c", "Temperature"), ("humidity_pct", "Humidity"),
                ("radius_mm", "Radius from axis"))
LAB_OUTCOMES = ("slipped", "held to max", "aborted", "invalid")
LAB_RADIUS_MM = 76.2           # 6 inch drum: the frog sits on the inside wall, 3 in from the axis
G0 = 9.80665


def lab_g(rpm, radius_mm):
    """Centripetal acceleration at the frog in g: a = omega^2 r."""
    if rpm is None or radius_mm is None:
        return None
    w = 2.0 * math.pi * float(rpm) / 60.0
    return round(w * w * float(radius_mm) / 1000.0 / G0, 4)


def lab_fields(body, partial=False):
    """Validated subject and conditions fields from a request body. ValueError with a readable message."""
    if not isinstance(body, dict):
        raise ValueError("lab must be an object")
    out = {}
    for k, n in LAB_TEXT.items():
        if k not in body:
            continue
        v = body[k]
        if v is None:
            v = ""
        if not isinstance(v, str):
            raise ValueError("%s must be text" % k)
        v = v.strip()
        if len(v) > n:
            raise ValueError("%s is longer than %d characters" % (k, n))
        out[k] = v
    for k, label in LAB_NUM.items():
        if k not in body:
            continue
        v = body[k]
        if v is None or (isinstance(v, str) and not v.strip()):
            out[k] = None
            continue
        if isinstance(v, bool):
            raise ValueError("%s must be a number" % label)
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError("%s must be a number, got %r" % (label, v))
        if not math.isfinite(f):
            raise ValueError("%s must be a finite number" % label)
        if f < 0:
            raise ValueError("%s cannot be negative" % label)
        if k == "humidity_pct" and f > 100:
            raise ValueError("Humidity (%) must be 0 to 100")
        out[k] = round(f, 3)
    if "sex" in body:
        v = body["sex"] or "unknown"
        if v not in LAB_SEX:
            raise ValueError("sex must be one of %s" % ", ".join(LAB_SEX))
        out["sex"] = v
    if "outcome" in body:
        v = body["outcome"]
        if v not in LAB_OUTCOMES and v is not None:
            raise ValueError("outcome must be one of %s" % ", ".join(LAB_OUTCOMES))
        out["outcome"] = v
    if not partial:
        for k in LAB_TEXT:
            out.setdefault(k, "")
        for k in LAB_NUM:
            out.setdefault(k, None)
        out.setdefault("sex", "unknown")     # radius has no server default: it is a required field
        out.update(slip_rpm=None, slip_t_s=None, slip_g=None, slip_source=None, outcome=out.get("outcome"))
    return out


def lab_slug(text, lower=True):
    """ASCII slug: letters and digits kept, every run of anything else collapsed to one hyphen, trimmed."""
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    t = re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-")
    return t.lower() if lower else t


def lab_name(epoch, species, frog_id, trial_number):
    """Automatic lab trial name: YYYYMMDD-HHMM_<species>_<frog-id>_tNN, local time on a 24 hour clock.
    A blank species becomes "unknown"; the frog ID part is dropped when blank; the frog ID keeps its case."""
    parts = [time.strftime("%Y%m%d-%H%M", time.localtime(epoch)), lab_slug(species) or "unknown"]
    fid = lab_slug(frog_id, lower=False)
    if fid:
        parts.append(fid)
    parts.append("t%02d" % int(trial_number or 1))
    return "_".join(parts)


def trial_file_name(meta):
    """Download file name stem: the lab name for Lab view trials, froggy-trial-<id> for the rest."""
    lab = meta.get("lab") if isinstance(meta, dict) else None
    if isinstance(lab, dict) and lab.get("name"):
        return lab["name"]
    return "froggy-trial-%s" % meta["id"]


def lab_trials_file_name(epoch=None):
    return time.strftime("%Y%m%d-%H%M", time.localtime(time.time() if epoch is None else epoch)) + "_lab-trials.csv"


def lab_missing(lab, body):
    """Labels of required Lab fields that are blank in a validated lab block, plus Target RPM and Ramp time."""
    miss = [label for k, label in LAB_REQUIRED if lab.get(k) in (None, "")]
    try:
        if not float(body.get("rpm", 0)) > 0:
            miss.append("Target RPM")
    except (TypeError, ValueError):
        miss.append("Target RPM")
    if body.get("accel_s") in (None, ""):
        miss.append("Ramp time")
    return miss


def lab_pending_entry(m):
    """The status summary of a lab trial still waiting for SAVE TRIAL, or None."""
    lab = m.get("lab") if isinstance(m, dict) else None
    if not isinstance(lab, dict) or lab.get("saved") is not False:
        return None
    return {"id": m["id"], "name": lab.get("name"), "outcome": lab.get("outcome"), "notes": lab.get("notes"),
            "slip_rpm": lab.get("slip_rpm"), "slip_g": lab.get("slip_g"), "slip_t_s": lab.get("slip_t_s"),
            "trial_number": lab.get("trial_number"), "duration_s": m.get("duration_s"), "stop_cause": m.get("stop_cause"),
            "slip_source": lab.get("slip_source"), "demo": lab.get("demo") is True}


def lab_trial_number(store, frog_id):
    """Saved lab trials for this frog ID, plus one."""
    n = 0
    for m, _ in store.metas():
        lab = m.get("lab")
        if isinstance(lab, dict) and (lab.get("frog_id") or "") == (frog_id or ""):
            n += 1
    return n + 1


def lab_summary(lab):
    return {k: lab.get(k) for k in ("name", "species", "frog_id", "trial_number", "slip_rpm", "slip_g", "outcome", "saved")}


LAB_CSV_COLUMNS = ["name", "trial_id", "start", "species", "frog_id", "trial_number", "mass_g", "svl_mm", "sex", "operator",
                   "surface", "temp_c", "humidity_pct", "radius_mm", "notes", "target_rpm", "ramp_s", "dir",
                   "slip_rpm", "slip_t_s", "slip_g", "slip_source", "outcome", "stop_cause", "duration_s",
                   "max_rpm_encoder", "saved", "dry_run", "start_local", "slip_force_mN", "video", "video_file",
                   "video_first_frame_t_s", "video_fps", "slip_video_t_s"] + [
                   # detector app (2026-12-04): its slip and the MARK SLIP press, kept apart
                   "auto_slip_t_s", "auto_slip_rpm", "auto_slip_g", "auto_slip_mode", "auto_slip_acted",
                   "auto_slip_video_t_s", "manual_slip_t_s", "manual_slip_rpm", "detector_connected_fraction"]


def lab_rows(store, vdir=None):
    """One flat row per saved trial that has a lab block, newest first (with the video alignment columns)."""
    rows = []
    for m, _ in store.metas():
        lab = m.get("lab")
        if not isinstance(lab, dict):
            continue
        r = {k: lab.get(k) for k in LAB_CSV_COLUMNS}
        r.update(trial_id=m["id"], start=m.get("start"), start_epoch=m.get("start_epoch"), target_rpm=m.get("rpm"),
                 ramp_s=m.get("accel_s"), dir=m.get("dir"), stop_cause=m.get("stop_cause"),
                 duration_s=m.get("duration_s"), max_rpm_encoder=(m.get("summary") or {}).get("max_rpm_encoder"),
                 dry_run=m.get("dry_run"), start_local=_local_iso(m.get("start_epoch")), slip_force_mN=slip_force_mn(lab))
        r.update(video_fields(video_info(vdir, m["id"]) if vdir else None, lab, trial_file_name(m)))
        r.update(detector_fields(m, r.get("video_first_frame_t_s")))
        rows.append(r)
    return rows


def detector_fields(m, video_off=None):
    """Spreadsheet columns for the detector app's slip and the MARK SLIP press of one saved trial."""
    a = m.get("auto_slip") if isinstance(m.get("auto_slip"), dict) else {}
    lab = m.get("lab") if isinstance(m.get("lab"), dict) else {}
    d = m.get("detector") if isinstance(m.get("detector"), dict) else {}
    man_t = lab.get("manual_slip_t_s")
    man_r = lab.get("manual_slip_rpm")
    if man_t is None and lab.get("slip_source") in ("encoder", "commanded"):   # trials from before 2026-12-04
        man_t, man_r = lab.get("slip_t_s"), lab.get("slip_rpm")
    t = a.get("t_s")
    return {"auto_slip_t_s": t, "auto_slip_rpm": a.get("rpm"), "auto_slip_g": a.get("g"),
            "auto_slip_mode": a.get("mode"), "auto_slip_acted": a.get("acted"),
            "auto_slip_video_t_s": None if t is None or video_off is None else round(t - video_off, 3),
            "manual_slip_t_s": man_t, "manual_slip_rpm": man_r,
            "detector_connected_fraction": d.get("connected_fraction")}


def lab_csv(rows):
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(LAB_CSV_COLUMNS)
    for r in rows:
        w.writerow(["" if r.get(k) is None else r.get(k) for k in LAB_CSV_COLUMNS])
    return buf.getvalue()


def trial_csv(rec, vinfo=None):
    """One trial as a spreadsheet: a block of '# field' / value rows (two proper CSV columns, so Excel and Numbers put
    names in column A and values in column B; pandas skips them with comment='#'), then the header row and one row
    per 100 ms sample. With a video, the info block says how to line it up and every sample gets video_t_s."""
    import io
    m = rec["meta"]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["# froggy trial", m["id"], m.get("format", TRIAL_FORMAT)])
    w.writerow(["# name", trial_file_name(m)])
    w.writerow(["# start_local", _local_iso(m.get("start_epoch")) or ""])
    for k in ("start", "end", "duration_s", "mode", "rpm", "dir", "accel_s", "hold_s", "decel_s", "stop_cause",
              "dry_run", "hostname", "software", "driver_settings", "cl_verdict", "sample_period_s"):
        v = m.get(k)
        w.writerow(["# " + k, "" if v is None else v])
    for k, v in (m.get("summary") or {}).items():
        w.writerow(["# summary." + k, "" if v is None else v])
    lab = m.get("lab")
    if isinstance(lab, dict):
        for k in sorted(lab):
            w.writerow(["# lab." + k, "" if lab[k] is None else str(lab[k]).replace("\n", " ")])
        f = slip_force_mn(lab)
        w.writerow(["# lab.slip_force_mN", "" if f is None else f])
    a = m.get("auto_slip")
    if isinstance(a, dict):
        for k in sorted(a):
            w.writerow(["# auto_slip." + k, "" if a[k] is None else a[k]])
    d = m.get("detector")
    if isinstance(d, dict):
        for k in sorted(d):
            v = d[k]
            w.writerow(["# detector." + k, "" if v is None else (json.dumps(v, separators=(",", ":"))
                                                               if isinstance(v, (dict, list)) else v)])
    dt = rec.get("detector_trace")
    if isinstance(dt, dict):
        w.writerow(["# detector_trace", "per-frame detector trace stored in the trial JSON (detector_trace.trace)"])
    vf = video_fields(vinfo, lab if isinstance(lab, dict) else None, trial_file_name(m))
    off = vf["video_first_frame_t_s"]
    if vinfo:
        w.writerow(["# video.file", vf["video_file"]])
        w.writerow(["# video.first_frame_t_s", "" if off is None else off])
        w.writerow(["# video.fps", "" if vf["video_fps"] is None else vf["video_fps"]])
        w.writerow(["# video.rotation_deg", vinfo.get("rotation_deg", "")])
        if vf["slip_video_t_s"] is not None:
            w.writerow(["# video.slip_video_t_s", vf["slip_video_t_s"]])
        w.writerow(["# video.how_to_align", "video time = t_s - first_frame_t_s (column video_t_s)"])
    else:
        w.writerow(["# video.file", "none (no video for this trial)"])
    w.writerow(["# clock", "times come from the motor Pi clock, which has no battery: after a cold start away from "
                "the network they can be wrong unless the page set the clock from the browser"])
    for e in rec.get("events", []):
        det = {k: v for k, v in e.items() if k not in ("t_s", "kind")}
        w.writerow(["# event", e.get("t_s"), e.get("kind"), json.dumps(det, separators=(",", ":"))])
    w.writerow(["# config", json.dumps(public_config(m.get("config")), separators=(",", ":"), sort_keys=True)])
    cols = list(m.get("columns") or TRIAL_COLUMNS)
    with_video = vinfo is not None and off is not None and "t_s" in cols
    w.writerow(cols + (["video_t_s"] if with_video else []))
    ti = cols.index("t_s") if with_video else None
    for r in rec.get("samples", []):
        row = ["" if v is None else v for v in r]
        if with_video:
            row.append(round(r[ti] - off, 3) if r[ti] is not None else "")
        w.writerow(row)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Laptop detector app link (app/froggy_detector_app.py). The app finds the frog in the drum camera picture, detects
# the slip and reports it here. Its heartbeat is only displayed and recorded: losing it never moves or stops the
# motor. Its slip report (POST /api/lab/slip with source "auto") is handled like STOP: no PIN, no arm token.
# ---------------------------------------------------------------------------
DETECTOR_MODES = ("off", "shadow", "active")
DETECTOR_KINDS = ("slip", "presence")   # app 1.3.0: the frog slip detector, or Presence (any object on the top face)


class DetectorLink:
    TIMEOUT_S = 3.0              # no heartbeat for this long = "detector not connected"
    REQUEST_S = 20.0             # a mode asked for on the page waits this long for the app to confirm it

    def __init__(self, clock=time.monotonic):
        self.lock = threading.Lock()
        self.clock = clock
        self.last = None
        self.t = None
        self.req = None          # mode asked for on the page: {"mode", "seq", "t"} until the app's heartbeat confirms it
        self.seq = 0
        self.demo = False        # Demo chosen on the page (Presence + Auto + the START gate); any other choice clears it

    def request(self, mode, kind=None, lock=False, demo=False):
        """The page asks the app for a mode (and, app 1.3.0 on, a detector kind or Lock on). It reaches the app in
        the reply to its next heartbeat; the app's following heartbeat confirms it (request_seq). Never moves the
        motor."""
        if mode not in DETECTOR_MODES:
            raise ValueError("mode must be one of %s" % ", ".join(DETECTOR_MODES))
        if kind is not None and kind not in DETECTOR_KINDS:
            raise ValueError("detector must be one of %s" % ", ".join(DETECTOR_KINDS))
        with self.lock:
            if self.t is None or self.clock() - self.t >= self.TIMEOUT_S:
                raise RuntimeError("the detector app is not running on a laptop: start FroggyDetector")
            if not self.last.get("remote"):
                raise RuntimeError("this detector app is too old to be switched from here: change the mode in the app")
            if (kind is not None or lock) and not self.last.get("remote_kind"):
                raise RuntimeError("this detector app has no Presence detector: update FroggyDetector to 1.3.0")
            self.seq = max(self.seq + 1, int(time.time() * 1000))    # never reused, even after a restart
            self.req = {"mode": mode, "seq": self.seq, "t": self.clock()}
            if kind is not None:
                self.req["kind"] = kind
            if lock:
                self.req["lock"] = True
            self.demo = demo is True and mode == "active" and kind == "presence"
            return {k: v for k, v in self.req.items() if k != "t"}

    def pending(self):
        """The unconfirmed request for the heartbeat reply, or None (call with the lock held)."""
        if self.req is not None and self.clock() - self.req["t"] > self.REQUEST_S:
            self.req = None
        return None if self.req is None else {k: v for k, v in self.req.items() if k != "t"}

    def beat(self, body, addr=""):
        """Record one heartbeat; returns the pending mode request for the reply (None when there is none)."""
        mode = body.get("mode")
        if mode not in DETECTOR_MODES:
            raise ValueError("mode must be one of %s" % ", ".join(DETECTOR_MODES))
        hb = {"mode": mode, "addr": str(addr)[:64], "remote": body.get("remote_mode") is True,
              "remote_kind": body.get("remote_kind") is True,
              "kind": body.get("kind") if body.get("kind") in DETECTOR_KINDS else None}
        for k in ("state", "note", "app", "video", "box_source", "trial_id"):
            v = body.get(k)
            hb[k] = v[:160] if isinstance(v, str) else (v if isinstance(v, bool) or v is None else str(v)[:160])
        for k in ("fps", "proc_ms", "disp_px", "thr_px", "score", "video_delay_ms"):
            v = body.get(k)
            hb[k] = round(float(v), 3) if isinstance(v, (int, float)) and not isinstance(v, bool) and \
                math.isfinite(float(v)) else None
        hb["box"] = detector_box(body.get("box"))   # [x, y, w, h] 0..1 on the upright picture, or None
        with self.lock:
            self.last, self.t = hb, self.clock()
            if self.req is not None and body.get("request_seq") == self.req["seq"]:
                self.req = None                          # the app switched: this heartbeat's mode is the truth
            return self.pending()

    def snapshot(self):
        with self.lock:
            if self.t is None:
                return {"connected": False, "seen": False}
            d = dict(self.last)
            age = self.clock() - self.t
            req = self.pending()
            if req is not None:
                req["age_s"] = round(self.clock() - self.req["t"], 1)
                req["demo"] = self.demo
            d["request"] = req
            # Demo is what the page chose AND what the app reports (Presence, Auto): Auto or Manual on the blue frog
            # without Demo is not Demo (no START gate)
            d["demo"] = self.demo and d.get("kind") == "presence" and d.get("mode") == "active"
        d.update(connected=age < self.TIMEOUT_S, seen=True, age_s=round(age, 1))
        if not d["connected"]:
            d["box"] = None                              # a stale detector's box is not shown
        return d


def demo_not_ready(det):
    """Why a Demo START (Presence detector, stop when the object is gone) must not run now, or None when it may:
    the detector app must be connected, in Demo (Presence, wire mode "active"), with live video and the object locked on."""
    if not det.get("connected"):
        return "Demo needs the detector app running on the laptop (FroggyDetector or froggy-presence)."
    if det.get("kind") != "presence" or det.get("mode") != "active":
        return "Demo is not switched on in the detector app yet: wait for DEMO to show, or press Demo again."
    if det.get("video") is not True:
        return "Demo: the detector app has no camera picture."
    if det.get("state") != "present":
        return "Demo: put the frog on the drum and wait for FROG ON before START."
    return None


def detector_box(box):
    """The detector app's frog box if valid (same rule as froggy_slip.valid_box), else None."""
    if not isinstance(box, (list, tuple)) or len(box) != 4 or \
            any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in box):
        return None
    x, y, w, h = [float(v) for v in box]
    if not all(math.isfinite(v) for v in (x, y, w, h)) or not (0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= 1 and
                                                                0.01 <= h <= 1 and x + w <= 1.0001 and y + h <= 1.0001):
        return None
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _num_or_none(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def auto_slip_fields(body):
    """Validated auto slip report from the detector app. ValueError with a readable message."""
    if body.get("mode") not in ("shadow", "active"):
        raise ValueError("mode must be shadow or active")
    if not valid_trial_id(body.get("trial_id")):
        raise ValueError("trial_id missing or malformed")
    onset, fire = _num_or_none(body.get("onset_epoch")), _num_or_none(body.get("fire_epoch"))
    if onset is None or fire is None or not (1.0e9 < onset < 4.1e9) or not (1.0e9 < fire < 4.1e9):
        raise ValueError("onset_epoch and fire_epoch must be wall-clock seconds from the camera hub")
    out = {"mode": body["mode"], "trial_id": body["trial_id"], "onset_epoch": onset, "fire_epoch": fire}
    for k in ("disp_px", "thr_px", "score"):
        out[k] = _num_or_none(body.get(k))
    for k in ("onset_frame", "fire_frame"):
        v = body.get(k)
        out[k] = int(v) if isinstance(v, int) and not isinstance(v, bool) else None
    r = body.get("reason")
    out["reason"] = r[:40] if isinstance(r, str) else None
    out["detector"] = "presence" if body.get("detector") == "presence" else "slip"
    return out


# ---------------------------------------------------------------------------
# Controller: one control thread, monotonic time, sleeps between 10 ms ticks.
# ---------------------------------------------------------------------------
class Controller:
    def __init__(self, cfg, pi, clock=time.monotonic, sleep=time.sleep, log_path=None, out=print):
        self.cfg, self.pi, self.clock, self.sleep, self.out = cfg, pi, clock, sleep, out
        self.p = cfg["pins"]
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.requests = []
        self.t0 = clock()
        self.profile = None
        self.direction = "cw"
        self.enabled = False
        self.phase = "idle"
        self.rpm_cmd = 0.0
        self.step_hz = 0.0
        self.applied_hz = 0
        self.total_steps = 0.0
        self.peak_rpm = 0.0
        self.estop_events = 0
        self.estop_latched = False
        self.last_stop_reason = ""
        self._estop_cb_flag = False
        self._estop_highs = 0
        self.hold_window = None    # (t0_us, t1_us, rpm) of the last hold
        self.last_summary = ""
        self.warnings = []
        self.log_path = log_path
        self.log_dir = None          # UI: each ramp from rest gets its own CSV here
        self._log_f = None
        self._log_w = None
        self._last_apply_t = None
        self._rpm_meas = math.nan
        self.disable_at_rest = False
        self.locked = False          # ui --locked: every ramp and enable is refused
        self.faults = 0
        self.alarm_latched = False   # driver ALM seen; cleared when ALM reads inactive at the next start
        self.alarm_events = 0
        self._alm_cb_flag = False
        self._alm_count = 0
        self._alm_level = None       # cached for status(): True alarm, False ok, None not wired
        self._pend_level = None
        self._brk_level = None
        self._ena_level = None
        self.target_rpm = 0.0
        self.alm_edges = 0           # ALM edges seen during runs while alm_blocks_start is false
        self._alm_noted = False
        self._rpm_enc = math.nan
        self._follow_deg = math.nan
        self._enc0 = 0
        self._fhist = []             # (t, cmd_rev, enc_rev) at each encoder sample, last ~1.2 s
        self._follow_pct = math.nan
        self.enc_no_pulses = False   # live: no edges for more than 1 s above 30 RPM
        self.enc_no_pulses_run = False
        self._nop_t = None
        self._nop_n = 0
        self.cl = None               # ClTest while a cl-test runs
        self.cl_verdict = ""
        self.cl_dir = os.path.join(HERE, "logs")
        self.trial = None            # Trial while a run is active (rest to rest)
        self.trials = TrialStore.from_config(cfg)
        self.last_trial_id = None
        self._lab_pending = None
        self._lab_pending_known = False     # first status() reads the newest saved lab trial once
        self._next_sample_t = 0.0
        self._trial_mode = None      # set by _start_cltest so the trial opens as "cl-test"
        self.detector = DetectorLink()
        self._setup()
        self._estop_level = self.estop_open()
        self._read_driver()
        self._ena_idle_guard()

    # hardware setup and teardown
    def _setup(self):
        pi, p = self.pi, self.p
        if p["ena"] is not None:
            # pigpio write() on a pin sets the latch, and the pin becomes an output only after set_mode:
            # latch the DISABLED level first so the pin never drives the enabled level, not even briefly.
            pi.write(p["ena"], 1 - self.cfg["ena_enable_level"])
        for g in (p["pul"], p["dir"], p["ena"]):
            if g is not None:
                pi.set_mode(g, pi.OUTPUT)
        self._ena(False)
        pi.write(p["dir"], 0)
        pi.hardware_PWM(p["pul"], 0, 0)
        for g in (p["estop"], p.get("index")):
            if g is None:
                continue
            pi.set_mode(g, pi.INPUT)
            pi.set_pull_up_down(g, pi.PUD_UP)
        pi.set_glitch_filter(p["estop"], 1000)
        self.index = Index(self.cfg, pi, pi.get_current_tick())
        self.enc = EncoderTap(self.cfg, pi)
        self._cbs = [pi.callback(p["estop"], pi.EITHER_EDGE, self._on_estop_edge)]
        if p.get("index") is not None:            # no hall sensor on the 2026-11 bench
            self._cbs.append(pi.callback(p["index"], pi.FALLING_EDGE, self.index.on_edge))
        # driver outputs: the external 5 V pull-up and divider set the level. The weak internal
        # pull-down only matters when a wire is off: ALM then reads 0 = alarm (fail safe, ramps are
        # refused) and the encoder tap reads a steady 0 instead of counting noise.
        for name in ("alm", "pend", "brk", "enc_a"):
            g = p.get(name)
            if g is None:
                continue
            pi.set_mode(g, pi.INPUT)
            # the encoder drives its own line (EA+ through 10 k): internal pull off; the others keep the pull-down
            pi.set_pull_up_down(g, pi.PUD_OFF if name == "enc_a" else pi.PUD_DOWN)
            if name == "alm":
                pi.set_glitch_filter(g, 1000)
                self._cbs.append(pi.callback(g, pi.EITHER_EDGE, self._on_alm_edge))
            elif name == "enc_a":
                try:
                    pi.set_glitch_filter(g, 3)        # 3 us: far below the 100 us period at 10 kHz
                except Exception:
                    pass
                # no Python function: pigpiod counts the edges, update_encoder reads tally() every 100 ms
                cb = pi.callback(g, pi.RISING_EDGE)
                self.enc.attach(cb)
                self._cbs.append(cb)

    def _ena(self, on):
        if self.p["ena"] is None:          # not wired: the driver is always enabled
            self.enabled = True
            return
        lvl = self.cfg["ena_enable_level"] if on else 1 - self.cfg["ena_enable_level"]
        self.pi.write(self.p["ena"], lvl)
        self.enabled = on
        self._ena_level = self.pi.read(self.p["ena"])      # what the pin really reads back

    def _ena_idle_guard(self):
        """Idle and disabled: the ENA pin must read the disabled level. Re-assert it if anything moved it."""
        if self.p["ena"] is None or self.enabled:
            return
        want = 1 - self.cfg["ena_enable_level"]
        got = self.pi.read(self.p["ena"])
        if got != want:
            self.out("ENA idle level was %s, wanted %d (disabled): rewriting it" % (got, want))
            self.pi.set_mode(self.p["ena"], self.pi.OUTPUT)
            self.pi.write(self.p["ena"], want)
            got = self.pi.read(self.p["ena"])
        self._ena_level = got

    def _on_estop_edge(self, gpio, level, tick):
        if level == self.cfg["estop_open_level"]:
            self._estop_cb_flag = True
            self.wake.set()

    def estop_open(self):
        return self.pi.read(self.p["estop"]) == self.cfg["estop_open_level"]

    # driver outputs (CL57T ALM, BRK; PEND on drivers that have it)
    def _on_alm_edge(self, gpio, level, tick):
        if level == self.cfg["driver"]["alm_active_level"]:
            self._alm_cb_flag = True
            self.wake.set()

    def alm_active(self):
        """True alarm, False ok, None when ALM is not wired."""
        g = self.p.get("alm")
        if g is None:
            return None
        return self.pi.read(g) == self.cfg["driver"]["alm_active_level"]

    def pend_active(self):
        g = self.p.get("pend")
        if g is None:
            return None
        return self.pi.read(g) == self.cfg["driver"]["pend_active_level"]

    def brk_level(self):
        g = self.p.get("brk")
        return None if g is None else self.pi.read(g)

    def _read_driver(self):
        self._alm_level = self.alm_active()
        self._pend_level = self.pend_active()
        self._brk_level = self.brk_level()
        return self._alm_level

    def _check_alm(self):
        """Edge callback or N polls in a row: the driver has faulted. Stop pulsing at once."""
        alm = self._read_driver()
        if alm is None:
            return False
        self._alm_count = self._alm_count + 1 if alm else 0
        fired = (self._alm_cb_flag and alm) or self._alm_count >= self.cfg["driver"]["alm_poll_count"]
        self._alm_cb_flag = False
        if not alm:
            self._alm_noted = False
        if fired and not self.alarm_latched:
            if self.cfg.get("alm_blocks_start", True):
                self._trigger_alarm()
            elif not self._alm_noted:
                self._note_alm_edge()
        return alm

    def _note_alm_edge(self):
        """alm_blocks_start = false: log and show the ALM edge, keep the run going."""
        self._alm_noted = True
        self.alm_edges += 1
        t, r = self.t(), self.rpm_cmd
        self.out("ALM went active at %.2f s, %.0f rpm commanded (unverified polarity: run continues)" % (t, r))
        if self.trial is not None:
            self.trial.event(self, "alm_edge", rpm_cmd=r)
        if self.cl is not None:
            self.cl.note_alarm(t, r)

    def _trigger_alarm(self):
        t, r = self.t(), self.rpm_cmd
        self.alarm_latched = True
        self.alarm_events += 1
        moving = r > 0.01 or self.profile is not None
        self.last_stop_reason = (
            "Driver alarm (ALM) at %.2f s with %.0f rpm commanded: pulses stopped. The CL57T frees the shaft "
            "on a fault. Count the red LED blinks (1 over-current, 2 over-voltage, 4 shaft not locked, "
            "7 position following error), fix the cause, then power-cycle the driver." % (t, r))
        self.out("driver ALM at %.2f s, %.0f rpm commanded%s" % (t, r, ": pulses stopped" if moving else ""))
        if self.trial is not None:
            self.trial.event(self, "alarm", rpm_cmd=r)
            self.trial.set_cause("alarm")
        if self.cl is not None:
            self.cl.note_alarm(t, r)
        self._apply(0)
        if self.phase == "hold":
            self.hold_window = (self._hold_t0, self.index.now_us(), self.rpm_cmd)
        self.profile = None
        self.rpm_cmd = self.step_hz = 0.0
        self._ena(False)
        self.phase = "alarm"
        if moving:
            self._log_row(t, 0.0, 0.0, self.index.rpm(0), int(self._estop_level))
            self._finish_run()

    def _finish_run(self):
        """End of a run (profile done, or stopped by ALM): summary, cl-test verdict, close the CSV."""
        self._summarize()
        self._sample(self.t(), force=True)
        verdict = None
        if self.cl is not None:
            self.cl_verdict = verdict = self.cl.finish(self)
            if self.log_dir:                  # UI: the verdict goes to ui.log; the CLI prints it itself
                self.out(self.cl_verdict)
            self.cl = None
        self._close_trial("complete", verdict)
        if self.log_dir:
            self._close_log()

    # trials: one per actuation from rest to rest
    def _sample(self, t, force=False):
        """The one 100 ms sampler: a row for the open trial and, during a cl-test, the cl-test CSV."""
        if self.trial is None and self.cl is None:
            return
        if not force:
            if t + 1e-9 < self._next_sample_t:
                return
            self._next_sample_t = max(self._next_sample_t + TRIAL_SAMPLE_S, t + TRIAL_SAMPLE_S / 2)
        st = self.cl_snapshot()
        if self.trial is not None:
            self.trial.add_sample(self, t, st)
            self.trial.note_detector(t - self.trial.t0, self.detector.snapshot())
        if self.cl is not None:
            self.cl.add_row(t, st)

    def _trial_event(self, kind, cause=None, **detail):
        if self.trial is not None:
            self.trial.event(self, kind, **detail)
            if cause:
                self.trial.set_cause(cause)

    def _close_trial(self, cause, verdict=None):
        """Save the open trial (never raises: a full disk must not stop the motor code)."""
        tr, self.trial = self.trial, None
        if tr is None:
            return None
        rec = tr.close(self, cause, verdict)
        if isinstance(rec["meta"].get("lab"), dict):
            self._lab_pending, self._lab_pending_known = lab_pending_entry(rec["meta"]), True
        try:
            path = self.trials.save(rec)
        except Exception as e:
            self.out("trial %s not saved: %s" % (tr.id, e))
            return None
        finally:
            self.last_trial_id = tr.id      # after the write: a page that lists trials on this change finds the file
        self.out("trial %s saved: %s, %s, %.1f s, %d samples (%s)" % (
            tr.id, rec["meta"]["mode"], rec["meta"]["stop_cause"], rec["meta"]["duration_s"] or 0,
            len(rec["samples"]), path))
        return path

    def current_trial(self):
        tr = self.trial
        return None if tr is None else tr.snapshot()

    def cl_snapshot(self):
        """Values for one cl-test row (control thread only)."""
        spr = self.cfg["steps_per_rev"] * self.cfg["microstep"]
        enc_rev = ((self.enc.count() - self._enc0) / self.cfg["driver"]["enc_ppr"]
                   if self.enc.wired else math.nan)
        return {"rpm_cmd": round(self.rpm_cmd, 2), "step_hz": round(self.step_hz, 1),
                "rpm_hall": self._rpm_meas, "rpm_encoder": self._rpm_enc,
                "cmd_rev": round(self.total_steps / spr, 4), "enc_rev": enc_rev,
                "follow_err_deg": self._follow_deg,
                "alm": None if self._alm_level is None else int(self._alm_level),
                "pend": None if self._pend_level is None else int(self._pend_level),
                "brk": self._brk_level, "estop": int(bool(self._estop_level)), "phase": self.phase}

    def _update_encoder(self, t):
        new = self.enc.sample(t)
        self._rpm_enc = self.enc.rpm()
        if not self.enc.wired:
            self._follow_deg = self._follow_pct = math.nan
            return
        if new:
            # commanded revs since the run start, extended to now at the applied rate, minus encoder revs
            spr = self.cfg["steps_per_rev"] * self.cfg["microstep"]
            since = t - self._last_apply_t if self._last_apply_t is not None else 0.0
            cmd = (self.total_steps + self.applied_hz * max(since, 0.0)) / spr
            got = (self.enc.count() - self._enc0) / self.cfg["driver"]["enc_ppr"]
            self._follow_deg = (cmd - got) * 360.0
            self._fhist.append((t, cmd, got))
            while len(self._fhist) > 2 and self._fhist[1][0] <= t - 1.0:
                self._fhist.pop(0)
            t0, c0, g0 = self._fhist[0]
            dc = cmd - c0
            self._follow_pct = ((dc - (got - g0)) / dc * 100.0
                                if t - t0 >= 0.5 and dc > 0.02 else math.nan)
        # no pulses: above 30 RPM commanded and zero new edges for more than 1 s (the run is not stopped)
        if self.profile is not None and self.rpm_cmd > 30.0:
            if self._nop_t is None or self.enc.n != self._nop_n:
                self._nop_t, self._nop_n = t, self.enc.n
                self.enc_no_pulses = False
            elif t - self._nop_t > 1.0:
                self.enc_no_pulses = self.enc_no_pulses_run = True
        else:
            self._nop_t = None
            self.enc_no_pulses = False

    def _safe_off(self):
        try:
            self.pi.hardware_PWM(self.p["pul"], 0, 0)
            self.applied_hz = 0
        finally:
            self.profile = None
            self.rpm_cmd = self.step_hz = 0.0
            self._ena(False)
            self._close_log()
            self.phase = "fault"
            self._trial_event("fault", cause="fault")
            self._close_trial("fault")

    def shutdown(self):
        """PWM off, ENA off, callbacks cancelled. Safe to call more than once."""
        try:
            self.pi.hardware_PWM(self.p["pul"], 0, 0)
            self._ena(False)
            for cb in getattr(self, "_cbs", []):
                cb.cancel()
            self._cbs = []
        finally:
            self._close_log()
            self._close_trial("exit")

    # logging
    def _open_log(self):
        if self.log_path and self._log_f is None:
            d = os.path.dirname(os.path.abspath(self.log_path))
            os.makedirs(d, exist_ok=True)
            self._log_f = open(self.log_path, "w", newline="")
            self._log_w = csv.writer(self._log_f)
            self._log_w.writerow(LOG_COLUMNS)

    def _close_log(self):
        # drop the writer with the file: a stale writer on a closed file crashed the ui on 2026-10-21
        self._log_w = None
        if self._log_f:
            self._log_f.close()
            self._log_f = None

    # requests (thread safe, used by the UI and signal handlers)
    def request(self, kind, **kw):
        with self.lock:
            self.requests.append((kind, kw))
        self.wake.set()

    def t(self):
        return self.clock() - self.t0

    def status(self):
        """Cached values from the control thread; no hardware calls from other threads."""
        rm = self._rpm_meas
        return {
            "phase": self.phase, "rpm_cmd": round(self.rpm_cmd, 2),
            "rpm_measured": None if math.isnan(rm) else round(rm, 2),
            "step_hz": round(self.step_hz, 1), "estop": bool(self._estop_level),
            "estop_latched": self.estop_latched, "enabled": self.enabled, "ena_wired": self.p["ena"] is not None,
            "last_stop_reason": self.last_stop_reason,
            "dir": self.direction, "t_s": round(self.t(), 3), "total_steps": int(self.total_steps),
            "index_pulses": self.index.count(), "max_rpm": self.cfg["max_rpm"],
            "warnings": self.warnings[-3:], "summary": self.last_summary,
            "driver": self.cfg["driver"]["model"], "closed_loop": closed_loop(self.cfg),
            "ena_level": self._ena_level, "ena_enable_level": self.cfg["ena_enable_level"],
            "target_rpm": self.target_rpm, "alm_blocks_start": bool(self.cfg.get("alm_blocks_start", True)),
            "alm_edges": self.alm_edges,
            "alm": self._alm_level, "alm_wired": self.p.get("alm") is not None,
            "alarm_latched": self.alarm_latched, "alarm_events": self.alarm_events,
            "pend": self._pend_level, "pend_wired": self.p.get("pend") is not None,
            "brk": self._brk_level, "enc_wired": self.enc.wired, "enc_edges": self.enc.count(),
            "rpm_encoder": None if math.isnan(self._rpm_enc) else round(self._rpm_enc, 2),
            "rpm_encoder_signed": None if math.isnan(self._rpm_enc) else round(
                self._rpm_enc * (1 if self.direction == "cw" else -1), 2),
            "follow_err_rev": None if math.isnan(self._follow_deg) else round(self._follow_deg / 360.0, 4),
            "follow_err_pct": None if math.isnan(self._follow_pct) else round(self._follow_pct, 2),
            "enc_no_pulses": self.enc_no_pulses,
            "follow_err_deg": None if math.isnan(self._follow_deg) else round(self._follow_deg, 1),
            "cl_running": self.cl is not None, "cl_verdict": self.cl_verdict,
            "trial_id": None if self.trial is None else self.trial.id, "last_trial_id": self.last_trial_id,
            "trial_lab": self._trial_lab(), "lab_pending": self.lab_pending(),
            "detector": self.detector_status(),
            "host": _hostname(), "enc_ppr": self.cfg["driver"]["enc_ppr"], "pins": dict(self.p),
            # true only when the ui server holds a Camera whose capture has not failed (dry run and camera = false: None)
            "camera": bool(getattr(self, "camera", None) is not None and not getattr(self.camera, "error", "")),
            # drum camera relay on the viewing Mac (ui --camera-url); the page shows it in the Camera group
            "camera_url": getattr(self, "camera_url", "") or None,
            "limits": "max %d rpm, accel up to %d rpm/s, e-stop decel %.2f s, 1/%d step (%.0f Hz at max)" % (
                self.cfg["max_rpm"], self.cfg["max_accel_rpm_per_s"], self.cfg["emergency_decel_s"],
                self.cfg["microstep"], rpm_to_hz(self.cfg, self.cfg["max_rpm"])),
        }

    def detector_status(self):
        """Detector app link for the page: connected or not, its mode, and what happened in the running trial."""
        d = self.detector.snapshot()
        tr = self.trial
        if tr is not None:
            d["lost_in_trial"] = bool(tr.det["disconnects"]) and not d.get("connected")
            with tr.lock:
                a = tr.meta.get("auto_slip")
                d["auto_slip"] = dict(a) if isinstance(a, dict) else None
        return d

    def lab_pending(self):
        """The newest lab trial if it still waits for its outcome (SAVE TRIAL), else None. Survives a restart."""
        if not self._lab_pending_known:
            pend = None
            try:
                for m, _ in self.trials.metas():
                    if isinstance(m.get("lab"), dict):
                        pend = lab_pending_entry(m)
                        break
            except Exception:
                pend = None
            self._lab_pending, self._lab_pending_known = pend, True
        return self._lab_pending

    def lab_saved(self, tid, lab):
        """SAVE TRIAL or a correction reached the file: refresh the pending summary."""
        p = self.lab_pending()
        if p is not None and p["id"] == tid:
            m = {"id": tid, "lab": lab, "duration_s": p.get("duration_s"), "stop_cause": p.get("stop_cause")}
            self._lab_pending = lab_pending_entry(m)

    def _trial_lab(self):
        tr = self.trial
        if tr is None:
            return None
        with tr.lock:
            lab = tr.meta.get("lab")
            return dict(lab) if isinstance(lab, dict) else None

    def _start_ramp(self, rpm, accel_s, hold_s, decel_s, direction="cw", continuous=False, lab=None):
        if self.locked:
            raise RuntimeError("server is --locked: ramps are refused")
        if not all(math.isfinite(v) and v >= 0 for v in (rpm, accel_s, hold_s, decel_s)):
            raise ValueError("speed and times must be finite, nonnegative numbers")
        if rpm < 0 or rpm > self.cfg["max_rpm"]:
            raise ValueError("rpm %.0f outside 0..%d" % (rpm, self.cfg["max_rpm"]))
        if self.estop_open():
            raise RuntimeError("e-stop is open: release it before ramping")
        if self.alm_active() and self.cfg.get("alm_blocks_start", True):
            self.alarm_latched = True
            raise RuntimeError("driver ALM is active: count the red LED blinks, fix the cause and power-cycle "
                               "the driver. If the red LED is off, alm_active_level in motor.defaults.toml is inverted.")
        moving = self.rpm_cmd > 0.01
        if moving and direction != self.direction:
            raise RuntimeError("direction change while moving: stop first")
        self.estop_latched = False
        self._estop_cb_flag = False
        self.alarm_latched = False
        self._alm_count = 0
        self._alm_noted = False
        self.last_stop_reason = ""
        self.target_rpm = rpm
        if not moving:
            self.direction = direction
            # manual p. 10: ENA at least 200 ms ahead of DIR, DIR at least 2 us ahead of PUL
            if not self.enabled:
                self._ena(True)
                self.sleep(self.cfg["ena_settle_s"])
            cw = self.cfg["dir_cw_level"]          # GPIO level on DIR for "cw" (motor.defaults.toml)
            self.pi.write(self.p["dir"], cw if direction == "cw" else 1 - cw)
            self.peak_rpm = 0.0
            self.total_steps = 0.0
            self.estop_events = 0
            self._enc0 = self.enc.refresh()
            self._fhist = []
            self._follow_pct = math.nan
            self._follow_deg = 0.0 if self.enc.wired else math.nan
            self.enc_no_pulses = self.enc_no_pulses_run = False
            self._nop_t = None
            if self.log_dir:
                self._close_log()
                self.log_path = os.path.join(self.log_dir, time.strftime("ui-ramp-%Y%m%d-%H%M%S.csv"))
                self._open_log()
        if continuous:
            self.profile = plan_speed(self.cfg, rpm, accel_s, start=self.t(), r_now=self.rpm_cmd)
            warn = []
        else:
            self.profile, warn = plan_ramp(self.cfg, rpm, accel_s, hold_s, decel_s, start=self.t(), r_now=self.rpm_cmd)
        self.warnings += warn
        for w in warn:
            self.out("warning: " + w)
        mode, self._trial_mode = self._trial_mode or ("speed" if continuous else "ramp"), None
        if self.trial is None:
            self.trial = Trial(self, mode, rpm, accel_s, hold_s, decel_s, direction, continuous)
            self._next_sample_t = self.t()
            det = self.detector.snapshot()
            if det.get("connected") and det.get("demo") is True:
                self.trial.meta["demo"] = True   # started in Demo (Lab or Motor view): the Trials list says "demo"
            if lab is not None:
                with self.trial.lock:
                    lab = dict(lab)
                    lab["saved"] = False         # SAVE TRIAL (outcome chosen) sets it; until then the Lab flow waits
                    lab["name"] = lab_name(self.trial.epoch0, lab.get("species"), lab.get("frog_id"),
                                           lab.get("trial_number"))
                    self.trial.meta["lab"] = lab
        else:
            self.trial.event(self, "apply", mode=mode, rpm=rpm, accel_s=accel_s,
                             hold_s=None if continuous else hold_s, decel_s=None if continuous else decel_s)
        self.disable_at_rest = True     # every run ends with ENA back at the disabled level (was False: the UI left it enabled)
        self.hold_window = None

    def _set_speed(self, rpm, accel_s=3.0, direction="cw", lab=None):
        if not math.isfinite(rpm) or not math.isfinite(accel_s) or rpm < 0 or accel_s < 0:
            raise ValueError("speed and change time must be finite, nonnegative numbers")
        if rpm == 0:
            self.last_stop_reason = "Target speed set to zero."
            self._trial_event("stop", cause="stop", source="speed zero")
            duration = max(accel_s, self.rpm_cmd / self.cfg["max_accel_rpm_per_s"])
            self._start_decel(duration, "decel")
        else:
            self._start_ramp(rpm, accel_s, 0, 0, direction, continuous=True, lab=lab)

    def _start_cltest(self, rpm, accel_s, hold_s, decel_s, direction="cw", path=None, lab=None):
        """Ramp with a 100 ms closed-loop log and a verdict at the end (CLI cl-test and the UI tile)."""
        if self.rpm_cmd > 0.01 or self.profile is not None:
            raise RuntimeError("cl-test starts from rest: stop first")
        path = path or os.path.join(self.cl_dir, "cl-test-%drpm-%s.csv" % (round(rpm), time.strftime("%Y%m%d-%H%M%S")))
        self._trial_mode = "cl-test"
        try:
            self._start_ramp(rpm, accel_s, hold_s, decel_s, direction, lab=lab)
        finally:
            self._trial_mode = None
        self.cl = ClTest(self, rpm, path)
        self.cl_verdict = ""
        self.out("cl-test %.0f rpm %s: 100 ms log %s" % (rpm, direction, path))

    def _start_decel(self, dur, phase, disable=True):
        t = self.t()
        r = self.rpm_cmd
        if r <= 0.01 and self.profile is None:      # already at rest: nothing to ramp, no log rows
            if disable:
                self._ena(False)
            if phase == "estop":
                self.phase = "estop"
            return
        self.target_rpm = 0.0
        if phase != "estop":
            if phase == "stopping":
                dur = max(dur * r / max(self.cfg["max_rpm"], 1), r / self.cfg["max_accel_rpm_per_s"])
        self.profile = plan_decel(t, r, dur, phase)
        self.disable_at_rest = disable

    def _handle_requests(self):
        with self.lock:
            reqs, self.requests = self.requests, []
        for kind, kw in reqs:
            done = kw.pop("done", None)
            try:
                if kind == "ramp":
                    self._start_ramp(**kw)
                elif kind == "cltest":
                    self._start_cltest(**kw)
                elif kind == "speed":
                    self._set_speed(**kw)
                elif kind == "slip":
                    self._mark_slip(**kw)
                elif kind == "autoslip":
                    self._auto_slip(**kw)
                elif kind == "lab":
                    self._set_lab(**kw)
                elif kind == "stop":
                    self.last_stop_reason = "Stop requested from the controls."
                    self._trial_event("stop", cause="stop", source="controls")
                    self._start_decel(self.cfg["stop_decel_s"], "stopping")
                elif kind == "estop":
                    self._trigger_estop(kw.get("why", "software"))
                elif kind == "enable":
                    if kw.get("on"):
                        if self.locked:
                            raise RuntimeError("server is --locked: enable is refused")
                        if not self.estop_open():
                            self._ena(True)
                            self.estop_latched = False
                    elif self.rpm_cmd > 0.01:
                        self._trial_event("stop", cause="stop", source="disable")
                        self._start_decel(self.cfg["stop_decel_s"], "stopping")
                    else:
                        self._ena(False)
                if done:
                    done(None)
            except (ValueError, RuntimeError) as e:
                self.warnings.append(str(e))
                if done:
                    done(str(e))
                else:
                    raise

    def _mark_slip(self, out=None):
        """Lab MARK SLIP: record the speed and time now, write a slip event, then the normal STOP deceleration.
        Works in every detector mode. When the detector already stopped the run (active mode), the press is still
        stored (manual_slip_*) beside the automatic one, and the deceleration already under way goes on."""
        tr = self.trial
        if tr is None or self.rpm_cmd <= 0.01:
            raise RuntimeError("the motor is not moving: nothing to mark")
        lab = tr.meta.get("lab")
        if isinstance(lab, dict) and (lab.get("manual_slip_rpm") is not None or
                                      (lab.get("slip_rpm") is not None and lab.get("slip_source") != "auto")):
            raise RuntimeError("slip already marked for this trial")
        enc = self._rpm_enc
        rpm, source = (enc, "encoder") if not math.isnan(enc) else (self.rpm_cmd, "commanded")
        rpm = round(float(rpm), 2)
        t_s = tr.rel(self)
        with tr.lock:
            if not isinstance(tr.meta.get("lab"), dict):
                tr.meta["lab"] = lab_fields({})
                tr.meta["lab"].update(trial_number=1, name=lab_name(tr.epoch0, "", "", 1))
            lab = tr.meta["lab"]
            g = lab_g(rpm, lab.get("radius_mm") if lab.get("radius_mm") is not None else LAB_RADIUS_MM)
            auto_first = lab.get("slip_source") == "auto" and lab.get("slip_rpm") is not None
            lab.update(manual_slip_rpm=rpm, manual_slip_t_s=t_s, manual_slip_g=g, manual_slip_source=source)
            if not auto_first:
                lab.update(slip_rpm=rpm, slip_t_s=t_s, slip_g=g, slip_source=source, outcome="slipped")
        tr.event(self, "slip", rpm=rpm, source=source, g=g, rpm_cmd=round(self.rpm_cmd, 2), manual=True)
        if out is not None:
            out.update(slip_rpm=rpm, slip_t_s=t_s, slip_g=g, slip_source=source, trial_id=tr.id, after_auto=auto_first)
        if auto_first and self.phase in ("stopping", "decel", "estop"):
            return                                    # the detector's deceleration is already running
        self.last_stop_reason = "Slip marked in the Lab view: normal deceleration."
        self._trial_event("stop", cause="stop", source="slip")
        self._start_decel(self.cfg["stop_decel_s"], "stopping")

    def _rpm_at(self, tr, t_rel):
        """Drum speed at trial time t_rel from the 100 ms sample history (encoder when it was measured, else the
        commanded speed), interpolated; the newest stretch up to now uses the live values. (rpm, source)."""
        ie, ic = TRIAL_COLUMNS.index("rpm_encoder"), TRIAL_COLUMNS.index("rpm_cmd")
        with tr.lock:
            pts = [(r[0], r[ie], r[ic]) for r in tr.samples]
        enc_now = None if math.isnan(self._rpm_enc) else self._rpm_enc
        pts.append((tr.rel(self), enc_now, self.rpm_cmd))
        pts.sort(key=lambda p: p[0])
        if t_rel <= pts[0][0]:
            a = b = pts[0]
        elif t_rel >= pts[-1][0]:
            a = b = pts[-1]
        else:
            k = next(i for i in range(1, len(pts)) if pts[i][0] >= t_rel)
            a, b = pts[k - 1], pts[k]
        f = 0.0 if b[0] == a[0] else (t_rel - a[0]) / (b[0] - a[0])
        hist = len(pts) > 1 and t_rel < pts[-1][0]
        if a[1] is not None and b[1] is not None:
            return round(a[1] + f * (b[1] - a[1]), 2), "encoder at the slip frame" + (" (sample history)" if hist else "")
        return round(a[2] + f * (b[2] - a[2]), 2), "commanded at the slip frame" + (" (sample history)" if hist else "")

    def _auto_slip(self, info, out=None):
        """The detector app saw the slip. Recorded in every mode; in active mode, and only while the trial is
        accelerating or holding, it also starts the normal STOP deceleration (source "auto"). The slip time is the
        camera frame where the movement began (hub clock = this Pi's clock), so the slip speed is looked up at that
        moment from the sample history, not at the moment the report arrived."""
        tr = self.trial
        if tr is None or tr.id != info["trial_id"]:
            raise RuntimeError("that trial is not running")
        with tr.lock:
            if isinstance(tr.meta.get("auto_slip"), dict):
                raise RuntimeError("auto slip already recorded for this trial")
        now_rel = tr.rel(self)
        onset = min(max(info["onset_epoch"] - tr.epoch0, 0.0), now_rel)
        fire = min(max(info["fire_epoch"] - tr.epoch0, 0.0), now_rel)
        rpm, src = self._rpm_at(tr, onset)
        phase = self.phase
        can_act = phase in ("accel", "hold") and self.rpm_cmd > 0.01
        acted = info["mode"] == "active" and can_act
        with tr.lock:
            lab = tr.meta.get("lab")
            radius = lab.get("radius_mm") if isinstance(lab, dict) and lab.get("radius_mm") is not None else LAB_RADIUS_MM
            g = lab_g(rpm, radius)
            rec = {"t_s": round(onset, 3), "fire_t_s": round(fire, 3), "arrived_t_s": round(now_rel, 3),
                   "delay_s": round(now_rel - fire, 3), "rpm": rpm, "rpm_source": src, "g": g,
                   "mode": info["mode"], "acted": acted, "phase": phase, "reason": info.get("reason"),
                   "disp_px": info.get("disp_px"), "thr_px": info.get("thr_px"), "score": info.get("score"),
                   "onset_frame": info.get("onset_frame"), "fire_frame": info.get("fire_frame"),
                   "detector": info.get("detector", "slip")}
            tr.meta["auto_slip"] = rec
            if isinstance(lab, dict):
                lab.update(auto_slip_t_s=rec["t_s"], auto_slip_rpm=rpm, auto_slip_g=g, auto_slip_mode=info["mode"],
                           auto_slip_acted=acted)
                if acted and lab.get("slip_rpm") is None:
                    lab.update(slip_rpm=rpm, slip_t_s=rec["t_s"], slip_g=g, slip_source="auto", outcome="slipped")
        tr.event(self, "auto_slip", rpm=rpm, g=g, mode=info["mode"], acted=acted, phase=phase, slip_t_s=rec["t_s"],
                 delay_s=rec["delay_s"], detector=rec["detector"])
        self.out("auto slip (%s) at %.2f s, %.1f rpm (%s), %s" % (
            info["mode"], onset, rpm, src, "deceleration started" if acted else "motor not stopped"))
        if out is not None:
            out.update(auto_slip=dict(rec), trial_id=tr.id)
        if acted and rec["detector"] == "presence":
            self.last_stop_reason = "Demo: frog gone from the drum, the detector stopped the drum: normal deceleration."
            self._trial_event("stop", cause="stop", source="auto presence")
            self._start_decel(self.cfg["stop_decel_s"], "stopping")
        elif acted:
            self.last_stop_reason = "Slip detected automatically (detector app, Auto): normal deceleration."
            self._trial_event("stop", cause="stop", source="auto slip")
            self._start_decel(self.cfg["stop_decel_s"], "stopping")

    def _set_lab(self, fields, trial_number=None, out=None):
        """Merge validated subject and conditions fields into the open trial's lab block."""
        tr = self.trial
        if tr is None:
            raise RuntimeError("no trial is running")
        with tr.lock:
            lab = tr.meta.get("lab")
            if not isinstance(lab, dict):
                lab = tr.meta["lab"] = lab_fields({})
            lab.update(fields)
            if trial_number is not None:
                lab["trial_number"] = trial_number
            lab["name"] = lab_name(tr.epoch0, lab.get("species"), lab.get("frog_id"), lab.get("trial_number"))
            if out is not None:
                out.update(lab=dict(lab), trial_id=tr.id)

    def _trigger_estop(self, why):
        self.last_stop_reason = ("Emergency stop requested by software (UI or command)." if why == "software"
                                 else "Physical e-stop input opened." if why == "button"
                                 else "Emergency stop: %s." % why)
        if not self.estop_latched:
            self.estop_events += 1
            self.out("e-stop (%s) at %.2f s, %.0f rpm: decel to rest in %.2f s"
                     % (why, self.t(), self.rpm_cmd, self.cfg["emergency_decel_s"]))
        self.estop_latched = True
        self._trial_event("estop", cause="estop", source=why, rpm_cmd=self.rpm_cmd)
        if self.rpm_cmd > 0.01 or self.profile is not None:
            self._start_decel(self.cfg["emergency_decel_s"], "estop")
        else:
            self._ena(False)
        self.phase = "estop"

    def _check_estop(self):
        lvl_open = self.estop_open()
        self._estop_highs = self._estop_highs + 1 if lvl_open else 0
        fired = self._estop_cb_flag or self._estop_highs >= 2
        self._estop_cb_flag = False
        if fired and not self.estop_latched:
            self._trigger_estop("button")
        self._estop_level = lvl_open
        return lvl_open

    def _apply(self, hz):
        now = self.t()
        if self._last_apply_t is not None:
            self.total_steps += self.applied_hz * (now - self._last_apply_t)
        self._last_apply_t = now
        hz_i = int(round(hz)) if hz >= 1.0 else 0
        if hz_i != self.applied_hz:
            self.pi.hardware_PWM(self.p["pul"], hz_i, 500000 if hz_i else 0)
            self.applied_hz = hz_i

    def _log_row(self, t, rpm, hz, rm, lvl_open):
        if self._log_w is not None and self._log_f is not None:
            self._log_w.writerow(["%.3f" % t, "%.2f" % rpm, "%.1f" % hz, _num(rm), _num(self._rpm_enc),
                                  "na" if self._alm_level is None else int(self._alm_level),
                                  int(lvl_open), self.phase])

    def tick(self):
        """One control step. Returns True while a profile is active."""
        self._handle_requests()
        lvl_open = self._check_estop()
        t = self.t()
        self._update_encoder(t)
        self._check_alm()
        dt = self.cfg["tick_s"]
        if self.profile is None:
            self._ena_idle_guard()
            self._apply(0)
            self.rpm_cmd = 0.0
            self.step_hz = 0.0
            self._rpm_meas = self.index.rpm(0)
            return False
        rpm, ph = self.profile.at(t + dt / 2)       # midpoint of the coming interval
        rpm = min(max(rpm, 0.0), self.cfg["max_rpm"])
        if ph == "done":
            rpm = 0.0
        hz = rpm_to_hz(self.cfg, rpm)
        self._apply(hz)
        if ph == "hold" and self.phase != "hold":
            self._hold_t0 = self.index.now_us()
        if self.phase == "hold" and ph != "hold":
            self.hold_window = (self._hold_t0, self.index.now_us(), self.rpm_cmd)
        self.rpm_cmd, self.step_hz = rpm, hz
        self.peak_rpm = max(self.peak_rpm, rpm)
        self.phase = ph if ph != "done" else ("estop" if self.estop_latched else "idle")
        rm = self.index.rpm(rpm)
        self._rpm_meas = rm
        self._log_row(t, rpm, hz, rm, lvl_open)
        self._sample(t)
        if ph == "done":
            self.profile = None
            self._apply(0)
            if self.disable_at_rest or self.estop_latched:
                self._ena(False)
            self.phase = "estop" if self.estop_latched else "idle"
            self._finish_run()
            return False
        return True

    def _summarize(self):
        s = "summary: peak %.1f rpm, %d steps (%.2f rev), estop events %d" % (
            self.peak_rpm, round(self.total_steps), self.total_steps / (self.cfg["steps_per_rev"] * self.cfg["microstep"]),
            self.estop_events)
        if self.alarm_latched:
            s += ", DRIVER ALARM (ALM) stopped the run"
        elif self._alm_noted:
            s += ", ALM went active (unverified polarity, run was not stopped)"
        if self.hold_window:
            m = self.index.rpm_between(self.hold_window[0], self.hold_window[1])
            if not math.isnan(m):
                c = self.hold_window[2]
                s += ", hold measured %.1f rpm vs %.1f commanded (%+.2f %%)" % (m, c, (m - c) / c * 100)
            else:
                s += ", hold measured n/a (index saw no pulses)"
        if self.log_path:
            s += ", log %s" % self.log_path
        self.last_summary = s

    def _sleep_until(self, deadline):
        rem = deadline - self.clock()
        if rem > 0:
            if isinstance(self.clock, FakeClock) or self.sleep is not time.sleep:
                self.sleep(rem)
            else:
                self.wake.wait(rem)      # wakes early on e-stop or a request
                self.wake.clear()

    def run_profile(self, rpm, accel_s, hold_s, decel_s, direction="cw", continuous=False):
        """CLI: run one ramp to rest, logging every tick. Returns the summary line."""
        self._open_log()
        self._start_ramp(rpm, accel_s, hold_s, decel_s, direction, continuous=continuous)
        self.disable_at_rest = True
        dt = self.cfg["tick_s"]
        nxt = self.clock()
        try:
            while self.tick():
                nxt += dt
                if nxt < self.clock() - dt:     # overran: resync rather than burst
                    nxt = self.clock()
                self._sleep_until(nxt)
            self._ena(False)
        finally:
            self._close_log()
        return self.last_summary

    def serve(self, stop_event):
        """UI: run forever, 10 ms ticks while moving, 50 ms polls while idle."""
        dt = self.cfg["tick_s"]
        nxt = self.clock()
        while not stop_event.is_set():
            try:
                active = self.tick()
            except Exception:
                # never let one bad tick kill the server with the motor in an unknown state
                self.faults += 1
                self.out("fault in control tick (%d), motor brought to rest:\n%s" % (self.faults, traceback.format_exc()))
                self._safe_off()
                active = False
            nxt += dt if active else 0.05
            if nxt < self.clock() - dt:
                nxt = self.clock()
            self._sleep_until(nxt)


# ---------------------------------------------------------------------------
# Camera (Pi only): rpicam-vid MJPEG on stdout, split into frames, served as multipart.
# ---------------------------------------------------------------------------
class Camera:
    def __init__(self, cmd):
        self.cmd = cmd
        self.cond = threading.Condition()
        self.frame = None
        self.seq = 0
        self.proc = None
        self.clients = 0
        self.error = ""
        self.frame_t = 0.0                 # monotonic time the newest frame arrived
        self.sent = collections.deque()    # (monotonic t, seq) of each distinct frame written out to a viewer
        self.sent_seq = 0

    FPS_WINDOW_S = 2.0

    def mark_sent(self, seq, now=None):
        """A viewer's write of frame `seq` finished. Counted once per frame however many viewers there are."""
        now = time.monotonic() if now is None else now
        with self.cond:
            if seq <= self.sent_seq:
                return
            self.sent_seq = seq
            self.sent.append((now, seq))
            while self.sent and now - self.sent[0][0] > self.FPS_WINDOW_S:
                self.sent.popleft()

    def stats(self, now=None):
        """Frames actually delivered per second over the last FPS_WINDOW_S (0 when nothing went out for 1 s),
        and the age of the newest frame from the camera (None before the first)."""
        now = time.monotonic() if now is None else now
        with self.cond:
            while self.sent and now - self.sent[0][0] > self.FPS_WINDOW_S:
                self.sent.popleft()
            n = len(self.sent)
            fresh = n > 0 and now - self.sent[-1][0] <= 1.0
            age = round(now - self.frame_t, 3) if self.frame_t else None
        return {"fps": round(n / self.FPS_WINDOW_S, 1) if fresh else 0.0, "frame_age_s": age, "viewers": self.clients}

    def _reader(self, proc):
        buf = b""
        # read1: return what the pipe has now, so each frame is published as it lands (read(n) waits for n bytes
        # and, with frames under 64 KB, would batch two and drop one: half rate and a frame of extra delay)
        read = getattr(proc.stdout, "read1", proc.stdout.read)
        while True:
            chunk = read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2)
                if a < 0 or b < 0:
                    if a > 0:
                        buf = buf[a:]
                    break
                with self.cond:
                    self.frame = buf[a:b + 2]
                    self.seq += 1
                    self.frame_t = time.monotonic()
                    self.cond.notify_all()
                buf = buf[b + 2:]
        with self.cond:
            self.proc = None
            self.cond.notify_all()

    def _ensure(self):
        with self.cond:
            if self.proc is None:
                try:
                    self.proc = subprocess.Popen(self.cmd.split(), stdout=subprocess.PIPE,
                                                 stderr=subprocess.DEVNULL)
                except OSError as e:
                    self.error = str(e)
                    return False
                threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
            return True

    def frames(self):
        if not self._ensure():
            return
        self.clients += 1
        last = -1
        try:
            while True:
                with self.cond:
                    self.cond.wait_for(lambda: (self.frame is not None and self.seq != last)
                                       or self.proc is None, timeout=5)
                    if self.seq == last or self.frame is None:
                        return
                    last, fr = self.seq, self.frame
                yield fr
                self.mark_sent(last)           # resumed: the write of that frame finished
        finally:
            self.clients -= 1
            if self.clients <= 0:
                tm = threading.Timer(10, self._idle_stop)
                tm.daemon = True
                tm.start()

    def _idle_stop(self):
        with self.cond:
            if self.clients <= 0 and self.proc is not None:
                self.proc.terminate()


ROTATE_VF = {0: None, 90: "transpose=1", 180: "hflip,vflip", 270: "transpose=2"}


class RelayCamera(Camera):
    """Mac side drum camera relay: one always-on ffmpeg reads froggy-zero's raw H.264 over TCP, rotates it and
    re-encodes to MJPEG frames for any number of viewers (the Zero takes one reader; transcoding stays off the Pis).
    Reconnects by itself and moves to the next source when a connection yields no frame. A viewer's stream
    stays open across camera drop-outs and resumes when frames come back.
    Latency (2026-12-02): over Tailscale the Zero's userspace WireGuard cannot keep up with 30 fps, so a held
    connection fell about 200 ms further behind every minute; over the campus LAN a held connection matched a fresh
    one. So the LAN address is the first source, and a fallback source is dropped after FALLBACK_HOLD_S to clear
    any backlog and to retry the first one."""
    FIRST_FRAME_S = 10.0       # a new viewer with no frame yet gets 503 after this, so the page shows "no stream"
    RETRY_S = 1.0
    FALLBACK_HOLD_S = 60.0

    def __init__(self, sources, rotate=180, quality=5, ffmpeg=None):
        super().__init__("")
        if rotate not in ROTATE_VF:
            raise ValueError("rotate must be one of %s" % sorted(ROTATE_VF))
        self.sources = [s for s in sources if s]
        if not self.sources:
            raise ValueError("no drum camera source")
        self.rotate, self.quality = rotate, quality
        import shutil
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
        self.src_i = 0
        self.stop_ev = threading.Event()
        self.thread = None
        self.boot = "%.3f" % time.time()   # /info: a page sees a new relay and reconnects its img

    def argv(self, src):
        vf = ROTATE_VF[self.rotate]
        return ([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                 "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "32768", "-analyzeduration", "0",
                 "-rw_timeout", "8000000", "-f", "h264", "-i", src, "-an"]
                + (["-vf", vf] if vf else [])
                + ["-c:v", "mjpeg", "-q:v", str(self.quality), "-f", "mjpeg", "pipe:1"])

    def start(self, log=print):
        def run():
            while not self.stop_ev.is_set():
                src = self.sources[self.src_i]
                seq0 = self.seq
                try:
                    proc = subprocess.Popen(self.argv(src), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            stdin=subprocess.DEVNULL)
                except OSError as e:
                    self.error = str(e)
                    log("drum camera relay: cannot run ffmpeg: %s" % e)
                    return
                with self.cond:
                    self.proc = proc
                log("drum camera relay: reading %s" % src)
                hold = None
                if self.src_i != 0:                # fallback: cap it so a backlog cannot grow, then retry the first
                    hold = threading.Timer(self.FALLBACK_HOLD_S, proc.terminate)
                    hold.daemon = True
                    hold.start()
                self._reader(proc)                 # until ffmpeg exits (camera gone, hold time, or stop())
                if hold is not None:
                    hold.cancel()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if self.seq == seq0:               # nothing from this source: try the next one
                    self.src_i = (self.src_i + 1) % len(self.sources)
                elif self.src_i != 0:              # a fallback that worked: still go back to the first source
                    self.src_i = 0
                if not self.stop_ev.is_set():
                    log("drum camera relay: %s ended, reconnecting" % src)
                    self.stop_ev.wait(self.RETRY_S)
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_ev.set()
        with self.cond:
            proc = self.proc
            self.cond.notify_all()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()

    def frames(self):
        self.clients += 1
        last = -1
        try:
            with self.cond:
                if not self.cond.wait_for(lambda: self.frame is not None or self.stop_ev.is_set(),
                                          timeout=self.FIRST_FRAME_S) or self.frame is None:
                    return
            while not self.stop_ev.is_set():
                with self.cond:
                    # camera paused: keep the viewer's stream open, resending the last frame every 5 s so a
                    # closed page is noticed (the write fails) and its thread ends
                    fresh = self.cond.wait_for(lambda: self.seq != last or self.stop_ev.is_set(), timeout=5.0)
                    if self.stop_ev.is_set():
                        return
                    if fresh:
                        last = self.seq
                    fr = self.frame
                yield fr
                if fresh:
                    self.mark_sent(last)       # resumed: the write finished (a 5 s keep-alive resend is not counted)
        finally:
            self.clients -= 1


# ---------------------------------------------------------------------------
# Camera hub (motor Pi): one reader of the Zero's raw H.264 feeds the page picture and the per-trial recorder.
# ---------------------------------------------------------------------------
def split_nals(buf):
    """Annex-B bytes -> (complete NAL units each with its start code, the unfinished rest). A NAL ends where the next
    start code begins, so the last one waits for more bytes. Bytes before the first start code are dropped."""
    starts = []
    i = buf.find(b"\x00\x00\x01")
    while i >= 0:
        starts.append(i - 1 if i > 0 and buf[i - 1] == 0 else i)
        i = buf.find(b"\x00\x00\x01", i + 3)
    if not starts:
        return [], bytes(buf[-3:])
    nals = [bytes(buf[starts[k]:starts[k + 1]]) for k in range(len(starts) - 1)]
    return nals, bytes(buf[starts[-1]:])


def nal_type(nal):
    """(nal_unit_type, starts a new picture) for one NAL with its start code."""
    k = 4 if nal[:4] == b"\x00\x00\x00\x01" else 3
    if len(nal) <= k:
        return -1, False
    t = nal[k] & 0x1F
    # a slice whose first_mb_in_slice is 0 (ue(v) "1" bit) starts a picture; the Zero sends one slice per frame
    return t, t in (1, 5) and len(nal) > k + 1 and bool(nal[k + 1] & 0x80)


def _tailscale_host(src):
    m = re.match(r"^tcp://(\d+)\.(\d+)\.\d+\.\d+:", src)
    return bool(m) and int(m.group(1)) == 100 and 64 <= int(m.group(2)) <= 127


def video_paths(vdir, tid):
    base = os.path.join(vdir, tid)
    return {"raw": base + ".h264", "mp4": base + ".mp4", "part": base + ".mp4.part", "meta": base + ".video.json"}


def video_info(vdir, tid):
    """The sidecar of a finished trial video (plus its size), or None when the trial has no playable video."""
    if not valid_trial_id(tid):
        return None
    p = video_paths(vdir, tid)
    if not os.path.isfile(p["mp4"]):
        return None
    info = {}
    try:
        with open(p["meta"]) as f:
            info = json.load(f)
    except (OSError, ValueError):
        info = {}
    info["bytes"] = os.path.getsize(p["mp4"])
    return info


def id_epoch(tid):
    """Trial id (UTC to the millisecond) -> epoch seconds."""
    import calendar
    t = time.strptime(tid[:15], "%Y%m%dT%H%M%S")
    return calendar.timegm(t) + int(tid[16:19]) / 1000.0


class VideoStore:
    """trials/video/<trial id>.mp4 plus <id>.video.json. Oldest deleted first past video_keep or video_max_mb, and a
    video whose trial record is gone is deleted with it. Only exact file paths built from valid trial ids are removed."""

    def __init__(self, vdir, keep=300, max_mb=8000.0, min_free_mb=1500.0, trials_dir=None):
        self.dir, self.keep, self.max_mb, self.min_free_mb = vdir, int(keep), float(max_mb), float(min_free_mb)
        self.trials_dir = trials_dir

    @classmethod
    def from_config(cls, cfg, trials_dir):
        return cls(os.path.join(trials_dir, "video"), cfg.get("video_keep", 300), cfg.get("video_max_mb", 8000),
                   cfg.get("video_min_free_mb", 1500), trials_dir)

    def ids(self):
        try:
            names = os.listdir(self.dir)
        except OSError:
            return []
        return sorted(n[:-4] for n in names if n.endswith(".mp4") and valid_trial_id(n[:-4]))

    def used_bytes(self):
        tot = 0
        for tid in self.ids():
            try:
                tot += os.path.getsize(video_paths(self.dir, tid)["mp4"])
            except OSError:
                pass
        return tot

    def free_bytes(self):
        import shutil
        try:
            os.makedirs(self.dir, exist_ok=True)
            return shutil.disk_usage(self.dir).free
        except OSError:
            return 0

    def room_bytes(self):
        """Bytes recording may still use: under the free-space floor and under video_max_mb."""
        return max(0, min(self.free_bytes() - self.min_free_mb * 1e6, self.max_mb * 1e6 - self.used_bytes()))

    def remove(self, tid):
        p = video_paths(self.dir, tid)
        for k in ("mp4", "meta", "raw", "part"):
            try:
                os.remove(p[k])
            except OSError:
                pass

    def prune(self):
        removed = []
        ids = self.ids()
        if self.trials_dir:
            for tid in list(ids):
                if not os.path.exists(os.path.join(self.trials_dir, tid + ".json.gz")) and \
                        time.time() - id_epoch(tid) > 600:     # its trial was pruned (not one still being saved)
                    self.remove(tid)
                    ids.remove(tid)
                    removed.append(tid)
        sizes = {}
        for tid in ids:
            try:
                sizes[tid] = os.path.getsize(video_paths(self.dir, tid)["mp4"])
            except OSError:
                sizes[tid] = 0
        total = sum(sizes.values())
        while ids and (len(ids) > self.keep or total > self.max_mb * 1e6):
            tid = ids.pop(0)
            self.remove(tid)
            total -= sizes[tid]
            removed.append(tid)
        return removed


def remux_video(raw, mp4, fps, rotate=180, ffmpeg=None, timeout=300):
    """Raw H.264 -> MP4 by stream copy (no re-encode); the picture is mounted upside down, so the file carries a
    display matrix that players apply (pixels untouched). Written to .part, then renamed. True on success."""
    import shutil
    ff = ffmpeg or shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    part = mp4 + ".part"
    # input -r (not -framerate): the Zero's SPS says 30 fps but it really sends about 32.3, and only -r overrides the
    # stream's own timing; otherwise a 60 s trial drifts about 5 s against the data
    argv = [ff, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-r", "%.3f" % fps]
    if rotate:
        argv += ["-display_rotation", str(int(rotate))]
    argv += ["-f", "h264", "-i", raw, "-c", "copy", "-movflags", "+faststart", "-f", "mp4", part]
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if r.returncode != 0 or not os.path.isfile(part) or os.path.getsize(part) < 100:
        try:
            os.remove(part)
        except OSError:
            pass
        return False
    os.replace(part, mp4)
    return True


class TrialRecorder:
    """One trial's video: raw Annex-B appended as it arrives (an unclean stop leaves a playable .h264 that the hub
    remuxes on its next start). The hub's reader thread calls write(); everything else is under the hub lock."""

    def __init__(self, vstore, tid, fps):
        self.vstore, self.tid, self.fps = vstore, tid, fps
        self.paths = video_paths(vstore.dir, tid)
        os.makedirs(vstore.dir, exist_ok=True)
        self.f = open(self.paths["raw"], "wb")
        self.frames = 0
        self.bytes = 0
        self.first_epoch = None       # wall time the first recorded frame reached the hub
        self.last_epoch = None
        self.synced = False           # writes start at a keyframe (SPS)
        self.stop_at = None           # monotonic: post-roll end
        self.note = ""
        self.source = ""
        self.room = None              # bytes this recording may use (free-space floor and video_max_mb)

    def write(self, nal, new_frame, epoch, is_sps):
        if not self.synced:
            if not is_sps:
                return
            self.synced = True
        self.f.write(nal)
        self.bytes += len(nal)
        if new_frame:
            self.frames += 1
            if self.first_epoch is None:
                self.first_epoch = epoch
            self.last_epoch = epoch

    def close(self, reason, rotate=180, ffmpeg=None, hub_rate=None):
        """Close the raw file, write the sidecar, remux to MP4 (blocking; call from a worker thread)."""
        try:
            self.f.close()
        except OSError:
            pass
        start = id_epoch(self.tid)
        meas = None
        if self.frames > 1 and self.last_epoch and self.first_epoch and self.last_epoch > self.first_epoch:
            meas = (self.frames - 1) / (self.last_epoch - self.first_epoch)
        # timebase: the rate the camera really delivered (TCP loses nothing, so frames/elapsed is the true rate);
        # a long recording measures it itself, a short one uses the hub's running estimate, else the nominal rate
        if meas is not None and self.frames >= 150 and 10.0 <= meas <= 90.0:
            fps, fps_src = meas, "measured over this recording"
        elif hub_rate:
            fps, fps_src = hub_rate, "camera hub running estimate"
        else:
            fps, fps_src = self.fps, "nominal (no measurement yet)"
        fps = round(fps, 3)
        info = {"trial_id": self.tid, "file": self.tid + ".mp4", "rotation_deg": rotate,
                "first_frame_epoch": None if self.first_epoch is None else round(self.first_epoch, 3),
                "video_offset_s": None if self.first_epoch is None else round(self.first_epoch - start, 3),
                "frames": self.frames, "fps": fps, "fps_source": fps_src,
                "measured_fps": None if meas is None else round(meas, 2),
                "duration_s": round(self.frames / fps, 3) if fps else None, "raw_bytes": self.bytes,
                "stopped": reason, "note": self.note, "source": self.source,
                "codec": "h264 (stream copy from the camera Pi, no re-encode)"}
        if self.frames == 0:
            for k in ("raw",):
                try:
                    os.remove(self.paths[k])
                except OSError:
                    pass
            return None
        with open(self.paths["meta"] + ".tmp", "w") as f:
            json.dump(info, f)
        os.replace(self.paths["meta"] + ".tmp", self.paths["meta"])
        if remux_video(self.paths["raw"], self.paths["mp4"], fps, rotate, ffmpeg):
            try:
                os.remove(self.paths["raw"])
            except OSError:
                pass
        return info


FRG_HEAD = struct.Struct("<4sIdQB")    # /stream.h264 packet: magic, payload length, hub wall clock, frame number, flags


class H264Sub:
    """One /stream.h264 client: a bounded queue of pictures. A slow client loses whole keyframe groups (it resyncs
    at the next keyframe), never single pictures, so its decoder never sees a broken reference chain."""

    def __init__(self, maxlen=90):
        import queue
        self.q = queue.Queue(maxsize=maxlen)
        self.need_key = True
        self.dropped = 0

    def offer(self, pkt):
        if self.need_key and not pkt[3] & 1:
            return
        try:
            self.q.put_nowait(pkt)
            self.need_key = False
        except Exception:
            self.need_key = True
            self.dropped += 1

    def get(self, timeout=2.0):
        import queue
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None


def frg_packet(payload, epoch, seq, flags):
    return FRG_HEAD.pack(b"FRGP", len(payload), float(epoch), int(seq), int(flags)) + payload


def serve_h264(h, camera):
    """GET /stream.h264 on the camera hub: framed raw H.264 pictures until the client goes away."""
    sub = camera.h264_subscribe()
    try:
        import socket
        h.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except (OSError, AttributeError):
        pass
    try:
        h.send_response(200)
        h.send_header("Content-Type", "application/x-froggy-h264")
        h.send_header("Cache-Control", "no-store")
        h.end_headers()
        while not camera.stop_ev.is_set():
            pkt = sub.get(2.0)
            if pkt is None:                       # camera silent: a keep-alive notices a closed app
                h.wfile.write(frg_packet(b"", time.time(), 0, 4))
                continue
            h.wfile.write(frg_packet(*pkt))
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        camera.h264_unsubscribe(sub)


class HubCamera(RelayCamera):
    """Motor Pi camera hub. One TCP reader of the Zero's raw H.264 (sources tried in order, forever, with backoff).
    Each NAL goes to: a ring of the last few keyframe groups (pre-roll), the open trial recorder (stream copy), and,
    only while someone watches, an ffmpeg that turns it into upright MJPEG for the page. The recorder follows the
    motor program's /api/status: a trial id opens a recording, its end closes it after the post-roll."""
    LINGER_S = 15.0            # decoder keeps running this long after the last viewer leaves
    CONNECT_S = 3.0
    READ_S = 5.0
    TAILSCALE_HOLD_S = 60.0

    def __init__(self, sources, rotate=180, quality=5, ffmpeg=None, fps=30, vstore=None, status_url=None,
                 preroll_s=2.0, postroll_s=2.0, log=print):
        super().__init__(sources, rotate, quality, ffmpeg)
        self.fps_nominal = float(fps)
        self.vstore, self.status_url = vstore, status_url
        self.preroll_s, self.postroll_s = float(preroll_s), float(postroll_s)
        self.log = log
        self.hub_lock = threading.RLock()
        self.gops = collections.deque()          # [wall t, monotonic t, [nals], frames]
        self.in_times = collections.deque()      # monotonic arrival of each frame, last 2 s
        self.bytes_win = collections.deque()     # (monotonic t, bytes) last 10 s
        self.connected = False
        self.source = ""
        self.last_frame_mono = 0.0
        self.dec = None                          # decoder Popen
        self.dec_q = None
        self.dec_sync = False
        self.dec_last_viewer = 0.0
        self.rec = None
        self.rec_note = ""                       # shown on the page when a recording could not start or stopped early
        self.last_video = None
        self.trial_seen = None
        self.closing = []
        self.rate_win = collections.deque()      # (monotonic t, frames in) once a second, last 120 s
        self.h264_subs = []                      # H264Sub per /stream.h264 client (the laptop detector app)
        self._pic = []                           # NAL units of the picture being assembled for the relay

    def rate_est(self):
        """Frames per second the camera really delivers, over up to the last 120 s (None before 10 s of data).
        The Zero's sensor runs a little faster than its nominal 30 fps (32.5 measured 2026-12-02), so video files
        use this rate as their timebase: otherwise a 60 s trial would drift about 5 s against the motor data."""
        with self.hub_lock:
            if len(self.rate_win) < 2:
                return None
            (t0, n0), (t1, n1) = self.rate_win[0], self.rate_win[-1]
        if t1 - t0 < 10.0 or n1 <= n0:
            return None
        r = (n1 - n0) / (t1 - t0)
        return r if 10.0 <= r <= 90.0 else None

    # ---------- reader ----------
    def start(self, log=None):
        if log is not None:
            self.log = log
        if self.vstore is not None:
            threading.Thread(target=self._recover, daemon=True).start()
        threading.Thread(target=self._read_loop, daemon=True).start()
        threading.Thread(target=self._decoder_reaper, daemon=True).start()
        if self.status_url:
            threading.Thread(target=self._follow_status, daemon=True).start()

    def _connect(self, src):
        import socket
        m = re.match(r"^tcp://([^:/]+):(\d+)$", src)
        if not m:
            return None
        s = socket.create_connection((m.group(1), int(m.group(2))), timeout=self.CONNECT_S)
        s.settimeout(self.READ_S)
        return s

    def _read_loop(self):
        backoff = 1.0
        while not self.stop_ev.is_set():
            got_any = False
            for i, src in enumerate(self.sources):
                if self.stop_ev.is_set():
                    return
                try:
                    sock = self._connect(src)
                except OSError as e:
                    self.error = "%s: %s" % (src, e)
                    continue
                if sock is None:
                    continue
                self.src_i, self.source, self.connected = i, src, True
                self.log("camera hub: reading %s" % src)
                t_conn = time.monotonic()
                buf = b""
                frames0 = self.seq_in
                try:
                    while not self.stop_ev.is_set():
                        chunk = sock.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                        nals, buf = split_nals(buf)
                        if nals:
                            self._on_nals(nals, len(chunk))
                        if _tailscale_host(src) and time.monotonic() - t_conn > self.TAILSCALE_HOLD_S:
                            break                     # Tailscale backlog grows on the Zero: reconnect, retry LAN first
                except OSError as e:
                    self.error = "%s: %s" % (src, e)
                finally:
                    try:
                        sock.close()
                    except OSError:
                        pass
                    self.connected = False
                if self.seq_in != frames0:
                    got_any = True
                    self.log("camera hub: %s ended, reconnecting" % src)
                    break                             # it worked: start again from the first source
            if self.stop_ev.wait(0.5 if got_any else backoff):
                return
            backoff = 1.0 if got_any else min(backoff * 2, 10.0)

    seq_in = 0

    def _on_nals(self, nals, nbytes):
        now_m, now_w = time.monotonic(), time.time()
        with self.hub_lock:
            self.bytes_win.append((now_m, nbytes))
            while self.bytes_win and now_m - self.bytes_win[0][0] > 10.0:
                self.bytes_win.popleft()
            for nal in nals:
                t, new_frame = nal_type(nal)
                is_sps = t == 7
                if is_sps:
                    self.gops.append([now_w, now_m, [], 0])
                    keep = self.preroll_s + 1.5
                    while len(self.gops) > 2 and now_m - self.gops[1][1] > keep:
                        self.gops.popleft()
                if self.gops:
                    g = self.gops[-1]
                    g[2].append(nal)
                    if new_frame:
                        g[3] += 1
                if new_frame:
                    self.seq_in += 1
                    if not self.rate_win or now_m - self.rate_win[-1][0] >= 1.0:
                        if self.rate_win and now_m - self.rate_win[-1][0] > 5.0:
                            self.rate_win.clear()     # a gap (camera lost): start the estimate again
                        self.rate_win.append((now_m, self.seq_in))
                        while now_m - self.rate_win[0][0] > 120.0:
                            self.rate_win.popleft()
                    self.last_frame_mono = now_m
                    self.in_times.append(now_m)
                    while self.in_times and now_m - self.in_times[0] > 2.0:
                        self.in_times.popleft()
                if self.h264_subs:
                    self._relay_nal(nal, t, new_frame, now_w)
                rec = self.rec
                if rec is not None:
                    try:
                        rec.write(nal, new_frame, now_w, is_sps)
                    except OSError as e:
                        self.rec_note = "recording stopped: %s" % e
                        self._rec_finish_locked("write error")
                if self.dec_q is not None:
                    if not self.dec_sync and is_sps:
                        self.dec_sync = True
                    if self.dec_sync:
                        try:
                            self.dec_q.put_nowait(nal)
                        except Exception:             # decoder behind: drop to the next keyframe
                            self.dec_sync = False

    # ---------- raw H.264 relay (/stream.h264) for the laptop detector app ----------
    # One packet per picture: parameter sets ride with the slice that follows them. Each packet carries the hub's
    # wall clock at the picture's arrival and its frame number, so the app can stamp a slip with the same clock the
    # motor program uses (both run on this Pi). No decoding here: the Pi only forwards bytes.
    def _relay_nal(self, nal, t, new_frame, now_w):
        """Called under hub_lock for every NAL while at least one app is subscribed."""
        if t in (1, 5) and not new_frame and self._pic:      # a further slice of the same picture
            self._pic.append(nal)
            return
        if t in (1, 5):
            self._pic.append(nal)
            payload = b"".join(self._pic)
            key = any(nal_type(x)[0] in (5, 7) for x in self._pic)
            self._pic = []
            pkt = (payload, now_w, self.seq_in, 1 if key else 0)
            for sub in list(self.h264_subs):
                sub.offer(pkt)
            return
        if t == 7 and self._pic and any(nal_type(x)[0] in (1, 5) for x in self._pic):
            self._pic = []
        self._pic.append(nal)

    def h264_subscribe(self, maxlen=90):
        sub = H264Sub(maxlen)
        with self.hub_lock:
            self.h264_subs.append(sub)
        self.log("camera hub: detector app connected to /stream.h264 (%d now)" % len(self.h264_subs))
        return sub

    def h264_unsubscribe(self, sub):
        with self.hub_lock:
            if sub in self.h264_subs:
                self.h264_subs.remove(sub)
            if not self.h264_subs:
                self._pic = []
        self.log("camera hub: detector app left /stream.h264")

    # ---------- decoder (page picture), on demand ----------
    def _dec_start_locked(self):
        import queue
        if self.dec is not None:
            return
        argv = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "32768", "-analyzeduration", "0",
                "-threads", "1",              # frame threading would hold several frames back
                "-f", "h264", "-i", "pipe:0", "-an"]
        vf = ROTATE_VF[self.rotate]
        argv += (["-vf", vf] if vf else []) + ["-c:v", "mjpeg", "-q:v", str(self.quality), "-f", "mjpeg", "pipe:1"]
        try:
            p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.error = "cannot run ffmpeg: %s" % e
            return
        self.dec, self.dec_q, self.dec_sync = p, queue.Queue(maxsize=60), False
        # start from the newest keyframe group already in the ring, so a new viewer sees a picture at once
        if self.gops:
            for nal in self.gops[-1][2]:
                try:
                    self.dec_q.put_nowait(nal)
                except Exception:
                    break
            self.dec_sync = True
        q = self.dec_q
        threading.Thread(target=self._dec_writer, args=(p, q), daemon=True).start()
        threading.Thread(target=self._dec_reader, args=(p,), daemon=True).start()
        self.log("camera hub: picture decoder started")

    def _dec_writer(self, p, q):
        try:
            while True:
                nal = q.get()
                if nal is None:
                    break
                p.stdin.write(nal)
                p.stdin.flush()
        except (OSError, ValueError):
            pass
        try:
            p.stdin.close()
        except OSError:
            pass

    def _dec_reader(self, p):
        buf = b""
        read = getattr(p.stdout, "read1", p.stdout.read)
        while True:
            chunk = read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2)
                if a < 0 or b < 0:
                    if a > 0:
                        buf = buf[a:]
                    break
                now = time.monotonic()
                with self.cond:
                    self.frame = buf[a:b + 2]
                    self.seq += 1
                    self.frame_t = now
                    self.cond.notify_all()
                buf = buf[b + 2:]
        with self.hub_lock:
            if self.dec is p:
                self.dec, self.dec_q = None, None

    def _dec_stop_locked(self):
        p, q = self.dec, self.dec_q
        self.dec, self.dec_q = None, None
        if q is not None:
            try:
                q.put_nowait(None)
            except Exception:
                pass
        if p is not None:
            try:
                p.terminate()
            except OSError:
                pass
            self.log("camera hub: picture decoder stopped (no viewers)")

    def _decoder_reaper(self):
        while not self.stop_ev.wait(1.0):
            with self.hub_lock:
                if self.dec is not None and self.clients <= 0 and time.monotonic() - self.dec_last_viewer > self.LINGER_S:
                    self._dec_stop_locked()

    def frames(self):
        with self.hub_lock:
            self.dec_last_viewer = time.monotonic()
            self._dec_start_locked()
        try:
            for fr in super().frames():
                yield fr
        finally:
            with self.hub_lock:
                self.dec_last_viewer = time.monotonic()

    # ---------- recorder ----------
    def bitrate_bps(self):
        with self.hub_lock:
            if len(self.bytes_win) < 2:
                return None
            span = self.bytes_win[-1][0] - self.bytes_win[0][0]
            return sum(b for _, b in self.bytes_win) * 8 / span if span > 1.0 else None

    def rec_start(self, tid):
        if self.vstore is None or not valid_trial_id(tid):
            return False
        with self.hub_lock:
            if self.rec is not None:
                self._rec_finish_locked("next trial")
            room = self.vstore.room_bytes()
            if room < 20e6:
                self.rec_note = "Not recording video: the SD card is nearly full. The run goes on without video."
                self.log("camera hub: trial %s not recorded (room %.0f MB)" % (tid, room / 1e6))
                return False
            try:
                rec = TrialRecorder(self.vstore, tid, self.fps_nominal)
            except OSError as e:
                self.rec_note = "Not recording video: %s" % e
                return False
            rec.source = self.source
            rec.room = room
            # pre-roll: from the newest keyframe group that began at least preroll_s ago (else the oldest one held)
            now_m = time.monotonic()
            rate = self.rate_est() or self.fps_nominal
            first = 0
            for k, g in enumerate(self.gops):
                if now_m - g[1] >= self.preroll_s:
                    first = k
            for g in list(self.gops)[first:]:
                t_w, t_m = g[0], g[1]
                n = 0
                for nal in g[2]:
                    _, nf = nal_type(nal)
                    # frames in a held group get times spread at the nominal rate from the group's arrival
                    rec.write(nal, nf, t_w + n / rate, nal_type(nal)[0] == 7)
                    if nf:
                        n += 1
            if not self.connected:
                rec.note = "camera Pi not connected at the start"
            self.rec = rec
            self.rec_note = ""
            self.log("camera hub: recording trial %s (%d pre-roll frames)" % (tid, rec.frames))
            return True

    def _rec_finish_locked(self, reason):
        rec, self.rec = self.rec, None
        if rec is None:
            return
        self.closing.append(rec.tid)

        def work():
            try:
                info = rec.close(reason, self.rotate, self.ffmpeg, self.rate_est())
                self.last_video = info
                self.log("camera hub: trial %s video %s" % (rec.tid, "saved: %d frames" % info["frames"] if info
                                                             else "not saved: no frames (camera Pi not connected)"))
                self.vstore.prune()
            except Exception as e:
                self.log("camera hub: trial %s video failed: %s" % (rec.tid, e))
            finally:
                with self.hub_lock:
                    if rec.tid in self.closing:
                        self.closing.remove(rec.tid)
        threading.Thread(target=work, daemon=True).start()

    def rec_stop(self, reason="trial end"):
        with self.hub_lock:
            self._rec_finish_locked(reason)

    def rec_tick(self, trial_id):
        """Called with each /api/status trial_id (None at rest): opens, keeps, or closes after the post-roll."""
        now = time.monotonic()
        with self.hub_lock:
            rec = self.rec
            if rec is not None and rec.room is not None and rec.bytes > rec.room:
                self.rec_note = "Recording stopped: the SD card is nearly full. The run goes on without video."
                self._rec_finish_locked("card full")
                rec = None
            if rec is not None and trial_id is None and rec.stop_at is None:
                rec.stop_at = now + self.postroll_s
            if rec is not None and trial_id is not None and trial_id == rec.tid:
                rec.stop_at = None
            if rec is not None and rec.stop_at is not None and now >= rec.stop_at:
                self._rec_finish_locked("trial end")
        if trial_id is not None and trial_id != self.trial_seen:
            self.trial_seen = trial_id
            if self.rec is None or self.rec.tid != trial_id:
                self.rec_start(trial_id)
        if trial_id is None:
            self.trial_seen = None

    def _follow_status(self):
        import urllib.request
        while not self.stop_ev.wait(0.25):
            try:
                with urllib.request.urlopen(self.status_url, timeout=2) as r:
                    st = json.loads(r.read())
                self.rec_tick(st.get("trial_id"))
            except Exception:
                # motor program restarting: a recording runs on to its post-roll as if the trial ended
                self.rec_tick(None)

    def _recover(self):
        """Raw .h264 left by an unclean stop: remux it now so the trial still gets its video."""
        vd = self.vstore.dir
        try:
            names = os.listdir(vd)
        except OSError:
            return
        for n in sorted(names):
            if n.endswith(".h264") and valid_trial_id(n[:-5]):
                tid = n[:-5]
                p = video_paths(vd, tid)
                if not os.path.exists(p["meta"]):
                    with open(p["meta"], "w") as f:
                        json.dump({"trial_id": tid, "file": tid + ".mp4", "rotation_deg": self.rotate,
                                   "fps": self.fps_nominal, "stopped": "recovered after an unclean stop",
                                   "first_frame_epoch": None, "video_offset_s": None}, f)
                if remux_video(p["raw"], p["mp4"], self.fps_nominal, self.rotate, self.ffmpeg):
                    os.remove(p["raw"])
                    self.log("camera hub: recovered video of trial %s" % tid)
        self.vstore.prune()

    def stop(self):
        self.stop_ev.set()
        with self.hub_lock:
            self._rec_finish_locked("hub stopped")
            self._dec_stop_locked()

    def stats(self, now=None):
        st = super().stats(now)
        now = time.monotonic()
        with self.hub_lock:
            n_in = len([t for t in self.in_times if now - t <= 2.0])
            fresh = self.connected and self.last_frame_mono and now - self.last_frame_mono < 3.0
            rec = self.rec
        br = self.bitrate_bps()
        st.update({
            "camera_found": bool(fresh), "source": self.source if self.connected else "",
            "in_fps": round(n_in / 2.0, 1), "rate_fps": None if self.rate_est() is None else round(self.rate_est(), 2),
            "decoder": self.dec is not None, "error": "" if fresh else self.error,
            "recording": rec is not None, "rec_trial": rec.tid if rec is not None else None,
            "rec_s": round(rec.frames / self.fps_nominal, 1) if rec is not None else None,
            "rec_note": self.rec_note, "bitrate_kbps": None if br is None else round(br / 1000.0),
            "h264_clients": len(self.h264_subs),
        })
        if self.vstore is not None:
            room = self.vstore.room_bytes()
            bps = br if br and br > 1e5 else 1.8e6
            st.update({"video_room_mb": round(room / 1e6), "video_room_min": int(room * 8 / bps / 60),
                       "video_used_mb": round(self.vstore.used_bytes() / 1e6), "video_count": len(self.vstore.ids()),
                       "video_mb_per_min": round(bps / 8 * 60 / 1e6, 1), "video_free_card_mb": round(self.vstore.free_bytes() / 1e6)})
        return st


# ---------------------------------------------------------------------------
# UI server: stdlib http.server + tiny JSON API.
# ---------------------------------------------------------------------------
def ui_log(msg):
    """One line per event to stdout (ui.log on the Pi), with wall-clock time."""
    t = time.time()
    print("%s.%03d %s" % (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)), int(t * 1000) % 1000, msg), flush=True)


class RampTokens:
    """One-time tokens: the page asks for one in the Ramp button's click handler, never on load."""
    TTL_S = 30.0

    def __init__(self):
        self.lock = threading.Lock()
        self.live = {}

    def issue(self):
        import secrets
        tok = secrets.token_urlsafe(16)
        with self.lock:
            now = time.monotonic()
            self.live = {k: v for k, v in self.live.items() if v > now}
            self.live[tok] = now + self.TTL_S
        return tok

    def spend(self, tok):
        with self.lock:
            exp = self.live.pop(tok, None) if isinstance(tok, str) else None
        return exp is not None and exp > time.monotonic()


class PinGate:
    """Control PIN, entered once per browser. A correct PIN sets an HttpOnly cookie holding HMAC(secret, PIN): a new
    PIN or a new secret file invalidates every old cookie. Several wrong PINs in a row lock entry for a while.
    STOP, EMERGENCY STOP and driver-off never pass through here (see OPEN_POSTS in make_server)."""
    COOKIE = "froggy_pin"

    def __init__(self, pin, secret_path=None, max_tries=5, lockout_s=60.0, clock=time.monotonic):
        import secrets
        self.pin = str(pin or "").strip()
        self.max_tries, self.lockout_s, self.clock = int(max_tries), float(lockout_s), clock
        self.lock = threading.Lock()
        self.fails = 0
        self.locked_until = 0.0
        self.secret = None
        if secret_path:
            try:
                with open(secret_path, "rb") as f:
                    self.secret = f.read()
            except OSError:
                pass
            if not self.secret or len(self.secret) < 16:
                self.secret = secrets.token_bytes(32)
                try:
                    fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(self.secret)
                except OSError:
                    pass
        if not self.secret:
            self.secret = secrets.token_bytes(32)

    @property
    def required(self):
        return bool(self.pin)

    def token(self):
        import hashlib
        import hmac
        return hmac.new(self.secret, ("froggy-pin:" + self.pin).encode(), hashlib.sha256).hexdigest()

    def cookie_ok(self, cookie_header):
        import hmac
        if not self.required:
            return True
        for part in (cookie_header or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == self.COOKIE and hmac.compare_digest(v.strip(), self.token()):
                return True
        return False

    def locked_s(self):
        with self.lock:
            return max(0.0, self.locked_until - self.clock())

    def check(self, candidate):
        """(ok, error text). Counts wrong tries; locks entry after max_tries in a row."""
        import hmac
        with self.lock:
            now = self.clock()
            if now < self.locked_until:
                return False, "Too many wrong PINs. Try again in %d s." % math.ceil(self.locked_until - now)
            if hmac.compare_digest(str(candidate or "").strip().encode(), self.pin.encode()):
                self.fails = 0
                return True, None
            self.fails += 1
            if self.fails >= self.max_tries:
                self.fails = 0
                self.locked_until = now + self.lockout_s
                return False, "Wrong PIN. Too many tries: PIN entry is locked for %d s." % self.lockout_s
            return False, "Wrong PIN (%d of %d tries)." % (self.fails, self.max_tries)

    def set_cookie(self):
        return "%s=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict" % (self.COOKIE, self.token())

    @classmethod
    def clear_cookie(cls):
        return "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict" % cls.COOKIE


def control_pin(cfg):
    """The PIN from FROGGY_CONTROL_PIN (if set, even empty) or control_pin in motor.defaults.toml."""
    env = os.environ.get("FROGGY_CONTROL_PIN")
    return (env if env is not None else str(cfg.get("control_pin") or "")).strip()


def _run(argv, timeout=5):
    """Output of a short system command, '' on any failure (never raises)."""
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


_health_cache = {"t": 0.0, "v": None}


def system_health(cfg, dry_run, force=False):
    """Network, clock and machine facts for the page's Setup panel. Read only; cached for 5 s. On the Mac (dry run)
    the Pi-only parts are reported as unknown."""
    now = time.monotonic()
    if not force and _health_cache["v"] is not None and now - _health_cache["t"] < 5.0:
        return _health_cache["v"]
    import socket
    h = {"hostname": socket.gethostname(), "mdns_name": "froggy.local", "addresses": [], "wifi_mode": "unknown",
         "wifi_name": "", "hotspot_ssid": "froggy", "hotspot_test": False, "clock_synced": None,
         "clock_epoch": round(time.time(), 3), "temp_c": None, "throttled": None, "uptime_s": None,
         "disk_free_mb": None, "pi": on_pi() and not dry_run}
    if h["pi"]:
        for line in _run(["ip", "-4", "-o", "addr", "show"]).splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[1] not in ("lo",):
                h["addresses"].append({"iface": parts[1], "ip": parts[3].split("/")[0]})
        act = _run(["nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active"])
        for line in act.splitlines():
            name, _, dev = line.rpartition(":")
            if dev == "wlan0":
                if name == "froggy-hotspot":
                    h["wifi_mode"], h["wifi_name"] = "hotspot", "froggy"
                else:
                    h["wifi_mode"] = "client"
                    h["wifi_name"] = _run(["nmcli", "-t", "-g", "802-11-wireless.ssid", "connection", "show", name]) or name
        link = (setup_status() or {}).get("link") or {}
        if h["wifi_mode"] in ("unknown", "none") and str(link.get("way")) in ("2", "3"):
            # froggy-link's own access point (way 2 plain WPA2, way 3 open): NetworkManager does not list it
            h["wifi_mode"], h["wifi_name"] = "hotspot", "froggy"
        h["wifi_way"] = link.get("way") or ""
        h["wifi_way_name"] = link.get("way_name") or ""
        if h["wifi_mode"] == "unknown":
            h["wifi_mode"] = "none"
        h["hotspot_test"] = _run(["systemctl", "is-active", "froggy-hotspot-revert.timer"]) == "active"
        h["clock_synced"] = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]) == "yes"
        t = _run(["vcgencmd", "measure_temp"])
        m = re.search(r"([\d.]+)", t)
        h["temp_c"] = float(m.group(1)) if m else None
        th = _run(["vcgencmd", "get_throttled"])
        h["throttled"] = th.split("=")[-1] if th else None
        try:
            with open("/proc/uptime") as f:
                h["uptime_s"] = int(float(f.read().split()[0]))
        except OSError:
            pass
    else:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("10.255.255.255", 1))
            h["addresses"].append({"iface": "default", "ip": s.getsockname()[0]})
            s.close()
        except OSError:
            pass
    try:
        import shutil
        h["disk_free_mb"] = round(shutil.disk_usage(HERE).free / 1e6)
    except OSError:
        pass
    h["net_mode"] = net_boot_mode()
    h["camera_key"] = zero_key_state(cfg)
    _health_cache.update(t=now, v=h)
    return h


def setup_status(path=None):
    """The card setup's status (froggy-link and the one-time fix-up) from /var/lib/froggy-setup/public/status.json,
    or None when this machine was never set up from a card. Holds no secret (froggy-link writes it for anyone)."""
    try:
        with open(path or SETUP_STATUS_PATH) as f:
            j = json.load(f)
        return j if isinstance(j, dict) else None
    except (OSError, ValueError):
        return None


def hotspot_password():
    """The "froggy" Wi-Fi password kept by pi/install.sh (.hotspot-psk next to the code), or "" when unknown."""
    try:
        with open(HOTSPOT_PSK_PATH) as f:
            v = f.readline().strip()
        return v if 8 <= len(v) <= 63 else ""
    except OSError:
        return ""


def net_boot_mode():
    """froggy-net boot mode from /etc/default/froggy-net: "hotspot" (always the froggy Wi-Fi), "fallback" (the
    froggy Wi-Fi only when no known Wi-Fi joins in 45 s), or "" when the file is missing (not installed)."""
    try:
        with open(NET_MODE_PATH) as f:
            for line in f:
                m = re.match(r"^\s*FROGGY_NET_MODE=\s*['\"]?(\w+)", line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return ""


def zero_key_state(cfg):
    """Camera Pi remote commands: "none" (no key here: Shut down turns off this box only), "learn" (key, host key
    learned on first use), "paired" (key and host key), or "changed" (the last try met a different host key)."""
    key = os.path.expanduser(cfg.get("zero_ssh_key") or "")
    kh = os.path.expanduser(cfg.get("zero_known_hosts") or "")
    if not (key and os.path.exists(key)):
        return "none"
    if _zero_key_changed["v"]:
        return "changed"
    return "paired" if kh and os.path.exists(kh) and os.path.getsize(kh) > 0 else "learn"


_zero_key_changed = {"v": False}


def zero_hosts(cfg, cam_port=7885):
    """Where to reach the camera Pi: the address the camera hub reads from right now first, then the drum_camera list."""
    import urllib.request
    hosts = []
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/stats" % cam_port, timeout=1.5) as r:
            src = json.loads(r.read()).get("source") or ""
        m = re.match(r"^tcp://([^:/]+):", src)
        if m:
            hosts.append(m.group(1))
    except Exception:
        pass
    for s in cfg.get("drum_camera") or []:
        m = re.match(r"^tcp://([^:/]+):", s)
        if m and m.group(1) not in hosts:
            hosts.append(m.group(1))
    return hosts


def zero_command(cfg, cmd, timeout=8):
    """Send one allowed command (poweroff, settime <epoch>, ping) to the camera Pi over the restricted ssh key.
    The key's forced command on froggy-zero allows nothing else. Returns (ok, host, text)."""
    import getpass
    key = os.path.expanduser(cfg.get("zero_ssh_key") or "")
    kh = os.path.expanduser(cfg.get("zero_known_hosts") or "")
    if not (key and os.path.exists(key)):
        return False, "", "no camera Pi key on this machine"
    user = cfg.get("zero_user") or getpass.getuser()
    last = "camera Pi not reachable"
    for host in zero_hosts(cfg, int(cfg.get("cam_port", 7885))):
        # accept-new: the first camera Pi seen on the froggy Wi-Fi is remembered; a DIFFERENT key later is refused
        argv = ["ssh", "-i", key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=4", "-o", "ServerAliveInterval=2",
                "-o", "ServerAliveCountMax=2", "-o", "HostKeyAlias=froggy-zero", "-o", "UserKnownHostsFile=" + kh,
                "-o", "StrictHostKeyChecking=accept-new", "-o", "IdentitiesOnly=yes", user + "@" + host, cmd]
        try:
            r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            last = str(e)
            continue
        out = (r.stdout + r.stderr).strip()
        if r.returncode == 255 and ("IDENTIFICATION HAS CHANGED" in out or "Host key verification failed" in out):
            _zero_key_changed["v"] = True
            return False, host, ("camera Pi host key changed (was the camera Pi rebuilt?). On the motor box run: "
                                 "bash pi/install.sh --zero-hostkey-scan 10.42.0.2")
        # a poweroff drops the connection before ssh sees an exit status: 255 with "closed by remote host" is a yes
        if r.returncode == 0 or (cmd == "poweroff" and r.returncode == 255 and "closed" in out):
            _zero_key_changed["v"] = False
            return True, host, out
        last = "%s: %s" % (host, out[-200:] or "exit %d" % r.returncode)
    return False, "", last


ALL_TRIALS_COLUMNS = ["trial_id", "name", "start_local", "start_utc", "mode", "target_rpm", "dir", "ramp_s", "hold_s",
                      "decel_s", "duration_s", "stop_cause", "max_rpm_cmd", "max_rpm_encoder", "follow_err_rev_mean",
                      "follow_err_rev_max", "alarm_edges", "estop_events", "species", "frog_id", "trial_number",
                      "mass_g", "svl_mm", "sex", "operator", "surface", "temp_c", "humidity_pct", "radius_mm",
                      "slip_rpm", "slip_t_s", "slip_g", "slip_force_mN", "slip_source", "outcome", "saved", "notes",
                      "video", "video_file", "video_first_frame_t_s", "video_fps", "slip_video_t_s", "dry_run",
                      "auto_slip_t_s", "auto_slip_rpm", "auto_slip_g", "auto_slip_mode", "auto_slip_acted",
                      "auto_slip_video_t_s", "manual_slip_t_s", "manual_slip_rpm", "detector_connected_fraction"]


def slip_force_mn(lab):
    """F = m w^2 r at the marked slip, in millinewtons (mass in g times slip acceleration in g times g0)."""
    if not isinstance(lab, dict) or lab.get("mass_g") is None or lab.get("slip_g") is None:
        return None
    return round(float(lab["mass_g"]) * float(lab["slip_g"]) * G0, 3)


def _local_iso(epoch):
    if epoch is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(epoch))


def video_fields(vinfo, lab=None, stem=None):
    """Columns that line the video up with the data: video time = trial time - video_first_frame_t_s. video_file is
    the name the page downloads it as (same stem as the CSV and PDF), not the trial-id name on the Pi."""
    if not vinfo:
        return {"video": False, "video_file": None, "video_first_frame_t_s": None, "video_fps": None,
                "slip_video_t_s": None}
    off = vinfo.get("video_offset_s")
    slip = lab.get("slip_t_s") if isinstance(lab, dict) else None
    return {"video": True, "video_file": (stem + ".mp4") if stem else vinfo.get("file"), "video_first_frame_t_s": off, "video_fps": vinfo.get("fps"),
            "slip_video_t_s": None if off is None or slip is None else round(slip - off, 3)}


def all_trials_rows(store, vdir):
    rows = []
    for m, _ in store.metas():
        s = m.get("summary") or {}
        lab = m.get("lab") if isinstance(m.get("lab"), dict) else {}
        r = {"trial_id": m["id"], "name": trial_file_name(m), "start_local": _local_iso(m.get("start_epoch")),
             "start_utc": m.get("start"), "mode": m.get("mode"), "target_rpm": m.get("rpm"), "dir": m.get("dir"),
             "ramp_s": m.get("accel_s"), "hold_s": m.get("hold_s"), "decel_s": m.get("decel_s"),
             "duration_s": m.get("duration_s"), "stop_cause": m.get("stop_cause"), "dry_run": m.get("dry_run")}
        for k in ("max_rpm_cmd", "max_rpm_encoder", "follow_err_rev_mean", "follow_err_rev_max", "alarm_edges",
                  "estop_events"):
            r[k] = s.get(k)
        for k in ("species", "frog_id", "trial_number", "mass_g", "svl_mm", "sex", "operator", "surface", "temp_c",
                  "humidity_pct", "radius_mm", "slip_rpm", "slip_t_s", "slip_g", "slip_source", "outcome", "saved",
                  "notes"):
            r[k] = lab.get(k)
        r["slip_force_mN"] = slip_force_mn(lab)
        r.update(video_fields(video_info(vdir, m["id"]), lab, trial_file_name(m)))
        r.update(detector_fields(m, r.get("video_first_frame_t_s")))
        rows.append(r)
    return rows


def rows_csv(rows, columns):
    import io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow(["" if r.get(k) is None else r.get(k) for k in columns])
    return buf.getvalue()


def all_trials_file_name(epoch=None):
    return time.strftime("%Y%m%d-%H%M", time.localtime(time.time() if epoch is None else epoch)) + "_all-trials.csv"


UI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
UI_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8", ".txt": "text/plain; charset=utf-8",
            ".png": "image/png", ".svg": "image/svg+xml"}


# POSTs anyone may send without the PIN: stopping is never gated. /api/enable is open only with on=false.
# The detector app's heartbeat and trace upload only record data; its slip report (/api/lab/slip with source "auto")
# can only start the normal STOP deceleration, so it is treated like STOP.
# connectivity checks: path -> (status, body or None, content type). Apple, Android/Chrome OS, Windows, Firefox,
# GNOME/NetworkManager. Bodies are what each system expects from its own server.
_APPLE_OK = "<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"
CAPTIVE_PROBES = {
    "/hotspot-detect.html": (200, _APPLE_OK, "text/html"),
    "/library/test/success.html": (200, _APPLE_OK, "text/html"),
    "/generate_204": (204, None, None),
    "/gen_204": (204, None, None),
    "/connecttest.txt": (200, "Microsoft Connect Test", "text/plain"),
    "/ncsi.txt": (200, "Microsoft NCSI", "text/plain"),
    "/success.txt": (200, "success\n", "text/plain"),
    "/canonical.html": (200, '<meta http-equiv="refresh" content="0;url=https://support.mozilla.org/kb/captive-portal"/>',
                        "text/html"),
    "/check_network_status.txt": (200, "NetworkManager is online\n", "text/plain"),
}

OPEN_POSTS = ("/api/stop", "/api/estop", "/api/pin", "/api/pin/forget", "/api/clock", "/api/detector/heartbeat",
              "/api/detector/trace")
OPEN_POSTS += ("/api/detector/frames",)     # the app's frog gone pictures (froggy_snaps.py): records data only
DETECTOR_TRACE_MAX_BYTES = 4_000_000


def make_server(ctl, host, port, dry_run, camera=None, label="", require_token=None, log=ui_log, show_camera=True,
                pin_gate=None, power=None):
    """require_token defaults to True for the live motor; the dry run (fake pigpio) accepts plain POSTs.
    pin_gate: PinGate (None = no PIN). power: callable(action) for "poweroff" / "hotspot-test" (None = log only)."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    ctl.camera = camera              # read by Controller.status() for the "camera" field
    if require_token is None:
        require_token = not dry_run
    gate = pin_gate or PinGate("")
    cfg = ctl.cfg
    vdir = os.path.join(ctl.trials.path, "video")
    shutdown_state = {"busy": False}
    mode = "DRY RUN" if dry_run else ("LIVE, LOCKED" if ctl.locked else "LIVE")
    page = UI_HTML.replace("__MODE__", mode).replace("__LABEL__", label) \
                  .replace("__DRY__", "true" if dry_run else "false") \
                  .replace("__CAM__", "true" if show_camera else "false")
    tokens = RampTokens()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"     # one request per connection: no keep-alive retries of a POST

        def log_message(self, *a):
            pass

        def _src(self):
            h = self.headers
            return "from %s ua=%r origin=%s referer=%s sec-fetch-site=%s sec-fetch-mode=%s" % (
                self.client_address[0], (h.get("User-Agent") or "-")[:80], h.get("Origin") or "-",
                h.get("Referer") or "-", h.get("Sec-Fetch-Site") or "-", h.get("Sec-Fetch-Mode") or "-")

        def _same_origin(self):
            """Reject anything a different site's page could send: cross-site fetch or form posts."""
            site = self.headers.get("Sec-Fetch-Site")
            if site and site not in ("same-origin", "none"):
                return False
            origin = self.headers.get("Origin")
            if origin and origin != "null":
                hostport = origin.split("://", 1)[-1]
                if hostport != self.headers.get("Host"):
                    return False
            return True

        def _json(self, obj, code=200, filename=None):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            if filename:
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _pin_ok(self):
            return gate.cookie_ok(self.headers.get("Cookie"))

        def _captive(self, path):
            """The operating systems' "is there internet" checks (their names point here on the froggy Wi-Fi, see
            pi/froggy-dnsmasq.conf). Answering "online" keeps phones and laptops on the machine's Wi-Fi instead of
            a sign-in sheet or mobile data. Plain GET, any Host, no same-origin check: nothing here reads or moves."""
            code, body, ctype = CAPTIVE_PROBES[path]
            self.send_response(code)
            if body is not None:
                b = body.encode()
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            else:
                self.send_header("Content-Length", "0")
                self.end_headers()

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in CAPTIVE_PROBES:
                return self._captive(path)
            if path not in ("/api/status", "/api/health", "/api/pin"):   # polled: not logged
                log("GET %s %s" % (path, self._src()))
            rel = "index.html" if path == "/" else path.lstrip("/")
            full = os.path.realpath(os.path.join(UI_DIR, rel))
            ctype = UI_TYPES.get(os.path.splitext(full)[1])
            if not path.startswith("/api/") and path != "/stream.mjpg" and ctype \
                    and full.startswith(os.path.realpath(UI_DIR) + os.sep) and os.path.isfile(full):
                with open(full, "rb") as f:
                    b = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif path == "/":                      # ui/ missing: fall back to the inline page
                b = page.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
            elif path == "/api/status":
                st = ctl.status()
                st["dry_run"] = dry_run
                st["pin_required"], st["pin_ok"] = gate.required, self._pin_ok()
                # the camera hub runs beside the motor program on the Pi; a Mac dry run has one only when asked
                # (camera = false only means the motor Pi has no camera of its own; the drum camera is separate)
                hub = cfg.get("drum_camera_hub") and cfg.get("drum_camera") and \
                    (not dry_run or os.environ.get("FROGGY_CAM_HUB") == "1")
                st["cam_port"] = int(cfg.get("cam_port", 7885)) if hub else None
                st["software"] = software_version()
                self._json(st)
            elif path == "/api/setup":
                # card setup progress for the laptop app: which Wi-Fi way works, whether video arrives, failed step
                self._json({"ok": True, "setup": setup_status()})
            elif path == "/api/pin":
                self._json({"required": gate.required, "ok": self._pin_ok(), "locked_s": round(gate.locked_s())})
            elif path == "/api/health":
                h = dict(system_health(cfg, dry_run))
                pin_ok = self._pin_ok()
                h.update(pin_required=gate.required, pin_ok=pin_ok, dry_run=dry_run,
                         shutting_down=shutdown_state["busy"], ports=sorted(set([port] + list(getattr(ctl, "ports", [])))))
                # secrets for the machine's label: only to a device that already holds the PIN (or when no PIN is set)
                trusted = pin_ok or not gate.required
                h["hotspot_password"] = hotspot_password() if trusted else None
                h["control_pin"] = gate.pin if (pin_ok and gate.required) else None
                self._json(h)
            elif path == "/api/trials.csv":
                if not self._same_origin():
                    return self._json({"error": "cross-origin request"}, 403)
                self._csv(rows_csv(all_trials_rows(ctl.trials, vdir), ALL_TRIALS_COLUMNS), all_trials_file_name())
            elif path == "/api/trials" or path.startswith("/api/trials/"):
                self._trials(path)
            elif path in ("/api/lab/trials", "/api/lab/trials.csv"):
                if not self._same_origin():
                    return self._json({"error": "cross-origin request"}, 403)
                rows_ = lab_rows(ctl.trials, vdir)
                if path.endswith(".json") or not path.endswith(".csv"):
                    return self._json(rows_)
                self._csv(lab_csv(rows_), lab_trials_file_name())
            elif path.startswith("/api/frames/"):
                self._frames(path)
            elif path == "/stream.mjpg":
                if camera is None:
                    return self._json({"error": "no camera on this controller (dry run, or camera = false)"}, 503)
                serve_mjpeg(self, camera)
            else:
                self._json({"error": "not found"}, 404)

        def _trials(self, path):
            """GET /api/trials, /api/trials/current, /api/trials/<id>.json, /api/trials/<id>.csv"""
            if not self._same_origin():
                return self._json({"error": "cross-origin request"}, 403)
            store = ctl.trials
            if path == "/api/trials":
                out = store.list()
                for e in out:
                    vi = video_info(vdir, e["id"])
                    e["video"] = vi is not None
                    if vi is not None:
                        e["video_bytes"] = vi.get("bytes")
                return self._json(out)
            name = path[len("/api/trials/"):]
            if name == "current":
                return self._json(ctl.current_trial())
            tid, ext = (name[:-5], "json") if name.endswith(".json") else \
                       (name[:-4], "csv") if name.endswith(".csv") else \
                       (name[:-4], "mp4") if name.endswith(".mp4") else (name, None)
            if ext is None or not valid_trial_id(tid):
                return self._json({"error": "bad trial id (expected like 20261109T171512.345Z-a3f9c2.json or .csv)"}, 400)
            try:
                rec = store.load(tid)
            except OSError:
                return self._json({"error": "no trial %s" % tid}, 404)
            stem = trial_file_name(rec["meta"])
            vi = video_info(vdir, tid)
            if ext == "json":
                if vi is not None:
                    rec["video"] = vi
                if isinstance(rec.get("meta"), dict) and "config" in rec["meta"]:
                    rec["meta"]["config"] = public_config(rec["meta"]["config"])     # trials saved before 2026-12-02
                return self._json(rec, filename=stem + ".json")
            if ext == "mp4":
                return self._video(tid, vi, stem)
            self._csv(trial_csv(rec, vi), stem + ".csv")

        def _video(self, tid, vi, stem):
            if vi is None:
                return self._json({"error": "no video for trial %s" % tid}, 404)
            fpath = video_paths(vdir, tid)["mp4"]
            try:
                f = open(fpath, "rb")
            except OSError:
                return self._json({"error": "no video for trial %s" % tid}, 404)
            with f:
                size = os.fstat(f.fileno()).st_size
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Disposition", 'attachment; filename="%s.mp4"' % stem)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                try:
                    while True:
                        b = f.read(262144)
                        if not b:
                            break
                        self.wfile.write(b)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _csv(self, text, filename):
            b = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            path = self.path.split("?")[0]
            if path != "/api/detector/heartbeat":        # once a second from the detector app: not logged
                log("POST %s %s body=%s" % (path, self._src(), raw[:200].decode("utf-8", "replace")))

            def refuse(code, why):
                log("  -> %d refused: %s" % (code, why))
                return self._json({"ok": False, "error": why}, code)

            if not self._same_origin():
                return refuse(403, "cross-origin request")
            if raw and "json" not in (self.headers.get("Content-Type") or ""):
                return refuse(415, "POST bodies must be application/json")
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return refuse(400, "bad json")
            # the control PIN: every POST that can start or change motion (or shut down, or change the network)
            # needs it; STOP, EMERGENCY STOP and driver-off never do
            open_ = path in OPEN_POSTS or (path == "/api/enable" and not body.get("on")) or \
                (path == "/api/lab/slip" and body.get("source") == "auto")
            if gate.required and not open_ and not self._pin_ok():
                log("  -> 401 refused: control PIN not entered in this browser")
                return self._json({"ok": False, "pin_required": True,
                                   "error": "Enter the control PIN first (STOP and EMERGENCY STOP never need it)."}, 401)
            if path == "/api/pin":
                ok, err = gate.check(body.get("pin"))
                log("  -> PIN %s" % ("accepted" if ok else "refused: " + err))
                b = json.dumps({"ok": ok, "error": err, "locked_s": round(gate.locked_s())}).encode()
                self.send_response(200 if ok else 403)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                if ok:
                    self.send_header("Set-Cookie", gate.set_cookie())
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if path == "/api/pin/forget":
                b = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Set-Cookie", gate.clear_cookie())
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if path == "/api/clock":
                return self._clock(body)
            if path == "/api/detector/heartbeat":
                try:
                    req = ctl.detector.beat(body, self.client_address[0])
                except ValueError as e:
                    return refuse(400, str(e))
                return self._json({"ok": True, "trial_id": None if ctl.trial is None else ctl.trial.id,
                                   "phase": ctl.phase, "request": req})
            if path == "/api/detector/mode":           # the page's Off / Auto / Manual and Demo: never moves the motor
                try:
                    req = ctl.detector.request(body.get("mode"), body.get("kind"), body.get("lock") is True,
                                               body.get("demo") is True)
                except ValueError as e:
                    return refuse(400, str(e))
                except RuntimeError as e:
                    return refuse(409, str(e))
                log("  -> detector mode %s requested (waits for the app's heartbeat)" % req["mode"])
                return self._json({"ok": True, "request": req})
            if path == "/api/detector/trace":
                return self._detector_trace(body, len(raw), refuse)
            if path == "/api/detector/frames":
                return self._detector_frames(body, len(raw), refuse)
            if path == "/api/shutdown":
                return self._shutdown(refuse)
            if path == "/api/hotspot/test":
                if dry_run or power is None:
                    log("  -> hotspot test (dry run: nothing switched)")
                    return self._json({"ok": True, "dry_run": True,
                                       "message": "Dry run: on the machine this turns on the froggy hotspot for 5 minutes."})
                ok, msg = power("hotspot-test")
                log("  -> hotspot test: %s" % msg)
                return self._json({"ok": ok, "message": msg}, 200 if ok else 500)
            res = {}
            ev = threading.Event()

            def done(err):
                res["err"] = err
                ev.set()

            if path == "/api/arm":
                if ctl.locked:
                    return refuse(409, "server is --locked: ramps are refused")
                tok = tokens.issue()
                log("  -> 200 one-time ramp token issued (valid %.0f s)" % tokens.TTL_S)
                return self._json({"ok": True, "token": tok, "ttl_s": tokens.TTL_S})
            if path in ("/api/ramp", "/api/speed", "/api/cltest"):
                if require_token and not tokens.spend(body.get("token")):
                    return refuse(403, "motor command needs a one-time token from the start controls (POST /api/arm)")
                try:
                    kw = dict(rpm=float(body.get("rpm", 0)),
                              accel_s=float(body.get("accel_s", 3)),
                              hold_s=float(body.get("hold_s", 5)),
                              decel_s=float(body.get("decel_s", 3)),
                              direction=str(body.get("dir", "cw")))
                except (TypeError, ValueError):
                    return self._json({"ok": False, "error": "bad numbers"}, 400)
                if kw["direction"] not in ("cw", "ccw"):
                    return self._json({"ok": False, "error": "dir must be cw or ccw"}, 400)
                det = ctl.detector.snapshot()
                demo_on = bool(det.get("connected")) and det.get("demo") is True
                if demo_on or body.get("demo") is True:
                    # Demo is on (the detector app watches the top face): every start, from the Lab or the Motor
                    # view, needs the object locked on and live video, so the drum never spins unwatched in Demo
                    why = demo_not_ready(det)
                    if why:
                        return refuse(409, why)
                if body.get("lab") is not None:
                    try:
                        lab = lab_fields(body["lab"])
                    except ValueError as e:
                        return refuse(400, str(e))
                    miss = lab_missing(lab, body)
                    if miss:
                        return refuse(400, "Missing required lab fields: " + ", ".join(miss))
                    pend = ctl.lab_pending()
                    if pend is not None:
                        return refuse(409, "Save the outcome of %s first" % (pend.get("name") or pend["id"]))
                    if ctl.trial is not None:
                        return refuse(409, "a run is already in progress: stop it first")
                    if body.get("demo") is True or demo_on:
                        lab["demo"] = True         # a Presence demo run (an object, not a frog): never frog data
                    lab["trial_number"] = lab_trial_number(ctl.trials, lab["frog_id"])
                    kw["lab"] = lab
                if path == "/api/speed":
                    kw.pop("hold_s")
                    kw.pop("decel_s")
                kind = {"/api/speed": "speed", "/api/ramp": "ramp", "/api/cltest": "cltest"}[path]
                ctl.request(kind, done=done, **kw)
            elif path == "/api/lab/slip" and body.get("source") == "auto":
                try:
                    info = auto_slip_fields(body)
                except ValueError as e:
                    return refuse(400, str(e))
                ctl.request("autoslip", info=info, out=res, done=done)
            elif path == "/api/lab/slip":
                ctl.request("slip", out=res, done=done)
            elif path == "/api/lab/current":
                try:
                    fields = lab_fields(body, partial=True)
                except ValueError as e:
                    return refuse(400, str(e))
                fields.pop("outcome", None)
                num = None
                cur = ctl._trial_lab()
                if "frog_id" in fields and (cur is None or cur.get("frog_id") != fields["frog_id"]):
                    num = lab_trial_number(ctl.trials, fields["frog_id"])
                ctl.request("lab", fields=fields, trial_number=num, out=res, done=done)
            elif path == "/api/lab/trial":
                return self._lab_trial(body, refuse)
            elif path == "/api/stop":
                ctl.request("stop", done=done)
            elif path == "/api/estop":
                ctl.request("estop", done=done)
            elif path == "/api/enable":
                ctl.request("enable", on=bool(body.get("on")), done=done)
            else:
                return self._json({"error": "not found"}, 404)
            ev.wait(2.0)        # the control thread picks requests up within one tick
            err = res.get("err")
            if path in ("/api/ramp", "/api/speed", "/api/cltest"):
                log("  -> %s %s: %s" % ({"/api/speed": "SPEED", "/api/ramp": "RAMP", "/api/cltest": "CL-TEST"}[path],
                    "STARTED" if err is None and ev.is_set() else "REFUSED", err or body))
            else:
                log("  -> %s" % ("ok" if err is None and ev.is_set() else "error: %s" % err))
            reply = {"ok": err is None and ev.is_set(), "error": err, "status": ctl.status()}
            if path == "/api/lab/slip" and "slip_rpm" in res:
                reply["slip"] = {k: res[k] for k in ("slip_rpm", "slip_t_s", "slip_g", "slip_source", "trial_id")}
                reply["slip"]["after_auto"] = bool(res.get("after_auto"))
            if path == "/api/lab/slip" and "auto_slip" in res:
                reply["auto_slip"] = res["auto_slip"]
            if path == "/api/lab/current" and "lab" in res:
                reply["lab"] = res["lab"]
            self._json(reply, 200 if err is None else 409)

        def _detector_frames(self, body, nbytes, refuse):
            """POST /api/detector/frames {trial_id, frames: {present, gone}}: the app's frog gone pictures."""
            try:
                import froggy_snaps
            except ImportError:
                return refuse(404, "froggy_snaps.py is not installed next to froggy_motor.py")
            if nbytes > froggy_snaps.MAX_BODY_BYTES:
                return refuse(413, "frog pictures too large")
            try:
                m = froggy_snaps.store(ctl.trials.path, body, ctl.trial.id if ctl.trial is not None else None)
            except ValueError as e:
                return refuse(400, str(e))
            except LookupError as e:
                return refuse(404, str(e))
            except OSError as e:
                return refuse(500, "frog pictures not saved: %s" % e)
            log("  -> frog pictures stored for %s (%s)" % (m["trial_id"], ", ".join(w for w in froggy_snaps.WHICH if w in m)))
            return self._json({"ok": True, "trial_id": m["trial_id"]})

        def _frames(self, path):
            """GET /api/frames/<id>.json and /api/frames/<id>.<present|gone>.jpg: the frog gone pictures, read only."""
            if not self._same_origin():
                return self._json({"error": "cross-origin request"}, 403)
            try:
                import froggy_snaps
            except ImportError:
                return self._json({"error": "no frog pictures on this machine"}, 404)
            r = froggy_snaps.route(path)
            if r is None:
                return self._json({"error": "not found"}, 404)
            if r[1] is None:
                m = froggy_snaps.info(ctl.trials.path, r[0])
                return self._json(m) if m else self._json({"error": "no frog pictures for trial %s" % r[0]}, 404)
            b = froggy_snaps.image(ctl.trials.path, r[0], r[1])
            if b is None:
                return self._json({"error": "no picture"}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _detector_trace(self, body, nbytes, refuse):
            """POST /api/detector/trace {trial_id, detector}: the app's record of a finished trial."""
            if nbytes > DETECTOR_TRACE_MAX_BYTES:
                return refuse(413, "detector trace too large")
            tid, det = body.get("trial_id"), body.get("detector")
            if not valid_trial_id(tid) or not isinstance(det, dict):
                return refuse(400, "send trial_id and a detector object")
            if ctl.trial is not None and ctl.trial.id == tid:
                return refuse(409, "trial still running: send the trace after it is saved")
            try:
                ctl.trials.put_detector_trace(tid, det)
            except OSError:
                return refuse(404, "no trial %s" % tid)
            log("  -> detector trace stored for %s (%d bytes)" % (tid, nbytes))
            return self._json({"ok": True, "trial_id": tid})

        def _clock(self, body):
            """Set the Pi clocks from the browser, only while the motor Pi has no network time (no clock battery)."""
            try:
                epoch = float(body.get("epoch_ms")) / 1000.0
            except (TypeError, ValueError):
                return self._json({"ok": False, "error": "epoch_ms must be a number"}, 400)
            if not (1.7e9 < epoch < 4.1e9):
                return self._json({"ok": False, "error": "that time is not plausible"}, 400)
            h = system_health(cfg, dry_run)
            delta = epoch - time.time()
            if dry_run or not h.get("pi"):
                return self._json({"ok": True, "set": False, "reason": "dry run", "delta_s": round(delta, 1)})
            if h.get("clock_synced"):
                return self._json({"ok": True, "set": False, "reason": "clock already set from the network"})
            if abs(delta) < 30:
                return self._json({"ok": True, "set": False, "reason": "clock already within 30 s"})
            ok = subprocess.run(["sudo", "-n", "date", "-s", "@%d" % int(epoch)], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=5).returncode == 0
            log("  -> clock set from the browser (%+.0f s): %s" % (delta, "ok" if ok else "failed"))
            _health_cache["v"] = None
            threading.Thread(target=zero_command, args=(cfg, "settime %d" % int(time.time())), daemon=True).start()
            return self._json({"ok": ok, "set": ok, "delta_s": round(delta, 1)})

        def _shutdown(self, refuse):
            """Power off the camera Pi, then this Pi, ONLY while the motor is idle (at rest, no trial running): a
            Shut down never stops a spinning drum by itself; the person presses STOP and waits for rest first.
            Replies before this Pi goes down."""
            if shutdown_state["busy"]:
                return self._json({"ok": True, "message": "already shutting down"})
            if ctl.rpm_cmd > 0.01 or ctl.trial is not None:
                return refuse(409, "The drum is still running. Press STOP, wait until the drum is at rest, then Shut down.")
            shutdown_state["busy"] = True
            steps = ["motor was at rest"]
            ctl.request("enable", on=False)
            if dry_run:
                cam = (True, "", "dry run")
            else:
                cam = zero_command(cfg, "poweroff", timeout=10)
            steps.append("camera Pi: %s" % ("powering off" if cam[0] else "not reached (%s)" % cam[2]))
            log("  -> SHUT DOWN: %s" % "; ".join(steps))
            reply = {"ok": True, "camera_off": cam[0], "camera_detail": cam[2] if not cam[0] else "",
                     "steps": steps, "dry_run": dry_run}
            self._json(reply)
            if dry_run or power is None:
                log("  -> dry run: the motor Pi would power off now")
                shutdown_state["busy"] = False
                return

            def later():
                time.sleep(3.0)
                power("poweroff")
            threading.Thread(target=later, daemon=True).start()

        def _lab_trial(self, body, refuse):
            """POST /api/lab/trial {id, outcome?, notes?, save?}: SAVE TRIAL for the trial waiting for its outcome
            (save: true, outcome required), or a correction of an older lab trial while nothing is running or waiting."""
            tid = body.get("id")
            if not valid_trial_id(tid):
                return refuse(400, "bad trial id")
            if ctl.trial is not None:
                return refuse(409, "a trial is running: outcomes are saved after the motor is at rest")
            pend = ctl.lab_pending()
            if pend is not None and pend["id"] != tid:
                return refuse(409, "Save the outcome of %s first" % (pend.get("name") or pend["id"]))
            changes = {k: body[k] for k in ("outcome", "notes") if k in body}
            save = bool(body.get("save"))
            if not changes and not save:
                return refuse(400, "nothing to change: send outcome and/or notes")
            try:
                changes = lab_fields(changes, partial=True)
                if save or (pend is not None and pend["id"] == tid):
                    outcome = changes.get("outcome", pend.get("outcome") if pend else None)
                    if outcome is None:
                        return refuse(400, "choose an outcome before SAVE TRIAL")
                    if save:
                        changes["saved"] = True
                lab = ctl.trials.update_lab(tid, changes)
                ctl.lab_saved(tid, lab)
            except ValueError as e:
                return refuse(400, str(e))
            except KeyError as e:
                return refuse(400, e.args[0])
            except OSError:
                return refuse(404, "no trial %s" % tid)
            log("  -> lab trial %s updated: %s" % (tid, changes))
            return self._json({"ok": True, "id": tid, "lab": lab, "status": ctl.status()})

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    return srv


def serve_mjpeg(h, camera):
    """multipart/x-mixed-replace stream; 503 (so the page shows 'camera offline') if no frame comes."""
    gen = camera.frames()
    first = next(gen, None)
    if first is None:
        b = json.dumps({"error": "camera offline: %s" % (camera.error or "no frames (camera busy? froggy-cam-live --stop)")}).encode()
        h.send_response(503)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(b)))
        h.end_headers()
        h.wfile.write(b)
        return
    try:
        import socket
        h.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # each frame goes out at once
    except (OSError, AttributeError):
        pass
    h.send_response(200)
    h.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    try:
        fr = first
        while fr is not None:
            h.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(fr))
            h.wfile.write(fr + b"\r\n")
            fr = next(gen, None)
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        gen.close()


def make_camera_server(camera, port, host="127.0.0.1"):
    """Plain MJPEG at http://<pi>:8889/stream.mjpg for viewers other than the UI page."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class C(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/info", "/stats"):
                # read by the motor page (another origin) every 1 s: a changed boot means the relay restarted, so
                # the page reopens its MJPEG img (a multipart img that ends just freezes on its last frame);
                # fps is frames this relay actually wrote out per second, shown in the camera picture's corner
                b = json.dumps(dict({"boot": getattr(camera, "boot", ""), "seq": camera.seq},
                                    **camera.stats())).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if path == "/stream.h264" and hasattr(camera, "h264_subscribe"):
                return serve_h264(self, camera)
            if path != "/stream.mjpg":
                self.send_error(404)
                return
            serve_mjpeg(self, camera)

    srv = ThreadingHTTPServer((host, port), C)
    srv.daemon_threads = True
    return srv


UI_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Froggy · Motor control</title>
<style>
:root{color-scheme:dark;--bg:#0b1017;--panel:#131b26;--line:#2c3848;--fg:#e7edf6;--mut:#a1adbe;--acc:#79a7ff;--meas:#edb365;--ok:#66d6a1;--bad:#f17682}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}button,input,select{font:inherit}button,input,select,summary{-webkit-tap-highlight-color:transparent}button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #91b6ff;outline-offset:3px}button{cursor:pointer;transition:background .12s,border-color .12s}button:disabled{cursor:default;opacity:.6}
.topbar{border-bottom:1px solid var(--line);background:var(--panel)}.topbar-inner{max-width:1240px;margin:auto;padding:22px 32px;display:flex;align-items:center;justify-content:space-between;gap:20px}.brand{display:flex;align-items:center;gap:12px}.mark{display:grid;place-items:center;width:38px;height:38px;border-radius:10px;background:#19332a;color:var(--ok);font-size:24px;font-weight:750}.brand strong{font-size:21px;letter-spacing:-.6px}.brand span{display:block;font-size:12px;color:var(--mut)}.connection{display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600}.dot{height:8px;width:8px;border-radius:50%;background:var(--ok)}.connection.offline .dot{background:var(--bad)}#mode{font-size:11px;letter-spacing:.08em;color:var(--mut);border-left:1px solid var(--line);padding-left:14px;margin-left:7px}
main{max-width:1240px;padding:32px;margin:auto}.intro{margin:0 0 24px}.intro h1{font-size:28px;letter-spacing:-.8px;line-height:1.2;margin:0 0 7px;font-weight:650}.intro p{margin:0;color:var(--mut)}.workspace{display:grid;grid-template-columns:370px minmax(0,1fr);gap:24px;align-items:start}.panel{background:var(--panel);border:1px solid var(--line);border-radius:14px;overflow:hidden}.controls{padding:26px}.eyebrow{display:block;font-size:11px;letter-spacing:.1em;font-weight:700;color:var(--mut);text-transform:uppercase}.control-heading{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:20px}.control-heading select{border:0;background:#1b2635;font-size:12px;font-weight:600;padding:7px 25px 7px 9px;width:auto;max-width:170px}
.target{display:flex;align-items:baseline;gap:10px;margin-top:3px}.target input{appearance:textfield;-moz-appearance:textfield;font-size:76px;line-height:1.12;font-weight:600;letter-spacing:-4px;border:0;border-radius:6px;padding:0;width:100%;min-width:0;color:var(--fg);background:transparent;font-variant-numeric:tabular-nums}.target input::-webkit-inner-spin-button,.target input::-webkit-outer-spin-button{-webkit-appearance:none;margin:0}.target span{font-size:14px;font-weight:600;color:var(--mut);letter-spacing:.03em;padding-right:4px}input[type=range]{width:100%;margin:18px 0 2px;accent-color:var(--acc);height:20px;cursor:pointer}.range-labels{display:flex;justify-content:space-between;color:var(--mut);font-size:11px}.settings{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:26px 0 22px}.field label{display:block;color:var(--mut);font-size:12px;font-weight:600;margin-bottom:6px}.field{min-width:0}.field input,.field select{width:100%;min-width:0}select,input[type=number]:not(#rpm){border:1px solid #3b485b;border-radius:7px;background:var(--panel);color:var(--fg);padding:9px 10px;font-size:14px;height:42px}.timed{gap:14px;margin:-8px 0 22px}.timed .field{flex:1}button{border:1px solid #3b485b;border-radius:8px;background:var(--panel);color:var(--fg);padding:11px 16px;font-weight:600;font-size:14px;min-height:44px}button:hover{background:#202d3e;border-color:#687c97}.go{background:#285fd8;border-color:#285fd8;color:#fff}.go:hover{background:#3470ec;border-color:#3470ec}.actions{display:grid;grid-template-columns:minmax(0,1fr) 90px;gap:10px}.actions button{height:48px;font-size:15px}#startmsg{font-size:12px;line-height:1.6;color:var(--mut);margin:13px 0 0;min-height:39px}#enablecontrols{margin-top:12px}#enablecontrols button{font-size:12px;padding:7px 10px;min-height:34px}.emergency{margin-top:23px;padding-top:22px;border-top:1px solid var(--line)}.emergency button{width:100%;border-color:#773c4a;color:#ffabb2;background:#301b24;font-size:14px;letter-spacing:.01em}.emergency button:hover{background:#44212b;border-color:#f17682}.emergency p{margin:7px 0 0;color:var(--mut);font-size:11px;text-align:center}.confirm{margin-top:15px;padding:15px;border-radius:9px;background:#17283f;border:1px solid #345781;font-size:13px}.confirm .row{display:flex;gap:8px;margin-top:13px;flex-wrap:wrap}.confirm button{font-size:12px;padding:9px 11px;min-height:38px}
.telemetry{min-width:0}.telemetry-heading{padding:23px 24px 0;display:flex;justify-content:space-between;align-items:center;gap:12px}.telemetry-heading h2{font-size:16px;letter-spacing:-.2px;font-weight:650;margin:0}.telemetry-heading span{font-size:11px;color:var(--mut)}.metrics{display:grid;grid-template-columns:1fr 1fr 1fr;padding:25px 24px 22px;gap:16px}.stat .k{font-size:11px;color:var(--mut);margin-bottom:5px}.stat .v{font-size:30px;line-height:1.25;letter-spacing:-1px;font-weight:600;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}.stat small{font-size:11px;color:var(--mut)}#s_phase{font-size:24px;text-transform:capitalize;padding-top:4px;letter-spacing:-.6px}.chartwrap{padding:0 20px}.legend{display:flex;align-items:center;gap:18px;padding:0 4px 16px;color:var(--mut);font-size:11px}.sw{display:inline-block;height:3px;width:17px;vertical-align:middle;margin-right:7px;border-radius:3px}canvas{width:100%;height:245px;display:block}.measurement{padding:16px 24px 20px;font-size:12px;color:var(--mut)}.telemetry-footer{border-top:1px solid var(--line);display:grid;grid-template-columns:1fr 1fr;padding:16px 24px;gap:16px;background:#101822}.compact{display:flex;justify-content:space-between;align-items:center;gap:10px;font-size:12px;color:var(--mut)}.compact strong{font-size:12px;font-weight:600;color:var(--fg);font-variant-numeric:tabular-nums}.drv{border-top:1px solid var(--line);padding:16px 24px 18px}.drv h3{margin:0 0 12px;font-size:13px;font-weight:650;display:flex;justify-content:space-between;gap:10px}.drv h3 span{font-size:11px;color:var(--mut);font-weight:500}.drvgrid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.drvgrid .k{font-size:11px;color:var(--mut)}.drvgrid .v{font-size:18px;font-weight:600;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}#clverdict{margin:12px 0 0;font-size:12px;color:var(--mut);overflow-wrap:anywhere}@media(max-width:760px){.drvgrid{grid-template-columns:1fr 1fr}}.extras.nocam{grid-template-columns:1fr}.ok{color:var(--ok)!important}.bad{color:var(--bad)!important}.extras{display:grid;grid-template-columns:1fr 1fr;gap:24px;margin-top:24px}details{background:var(--panel);border:1px solid var(--line);border-radius:10px;min-width:0;align-self:start}summary{cursor:pointer;padding:16px 20px;font-size:13px;font-weight:600}summary::marker{color:#a1adbe}.detail-body{border-top:1px solid var(--line);padding:18px 20px;font-size:12px;color:var(--mut)}.detail-body p{margin:0 0 14px;overflow-wrap:anywhere}.detail-body p:last-child{margin:0}.detail-body b{display:block;font-weight:600;color:var(--fg);margin-bottom:4px}.cam{position:relative;aspect-ratio:16/9;background:#0c131d;overflow:hidden;display:flex;align-items:center;justify-content:center;border-radius:6px}.cam img{width:100%;height:100%;object-fit:contain}.tile{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;padding:20px;color:var(--mut);font-size:13px}.footer{font-size:11px;color:var(--mut);margin:20px 0 0}#stopreason:empty{display:none}
@media(max-width:1000px){.workspace{grid-template-columns:330px minmax(0,1fr);gap:18px}.controls{padding:22px}.metrics{gap:10px;padding:24px 18px}.stat .v{font-size:26px}#s_phase{font-size:21px}.target input{font-size:68px}}
@media(max-width:760px){main{padding:24px 18px}.topbar-inner{padding:16px 18px}.workspace{grid-template-columns:1fr}.controls{padding:24px}.target input{font-size:76px}.extras{grid-template-columns:1fr;gap:14px}.intro h1{font-size:25px}.metrics{padding:24px;gap:12px}.stat .v{font-size:30px}#s_phase{font-size:24px}.connection{font-size:12px}#mode{display:none}.chartwrap{padding:0 14px}.telemetry-heading{padding:22px 24px 0}}
.simple{padding:26px;margin-bottom:28px;font-size:22px;color:var(--fg)}.simple label{display:block;font-size:20px;font-weight:700;margin-bottom:6px;color:var(--fg)}.simple input{font-size:44px;width:190px;padding:6px 12px;background:#1b2635;color:var(--fg);border:2px solid var(--line);border-radius:10px}.srow{display:flex;gap:20px;flex-wrap:wrap;align-items:flex-end;margin-bottom:20px}.simple #sdir{font-size:26px;font-weight:700;padding:16px 26px;background:#1b2635;color:var(--fg);border:2px solid var(--line);border-radius:10px}#son,#soff{flex:1;min-width:220px;font-size:56px;font-weight:800;padding:34px 20px;border-radius:16px;border:0;color:#04140c}#son{background:#3fd08a}#soff{background:#ff5a67;color:#2a0206}#sline1{font-size:34px;font-weight:750;margin-top:8px}#sline2{font-size:24px;margin-top:6px}#sline3{font-size:34px;font-weight:750;margin-top:8px;color:var(--fg)}#smsg{font-size:20px;margin-top:8px;min-height:1.4em}.detailsh{font-size:30px;margin:0 0 18px;font-weight:700}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
</style></head><body>
<header class="topbar"><div class="topbar-inner"><div class="brand"><div class="mark" aria-hidden="true">f</div><div><strong>Froggy</strong><span>Motor control</span></div></div><div class="connection" id="connectionwrap"><i class="dot" aria-hidden="true"></i><span id="connection" role="status">Connecting</span><span id="mode">__MODE__</span></div></div></header>
<main>
 <section class="panel simple" id="simple" aria-label="Simple on and off">
  <div class="srow"><div class="sfield"><label for="srpm">Speed (RPM)</label><input type="number" id="srpm" min="0" max="600" value="60"></div>
  <div class="sfield"><label for="sdir">Direction</label><button type="button" id="sdir" data-dir="cw" aria-live="polite">Clockwise</button></div></div>
  <div class="srow"><button type="button" id="son">ON</button><button type="button" id="soff">OFF</button></div>
  <div class="confirm" id="sconfirm" style="display:none"><div id="sconfirmtxt"></div><div class="row"><button class="go" id="sconfirmyes">Yes, spin the motor</button><button id="sconfirmno">Cancel</button></div></div>
  <div id="sline1" role="status" aria-live="polite">Motor: off</div>
  <div id="sline2">Driver: - &nbsp;&nbsp; ALM: -</div>
  <div id="sline3" role="status" aria-live="polite">Encoder: 0 rpm</div>
  <div id="smsg" role="status"></div>
 </section>
 <h2 class="detailsh">Details</h2>
 <div class="intro"><h1>Speed control</h1><p>Set a speed. Adjust it as you go.</p></div><span id="msg" hidden></span>
 <div class="workspace">
  <section class="panel controls" aria-label="Motor controls">
   <div class="control-heading"><label class="eyebrow" for="rpm">Target speed</label><select id="runmode" aria-label="Run mode"><option value="speed">Continuous speed</option><option value="ramp">Timed test</option><option value="cltest">Closed-loop test</option></select></div>
   <div class="target"><input type="number" id="rpm" min="0" max="600" value="60" aria-label="Target RPM"><span>RPM</span></div>
   <input type="range" id="rpmr" min="0" max="600" step="10" value="60" aria-label="Target RPM slider"><div class="range-labels"><span>0</span><span id="maxlabel">600 RPM</span></div>
   <div class="settings"><div class="field"><label for="dir">Direction</label><select id="dir"><option value="cw">Clockwise</option><option value="ccw">Counterclockwise</option></select></div><div class="field"><label for="acc">Change time · seconds</label><input type="number" id="acc" value="3" step="0.5" min="0"></div></div>
   <div class="timed" id="timedfields" style="display:none"><div class="field"><label for="hold">Hold · seconds</label><input type="number" id="hold" value="5" step="1" min="0"></div><div class="field"><label for="dec">Deceleration · seconds</label><input type="number" id="dec" value="3" step="0.5" min="0"></div></div>
   <div class="actions"><button type="button" class="go" id="startmotor">Set speed</button><button type="button" onclick="post('/api/stop')">Stop</button></div>
   <div id="startmsg" role="status" aria-live="polite">Runs until you press Stop. Apply a new speed anytime.</div>
   <div class="confirm" id="confirm" style="display:none"><div id="confirmtxt"></div><div class="row"><button class="go" id="confirmyes">Yes, spin the motor</button><button id="confirmno">Cancel</button></div></div>
   <div id="enablecontrols" hidden><button onclick="post('/api/enable',{on:true})">Enable driver</button> <button onclick="post('/api/enable',{on:false})">Disable driver</button></div>
   <div class="emergency"><button type="button" onclick="post('/api/estop')">Emergency STOP</button><p>Use Stop above for a controlled deceleration.</p></div>
  </section>
  <section class="panel telemetry" aria-label="Motor telemetry">
   <div class="telemetry-heading"><h2>Speed overview</h2><span>LAST 60 SECONDS</span></div>
   <div class="metrics"><div class="stat"><div class="k">Commanded</div><div class="v" id="s_cmd">-</div><small>RPM</small></div><div class="stat"><div class="k">Encoder RPM</div><div class="v" id="s_meas">-</div><small id="s_meassrc">RPM · encoder tap</small></div><div class="stat"><div class="k">Motor state</div><div class="v" id="s_phase">-</div></div></div>
   <div class="chartwrap"><div class="legend"><span><i class="sw" style="background:var(--acc)"></i>Commanded</span><span><i class="sw" style="background:var(--meas)"></i>Measured</span></div><canvas id="chart" role="img" aria-label="Commanded and measured speed over the last 60 seconds"></canvas></div>
   <div class="measurement" id="measurementnote">Waiting for motor status.</div>
   <div class="telemetry-footer"><div class="compact"><span>E-stop input</span><strong id="s_es">-</strong></div><div class="compact"><span>Elapsed</span><strong id="s_t">-</strong></div></div>
   <div class="drv" id="drivertile"><h3>Closed loop driver<span id="d_model">-</span></h3>
    <div class="drvgrid"><div><div class="k">ALM (fault)</div><div class="v" id="d_alm">-</div></div><div><div class="k">PEND (in position)</div><div class="v" id="d_pend">-</div></div><div><div class="k">Encoder RPM</div><div class="v" id="d_enc">-</div></div><div><div class="k">Following error</div><div class="v" id="d_fe">-</div></div></div>
    <p id="clverdict">No closed-loop test yet. Pick "Closed-loop test" above to run one.</p></div>
  </section>
 </div>
 <div class="extras" id="extras"><details id="diagnostics"><summary>Run details &amp; diagnostics</summary><div class="detail-body"><p><b>Last stop</b><span id="stopreason">No stop recorded.</span></p><p><b>Last run</b><span id="summary">No run yet.</span></p><p><b>Step frequency</b><span id="s_hz">0</span> Hz</p><p><b>Limits</b><span id="limits">-</span></p><p><b>Controller</b>__LABEL__</p></div></details>
 <details id="camera-panel"><summary>Camera preview</summary><div class="detail-body"><div class="cam" id="cam"><img id="camimg" alt="Camera stream" style="display:none"><div class="tile" id="camtile"><span id="camtxt">Open the preview to connect.</span></div></div></div></details></div>
 <p class="footer">Change time controls speed increases and decreases. Click Set speed to apply. Stop before reversing.</p>
</main>
<script>
const DRY=__DRY__,CAM=__CAM__;const $=id=>document.getElementById(id);
if(!CAM){$('camera-panel').hidden=true;$('extras').classList.add('nocam');}
const hist=[];let runStart=null,runElapsed=0,lastRpm=0,cameraRetry=null;
$('rpmr').oninput=e=>$('rpm').value=e.target.value;$('rpm').oninput=e=>$('rpmr').value=e.target.value;
function camInit(){const img=$('camimg');
 if(DRY){$('camtxt').innerHTML='dry run on the Mac<br>no Pi camera; the live view streams from the Pi 3 B+';return;}
 img.onload=()=>{img.style.display='block';$('camtile').style.display='none'};
 img.onerror=()=>{img.style.display='none';$('camtile').style.display='flex';$('camtxt').textContent='Camera unavailable. Check the camera connection.';if($('camera-panel').open)cameraRetry=setTimeout(()=>{if($('camera-panel').open)img.src='/stream.mjpg?'+Date.now()},4000)};
 img.src='/stream.mjpg?'+Date.now();}
$('camera-panel').addEventListener('toggle',()=>{if($('camera-panel').open)camInit();else{clearTimeout(cameraRetry);$('camimg').removeAttribute('src');}});
function feedback(text){$('msg').textContent=text;$('startmsg').textContent=text;}
window.addEventListener('error',e=>feedback('Page error: '+e.message+'. Reload the page and try again.'));
async function post(u,b){try{const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});const j=await r.json();feedback(j.ok?(u==='/api/speed'?(b.rpm===0?'Target set to zero. Stopping motor.':'Target set to '+b.rpm+' RPM. Running until stopped.'):u==='/api/ramp'?'Timed run started.':u==='/api/cltest'?'Closed-loop test started.':u==='/api/stop'||u==='/api/estop'?'Stop requested.':'Driver setting updated.'):(j.error||'request failed'));}catch(e){feedback('Server not reachable. Keep froggy-motor ui running.');}}
// Ramps only ever start from a click on Start motor. Nothing on load or on a timer posts /api/ramp.
// The first ramp after each page load needs a second click on the confirm panel, and every ramp first
// asks the server for a one-time token (POST /api/arm), which the server requires on the live motor.
let confirmedThisLoad=false;
function rampParams(){return {mode:$('runmode').value,rpm:+$('rpm').value,accel_s:+$('acc').value,hold_s:+$('hold').value,decel_s:+$('dec').value,dir:$('dir').value};}
$('runmode').onchange=()=>{const m=$('runmode').value,timed=m!=='speed';$('timedfields').style.display=timed?'flex':'none';$('startmotor').textContent=m==='cltest'?'Start closed-loop test':timed?'Start timed run':'Set speed';feedback(m==='cltest'?'Ramps, holds, stops, and logs ALM, PEND and measured speed every 100 ms, then gives a verdict.':timed?'Accelerates, holds, then stops automatically.':'Runs until you press Stop. Change RPM and click Set speed to adjust while running.');$('confirm').style.display='none';};
function trustedStart(ev){if(ev&&ev.isTrusted)return true;feedback('Start click was not accepted by the browser. Click the blue button directly in the browser.');return false;}
function handleMotorStart(ev){if(!trustedStart(ev))return;const p=rampParams();
 if(!confirmedThisLoad&&p.rpm>0){$('confirmtxt').textContent=(DRY?'Dry run: ':'This spins the REAL motor: ')+p.rpm+' rpm '+p.dir.toUpperCase()+(p.mode==='speed'?', run until stopped.':(p.mode==='cltest'?' closed-loop test':'')+', accelerate '+p.accel_s+' s, hold '+p.hold_s+' s, decelerate '+p.decel_s+' s.')+' Area clear?';
  feedback('Confirm below to start the motor.');$('confirm').style.display='block';$('confirmyes').focus();
  $('confirmyes').onclick=e=>{if(!trustedStart(e))return;confirmedThisLoad=true;$('confirm').style.display='none';armAndRamp(p)};
  $('confirmno').onclick=()=>{$('confirm').style.display='none';feedback('Start cancelled. Motor was not started.');$('startmotor').focus()};return;}
 armAndRamp(p);}
$('startmotor').addEventListener('click',handleMotorStart);
async function armAndRamp(p){try{const r=await fetch('/api/arm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({intent:p.mode})});const a=await r.json();
 if(!a.token){feedback(a.error||'no ramp token');return;}p.token=a.token;post(p.mode==='speed'?'/api/speed':p.mode==='cltest'?'/api/cltest':'/api/ramp',p);}catch(e){feedback('Server not reachable. Keep froggy-motor ui running.');}}

// Simple ON/OFF panel: same one-time token and first-click confirmation as the detailed controls.
function smsg(t){$('smsg').textContent=t;}
$('sdir').onclick=()=>{const b=$('sdir');const d=b.dataset.dir==='cw'?'ccw':'cw';b.dataset.dir=d;b.textContent=d==='cw'?'Clockwise':'Counterclockwise';};
async function simpleStart(p){try{const r=await fetch('/api/arm',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({intent:'speed'})});const a=await r.json();
 if(!a.token){smsg(a.error||'no ramp token');return;}p.token=a.token;
 const q=await fetch('/api/speed',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});const j=await q.json();smsg(j.ok?'Starting.':(j.error||'request failed'));}catch(e){smsg('Server not reachable. Keep froggy-motor ui running.');}}
$('son').addEventListener('click',ev=>{if(!ev.isTrusted){smsg('Click was not accepted by the browser. Click the button directly.');return;}
 const p={rpm:+$('srpm').value,accel_s:+$('acc').value||3,dir:$('sdir').dataset.dir};
 if(!(p.rpm>0)){smsg('Enter a speed above 0 RPM.');return;}
 if(!confirmedThisLoad){$('sconfirmtxt').textContent=(DRY?'Dry run: ':'This spins the REAL motor: ')+p.rpm+' rpm '+p.dir.toUpperCase()+', run until OFF. Area clear?';$('sconfirm').style.display='block';
  $('sconfirmyes').onclick=e=>{if(!e.isTrusted)return;confirmedThisLoad=true;$('sconfirm').style.display='none';simpleStart(p)};
  $('sconfirmno').onclick=()=>{$('sconfirm').style.display='none';smsg('Cancelled. Motor was not started.')};return;}
 simpleStart(p);});
$('soff').addEventListener('click',()=>{$('sconfirm').style.display='none';post('/api/stop');smsg('Stopping.');});
function simpleStatus(s){const r=Math.round(s.rpm_cmd),t=Math.round(s.target_rpm);let m;
 if(s.rpm_cmd<0.5&&['idle','estop','alarm','fault'].includes(s.phase))m='off';
 else if(s.phase==='stopping'||s.phase==='estop'||t===0)m='stopping';
 else if(s.phase==='hold')m='holding '+r+' rpm';else m='ramping to '+t+' rpm';
 $('sline1').textContent='Motor: '+m;
 const drv=s.ena_wired?(s.enabled?'enabled':'disabled')+(s.ena_level==null?'':' (pin reads '+s.ena_level+')'):'always enabled (ENA not wired)';
 const alm=!s.alm_wired?'not wired':(s.alm?'active':'ok')+(s.alm_blocks_start?'':' (unverified polarity)');
 $('sline2').textContent='Driver: '+drv+'    ALM: '+alm;}
function encLine(s){let m;const sg=s.dir==='ccw'?-1:1;
 if(!s.enc_wired)m='Encoder: not wired';
 else if(s.enc_no_pulses)m='Encoder: no pulses, check EA+ wire';
 else if(s.rpm_cmd<0.5&&['idle','estop','alarm','fault'].includes(s.phase))m='Encoder: 0 rpm';
 else m='Encoder: '+Math.round(s.rpm_encoder_signed||0)+' rpm (commanded '+Math.round(sg*s.rpm_cmd)+' rpm), error '+(s.follow_err_pct==null?'-':s.follow_err_pct.toFixed(1))+' %';
 $('sline3').textContent=m;}
function fmt(x,d){return x==null||isNaN(x)?'-':(+x).toFixed(d)}
async function poll(){try{const r=await fetch('/api/status',{cache:'no-store'});const s=await r.json();
 $('connection').textContent=DRY?'Simulation connected':'Connected';$('connectionwrap').classList.remove('offline');
 simpleStatus(s);$('srpm').max=s.max_rpm;$('rpm').max=s.max_rpm;$('rpmr').max=s.max_rpm;$('maxlabel').textContent=s.max_rpm+' RPM';
 const meas=s.rpm_encoder;
 $('s_phase').textContent=s.phase+(s.enabled?'':' (off)');$('s_cmd').textContent=fmt(s.rpm_cmd,1);$('s_meas').textContent=fmt(meas,1);$('s_meassrc').textContent=s.enc_wired?'RPM · encoder tap':'RPM · encoder not wired';
 encLine(s);
 $('d_model').textContent=s.driver+(s.closed_loop?' · closed loop':' · open loop');
 const da=$('d_alm');da.textContent=s.alm==null?'not wired':(s.alm?'ALARM':'ok');da.className='v '+(s.alm?'bad':(s.alm==null?'':'ok'));
 $('d_pend').textContent=s.pend==null?'none on driver':(s.pend?'in position':'moving');
 $('d_enc').textContent=s.enc_wired?fmt(s.rpm_encoder,1):'not wired';$('d_fe').textContent=s.follow_err_deg==null?'-':fmt(s.follow_err_deg,1)+' deg';
 $('clverdict').textContent=s.cl_running?'Closed-loop test running: logging every 100 ms.':(s.cl_verdict||'No closed-loop test yet. Pick "Closed-loop test" above to run one.');
 $('enablecontrols').hidden=!s.ena_wired;
 $('stopreason').textContent=s.last_stop_reason||'No stop recorded.';
 $('measurementnote').textContent=meas==null?'No measured RPM: the blue line shows commands only and cannot confirm shaft rotation.':'Encoder tap is reporting measured shaft speed.';
 $('s_hz').textContent=fmt(s.step_hz,0);const es=$('s_es');es.textContent=s.estop?'OPEN':'closed';es.className='v '+(s.estop?'bad':'ok');
 if(s.rpm_cmd>0&&lastRpm<=0)runStart=s.t_s;if(runStart!=null&&(s.rpm_cmd>0||lastRpm>0))runElapsed=s.t_s-runStart;lastRpm=s.rpm_cmd;
 $('s_t').textContent=runStart==null?'-':fmt(runElapsed,1)+' s';
 $('summary').textContent=s.summary?s.summary.replace(/^summary: /,'').replace(/^peak /,'peak commanded ').replace(/, log .*/,''):'No run yet.';$('limits').textContent=s.limits||'-';
 if(s.warnings&&s.warnings.length&&!$('msg').textContent)$('msg').textContent=s.warnings[s.warnings.length-1];
 hist.push([s.t_s,s.rpm_cmd,meas]);while(hist.length&&hist[0][0]<s.t_s-60)hist.shift();draw(s.t_s,s.max_rpm);
 }catch(e){$('connection').textContent='Disconnected';$('connectionwrap').classList.add('offline');feedback('Connection lost. Keep froggy-motor ui running.');}}
function draw(now,maxr){const c=$('chart'),dpr=window.devicePixelRatio||1,W=c.clientWidth,Hh=c.clientHeight;c.width=W*dpr;c.height=Hh*dpr;
 const g=c.getContext('2d');g.scale(dpr,dpr);g.clearRect(0,0,W,Hh);const L=38,B=24,T=12,R=20;
 let top=100;for(const h of hist){top=Math.max(top,h[1]||0,h[2]||0)}top=Math.min(Math.ceil(top/100)*100,Math.max(maxr,100));
 const X=t=>L+(W-L-R)*(1-(now-t)/60),Y=v=>T+(Hh-T-B)*(1-v/top);
 g.strokeStyle='#2a3646';g.fillStyle='#a1adbe';g.font='11px -apple-system,sans-serif';g.lineWidth=1;
 for(let i=0;i<=4;i++){const v=top*i/4,y=Y(v);g.beginPath();g.moveTo(L,y);g.lineTo(W-R,y);g.stroke();g.fillText(v.toFixed(0),4,y+4)}
 for(let s=0;s<=60;s+=10){g.fillText('-'+(60-s)+'s',X(now-60+s)-14,Hh-5)}
 function line(i,col){g.strokeStyle=col;g.lineWidth=2.5;g.beginPath();let on=false;for(const h of hist){const v=h[i];if(v==null||isNaN(v)){on=false;continue}const x=X(h[0]),y=Y(v);if(!on){g.moveTo(x,y);on=true}else g.lineTo(x,y)}g.stroke()}
 line(1,'#79a7ff');line(2,'#edb365');}
poll();setInterval(poll,200);
</script></body></html>
"""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser():
    ap = argparse.ArgumentParser(prog="froggy_motor.py", allow_abbrev=False,
                                 description="CL57T-V41 / DM320T stepper test tool for the Froggy Turntable")
    ap.add_argument("--dry-run", action="store_true", help="use the fake pigpio (automatic when pigpio is missing off the Pi)")
    ap.add_argument("--sim-fast", action="store_true", help="dry run only: simulated clock, runs instantly")
    ap.add_argument("--sim-estop-at", type=float, default=None, metavar="S", help="dry run only: press the fake e-stop S seconds in")
    ap.add_argument("--sim-stall-rpm", type=float, default=None, metavar="R",
                    help="dry run only: the fake rotor loses sync above R rpm (open loop: silent stall, closed loop: ALM)")
    ap.add_argument("--sim-alarm-at", type=float, default=None, metavar="S", help="dry run only: the fake driver raises ALM S seconds in")
    ap.add_argument("--driver", choices=sorted(DRIVERS), default=None, help="override [driver] model from motor.defaults.toml")
    ap.add_argument("--config", default=None, help="motor.defaults.toml path (default: next to this file)")
    ap.add_argument("--motor", choices=sorted(MOTORS), default=None, help="which NEMA 17 is fitted")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("ramp", help="ramp up, hold, ramp down to rest")
    r.add_argument("--rpm", type=float, required=True)
    r.add_argument("--accel-s", type=float, required=True, help="acceleration time in seconds")
    r.add_argument("--hold-s", type=float, required=True)
    r.add_argument("--decel-s", type=float, required=True, help="deceleration time in seconds")
    r.add_argument("--dir", choices=["cw", "ccw"], default="cw")
    r.add_argument("--log", default=None, help="CSV log path (default logs/ramp-<time>.csv)")
    s = sub.add_parser("speed", help="run at a constant speed until Stop or Ctrl-C")
    s.add_argument("--rpm", type=float, required=True)
    s.add_argument("--accel-s", type=float, default=3.0, help="seconds to reach target (default 3)")
    s.add_argument("--dir", choices=["cw", "ccw"], default="cw")
    s.add_argument("--log", default=None)
    c = sub.add_parser("cl-test", help="closed-loop test: ramp, hold, stop; 100 ms CSV of ALM, PEND, measured RPM; verdict")
    c.add_argument("--rpm", type=float, required=True)
    c.add_argument("--accel-s", type=float, default=None, help="seconds to reach rpm (default rpm / max accel, at least 2)")
    c.add_argument("--hold-s", type=float, default=10.0)
    c.add_argument("--decel-s", type=float, default=None, help="default: same as accel")
    c.add_argument("--dir", choices=["cw", "ccw"], default="cw")
    c.add_argument("--log", default=None, help="CSV path (default logs/cl-test-<rpm>rpm-<time>.csv)")
    sub.add_parser("stop", help="emergency decel of a running ramp (or of the live PWM), then ENA off")
    e = sub.add_parser("estop-test", help="read the e-stop input and watch it for a few seconds")
    e.add_argument("--s", type=float, default=5.0)
    i = sub.add_parser("index-test", help="count hall index pulses and report RPM")
    i.add_argument("--s", type=float, required=True)
    i.add_argument("--rpm", type=float, default=0.0, help="spin at this RPM during the count (0: turn by hand)")
    sub.add_parser("status", help="backend, config, input levels")
    tr = sub.add_parser("trials", help="saved trials (one per actuation): list, export, prune")
    tsub = tr.add_subparsers(dest="trials_cmd", required=True)
    tsub.add_parser("list", help="table of saved trials, newest first")
    te = tsub.add_parser("export", help="write one trial as CSV and/or JSON (CSV to stdout when neither flag is given; "
                                        "--csv or --json without a PATH writes <trial name>.csv / .json here)")
    te.add_argument("id", help="trial id, or 'latest'")
    te.add_argument("--csv", default=None, nargs="?", const="", metavar="PATH")
    te.add_argument("--json", default=None, nargs="?", const="", metavar="PATH")
    tsub.add_parser("prune", help="apply trials_keep / trials_max_mb now")
    tr.add_argument("--dir", default=None, help=argparse.SUPPRESS)     # tests: a different trials directory
    u = sub.add_parser("ui", help="serve the control page and JSON API")
    u.add_argument("--port", type=int, default=7895)
    u.add_argument("--host", default=None, help="bind address (default 127.0.0.1; froggy-motor.service uses 0.0.0.0 so any "
                                                 "browser on the network opens it, with the control PIN)")
    u.add_argument("--also-port", type=int, action="append", default=[],
                   help="serve the same page on this port too (froggy-motor.service: 80, so the address is just http://froggy.local/)")
    u.add_argument("--no-open", action="store_true", help="do not open a browser (dry run on the Mac)")
    u.add_argument("--camera-port", type=int, default=8889)
    u.add_argument("--locked", action="store_true", help="refuse every ramp and enable (testing the page safely)")
    u.add_argument("--camera-url", default="", type=_camera_url,
                   help="drum camera MJPEG URL the page shows in its Camera group (the Mac relay; set by froggy-motor ui)")
    cr = sub.add_parser("cam-relay", help="Mac only: drum camera H.264 (froggy-zero) to MJPEG on 127.0.0.1, rotated")
    cr.add_argument("--port", type=int, default=7885)
    cr.add_argument("--src", action="append", default=None,
                    help="tcp://host:port of the raw H.264 stream; repeat for fallbacks (default: drum_camera in motor.defaults.toml)")
    cr.add_argument("--rotate", type=int, choices=sorted(ROTATE_VF), default=None,
                    help="degrees (default: drum_camera_rotate in motor.defaults.toml)")
    cr.add_argument("--parent", type=int, default=0,
                    help="exit when this pid is gone (froggy-motor ui passes its own, so the relay never outlives it)")
    ch = sub.add_parser("cam-hub", help="motor Pi: drum camera hub (page picture + per-trial video), froggy-cam-hub.service")
    ch.add_argument("--host", default="0.0.0.0", help="bind address (default all interfaces: the page loads it from the same host)")
    ch.add_argument("--port", type=int, default=None, help="default: cam_port in motor.defaults.toml (7885)")
    ch.add_argument("--src", action="append", default=None, help="tcp://host:port, repeat for fallbacks (default: drum_camera)")
    ch.add_argument("--status-url", default="http://127.0.0.1:7895/api/status",
                    help="motor program status: a trial id starts a recording, its end stops it ('' = never record)")
    ch.add_argument("--video-dir-trials", default=None, help=argparse.SUPPRESS)   # tests and the Mac sample run
    return ap


def _camera_url(s):
    if s and not re.match(r"^https?://[^\s\"'<>]+$", s):
        raise argparse.ArgumentTypeError("camera url must be http(s)://...")
    return s


def cmd_cam_relay(cfg, a):
    """Serve the drum camera as MJPEG at http://127.0.0.1:<port>/stream.mjpg until SIGTERM / Ctrl-C."""
    cam = RelayCamera(a.src or cfg.get("drum_camera") or [],
                      a.rotate if a.rotate is not None else int(cfg.get("drum_camera_rotate", 180)))
    srv = make_camera_server(cam, a.port, "127.0.0.1")
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(sig, lambda *_: done.set())
    cam.start(log=ui_log)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui_log("drum camera relay on http://127.0.0.1:%d/stream.mjpg (rotate %d)" % (a.port, cam.rotate))
    def parent_gone():
        if not a.parent:
            return False
        try:
            os.kill(a.parent, 0)
            return False
        except ProcessLookupError:
            return True
        except PermissionError:
            return False
    try:
        while not done.wait(0.5):
            if parent_gone():
                ui_log("drum camera relay: parent %d is gone" % a.parent)
                break
    finally:
        cam.stop()
        srv.shutdown()
        ui_log("drum camera relay stopped")
    return 0


def cmd_cam_hub(cfg, a):
    """Motor Pi camera hub until SIGTERM: page picture at :<cam_port>/stream.mjpg and /stats, per-trial video."""
    port = a.port or int(cfg.get("cam_port", 7885))
    tdir = a.video_dir_trials or TRIALS_DIR
    vstore = VideoStore.from_config(cfg, tdir) if cfg.get("video", True) else None
    cam = HubCamera(a.src or cfg.get("drum_camera") or [], int(cfg.get("drum_camera_rotate", 180)),
                    fps=float(cfg.get("drum_camera_fps", 30)), vstore=vstore, status_url=a.status_url or None,
                    preroll_s=cfg.get("video_preroll_s", 2.0), postroll_s=cfg.get("video_postroll_s", 2.0), log=ui_log)
    srv = make_camera_server(cam, port, a.host)
    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM)):
        signal.signal(sig, lambda *_: done.set())
    cam.start(log=ui_log)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui_log("camera hub on http://%s:%d/stream.mjpg and /stats (rotate %d, sources %s, video %s)" % (
        a.host, port, cam.rotate, ", ".join(cam.sources), vstore.dir if vstore else "off"))
    try:
        done.wait()
    finally:
        cam.stop()
        # let a closing recording finish its remux (bounded) so a clean stop never leaves raw files
        t_end = time.monotonic() + 30
        while cam.closing and time.monotonic() < t_end:
            time.sleep(0.2)
        srv.shutdown()
        ui_log("camera hub stopped")
    return 0


def _setup_signals(on_signal):
    def h(signum, frame):
        on_signal(signum)
    signal.signal(signal.SIGINT, h)
    signal.signal(signal.SIGTERM, h)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, h)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, h)


def main(argv=None):
    a = build_parser().parse_args(argv)
    cfg = load_config(a.config)
    if a.motor:
        cfg["motor"] = a.motor
    if a.driver:
        cfg["driver"]["model"] = a.driver
    if a.cmd == "trials":            # files only: no pigpio, no motor lock
        return cmd_trials(TrialStore.from_config(cfg, a.dir), a)
    if a.cmd == "cam-relay":         # camera only: no pigpio, no motor lock, never touches the motor
        return cmd_cam_relay(cfg, a)
    if a.cmd == "cam-hub":           # camera only: no pigpio, no motor lock, never touches the motor
        return cmd_cam_hub(cfg, a)
    if a.cmd in ("ramp", "speed", "cl-test") and not (0 < a.rpm <= cfg["max_rpm"]):
        print("error: --rpm must be in 0..%d" % cfg["max_rpm"], file=sys.stderr)
        return 2
    fast = a.sim_fast and (a.dry_run or not on_pi())
    clock = FakeClock() if fast else time.monotonic
    sleep = clock.sleep if fast else time.sleep
    pi, backend = connect(cfg, a.dry_run or a.sim_fast, clock=clock, estop_at=a.sim_estop_at,
                          stall_rpm=a.sim_stall_rpm, alarm_at=a.sim_alarm_at)
    dry = isinstance(pi, FakePi)

    if a.cmd == "stop":
        return cmd_stop(cfg, pi, dry, clock, sleep)

    lockf = None
    if not dry:
        lockf, holder = take_motor_lock()
        if lockf is None:
            if a.cmd == "status":
                return cmd_status_readonly(cfg, pi, backend, holder)
            if a.cmd == "stop":              # the boot service holds the motor: stop it through its own page
                return stop_via_page(holder)
            print("error: the motor is in use by %s; stop it first (froggy-motor stop, or Ctrl-C in its window)"
                  % holder, file=sys.stderr)
            return 4

    log = None
    if a.cmd in ("ramp", "speed"):
        log = a.log or os.path.join(HERE, "logs", time.strftime("ramp-%Y%m%d-%H%M%S.csv"))
    ctl = Controller(cfg, pi, clock=clock, sleep=sleep, log_path=log)
    hits = {"n": 0}

    def on_signal(signum):
        hits["n"] += 1
        hits["sig"] = signum
        if hits["n"] > 1 or signum != getattr(signal, "SIGUSR1", -1) and ctl.rpm_cmd <= 0.01:
            ctl.shutdown()
            if a.cmd == "ui":
                ui_log("signal %d: motor at rest, PWM off, %s, exiting"
                       % (signum, "ENA off" if ena_wired(cfg) else "ENA not wired"))
            os._exit(130)
        ctl.request("estop", why="signal")
        if a.cmd == "ui" and signum != getattr(signal, "SIGUSR1", -1):
            stop_ev.set()

    stop_ev = threading.Event()
    _setup_signals(on_signal)
    try:
        if a.cmd in ("ramp", "speed", "ui", "index-test", "cl-test") and not dry:
            _write_pid()
        if a.cmd == "speed":
            print("speed %.0f rpm %s, change %.1f s, runs until Stop or Ctrl-C [%s]"
                  % (a.rpm, a.dir, a.accel_s, backend), flush=True)
            try:
                print(ctl.run_profile(a.rpm, a.accel_s, 0, 0, a.dir, continuous=True))
            except (RuntimeError, ValueError) as e:
                print("error: %s" % e, file=sys.stderr)
                return 3
            return 130 if hits["n"] and hits.get("sig") != getattr(signal, "SIGUSR1", -1) else 0
        if a.cmd == "ramp":
            print("ramp %.0f rpm %s, accel %.1f s, hold %.1f s, decel %.1f s, microstep %d, peak step_hz %.0f [%s]"
                  % (a.rpm, a.dir, a.accel_s, a.hold_s, a.decel_s, cfg["microstep"], rpm_to_hz(cfg, a.rpm), backend))
            try:
                print(ctl.run_profile(a.rpm, a.accel_s, a.hold_s, a.decel_s, a.dir))
            except RuntimeError as e:
                print("error: %s" % e, file=sys.stderr)
                return 3
            return 130 if hits["n"] and hits.get("sig") != getattr(signal, "SIGUSR1", -1) else 0
        if a.cmd == "cl-test":
            rc = cmd_cl_test(cfg, ctl, a, backend)
            return 130 if rc == 0 and hits["n"] and hits.get("sig") != getattr(signal, "SIGUSR1", -1) else rc
        if a.cmd == "status":
            return cmd_status(cfg, ctl, backend)
        if a.cmd == "estop-test":
            return cmd_estop_test(cfg, ctl, a.s, dry, clock, sleep)
        if a.cmd == "index-test":
            return cmd_index_test(cfg, ctl, a.s, a.rpm, clock, sleep)
        if a.cmd == "ui":
            return cmd_ui(cfg, ctl, a, dry, stop_ev, backend)
    finally:
        ctl.shutdown()
        _clear_pid()
        try:
            pi.stop()
        except Exception:
            pass
    return 0


def _write_pid():
    try:
        with open(PIDFILE, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def _clear_pid():
    try:
        with open(PIDFILE) as f:
            if f.read().strip() == str(os.getpid()):
                os.remove(PIDFILE)
    except OSError:
        pass


def _running_ramp_pid():
    """pid of a running `froggy_motor.py ramp`, checked against its command line (stale pidfiles ignored)."""
    try:
        with open(PIDFILE) as f:
            pid = int(f.read().strip())
        cmd = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True).stdout
        return pid if "froggy_motor" in cmd else None
    except (OSError, ValueError):
        return None


def cmd_stop(cfg, pi, dry, clock, sleep):
    pid = _running_ramp_pid()
    if pid:
        os.kill(pid, signal.SIGUSR1)
        print("sent emergency decel to running ramp (pid %d)" % pid)
        return 0
    p = cfg["pins"]
    try:
        hz = pi.get_PWM_frequency(p["pul"]) if not dry else 0
    except Exception:
        hz = 0
    if hz and hz > 0:
        steps = max(2, int(cfg["emergency_decel_s"] / cfg["tick_s"]))
        for k in range(steps, -1, -1):
            pi.hardware_PWM(p["pul"], int(hz * k / steps), 500000 if k else 0)
            sleep(cfg["tick_s"])
    pi.hardware_PWM(p["pul"], 0, 0)
    if ena_wired(cfg):
        pi.write(p["ena"], 1 - cfg["ena_enable_level"])
        pi.set_mode(p["ena"], pi.OUTPUT)
        pi.write(p["ena"], 1 - cfg["ena_enable_level"])
    print("stopped: PWM off, %s (was %d Hz)" % ("ENA off" if ena_wired(cfg) else "ENA not wired, motor holds", hz or 0))
    return 0


def cmd_status_readonly(cfg, pi, backend, holder):
    """Status while another process drives the motor: reads only, never touches an output."""
    p = cfg["pins"]
    print("backend: %s" % backend)
    print("motor in use by %s (read-only status)" % holder)
    print("pins: %s" % json.dumps(p))
    print("e-stop: %s, PUL frequency now %d Hz, %s"
          % ("OPEN (stop)" if pi.read(p["estop"]) == cfg["estop_open_level"] else "closed (run allowed)",
             pi.get_PWM_frequency(p["pul"]) if pi.read(p["pul"]) is not None else 0,
             "ENA: not wired (driver always enabled)" if not ena_wired(cfg) else "ENA level %d" % pi.read(p["ena"])))
    for line in driver_lines(cfg, pi):
        print(line)
    return 0


def driver_switch_text(cfg):
    """One line: driver model and its switch settings, from the config only (no GPIO reads)."""
    d = cfg["driver"]
    if d["model"] == "CL57T-V41":
        s1 = CL57T_S1.get(d["s1"])
        sw = CL57T_MICROSTEP.get(cfg["microstep"])
        return ("driver: CL57T-V41, %s loop (SW6 %s), S1 code %s = %s, microstep %d = SW1..SW4 %s, S3 = 5V"
                % (d.get("loop", "closed"), "OFF" if closed_loop(cfg) else "ON", d["s1"],
                   "%.1f A peak / %.1f A RMS, velocity Ki %d, position Kp %d, velocity Kp %d" % s1 if s1 else "?",
                   cfg["microstep"], sw or "not a CL57T setting"))
    return "driver: %s (%s)" % (d["model"], "closed loop" if driver_info(cfg)["closed_loop"] else "open loop")


def driver_lines(cfg, pi, enc_edges=None):
    """status lines for the driver: model, switch settings, and the live ALM / PEND / BRK levels."""
    d, p = cfg["driver"], cfg["pins"]
    info = driver_info(cfg)
    out = [driver_switch_text(cfg)]
    out.append("driver outputs: %s" % info["outputs"])

    def lvl(name):
        g = p.get(name)
        return None if g is None else pi.read(g)
    a = lvl("alm")
    if a is None:
        out.append("ALM: not wired (the Pi cannot see driver faults)")
    else:
        out.append("ALM: %s (GPIO %d reads %d; alarm when %d)%s" % (
            "ALARM" if a == d["alm_active_level"] else "ok", p["alm"], a, d["alm_active_level"],
            "" if cfg.get("alm_blocks_start", True) else " unverified polarity, starts are not blocked"))
    pe = lvl("pend")
    if pe is None:
        out.append("PEND: not wired%s" % (" (the CL57T-V41 P1 connector has no PEND terminal)"
                                          if d["model"] == "CL57T-V41" else ""))
    else:
        out.append("PEND: %s (GPIO %d reads %d; in position when %d)" % (
            "in position" if pe == d["pend_active_level"] else "not in position", p["pend"], pe, d["pend_active_level"]))
    b = lvl("brk")
    out.append("BRK: not wired" if b is None else "BRK: GPIO %d reads %d (raw, meaning not documented)" % (p["brk"], b))
    if p.get("enc_a") is None:
        out.append("encoder tap: not wired")
    else:
        out.append("encoder tap: GPIO %d on EA+, %d lines/rev%s" % (
            p["enc_a"], d["enc_ppr"], "" if enc_edges is None else ", %d edges counted so far" % enc_edges))
    return out


def cmd_status(cfg, ctl, backend):
    m = MOTORS.get(cfg["motor"], {})
    print("backend: %s" % backend)
    for line in driver_lines(cfg, ctl.pi, ctl.enc.count())[:1]:
        print(line)
    if cfg["driver"]["model"] == "CL57T-V41":
        print("motor: %s (%.1f A rated), CL57T current %s" % (cfg["motor"], m.get("rated_a", 0), m.get("cl57t", "?")))
    else:
        print("motor: %s (%.1f A rated), DIP current %s" % (cfg["motor"], m.get("rated_a", 0), m.get("dip_current", "?")))
    print("microstep %d -> %d pulses/rev; max %d rpm = %.0f Hz; max accel %d rpm/s; e-stop decel %.2f s"
          % (cfg["microstep"], cfg["steps_per_rev"] * cfg["microstep"], cfg["max_rpm"],
             rpm_to_hz(cfg, cfg["max_rpm"]), cfg["max_accel_rpm_per_s"], cfg["emergency_decel_s"]))
    print("pins: %s" % json.dumps(cfg["pins"]))
    print("e-stop: %s, %s"
          % ("OPEN (stop)" if ctl.estop_open() else "closed (run allowed)",
             "index: not fitted" if cfg["pins"].get("index") is None
             else "index input level %d" % ctl.pi.read(cfg["pins"]["index"])))
    if not ena_wired(cfg):
        print("ENA: not wired (driver always enabled)")
    else:
        lvl = ctl.pi.read(cfg["pins"]["ena"])
        print("ENA: GPIO %d set and read back as %d (driver %s; enabled when %d)"
              % (cfg["pins"]["ena"], lvl, "enabled" if lvl == cfg["ena_enable_level"] else "disabled",
                 cfg["ena_enable_level"]))
    for line in driver_lines(cfg, ctl.pi, ctl.enc.count())[1:]:
        print(line)
    return 0


def cmd_cl_test(cfg, ctl, a, backend):
    """Ramp to --rpm, hold, stop; one CSV row per 100 ms; verdict line at the end."""
    acc = a.accel_s if a.accel_s is not None else max(a.rpm / cfg["max_accel_rpm_per_s"], 2.0)
    dec = a.decel_s if a.decel_s is not None else acc
    path = a.log or os.path.join(HERE, "logs", "cl-test-%drpm-%s.csv" % (round(a.rpm), time.strftime("%Y%m%d-%H%M%S")))
    print("cl-test %.0f rpm %s, accel %.1f s, hold %.1f s, decel %.1f s, %s %s loop, 1/%d step (%.0f Hz at target) [%s]"
          % (a.rpm, a.dir, acc, a.hold_s, dec, cfg["driver"]["model"], "closed" if closed_loop(cfg) else "open",
             cfg["microstep"], rpm_to_hz(cfg, a.rpm), backend), flush=True)
    for line in driver_lines(cfg, ctl.pi, ctl.enc.count())[2:]:
        print("  " + line)
    try:
        ctl._start_cltest(a.rpm, acc, a.hold_s, dec, a.dir, path=path)
    except (RuntimeError, ValueError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 3
    ctl.disable_at_rest = True
    dt = cfg["tick_s"]
    nxt = ctl.clock()
    while ctl.tick():
        nxt += dt
        if nxt < ctl.clock() - dt:
            nxt = ctl.clock()
        ctl._sleep_until(nxt)
    ctl._ena(False)
    print(ctl.last_summary)
    print(ctl.cl_verdict)               # last line: the verdict
    return 5 if ctl.alarm_events else 0


def _fmt_size(n):
    return "%.0f B" % n if n < 1024 else "%.1f KB" % (n / 1024) if n < 1024 * 1024 else "%.1f MB" % (n / 1048576)


def cmd_trials(store, a):
    if a.trials_cmd == "list":
        rows_ = store.list()
        if not rows_:
            print("no trials in %s" % store.path)
            return 0
        print("%-28s  %-19s  %-7s  %7s  %9s  %-8s  %8s" % ("id", "start (UTC)", "mode", "rpm", "duration", "stop", "size"))
        for e in rows_:
            print("%-28s  %-19s  %-7s  %7s  %9s  %-8s  %8s" % (
                e["id"], (e["start"] or "")[:19].replace("T", " "), e["mode"] or "",
                "" if e["rpm"] is None else "%.0f" % e["rpm"],
                "" if e["duration_s"] is None else "%.1f s" % e["duration_s"],
                e["stop_cause"] or "", _fmt_size(e["size_bytes"])))
        print("%d trials, %s, in %s" % (len(rows_), _fmt_size(sum(e["size_bytes"] for e in rows_)), store.path))
        return 0
    if a.trials_cmd == "export":
        tid = a.id
        if tid == "latest":
            rows_ = store.list()
            if not rows_:
                print("error: no trials in %s" % store.path, file=sys.stderr)
                return 2
            tid = rows_[0]["id"]
        if not valid_trial_id(tid):
            print("error: %r is not a trial id (expected like 20261109T171512.345Z-a3f9c2)" % tid, file=sys.stderr)
            return 2
        try:
            rec = store.load(tid)
        except OSError:
            print("error: no trial %s in %s" % (tid, store.path), file=sys.stderr)
            return 2
        if a.csv is None and a.json is None:
            sys.stdout.write(trial_csv(rec, video_info(os.path.join(store.path, "video"), rec["meta"]["id"])))
            return 0
        stem = trial_file_name(rec["meta"])
        if a.csv == "":
            a.csv = stem + ".csv"
        if a.json == "":
            a.json = stem + ".json"
        if a.csv:
            with open(a.csv, "w", newline="") as f:
                f.write(trial_csv(rec, video_info(os.path.join(store.path, "video"), rec["meta"]["id"])))
            print("wrote %s" % a.csv)
        if a.json:
            with open(a.json, "w") as f:
                json.dump(rec, f, indent=1)
            print("wrote %s" % a.json)
        return 0
    removed = store.prune()
    print("pruned %d trials (keep %d, max %.0f MB)%s" % (len(removed), store.keep, store.max_mb,
                                                          ": " + ", ".join(removed) if removed else ""))
    return 0


def cmd_estop_test(cfg, ctl, secs, dry, clock, sleep):
    st = ctl.estop_open()
    print("e-stop now: %s%s" % ("OPEN (stop)" if st else "closed (run allowed)", " [simulated]" if dry else ""))
    print("watching %.0f s: press and release the mushroom button" % secs)
    edges = []
    cb = ctl.pi.callback(cfg["pins"]["estop"], ctl.pi.EITHER_EDGE, lambda g, l, t: edges.append(l))
    t_end = clock() + secs
    last = st
    while clock() < t_end:
        sleep(0.05)
        now = ctl.estop_open()
        if now != last:
            print("  %.2f s: %s" % (secs - (t_end - clock()), "OPEN" if now else "closed"))
            last = now
    cb.cancel()
    print("estop-test: %d edges seen, ends %s" % (len(edges), "OPEN" if last else "closed"))
    return 0


def cmd_index_test(cfg, ctl, secs, rpm, clock, sleep):
    if cfg["pins"].get("index") is None:
        print("index-test: no hall index sensor configured ([pins] index = \"none\"); nothing to count", file=sys.stderr)
        return 2
    n0 = ctl.index.count()
    t0 = ctl.index.now_us()
    if rpm > 0:
        acc = max(rpm / cfg["max_accel_rpm_per_s"], 1.0)
        print("spinning at %.0f rpm for the count (accel %.1f s)" % (rpm, acc))
        ctl._open_log()
        ctl._start_ramp(rpm, acc, secs, acc)
        ctl.disable_at_rest = True
        dt = cfg["tick_s"]
        nxt = clock()
        while ctl.tick():
            nxt += dt
            ctl._sleep_until(nxt)
        ctl._ena(False)
        m = ctl.index.rpm_between(*ctl.hold_window[:2]) if ctl.hold_window else math.nan
        n = ctl.index.count() - n0
        print("index-test: %d pulses total; at hold measured %s rpm vs %.1f commanded"
              % (n, "n/a" if math.isnan(m) else "%.1f" % m, rpm))
        return 0
    print("counting hall pulses for %.0f s (turn the drum by hand or let it spin)" % secs)
    t_end = clock() + secs
    while clock() < t_end:
        sleep(0.1)
    n = ctl.index.count() - n0
    m = ctl.index.rpm_between(t0, ctl.index.now_us())
    print("index-test: %d pulses in %.1f s, mean %.1f rpm (from pulse count), %s rpm (from periods)"
          % (n, secs, n / secs * 60 / cfg["index_pulses_per_rev"], "n/a" if math.isnan(m) else "%.1f" % m))
    return 0


def pi_power(action):
    """Machine actions the page may ask for (PIN checked by the server first). Returns (ok, message)."""
    if action == "poweroff":
        r = subprocess.run(["sudo", "-n", "systemctl", "poweroff"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=10)
        return r.returncode == 0, "powering off" if r.returncode == 0 else (r.stderr.strip() or "poweroff failed")
    if action == "hotspot-test":
        # froggy-net schedules its own revert timer BEFORE switching, so a closed browser cannot strand the Pi
        r = subprocess.run(["sudo", "-n", "systemd-run", "--collect", "--unit", "froggy-hotspot-test",
                            "/usr/local/sbin/froggy-net", "test-start"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=10)
        if r.returncode != 0:
            return False, "Could not start the hotspot test: %s" % (r.stderr.strip()[-200:] or "systemd-run failed")
        return True, ("In about 5 s this machine leaves its normal Wi-Fi and becomes the hotspot 'froggy' for 5 "
                      "minutes. Join it and open http://10.42.0.1/ . After 5 minutes it goes back by itself.")
    return False, "unknown action"


def cmd_ui(cfg, ctl, a, dry, stop_ev, backend):
    # default loopback only (a hand-started run reached through an SSH tunnel); froggy-motor.service passes
    # --host 0.0.0.0 so laptops and phones on the machine's Wi-Fi reach the page (PIN-gated for motion)
    host = a.host or "127.0.0.1"
    camera = None if dry or not cfg.get("camera", True) else Camera(cfg["camera_cmd"])
    label = "%s, %s, 1/%d step" % (backend, cfg["motor"], cfg["microstep"])
    ctl.log_dir = os.path.join(HERE, "logs")
    ctl.out = ui_log
    ctl.camera_url = a.camera_url
    if a.locked:
        ctl.locked = True
        ctl._ena(False)
        label += ", LOCKED: ramps refused"
    if not dry and camera is None:
        label += ", no camera (camera = false)"
    pin = control_pin(cfg)            # empty (the default): no PIN anywhere; only a PIN someone set is asked for
    gate = PinGate(pin, None if dry else os.path.join(HERE, ".pin-secret"), cfg.get("pin_max_tries", 5),
                   cfg.get("pin_lockout_s", 60))
    ctl.ports = [a.port] + list(a.also_port)
    power = None if dry else pi_power
    srv = make_server(ctl, host, a.port, dry, camera, label, show_camera=bool(cfg.get("camera", True)),
                      pin_gate=gate, power=power)
    servers = [srv]
    for ap in a.also_port:
        try:
            servers.append(make_server(ctl, host, ap, dry, camera, label, show_camera=bool(cfg.get("camera", True)),
                                       pin_gate=gate, power=power))
        except OSError as e:
            ui_log("port %d not served: %s" % (ap, e))
    if camera is not None:
        try:
            servers.append(make_camera_server(camera, a.camera_port, host))
        except OSError as e:
            print("camera port %d not served: %s" % (a.camera_port, e))
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    url = "http://%s:%d/" % ("127.0.0.1" if host in ("0.0.0.0", "127.0.0.1") else host, a.port)
    ui_log("froggy motor ui on %s [%s]%s%s, ramp token %s" % (url, backend, "" if camera is None else
                                              ", camera at :%d/stream.mjpg" % a.camera_port,
                                              ", LOCKED" if a.locked else "", "not required (dry run)" if dry else "required"))
    if dry and not a.no_open and sys.platform == "darwin":
        subprocess.Popen(["open", url])
    try:
        ctl.serve(stop_ev)
        # controlled stop on the way out; an open trial closes with cause "exit"
        ctl._trial_event("exit", cause="exit")
        ctl.request("estop", why="server exit")
        t_end = time.monotonic() + cfg["emergency_decel_s"] + 0.5
        while ctl.tick() and time.monotonic() < t_end:
            time.sleep(cfg["tick_s"])
    finally:
        for s in servers:
            s.shutdown()
        ctl.shutdown()
        ui_log("ui exiting: PWM off, %s" % ("ENA off" if ena_wired(cfg) else "ENA not wired (driver holds)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
