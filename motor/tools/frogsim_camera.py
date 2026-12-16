#!/usr/bin/env python3
"""Simulated drum camera: serves the frogsim picture as raw H.264 on a TCP port, exactly like the camera Pi.

    python3 tools/frogsim_camera.py --port 8564 --status http://127.0.0.1:7897/api/status

Framing: the same as pi/froggy-cam-relay.py on the camera Pi (tcp 8554 there): a plain TCP stream of Annex-B H.264
(baseline, SPS + PPS inline before every IDR, an IDR every 15 pictures, 640 x 480, 30 fps, mounted upside down),
no header of any kind. Each new client starts at the next keyframe, so its first bytes are SPS, PPS, IDR. A slow
client is dropped back to "wait for the next keyframe". The motor program's camera hub (froggy_motor.py cam-hub
--src tcp://127.0.0.1:PORT) reads it as it reads the real camera, so the page, the trial videos and the detector app
all see the simulated frog.

The drum speed comes live from the dry-run motor page's /api/status (rpm_cmd and dir, polled 10 times a second): the
physics runs in real time at the commanded speed, so the frog slips when the physics says so for the speed the
operator asks for. A new random frog sits down when the drum has stood still for 2 s after the last one left (or at
a new trial with no frog). While held, it breathes, shifts, repositions a foot now and then, and sometimes walks a
step or turns. Without --status the drum turns at --rpm.

--object eraser|coin|tape|frog shows a plain object on the top face instead of the simulated frog (the Presence
detector's demo): the top face is empty for --appear-s seconds, then the object is put down (a hand reaches in and
leaves it); it lets go when the drum reaches --leave-rpm and slides off at --leave-speed (m/s); 3 s after it left and
the drum has stopped, it is put down again. "frog" is the frog sprite as a toy frog (no frog physics).
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import signal
import socket
import sys
import threading
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
B = os.path.dirname(HERE)
sys.path.insert(0, B)
import frogsim as F  # noqa: E402

CLIENT_MAX = 1024 * 1024
stop_ev = threading.Event()


def log(msg):
    sys.stderr.write("frogsim-camera: %s\n" % msg)
    sys.stderr.flush()


class Client:
    def __init__(self, sock, addr):
        self.sock, self.addr = sock, addr
        self.q = collections.deque()
        self.qbytes = 0
        self.synced = False
        self.alive = True
        self.cond = threading.Condition()

    def put(self, data, key):
        with self.cond:
            if not self.alive:
                return
            if not self.synced:
                if not key:
                    return
                self.synced = True
            if self.qbytes + len(data) > CLIENT_MAX:
                self.q.clear()
                self.qbytes = 0
                self.synced = False
                return
            self.q.append(data)
            self.qbytes += len(data)
            self.cond.notify()

    def writer(self):
        try:
            while not stop_ev.is_set():
                with self.cond:
                    while self.alive and not self.q and not stop_ev.is_set():
                        self.cond.wait(1.0)
                    if not self.alive or stop_ev.is_set():
                        break
                    data = b"".join(self.q)
                    self.q.clear()
                    self.qbytes = 0
                self.sock.sendall(data)
        except OSError:
            pass
        finally:
            self.close()

    def close(self):
        with self.cond:
            was, self.alive = self.alive, False
            self.cond.notify_all()
        if was:
            try:
                self.sock.close()
            except OSError:
                pass
            log("client %s:%d gone" % self.addr[:2])


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []

    def add(self, c):
        with self.lock:
            self.clients = [x for x in self.clients if x.alive]
            if len(self.clients) >= 6:
                return False
            self.clients.append(c)
            return True

    def send(self, data, key):
        with self.lock:
            self.clients = [c for c in self.clients if c.alive]
            cs = list(self.clients)
        for c in cs:
            c.put(data, key)


def accept_loop(hub, srv):
    while not stop_ev.is_set():
        try:
            s, addr = srv.accept()
        except socket.timeout:
            continue
        except OSError:
            if stop_ev.is_set():
                return
            time.sleep(0.2)
            continue
        try:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(10.0)
        except OSError:
            pass
        c = Client(s, addr)
        if not hub.add(c):
            s.close()
            continue
        log("client %s:%d connected" % addr[:2])
        threading.Thread(target=c.writer, daemon=True).start()


class Drum:
    """Drum speed from the motor page, polled in the background."""

    def __init__(self, url, rpm):
        self.url, self.fixed = url, rpm
        self.rpm, self.trial, self.ok = (rpm if not url else 0.0), None, not url
        if url:
            threading.Thread(target=self._poll, daemon=True).start()

    def _poll(self):
        while not stop_ev.is_set():
            try:
                with urllib.request.urlopen(self.url, timeout=1.0) as r:
                    st = json.load(r)
                # positive speed = the page's "cw" = clockwise seen from above (motor.defaults.toml dir_cw_level, set
                # 2026-12-02 on the real drum); frogsim.DRUM_SENSE turns that into the lab rotation (negative about
                # the up axis), so the room moves left across the lower picture for CW and right for CCW
                sgn = -1.0 if st.get("dir") == "ccw" else 1.0
                self.rpm = sgn * float(st.get("rpm_cmd") or 0.0)
                self.trial = st.get("trial_id")
                self.ok = True
            except Exception:
                self.ok = False
            stop_ev.wait(0.1)


def live_scene(rng, f):
    """Scene settings for the live camera. Smear, glints and water drops on the acrylic only for a wet frog (asked for
    with --surface wet); the default frog is dry and its picture has none of them (frogsim.acrylic)."""
    sc = {"seed": int(rng.integers(0, 2 ** 31)), "mm_per_px": float(rng.uniform(0.38, 0.5)),
          "station_angle": float(rng.uniform(-0.6, 1.2)), "glints": int(rng.integers(0, 3)),
          "smear": float(rng.uniform(0.0, 0.2)), "noise": 2.0, "flicker": 0.0, "light": 0.15,
          "t_readout": 0.022, "t_exp": 0.012, "drop_frames": [], "late_frames": []}
    sc.update(F.acrylic(f["surface"], sc["glints"], sc["smear"]))
    return sc


class LiveFrog:
    def __init__(self, a, rng):
        self.a, self.rng = a, rng
        self.renderer = F.FrogRenderer(live=True)       # never wait for Blender on a frame
        self.new_frog()

    def new_frog(self):
        rng, a = self.rng, self.a
        f = F.sample_frog(rng, face=a.face, surface=a.surface, mode=a.mode, length_cm=a.length_cm, mass_g=a.mass_g)
        rpm_fail = F.predicted_slip_rpm(f)
        if rpm_fail < 90 or rpm_fail > 560:          # keep the frog inside the machine's useful range
            target = float(rng.uniform(150, 450))
            sc = (target / max(rpm_fail, 1.0)) ** 2
            for p in f["pads"].values():
                p["shear_mN"] *= sc
                p["adh_mN"] *= sc
            f["belly"]["shear_mN"] *= sc
            f["belly"]["adh_mN"] *= sc
        self.f = f
        self.sim = F.FrogSim(f, rng)
        sc = live_scene(rng, f)
        self.scene = F.Scene(f, sc, self.renderer)
        self.gone_since = None
        self.next_beh = 3.0
        log("new frog: %.1f cm, %.1f g, %s face, %s, character %s, lets go near %.0f rpm" % (
            f["length_cm"], f["mass_g"], f["face"], f["surface"], f["mode"], F.predicted_slip_rpm(f)))

    def step_frame(self, rpm, prev_rpm, dt):
        sim = self.sim
        if sim.phase in ("stuck", "creep") and sim.t >= self.next_beh:
            kind = self.rng.choice(["reposition", "reposition", "walk", "turn"])
            sim.schedule(sim.t, str(kind))
            self.next_beh = sim.t + float(self.rng.uniform(3.0, 9.0))
        n = sim.SUB
        for i in range(n):
            r = prev_rpm + (rpm - prev_rpm) * (i + 1) / n
            w = r * 2 * math.pi / 60
            al = (rpm - prev_rpm) / dt * 2 * math.pi / 60
            sim.step(dt / n, w, al)
        st = sim.frame()
        return self.scene.render(st, 0)


class LiveObject:
    """A plain object on the top face (frogsim.TopObject), put down by a hand after the top was empty a while."""

    def __init__(self, a, rng, renderer=None):
        self.a, self.rng, self.renderer = a, rng, renderer
        self.t = 0.0
        self.n = 0
        self.place_at = a.appear_s
        self.sim = self                      # the main loop reads .sim.phase and .sim.events
        self.new_object()

    def new_object(self):
        a, rng = self.a, self.rng
        self.obj = F.TopObject(a.object, float(rng.uniform(0.012, 0.028)), a.leave_speed, a.leave_rpm,
                               float(rng.uniform(-0.6, 0.6)))
        self.scene = F.ObjectScene(self.obj, F.object_scene_settings(rng), self.renderer)
        self.scene.hands = [(self.place_at - 0.7, self.place_at + 0.35)]
        self.gone_since = None
        self.events = {"t_slip_onset": None}
        log("object: %s, lets go at %.0f rpm, slides off at %.2f m/s, put down at t = %.1f s" % (
            a.object, a.leave_rpm, a.leave_speed, self.place_at))

    @property
    def phase(self):
        if self.t < self.place_at:
            return "empty"
        return "off the top" if self.obj.gone() else ("sliding" if self.obj.t_release is not None else "resting")

    def step_frame(self, rpm, prev_rpm, dt):
        self.t += dt
        self.n += 1
        if self.t >= self.place_at:
            self.obj.step(dt, rpm * 2 * math.pi / 60)
        if self.obj.t_release is not None and self.events["t_slip_onset"] is None:
            self.events["t_slip_onset"] = self.t
        st = self.obj.state()
        st["t"] = self.t
        st["show"] = self.t >= self.place_at and not self.obj.gone()
        st["phase"] = "resting"
        if self.obj.gone():
            if abs(rpm) < 1.0:
                self.gone_since = self.gone_since or self.t
                if self.t - self.gone_since > 3.0:          # put down again: the hand comes in from now
                    self.place_at = self.t + 1.0
                    self.new_object()
            else:
                self.gone_since = None
        return self.scene.render(st, self.n)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Simulated drum camera (raw H.264 on TCP, like the camera Pi)")
    ap.add_argument("--port", type=int, default=8564)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--status", default=None, help="dry-run motor page /api/status URL (drum speed)")
    ap.add_argument("--rpm", type=float, default=60.0, help="drum speed without --status")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--face", choices=["top", "wall"], default=None)
    ap.add_argument("--surface", choices=["dry", "wet"], default="dry",
                    help="dry (default: a clean acrylic picture) or wet (a few water drops, a smear and glints)")
    ap.add_argument("--mode", choices=list(F.MODES), default=None)
    ap.add_argument("--length-cm", type=float, default=None)
    ap.add_argument("--mass-g", type=float, default=None)
    ap.add_argument("--kbps", type=int, default=1800)
    ap.add_argument("--report-s", type=float, default=10.0, help="log the frame rate this often (seconds)")
    ap.add_argument("--object", choices=list(F.OBJECT_KINDS), default=None,
                    help="a plain object on the top face instead of the frog (Presence detector demo)")
    ap.add_argument("--leave-rpm", type=float, default=180.0, help="--object: drum speed at which it lets go")
    ap.add_argument("--leave-speed", type=float, default=0.6, help="--object: how fast it slides off, m/s")
    ap.add_argument("--appear-s", type=float, default=3.0, help="--object: seconds of empty top face first")
    a = ap.parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: stop_ev.set())
    signal.signal(signal.SIGINT, lambda *_: stop_ev.set())
    rng = np.random.default_rng(a.seed)
    # Blender renders new poses on a helper thread while frames go out (FrogRenderer live mode): 2 cores leave the
    # frame loop room (4 cores: a 9 cm wall frog took ~31 ms of work per frame, 2 cores: ~19 ms, both 30 fps)
    os.environ.setdefault("FROGSIM_BLENDER_THREADS", "2")
    if a.object:
        frog = LiveObject(a, rng, F.FrogRenderer(live=True) if a.object == "frog" else None)
    else:
        frog = LiveFrog(a, rng)
    hub = Hub()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((a.host, a.port))
    srv.listen(8)
    srv.settimeout(0.5)
    threading.Thread(target=accept_loop, args=(hub, srv), daemon=True).start()
    drum = Drum(a.status, a.rpm)
    enc = F.Encoder(a.kbps)
    log("serving raw H.264 on tcp %s:%d (640x480, 30 fps, IDR every 15), drum speed from %s" % (
        a.host, a.port, a.status or "%.0f rpm (fixed)" % a.rpm))
    dt = 1.0 / F.FPS
    t_next = time.monotonic()
    prev = drum.rpm
    late = 0
    n_frames, t_rep, work = 0, time.monotonic(), 0.0
    try:
        while not stop_ev.is_set():
            t_work = time.monotonic()
            rpm = drum.rpm
            sim = frog.sim
            if sim.phase == "gone":
                if abs(rpm) < 1.0:
                    frog.gone_since = frog.gone_since or time.monotonic()
                    if time.monotonic() - frog.gone_since > 2.0:
                        frog.new_frog()
                else:
                    frog.gone_since = None
            onset_before = frog.sim.events["t_slip_onset"]
            img = frog.step_frame(rpm, prev, dt)
            prev = rpm
            if onset_before is None and frog.sim.events["t_slip_onset"] is not None:
                # the physics' whole-body slip onset, on this computer's clock (the same clock as the page's trial)
                log("frog slip onset (physics) at epoch %.3f, drum %.0f rpm" % (time.time(), rpm))
            ch = getattr(getattr(frog, "scene", None), "chroma", None)
            data = enc.encode(img, ch() if ch else None)
            if data:
                key = b"\x00\x00\x00\x01\x67" in data[:64] or b"\x00\x00\x01\x67" in data[:64]
                hub.send(data, key)
            n_frames += 1
            work += time.monotonic() - t_work
            if time.monotonic() - t_rep >= a.report_s:
                el = time.monotonic() - t_rep
                log("%.1f fps (%.1f ms of work per frame), drum %.0f rpm, frog %s, %d late bursts" % (
                    n_frames / el, 1000.0 * work / max(n_frames, 1), rpm, frog.sim.phase, late))
                n_frames, t_rep, work = 0, time.monotonic(), 0.0
            t_next += dt
            d = t_next - time.monotonic()
            if d > 0:
                stop_ev.wait(d)
            elif d < -0.25:                      # fell behind: do not try to catch up with a burst
                late += 1
                t_next = time.monotonic()
    finally:
        stop_ev.set()
        if getattr(frog, "renderer", None) is not None:
            frog.renderer.close()
        try:
            srv.close()
        except OSError:
            pass
        log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
