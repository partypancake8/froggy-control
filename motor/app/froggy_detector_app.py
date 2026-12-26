#!/usr/bin/env python3
"""Froggy Detector: the laptop program that watches the drum camera, finds the frog and detects the slip.

Double-click it. It finds the Froggy machine on the network (http://10.42.0.1 on the machine's own "froggy" Wi-Fi,
then http://froggy.local, then the last address that worked, or one you type), reads the camera picture from the
machine's camera hub (/stream.h264 on port 7885: the camera's own H.264, forwarded untouched), and opens a page
in your browser at http://127.0.0.1:7896/ with the live picture, the frog box, the mode and the slip meter.

Modes, as a person reads them: Off (nothing analysed), Manual (wire value "shadow", the default: detects and records
the slip, never touches the motor), Auto (wire value "active": detects the slip and asks the machine for its normal
STOP deceleration). Demo (detector "presence", always Auto) watches the frog on the drum (the blue eraser) and stops the drum when
it is gone. All of them are chosen on the machine's control page only (the request comes back with the heartbeat;
the next heartbeat confirms it); this program's own page only shows what it sees. MARK SLIP on the machine's page works in every mode. If this program or the Wi-Fi stops during a trial the motor simply keeps its programmed run.

    FroggyDetector                       normal start (opens the browser)
    FroggyDetector --self-test           headless check on a bundled clip and a fake machine; exit 0 = pass
    FroggyDetector --address 10.42.0.1   start with this machine address
    FroggyDetector --no-browser          do not open the browser (the page is still served)
    FroggyDetector --address 127.0.0.1:7897 --no-search   only that address (froggy-sim's simulated machine)
    FroggyDetector --prepare-card E:\\ [--role motor|camera] [--yes]   card setup on that drive, no page (tests, CI)
    FroggyDetector --undo-card E:\\        undo a card setup the Pi has not run yet
    FroggyDetector --help-report           print the help report (no secrets) and exit
    FroggyDetector --presence-preset demo-2026-12-09   Demo detector settings preset (default: lab)

Card setup (froggy_card.py): with a Froggy Pi's micro SD card in the laptop, the page shows which Pi it belongs to and
gets it ready in seconds (a fresh Froggy card is prepared by itself; a card done before offers Undo and Redo). After
the cards are back and the machine is on, the app joins the "froggy" Wi-Fi by itself (Windows), shows the setup
progress and "camera warming up" until video arrives, and "Copy help report" gives a chatbot-ready report.
"""
from __future__ import annotations

import argparse
import fractions
import http.client
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = getattr(sys, "_MEIPASS", HERE)
sys.path.insert(0, os.path.dirname(HERE))          # froggy_slip.py next to the motor code (source checkout)
import froggy_slip as fs  # noqa: E402
import froggy_presence as fp  # noqa: E402
import froggy_card as fcard  # noqa: E402
import froggy_rig as frig  # noqa: E402
import froggy_help as fhelp  # noqa: E402
try:
    import froggy_snaps as fsn  # noqa: E402  (frog gone pictures for the Results view; optional)
except ImportError:
    fsn = None

APP_VERSION = "1.4.0"   # this app (1.4.0: card setup, Wi-Fi join, help report); the detectors are fs.VERSION, fp.VERSION
MODE_WORDS = {"off": "Off", "active": "Auto", "shadow": "Manual"}     # what a person reads; the wire keeps the values
APP = "froggy-detector %s" % APP_VERSION
DEFAULT_PORT = 7896
CANDIDATES = ["http://10.42.0.1", "http://froggy.local", "http://10.42.0.1:7895", "http://froggy.local:7895"]
MODES = ("off", "shadow", "active")
KINDS = ("slip", "presence")     # slip: the frog slip detector (froggy_slip); presence: any object (froggy_presence)
_no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # a laptop proxy must not eat local traffic
LOG_RING = []                      # the last messages, for the help report
os.environ.setdefault("FROGGY_APP_VERSION", APP_VERSION)


def web_dir():
    for d in (os.path.join(BUNDLE, "web"), os.path.join(HERE, "web")):
        if os.path.isdir(d):
            return d
    return os.path.join(HERE, "web")


def sprite_path():
    for p in (os.path.join(web_dir(), "vendor", "sprite.svg"),
              os.path.join(os.path.dirname(HERE), "ui", "vendor", "tabler-icons", "sprite.svg")):
        if os.path.isfile(p):
            return p
    return None


def settings_path():
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "FroggyDetector", "settings.json")


class Settings:
    """Remembered between runs: the last machine address that worked, the mode, the operator's frog box and any
    detector setting overrides ("detector": {"disp_frac": 0.1, ...}, see froggy_slip.DEFAULTS)."""

    def __init__(self, path=None):
        self.path = path
        self.d = {"address": None, "mode": "shadow", "box": None, "detector": {}, "kind": "slip", "presence": {},
                  "presence_preset": fp.DEFAULT_PRESET}
        if path:
            try:
                with open(path) as f:
                    j = json.load(f)
                if isinstance(j, dict):
                    self.d.update({k: j[k] for k in self.d if k in j})
            except (OSError, ValueError):
                pass
        if self.d.get("mode") not in MODES:
            self.d["mode"] = "shadow"
        if self.d.get("kind") not in KINDS:
            self.d["kind"] = "slip"
        if self.d.get("presence_preset") not in fp.PRESETS:
            self.d["presence_preset"] = fp.DEFAULT_PRESET
        try:
            fp.merge_params(self.d.get("presence") or {})
        except (KeyError, ValueError, TypeError):
            self.d["presence"] = {}
        if self.d.get("box") is not None and not fs.valid_box(self.d["box"]):
            self.d["box"] = None
        try:
            fs.merge_params(self.d.get("detector") or {})
        except (KeyError, ValueError, TypeError):
            self.d["detector"] = {}

    def save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.d, f, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------------------------
# The machine (motor Pi): JSON over HTTP
# ------------------------------------------------------------------------------------------------------------------
def normalise_address(a):
    a = (a or "").strip().rstrip("/")
    if not a:
        return None
    if "://" not in a:
        a = "http://" + a
    u = urllib.parse.urlparse(a)
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    return "%s://%s%s" % (u.scheme, u.hostname, (":%d" % u.port) if u.port else "")


def http_json(url, body=None, timeout=2.0):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json", "User-Agent": APP})
    try:
        with _no_proxy.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


class Core:
    """Everything the app does, without the browser page: find the machine, follow its status, read and decode
    the camera, run the detector during trials, report slips, heartbeats and traces."""

    def __init__(self, settings, log=print):
        self.s = settings
        self.log = log
        self.lock = threading.RLock()
        self.stop_ev = threading.Event()
        self.mode = settings.d["mode"]
        self.box = settings.d["box"]
        self.params = fs.merge_params(settings.d.get("detector") or {})
        self.kind = settings.d.get("kind", "slip")
        self.pparams = fp.merge_params(settings.d.get("presence") or {}, preset=settings.d.get("presence_preset"))
        self.pres = None                   # the Presence detector: runs all the time in presence (not only in trials)
        self.trial_kind = None
        self.typed = None
        self.machine = None                # base URL of the motor program once found
        self.machine_state = "searching"
        self.tried = []
        self.status = None
        self.status_fail = 0
        self.video = {"state": "none", "url": None, "fps": None, "dropped": 0, "error": ""}
        self.frame_times = []
        self.last_frame_mono = None
        self.preview = None                # latest decoded PyAV frame (for the page picture)
        self.det_error = None              # {"t", "msg"}: the last detector exception (shown for 3 s)
        self.det_errors_seen = set()       # each kind of error is logged once
        self.det_error_stop = None         # the trial a detector error stopped (once per trial)
        self.preview_seq = 0
        self.pcond = threading.Condition()
        self.trial_id = None
        self.trial_start = None
        self.trial_name = None
        self.trial_modes = []
        self.det = None
        self.hist = []                     # (t, disp px, thr px) for the meter, last 12 s
        self.slip = None                   # the last auto slip this app reported
        self.uploads = []
        self.heartbeats_ok = 0
        self.decoder_dropped = 0
        self.remote_seq = None             # the last mode request from the machine's page this app carried out
        self.search = True                 # False (--no-search): only ever the typed address (froggy-sim, tests)
        # card setup and the machine's setup progress
        self.data_dir = os.path.dirname(settings.path) if settings.path else fcard.app_data_dir()
        self.cards = {}                    # drive -> {"info", "summary", "message", "busy"}
        self.card_auto_done = set()        # drives prepared by themselves this run (never twice in a row)
        self.rig = {"motor": None, "camera": None, "progress": {"stage": "unknown", "line": ""},
                    "joined": None, "last_join": 0.0}
        self.watch_cards = False           # main() turns these on: tests and the self-test never look at the
        self.watch_rig = False             # laptop's drives or touch its Wi-Fi

    # ----- lifecycle -----
    def start(self):
        fns = [self._find_and_follow, self._video_loop, self._heartbeat_loop]
        if self.watch_cards:
            fns += [self._card_loop]
        if self.watch_rig and self.search:
            fns += [self._rig_loop]
        for fn in fns:
            threading.Thread(target=fn, daemon=True).start()

    def stop(self):
        self.stop_ev.set()
        with self.pcond:
            self.pcond.notify_all()

    # ----- settings from the page -----
    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError("mode must be off, shadow or active")
        with self.lock:
            self.mode = mode
            if self.trial_id:
                self.trial_modes.append([round(time.time(), 3), mode])
                if mode != "off" and self.det is None and self.kind == "slip":
                    try:
                        self.det = fs.SlipDetector(self.params, self.box)
                    except Exception as e:      # no slip box yet: the mode still changes, the slip detector waits
                        self.log("slip detector not started: %s" % e)
        self.s.d["mode"] = mode
        self.s.save()

    def set_kind(self, kind):
        """Slip (the frog slip detector) or presence (any object on the top face)."""
        if kind not in KINDS:
            raise ValueError("detector must be slip or presence")
        with self.lock:
            self.kind = kind
            if self.trial_id:
                self.trial_modes.append([round(time.time(), 3), "detector " + kind])
                if kind == "slip" and self.det is None and self.mode != "off":
                    self.det = fs.SlipDetector(self.params, self.box)
        self.s.d["kind"] = kind
        self.s.save()

    def lock_on(self):
        """Presence: Lock on the object now (also re-arms after GONE). The drum must be stopped."""
        if self.kind != "presence":
            raise RuntimeError("Lock on is for the Presence detector: pick Presence first")
        if self._turning():
            raise RuntimeError("Lock on needs the drum stopped")
        with self.lock:
            if self.pres is None:
                self.pres = fp.PresenceDetector(self.pparams)
            self.pres.lock_now()

    def _turning(self):
        """The machine says the drum is turning (commanded speed), or None when that is not known."""
        st = self.status
        if not st or self.machine is None:
            return None
        try:
            return float(st.get("rpm_cmd") or 0.0) > 0.5 or abs(float(st.get("rpm_encoder") or 0.0)) > 2.0
        except (TypeError, ValueError):
            return None

    def set_box(self, box):
        if box is not None and not fs.valid_box(box):
            raise ValueError("box must be [x, y, w, h] inside 0..1")
        with self.lock:
            if self.trial_id:
                raise RuntimeError("the frog box is locked while a trial runs")
            self.box = [round(float(v), 4) for v in box] if box else None
        self.s.d["box"] = self.box
        self.s.save()

    def set_address(self, addr):
        a = normalise_address(addr)
        if not a:
            raise ValueError("type an address like 10.42.0.1 or froggy.local")
        with self.lock:
            self.typed = a
            self.machine = None
            self.machine_state = "searching"

    # ----- machine: find, then follow its status 5 times a second -----
    def _candidates(self):
        if not self.search and self.typed:
            return [self.typed]
        c = []
        extra = []
        try:
            if self.watch_rig:
                extra = frig.mdns_candidates()     # the motor Pi's Ethernet door (froggy.local answered by mDNS)
        except Exception:
            pass
        for a in [self.typed, self.s.d.get("address")] + CANDIDATES + extra:
            if a and a not in c:
                c.append(a)
        return c

    def _probe(self, base, found):
        try:
            code, j = http_json(base + "/api/status", timeout=1.5)
            if code == 200 and "phase" in j and "rpm_cmd" in j and not found:
                found.append((base, j))
        except Exception:
            pass

    def _find_and_follow(self):
        while not self.stop_ev.is_set():
            if self.machine is None:
                cands = self._candidates()
                self.tried = cands
                found = []
                ths = [threading.Thread(target=self._probe, args=(b, found), daemon=True) for b in cands]
                for t in ths:
                    t.start()
                for t in ths:
                    t.join(2.5)
                if found:
                    base, st = found[0]
                    with self.lock:
                        self.machine, self.machine_state, self.status_fail = base, "found", 0
                    self.s.d["address"] = base
                    self.s.save()
                    self.log("machine found at %s" % base)
                    self._on_status(st)
                else:
                    self.machine_state = "not found"
                    self.stop_ev.wait(2.0)
                continue
            try:
                code, st = http_json(self.machine + "/api/status", timeout=1.5)
                if code != 200:
                    raise OSError("status %d" % code)
                self.status_fail = 0
                if self.machine_state != "found":
                    self.machine_state = "found"
                self._on_status(st)
            except Exception:
                self.status_fail += 1
                if self.status_fail >= 10:          # 2 s without the machine: look again (the trial is not touched)
                    self.log("machine lost at %s" % self.machine)
                    with self.lock:
                        self.machine, self.machine_state = None, "lost"
                    continue
            self.stop_ev.wait(0.2)

    def _on_status(self, st):
        self.status = st
        tid = st.get("trial_id")
        if tid != self.trial_id:
            if self.trial_id:
                self._end_trial()
            if tid:
                self._start_trial(tid)

    def _start_trial(self, tid):
        with self.lock:
            self.trial_id, self.trial_start, self.trial_name = tid, None, None
            self.trial_modes = [[round(time.time(), 3), self.mode]]
            self.trial_kind = self.kind
            self.det = fs.SlipDetector(self.params, self.box) if self.mode != "off" and self.kind == "slip" else None
            if self.pres is not None:
                self.pres.new_trial()
            self.snaps = fsn.GoneSnaps(self.pparams.get("rotate", 180)) if fsn is not None else None
            self.slip = None
            self.hist = []
        self.log("trial %s started (%s)" % (tid, "Demo" if self.kind == "presence" else MODE_WORDS.get(self.mode, self.mode)))

        def meta():
            try:
                code, cur = http_json(self.machine + "/api/trials/current", timeout=2.0)
                m = (cur or {}).get("meta") or {}
                if m.get("id") == tid:
                    self.trial_start = m.get("start_epoch")
                    self.trial_name = ((m.get("lab") or {}).get("name")) or tid
            except Exception:
                pass
        threading.Thread(target=meta, daemon=True).start()

    def _end_trial(self):
        with self.lock:
            tid, det, start, modes, slip = self.trial_id, self.det, self.trial_start, self.trial_modes, self.slip
            pres = self.pres if (self.trial_kind == "presence" or self.kind == "presence") else None
            self.trial_id, self.det = None, None
        self.log("trial %s ended" % tid)
        if pres is not None and (det is None or pres.trace):
            summ = pres.summary(t_offset=start or 0.0)
        elif det is None:
            summ = {"version": fs.VERSION, "fired": None, "note": "detector off for this trial"}
        else:
            summ = det.summary(t_offset=start or 0.0)
        summ.update(app=APP, trial_id=tid, mode_changes=[[round(t - (start or 0.0), 3), m] for t, m in modes],
                    reported_slip=slip, time_base="t_s = camera hub clock minus the trial start (same Pi clock)"
                    if start else "t_s = camera hub clock (trial start unknown)")
        threading.Thread(target=self._upload, args=(tid, summ), daemon=True).start()
        snaps, self.snaps = getattr(self, "snaps", None), None
        if snaps is not None and snaps.gone is not None:
            threading.Thread(target=self._upload_snaps, args=(tid, snaps, start), daemon=True).start()

    def _upload_snaps(self, tid, snaps, start):
        """The frog gone pictures (froggy_snaps.py) to POST /api/detector/frames. An older machine answers 404 "not
        found": nothing more is sent. Never retried for long: the pictures are a nice-to-have."""
        try:
            frames = snaps.payload(t_offset=start or 0.0)
        except Exception as e:
            self.log("frog pictures for trial %s not made: %s" % (tid, e))
            return
        if not frames:
            return
        base = self.machine
        for _ in range(10):
            if self.stop_ev.is_set() or not base:
                return
            try:
                code, j = http_json(base + "/api/detector/frames", {"trial_id": tid, "app": APP, "detector": "presence",
                                                                   "frames": frames}, timeout=5.0)
                if code == 200 and j.get("ok"):
                    self.log("frog pictures stored with trial %s" % tid)
                    return
                if code == 404 and (j or {}).get("error") == "not found":
                    self.log("frog pictures not sent: the machine's software does not take them yet")
                    return
                if code in (400, 401, 403, 413):
                    self.log("frog pictures refused: %s" % (j or {}).get("error"))
                    return
            except Exception:
                pass
            self.stop_ev.wait(1.0)
            base = self.machine or base

    def _upload(self, tid, summ):
        rec = {"trial_id": tid, "ok": False, "tries": 0, "error": ""}
        self.uploads.append(rec)
        base = self.machine
        for _ in range(30):
            if self.stop_ev.is_set() or not base:
                break
            rec["tries"] += 1
            try:
                code, j = http_json(base + "/api/detector/trace", {"trial_id": tid, "detector": summ}, timeout=5.0)
                if code == 200 and j.get("ok"):
                    rec["ok"] = True
                    self.log("detector trace stored with trial %s" % tid)
                    return
                rec["error"] = j.get("error") or "status %d" % code
            except Exception as e:
                rec["error"] = str(e)
            self.stop_ev.wait(1.0)
            base = self.machine or base

    # ----- camera: framed H.264 from the hub, decoded here -----
    def _video_url(self):
        st, base = self.status, self.machine
        if not st or not base or not st.get("cam_port"):
            return None
        return "http://%s:%d/stream.h264" % (urllib.parse.urlparse(base).hostname, int(st["cam_port"]))

    def _video_loop(self):
        while not self.stop_ev.is_set():
            url = self._video_url()
            if not url:
                self.video.update(state="none", url=None,
                                  error="" if self.machine is None else "the machine reports no camera hub")
                self.stop_ev.wait(1.0)
                continue
            self.video.update(state="connecting", url=url)
            try:
                self._read_video(url)
                self.video["error"] = "camera stream ended"
            except Exception as e:
                self.video["error"] = str(e) or e.__class__.__name__
            self.video["state"] = "lost"
            self.stop_ev.wait(1.0)

    def _read_video(self, url):
        u = urllib.parse.urlparse(url)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=5.0)
        conn.request("GET", u.path, headers={"User-Agent": APP})
        r = conn.getresponse()
        if r.status != 200:
            raise OSError("camera hub answered %d (old software on the machine?)" % r.status)
        try:
            r.fp.raw._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        self.consume(fs.frg_read(r))
        conn.close()

    def consume(self, packets):
        """Decode and analyse framed pictures (live stream, or the self-test). Returns when the stream ends."""
        dec = fs.H264Decoder(self.params["gap_s"], chroma=True)     # colour too: Presence and the page picture
        for payload, epoch, seq, flags in packets:
            if self.stop_ev.is_set():
                return
            if flags & fs.FRG_KEEPALIVE:
                if self.last_frame_mono and time.monotonic() - self.last_frame_mono > 1.0:
                    self.video["state"] = "lost"
                continue
            pics = dec.decode(payload, epoch, seq, bool(flags & fs.FRG_KEY))
            for i, (grey, t, s) in enumerate(pics):
                self._on_frame(grey, t, s, dec, dec.chroma_out[i] if i < len(dec.chroma_out) else None)
            self.decoder_dropped = dec.dropped

    def _on_frame(self, grey, t, seq, dec, uv=None):
        now = time.monotonic()
        self.last_frame_mono = now
        self.frame_times.append(now)
        while self.frame_times and now - self.frame_times[0] > 2.0:
            self.frame_times.pop(0)
        self.video.update(state="live", fps=round(len(self.frame_times) / 2.0, 1), error="")
        with self.lock:
            det, mode, tid, kind = self.det, self.mode, self.trial_id, self.kind
            if kind == "presence" and mode != "off" and self.pres is None:
                self.pres = fp.PresenceDetector(self.pparams)
            pres = self.pres
        if kind == "presence" and mode != "off" and pres is not None:
            try:
                fr = fs.prepare(grey, self.pparams["scale"], self.pparams["rotate"])
                cuv = fp.prepare_uv(uv[0], uv[1], fr.shape, self.pparams["rotate"]) if uv is not None else None
                r = pres.process(fr, t, seq, self._turning(), cuv)
            except Exception as e:                  # a detector bug must never take the video down with it
                r = {}
                self._detector_failed(e, mode, tid)
                with self.lock:
                    if self.pres is pres:
                        self.pres = None            # a fresh detector from the next picture on
            snaps = getattr(self, "snaps", None)
            if snaps is not None and tid:
                snaps.note(grey, uv, t, seq, pres, r)   # the last picture with the frog on, and the GONE picture
            if r.get("fire"):
                if tid:
                    self._report_slip(tid, pres, mode)
                else:
                    self.log("FROG GONE (%s), no trial running: nothing sent to the machine" % MODE_WORDS.get(mode, mode))
        elif det is not None and mode != "off" and tid and kind == "slip":
            try:
                r = det.process(fs.prepare(grey, self.params["scale"], self.params["rotate"]), t, seq)
            except Exception as e:                  # a detector bug must never take the video down with it
                r = {"skipped": True}
                self._detector_failed(e, mode, tid)
            if not r.get("skipped"):
                with self.lock:
                    if r.get("disp") is not None:
                        k = det.k()
                        self.hist.append((round(t, 3), round(r["disp"] / k, 2), round(r["thr"] / k, 2)))
                        while self.hist and t - self.hist[0][0] > 12.0:
                            self.hist.pop(0)
            if r.get("fire"):
                self._report_slip(tid, det, mode)
        with self.pcond:
            self.preview = (grey, seq, uv)
            self.preview_seq += 1
            self.pcond.notify_all()

    def _detector_failed(self, e, mode, tid):
        """A detector raised: logged once per kind of error, shown on both pages for a few seconds as "detector
        error", and the video and the app carry on (the Presence detector is rebuilt from the next picture). In Auto
        (and so in Demo), during a trial, with the drum turning, the drum is stopped with a normal STOP: nothing would
        see the object leave or the frog slip, so the run must not go on unwatched."""
        msg = "%s: %s" % (e.__class__.__name__, str(e)[:160])
        now = time.monotonic()
        first = msg not in self.det_errors_seen
        if first:
            self.det_errors_seen.add(msg)
            import traceback
            self.log("DETECTOR ERROR (carrying on with a fresh detector): %s" % msg)
            for line in traceback.format_exc().strip().splitlines()[-6:]:
                self.log("    " + line)
        self.det_error = {"t": now, "msg": msg}
        if mode == "active" and tid and self._turning() and self.det_error_stop != tid:
            self.det_error_stop = tid
            self.log("DETECTOR ERROR in Auto with the drum turning: asking the machine for a normal STOP")
            base = self.machine

            def stop():
                try:
                    http_json(base + "/api/stop", {}, timeout=2.0)
                except Exception as ex:
                    self.log("STOP after the detector error not sent: %s" % ex)
            if base:
                threading.Thread(target=stop, daemon=True).start()

    def _report_slip(self, tid, det, mode):
        f = det.fired
        k = det.k()
        kind = getattr(det, "KIND", "slip")
        # the same report as a slip (the machine stops the drum the same way in Auto); "detector" tells a presence
        # GONE apart in the trial record (an older machine ignores the field and records it as an auto slip)
        body = {"source": "auto", "mode": mode, "trial_id": tid, "onset_epoch": f["onset_t"], "fire_epoch": f["fire_t"],
                "onset_frame": f["onset_seq"], "fire_frame": f["fire_seq"], "disp_px": f["disp_px"],
                "thr_px": f["thr_px"], "score": f["score"], "reason": f["reason"], "detector": kind}
        rec = {"mode": mode, "reason": f["reason"], "fire_frame": f["fire_seq"], "sent": False, "reply": None,
               "error": "", "t_detect_mono": time.monotonic(), "round_trip_ms": None, "k": k, "detector": kind}
        with self.lock:
            self.slip = rec
        if kind == "presence":
            self.log("FROG GONE (%s): frame %s, sent to the machine as an auto stop report" % (MODE_WORDS.get(mode, mode), f["fire_seq"]))
        else:
            self.log("SLIP DETECTED (%s): frog %s, frame %s" % (MODE_WORDS.get(mode, mode), f["reason"], f["fire_seq"]))

        def send():
            base = self.machine
            for attempt in range(3):
                if not base:
                    break
                t0 = time.monotonic()
                try:
                    code, j = http_json(base + "/api/lab/slip", body, timeout=2.0)
                    rec["round_trip_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
                    rec["sent"] = True
                    rec["reply"] = j.get("auto_slip") or {"error": j.get("error")}
                    if code != 200:
                        rec["error"] = j.get("error") or "status %d" % code
                    return
                except Exception as e:
                    rec["error"] = str(e)
                    base = self.machine or base
        threading.Thread(target=send, daemon=True).start()

    # ----- heartbeat once a second; the reply may carry a mode asked for on the machine's page -----
    def _heartbeat_loop(self):
        again = False
        while again or not self.stop_ev.wait(1.0):
            again = False
            if self.stop_ev.is_set():
                break
            base = self.machine
            if not base:
                continue
            h = self.health()
            body = {"mode": self.mode, "app": APP, "state": h["state"], "note": h["note"][:160],
                    "remote_mode": True, "request_seq": self.remote_seq, "kind": self.kind, "remote_kind": True,
                    "video": self.video["state"] == "live", "fps": self.video.get("fps"),
                    "proc_ms": h.get("proc_ms_mean"), "box_source": h.get("box_source"), "trial_id": self.trial_id,
                    "box": [float(v) for v in h["box"]] if fs.valid_box(h.get("box")) else None}
            last = self.hist[-1] if self.hist else None
            if last:
                body.update(disp_px=last[1], thr_px=last[2])
            try:
                code, j = http_json(base + "/api/detector/heartbeat", body, timeout=1.5)
                if code == 200:
                    self.heartbeats_ok += 1
                    again = self.remote_request((j or {}).get("request"))
            except Exception:
                pass

    def remote_request(self, req):
        """A mode asked for on the machine's page (the heartbeat reply). Carried out once per request; True when the
        mode was set, so the next heartbeat goes out at once and confirms it. An older machine never sends one."""
        if not isinstance(req, dict) or req.get("mode") not in MODES or not isinstance(req.get("seq"), int) or \
                isinstance(req.get("seq"), bool) or req["seq"] == self.remote_seq:
            return False
        self.set_mode(req["mode"])
        if req.get("kind") in KINDS and req["kind"] != self.kind:
            self.set_kind(req["kind"])
            self.log("watching %s, from the machine's page" % ("the blue frog" if req["kind"] == "presence" else "for a frog slip"))
        if req.get("lock") is True:
            try:
                self.lock_on()
                self.log("Lock on from the machine's page")
            except RuntimeError as e:
                self.log("Lock on from the machine's page refused: %s" % e)
        self.remote_seq = req["seq"]
        self.log("mode set to %s from the machine's page" % MODE_WORDS.get(req["mode"], req["mode"]))
        return True

    # ----- card setup: a Froggy card in the laptop -----
    def _card_entry(self, path, message=""):
        info = fcard.inspect_card(path)
        e = {"path": path, "info": {k: info[k] for k in ("pi", "froggy", "role", "ok", "why", "state", "status",
                                                          "marks", "arch", "hook")},
             "summary": fcard.card_summary(info), "message": message,
             "setup_id": (info.get("record") or {}).get("setup_id")}
        return e

    def _card_loop(self):
        while not self.stop_ev.is_set():
            try:
                paths = fcard.find_cards()
            except Exception as ex:
                paths = []
                self.log("could not list the drives: %s" % ex)
            for p in paths:
                cur = self.cards.get(p)
                if cur and cur.get("busy"):
                    continue
                e = self._card_entry(p, (cur or {}).get("message", ""))
                inf = e["info"]
                if inf["ok"] and inf["froggy"] and inf["state"] == "fresh" and p not in self.card_auto_done:
                    self.card_auto_done.add(p)
                    self.cards[p] = dict(e, busy=True, message="Getting the card ready...")
                    e = self.card_action("prepare", p)
                else:
                    self.cards[p] = e
            for p in list(self.cards):
                if p not in paths:
                    self.cards.pop(p, None)
                    self.card_auto_done.discard(p)
            self.stop_ev.wait(2.0)

    def card_action(self, what, path, confirm=False):
        """prepare | undo | redo on the card at path. Returns the card's new page entry (message in plain words)."""
        try:
            if what == "undo":
                fcard.undo_card(path, log=self.log)
                msg = "Undone: the card is back as it was. You can take it out."
            else:
                known = []
                try:
                    known = frig.laptop_macs()
                except Exception:
                    pass
                rec = fcard.prepare_card(path, confirm=confirm, data_dir=self.data_dir, known_macs=known, log=self.log)
                who = "electronics box" if rec["role"] == "motor" else "camera Pi inside the drum"
                msg = "Card ready: take it out and put it back into the %s." % who
        except fcard.CardError as ex:
            msg = "Not changed: %s." % str(ex).rstrip(".")
        except OSError as ex:
            msg = "Could not write to the card (%s). Take it out, put it in again and try once more." % ex.strerror
            self.log("card %s on %s failed: %s" % (what, path, ex))
        e = self._card_entry(path, msg)
        self.cards[path] = e
        return e

    # ----- the machine's own setup progress, and joining its Wi-Fi -----
    def _rig_loop(self):
        lost_since = time.monotonic()
        while not self.stop_ev.is_set():
            if self.machine is not None:
                lost_since = time.monotonic()
                host = urllib.parse.urlparse(self.machine).hostname or frig.MOTOR_IP
            else:
                host = frig.MOTOR_IP
                secrets_there = os.path.isfile(os.path.join(self.data_dir, "rig", "wifi-password.txt"))
                if secrets_there and time.monotonic() - lost_since > 8 and \
                        time.monotonic() - self.rig["last_join"] > 60 and sys.platform.startswith("win"):
                    self.rig["last_join"] = time.monotonic()
                    try:
                        psk = fcard.rig_secrets(self.data_dir)["psk"]
                        self.rig["joined"] = frig.join_froggy(psk, log=self.log)
                    except Exception as ex:
                        self.log("could not join the froggy Wi-Fi: %s" % ex)
            m = frig.setup_status(host)
            c = frig.setup_status(frig.CAMERA_IP) if m is not None or self.machine else None
            self.rig["motor"], self.rig["camera"] = m, c
            prog = frig.describe(m, c)
            if self.video.get("state") == "live":
                prog = {"stage": "video", "line": "Camera video arrives."}
            elif self.machine is not None and prog["stage"] == "waiting":
                prog = {"stage": "warming", "line": "Camera warming up."}
            self.rig["progress"] = prog
            self.stop_ev.wait(5.0)

    def help_report(self):
        """The help report text (no secrets)."""
        secrets_ = []
        try:
            if os.path.isfile(os.path.join(self.data_dir, "rig", "wifi-password.txt")):
                secrets_.append(fcard.rig_secrets(self.data_dir)["psk"])
        except Exception:
            pass
        hosts = {"motor": frig.MOTOR_IP, "camera": frig.CAMERA_IP}
        if self.machine:
            hosts["motor"] = urllib.parse.urlparse(self.machine).hostname or frig.MOTOR_IP
        logs = {}
        for who, h in hosts.items():
            if self.rig.get(who) is not None:
                for name in ("fixup-log.txt", "link-log.txt"):
                    logs["%s Pi %s" % (who, name)] = frig.text_file(h, name)
        logs["this app"] = "\n".join(LOG_RING[-200:])
        cards = []
        for e in list(self.cards.values()):
            cards.append({"setup_id": e.get("setup_id"), "role": e["info"].get("role"), "time": "",
                          "removed_secrets": None, "scrubbed": None, "undone": e["info"].get("state") == "undone"})
        st = self.status or {}
        ctx = {"app": APP, "progress": self.rig.get("progress"), "motor": self.rig.get("motor"),
               "camera": self.rig.get("camera"), "logs": logs, "cards": cards,
               "machine": {"state": self.machine_state, "url": self.machine, "tried": self.tried,
                           "phase": st.get("phase"), "software": st.get("software"),
                           "video": self.video.get("state"), "video_error": self.video.get("error")},
               "laptop": {"wifi": [{k: i.get(k) for k in ("state", "ssid")} for i in frig.wlan_interfaces()],
                          "joined_by_app": self.rig.get("joined")}}
        return fhelp.build_report(ctx, secrets_)

    # ----- what the page shows -----
    def health(self):
        with self.lock:
            det, mode, tid = self.det, self.mode, self.trial_id
        lost = self.last_frame_mono is None or time.monotonic() - self.last_frame_mono > 0.5
        if mode == "off":
            return {"state": "off", "note": "detection is off (paused): turn it on here or on the machine's page",
                    "box": self.box,
                    "box_source": "operator" if self.box else None}
        if self.machine is None:
            return {"state": "no machine", "note": "looking for the machine", "box": self.box,
                    "box_source": "operator" if self.box else None}
        if lost:
            return {"state": "lost video", "note": "detector lost video: " + (self.video.get("error") or "no camera picture"),
                    "box": self.box, "box_source": "operator" if self.box else None}
        de = self.det_error
        if de and time.monotonic() - de["t"] < 3.0:
            stopped = self.det_error_stop is not None and self.det_error_stop == tid
            return {"state": "detector error", "note": "detector error, restarting it" + (
                    ": the drum was stopped" if stopped else "") + " (" + de["msg"][:80] + ")",
                    "box": None, "box_source": "presence" if self.kind == "presence" else None}
        if self.kind == "presence":
            if self.pres is None:
                return {"state": "no object", "note": "starting the frog watcher", "box": None,
                        "box_source": "presence"}
            return self.pres.health()
        if not tid or det is None:
            return {"state": "ready", "note": "ready: starts with the next trial", "box": self.box,
                    "box_source": "operator" if self.box else None}
        h = det.health()
        return h

    def state(self):
        st = self.status or {}
        h = self.health()
        with self.lock:
            hist = list(self.hist)
            slip = None if self.slip is None else {k: v for k, v in self.slip.items() if k not in ("k",)}
            det = self.det
        tl = st.get("trial_lab") or {}
        pres = self.pres
        return {"app": APP, "mode": self.mode, "kind": self.kind, "op_box": self.box,
                "presence": None if pres is None else {
                    "state": pres.state, "note": pres.note, "score": pres.score, "turning": pres.turning,
                    "fired": None if pres.fired is None else dict(pres.fired), "box": pres.box_norm(),
                    "auto_lock": pres.p["auto_lock"]},
                "machine": {"state": self.machine_state, "url": self.machine, "tried": self.tried,
                            "typed": self.typed},
                "status": {"trial_id": st.get("trial_id"), "phase": st.get("phase"), "rpm_cmd": st.get("rpm_cmd"),
                           "rpm_encoder": st.get("rpm_encoder"), "dry_run": st.get("dry_run"),
                           "trial_name": self.trial_name or tl.get("name"), "host": st.get("host"),
                           "detector_seen_by_machine": (st.get("detector") or {}).get("connected")},
                "video": dict(self.video, decoder_dropped=self.decoder_dropped,
                              age_s=None if self.last_frame_mono is None else round(time.monotonic() - self.last_frame_mono, 2)),
                "detector": h, "fired": None if det is None or det.fired is None else dict(det.fired),
                "score": None if det is None or det.last.get("score") is None else round(det.last["score"], 3),
                "hist": hist, "slip": slip, "uploads": self.uploads[-3:], "heartbeats_ok": self.heartbeats_ok,
                "presence_preset": self.s.d.get("presence_preset"),
                "cards": [{k: e.get(k) for k in ("path", "info", "summary", "message", "busy")}
                          for e in list(self.cards.values())],
                "setup": {"progress": self.rig.get("progress"), "joined": self.rig.get("joined"),
                          "motor_way": ((self.rig.get("motor") or {}).get("link") or {}).get("way_name")}}


# ------------------------------------------------------------------------------------------------------------------
# The local page (127.0.0.1 only)
# ------------------------------------------------------------------------------------------------------------------
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


class JpegMaker:
    """Upright JPEG of the newest picture, in colour when the colour planes are given (grey otherwise)."""

    def __init__(self, rotate=180):
        import av
        import numpy as np
        self.av, self.np, self.rotate, self.enc = av, np, rotate, None
        self.n = 0

    def make(self, grey, uv=None):
        np = self.np
        g = grey[::-1, ::-1] if self.rotate == 180 else grey
        h, w = g.shape
        if uv is not None and h % 2 == 0 and w % 2 == 0 and uv[0].shape == (h // 2, w // 2):
            u, v = (c[::-1, ::-1] if self.rotate == 180 else c for c in uv)
            f = self.av.VideoFrame.from_ndarray(np.concatenate([np.ascontiguousarray(g), np.ascontiguousarray(u)
                                                                .reshape(h // 4, w), np.ascontiguousarray(v)
                                                                .reshape(h // 4, w)]), format="yuv420p")
            f = f.reformat(format="yuvj420p")
        else:
            f = None
        if self.enc is None or (self.enc.width, self.enc.height) != (w, h):
            self.enc = self.av.CodecContext.create("mjpeg", "w")
            self.enc.width, self.enc.height, self.enc.pix_fmt = w, h, "yuvj420p"
            self.enc.time_base = fractions.Fraction(1, 30)
            self.enc.bit_rate = 4_000_000
            self.enc.options = {"qmin": "3", "qmax": "9"}
        if f is None:
            f = self.av.VideoFrame.from_ndarray(np.ascontiguousarray(g), format="gray").reformat(format="yuvj420p")
        f.pts = self.n
        self.n += 1
        pk = self.enc.encode(f)
        return bytes(pk[0]) if pk else None


def make_page_server(core, port, host="127.0.0.1"):
    wd = web_dir()
    sprite = sprite_path()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *a):
            pass

        def _ok_host(self):
            h = (self.headers.get("Host") or "").split(":")[0]
            return h in ("127.0.0.1", "localhost")

        def _send(self, code, ctype, b):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _json(self, obj, code=200):
            self._send(code, "application/json", json.dumps(obj).encode())

        def do_GET(self):
            if not self._ok_host():
                return self._json({"error": "use http://127.0.0.1"}, 403)
            path = self.path.split("?")[0]
            if path == "/api/state":
                return self._json(core.state())
            if path == "/api/ping":
                return self._json({"app": APP, "ok": True})
            if path == "/api/help/report":
                return self._json({"ok": True, "report": core.help_report()})
            if path == "/live.mjpg":
                return self._mjpeg()
            if path == "/vendor/sprite.svg" and sprite:
                with open(sprite, "rb") as f:
                    return self._send(200, TYPES[".svg"], f.read())
            rel = "index.html" if path == "/" else path.lstrip("/")
            full = os.path.realpath(os.path.join(wd, rel))
            ctype = TYPES.get(os.path.splitext(full)[1])
            if ctype and full.startswith(os.path.realpath(wd) + os.sep) and os.path.isfile(full):
                with open(full, "rb") as f:
                    return self._send(200, ctype, f.read())
            self._json({"error": "not found"}, 404)

        def _mjpeg(self):
            jm = JpegMaker(core.params["rotate"])
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last, t_last = -1, 0.0
            try:
                while not core.stop_ev.is_set():
                    with core.pcond:
                        core.pcond.wait_for(lambda: core.preview_seq != last or core.stop_ev.is_set(), timeout=5.0)
                        pv, seq = core.preview, core.preview_seq
                    if pv is None or seq == last:
                        continue
                    last = seq
                    if time.monotonic() - t_last < 1 / 15.0:      # 15 pictures a second is plenty to aim the box
                        continue
                    t_last = time.monotonic()
                    jpg = jm.make(pv[0], pv[2] if len(pv) > 2 else None)
                    if jpg:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg))
                        self.wfile.write(jpg + b"\r\n")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def do_POST(self):
            if not self._ok_host():
                return self._json({"ok": False, "error": "use http://127.0.0.1"}, 403)
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._json({"ok": False, "error": "cross-origin request"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._json({"ok": False, "error": "bad json"}, 400)
            path = self.path.split("?")[0]
            try:
                if path == "/api/mode":
                    core.set_mode(body.get("mode"))
                elif path == "/api/kind":
                    core.set_kind(body.get("kind"))
                elif path == "/api/lock":
                    core.lock_on()
                elif path == "/api/box":
                    core.set_box(body.get("box"))
                elif path == "/api/address":
                    core.set_address(body.get("address"))
                elif path == "/api/retry":
                    core.set_address(core.typed or core.s.d.get("address") or CANDIDATES[0])
                elif path in ("/api/card/prepare", "/api/card/redo", "/api/card/undo"):
                    drive = body.get("path")
                    if drive not in core.cards:
                        raise ValueError("that card is not in the laptop any more")
                    e = core.card_action(path.rsplit("/", 1)[1], drive, confirm=bool(body.get("confirm")))
                    return self._json({"ok": True, "card": e, "state": core.state()})
                elif path == "/api/help/copy":
                    text = core.help_report()
                    ok = copy_to_clipboard(text)
                    return self._json({"ok": ok, "chars": len(text),
                                       "error": "" if ok else "could not reach the clipboard"})
                elif path == "/api/quit":
                    self._json({"ok": True})
                    threading.Timer(0.3, core.stop).start()
                    return
                else:
                    return self._json({"ok": False, "error": "not found"}, 404)
            except (ValueError, RuntimeError) as e:
                return self._json({"ok": False, "error": str(e)}, 409)
            self._json({"ok": True, "state": core.state()})

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    return srv


def copy_to_clipboard(text):
    """Put text on this computer's clipboard (Windows clip, macOS pbcopy). True when it worked."""
    import subprocess
    try:
        if sys.platform.startswith("win"):
            r = subprocess.run(["clip"], input=text.encode("utf-16"), timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif sys.platform == "darwin":
            r = subprocess.run(["pbcopy"], input=text.encode(), timeout=10)
        else:
            r = subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def card_cli(a, log):
    """--prepare-card / --undo-card: the card setup without the page (the Windows build check, a helper)."""
    path = a.prepare_card or a.undo_card
    data_dir = a.data_dir or os.path.dirname(a.settings or settings_path())
    try:
        if a.undo_card:
            rec = fcard.undo_card(path, log=log)
        else:
            rec = fcard.prepare_card(path, role=a.role, confirm=a.yes, data_dir=data_dir,
                                     known_macs=frig.laptop_macs(), log=log)
    except fcard.CardError as e:
        log("NOT CHANGED: %s" % e)
        return 2
    info = fcard.inspect_card(path)
    log("card: %s" % fcard.card_summary(info))
    log("setup %s, role %s, state %s, files written %d, old secret files removed %s" % (
        rec["setup_id"], rec["role"], info["state"], len(rec.get("written") or []),
        ", ".join(rec.get("removed_secrets") or []) or "none"))
    return 0


def already_running(port):
    try:
        code, j = http_json("http://127.0.0.1:%d/api/ping" % port, timeout=1.0)
        return code == 200 and str(j.get("app", "")).startswith("froggy-detector")
    except Exception:
        return False


# ------------------------------------------------------------------------------------------------------------------
# Self-test: the bundled clip through a fake machine, headless
# ------------------------------------------------------------------------------------------------------------------
class FakeMachine:
    """Just enough of froggy_motor.py for the self-test: status with a running trial, the camera hub's framed
    stream of a bundled clip at camera speed, and the detector endpoints."""

    def __init__(self, clip, truth):
        self.clip, self.truth = clip, truth
        self.trial_id = "20261204T120000.000Z-abc123"
        self.running = False
        self.start_epoch = None
        self.slips, self.beats, self.traces = [], [], []
        self.lock = threading.Lock()
        self.streamed = threading.Event()
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path.startswith("/api/status"):
                    return self._json({"phase": "accel" if me.running else "idle", "rpm_cmd": 120.0 if me.running else 0.0,
                                       "trial_id": me.trial_id if me.running else None, "cam_port": me.cam_port,
                                       "dry_run": True, "detector": {"connected": bool(me.beats)}})
                if self.path.startswith("/api/trials/current"):
                    return self._json({"meta": {"id": me.trial_id, "start_epoch": me.start_epoch}} if me.running else None)
                if self.path.startswith("/stream.h264"):
                    return me.serve_stream(self)
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                with me.lock:
                    if self.path == "/api/lab/slip":
                        me.slips.append((time.time(), body))
                        return self._json({"ok": True, "auto_slip": {"acted": body.get("mode") == "active", "rpm": 120.0}})
                    if self.path == "/api/detector/heartbeat":
                        me.beats.append(body)
                        return self._json({"ok": True})
                    if self.path == "/api/detector/trace":
                        if me.running:
                            return self._json({"ok": False, "error": "trial still running"}, 409)
                        me.traces.append(body)
                        return self._json({"ok": True})
                self._json({"error": "not found"}, 404)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.cam_port = self.srv.server_address[1]

    def serve_stream(self, h):
        h.send_response(200)
        h.send_header("Content-Type", "application/x-froggy-h264")
        h.end_headers()
        timing = dict((int(s), float(t)) for s, t in (self.truth.get("timing") or []))
        t0 = time.time() + 0.2
        self.start_epoch = t0 - 0.1
        self.running = True
        try:
            for payload, t, seq, key in fs.file_pictures(self.clip, self.truth.get("fps", 30.0)):
                when = t0 + timing.get(seq, t)
                d = when - time.time()
                if d > 0:
                    time.sleep(d)
                h.wfile.write(fs.frg_pack(payload, when, seq, fs.FRG_KEY if key else 0))
                h.wfile.flush()
            time.sleep(0.3)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.streamed.set()
        time.sleep(30)            # keep the connection open: the app must not see a new stream

    def start(self):
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def self_test(log):
    """Exit status 0 when: the slip on the bundled clip is reported within 5 frames of its true start in active
    mode, heartbeats reach the machine, the trace is uploaded after the trial, and the local page serves."""
    try:
        import numpy  # noqa: F401
        import av  # noqa: F401
    except ImportError as e:
        log("FAIL: %s" % e)
        return 1
    clip = os.path.join(BUNDLE, "selftest", "selftest_slip.h264")
    if not os.path.isfile(clip):
        clip = os.path.join(HERE, "selftest", "selftest_slip.h264")
    truth = fs.load_sidecar(clip)
    if not truth:
        log("FAIL: bundled clip missing: %s" % clip)
        return 1
    fake = FakeMachine(clip, truth)
    fake.start()
    st = Settings(None)
    st.d["mode"] = "active"
    core = Core(st, log=lambda m: log("  app: " + m))
    core.set_address("http://127.0.0.1:%d" % fake.port)
    core.search = False                      # the fake machine only, never a real one on the network
    srv = make_page_server(core, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    page_port = srv.server_address[1]
    core.start()
    t_end = time.time() + 25.0
    ok = True
    while time.time() < t_end and not fake.streamed.is_set():
        time.sleep(0.1)
    time.sleep(0.5)
    fake.running = False                     # the trial ends: the app must upload its trace
    t_up = time.time() + 8.0
    while time.time() < t_up and not fake.traces:
        time.sleep(0.1)
    lines = []
    if not fake.slips:
        lines.append("FAIL: no slip reported (detector: %s)" % core.health().get("note"))
        ok = False
    else:
        t_post, body = fake.slips[0]
        late = body["fire_frame"] - truth["slip_frame"]
        good = 0 <= late <= 5 and body["mode"] == "active" and body["source"] == "auto"
        ok &= good
        lines.append("%s: slip reported, true start frame %d, fired at frame %d (%+d frames), movement began at "
                     "frame %d, reason %s, mode %s" % ("PASS" if good else "FAIL", truth["slip_frame"], body["fire_frame"],
                                                       late, body["onset_frame"], body["reason"], body["mode"]))
        lag = t_post - body["fire_epoch"]
        lines.append("INFO: fire frame arrival to slip POST received: %.1f ms (decode + detect + local HTTP)" % (lag * 1000))
    n_slip = len(fake.slips)
    lines.append("%s: %d slip report(s) (exactly one expected)" % ("PASS" if n_slip == 1 else "FAIL", n_slip))
    ok &= n_slip == 1
    lines.append("%s: %d heartbeats received" % ("PASS" if len(fake.beats) >= 2 else "FAIL", len(fake.beats)))
    ok &= len(fake.beats) >= 2
    boxes = [b.get("box") for b in fake.beats if b.get("box") is not None]
    good = bool(boxes) and all(fs.valid_box(b) for b in boxes)
    lines.append("%s: heartbeats carry the frog box (%d of %d, last %s)" % (
        "PASS" if good else "FAIL", len(boxes), len(fake.beats), boxes[-1] if boxes else None))
    ok &= good
    dm = fs.drum_mask(dict(fs.DEFAULTS), (240, 320))
    good = dm is not None and dm.shape == (240, 320) and 0 < int(dm.sum()) < dm.size and \
        (not getattr(sys, "frozen", False) or os.path.abspath(fs.DRUM_MASK_AUTO).startswith(os.path.abspath(BUNDLE)))
    lines.append("%s: drum mask loaded (%s, %s drum pixels at 320 x 240)" % (
        "PASS" if good else "FAIL", fs.DRUM_MASK_AUTO, None if dm is None else int(dm.sum())))
    ok &= good
    if fake.traces:
        tr = fake.traces[0]["detector"]
        rows = len(tr.get("trace", {}).get("rows", []))
        good = rows > 50 and tr.get("fired") is not None
        lines.append("%s: trace uploaded after the trial (%d frames, box %s from %s, %.2f ms per frame)" % (
            "PASS" if good else "FAIL", rows, tr.get("box"), tr.get("box_source"), tr.get("proc_ms_mean") or 0))
        ok &= good
    else:
        lines.append("FAIL: no trace uploaded")
        ok = False
    try:
        with _no_proxy.open("http://127.0.0.1:%d/" % page_port, timeout=3) as r:
            html = r.read().decode("utf-8", "replace")
        code, stj = http_json("http://127.0.0.1:%d/api/state" % page_port, timeout=3)
        with _no_proxy.open("http://127.0.0.1:%d/vendor/sprite.svg" % page_port, timeout=3) as r:
            icons = r.read().count(b"<symbol")
        good = "Froggy" in html and code == 200 and stj.get("mode") == "active" and icons > 5
        lines.append("%s: local page served (%d bytes, %d icons) and /api/state answers" % (
            "PASS" if good else "FAIL", len(html), icons))
        ok &= good
    except Exception as e:
        lines.append("FAIL: local page: %s" % e)
        ok = False
    core.stop()
    srv.shutdown()
    for ln in lines:
        log(ln)
    log("SELF-TEST %s (%s, detector %s, numpy %s, PyAV %s)" % ("PASSED" if ok else "FAILED", APP, fs.VERSION,
                                                                numpy.__version__, av.__version__))
    return 0 if ok else 1


# ------------------------------------------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(prog="FroggyDetector", description="Froggy Turntable slip detector (laptop app)")
    ap.add_argument("--self-test", action="store_true", help="headless check on a bundled clip; exit 0 = pass")
    ap.add_argument("--address", default=None, help="machine address, e.g. 10.42.0.1 or froggy.local")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="local page port (default 7896)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    ap.add_argument("--no-search", action="store_true",
                    help="only ever use --address, never look for the machine elsewhere (froggy-sim's simulation)")
    ap.add_argument("--log", default=None, help="also write messages to this file")
    ap.add_argument("--settings", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--prepare-card", default=None, metavar="DRIVE",
                    help="card setup on this drive (a Froggy Pi's boot partition), then exit")
    ap.add_argument("--undo-card", default=None, metavar="DRIVE", help="undo a card setup the Pi has not run yet")
    ap.add_argument("--role", choices=("motor", "camera"), default=None,
                    help="with --prepare-card: refuse unless the card is this Pi's")
    ap.add_argument("--yes", action="store_true",
                    help="with --prepare-card: the card came out of the Froggy machine (needed without a Froggy mark)")
    ap.add_argument("--data-dir", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--help-report", action="store_true", help="print the help report (no secrets) and exit")
    ap.add_argument("--presence-preset", default=None, choices=sorted(fp.PRESETS),
                    help="Demo detector settings: lab (default) or demo-2026-12-09 (remembered)")
    a = ap.parse_args(argv)
    logf = None
    if a.log:
        logf = open(a.log, "a")

    def log(m):
        line = "%s %s" % (time.strftime("%H:%M:%S"), m)
        LOG_RING.append(line)
        del LOG_RING[:-400]
        if sys.stdout is not None:
            try:
                print(line, flush=True)
            except Exception:
                pass
        if logf:
            logf.write(line + "\n")
            logf.flush()

    if a.self_test:
        rc = self_test(log)
        if logf:
            logf.close()
        return rc
    if a.prepare_card or a.undo_card:
        rc = card_cli(a, log)
        if logf:
            logf.close()
        return rc
    if a.help_report:
        core = Core(Settings(a.settings or settings_path()), log)
        core.watch_cards = False
        core._candidates()
        print(core.help_report())
        return 0
    if already_running(a.port):            # double-clicked again: show the page of the one already running
        if not a.no_browser:
            webbrowser.open("http://127.0.0.1:%d/" % a.port)
        return 0
    s = Settings(a.settings or settings_path())
    if a.presence_preset:
        s.d["presence_preset"] = a.presence_preset
        s.save()
    core = Core(s, log)
    core.watch_cards = core.watch_rig = True
    if a.address:
        core.set_address(a.address)
        core.search = not a.no_search
    try:
        srv = make_page_server(core, a.port)
    except OSError:
        srv = make_page_server(core, 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    core.start()
    url = "http://127.0.0.1:%d/" % port
    log("Froggy Detector page: %s" % url)
    if not a.no_browser:
        webbrowser.open(url)
    try:
        while not core.stop_ev.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    core.stop()
    srv.shutdown()
    log("Froggy Detector stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
