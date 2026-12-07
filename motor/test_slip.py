"""Mac-side tests for the slip detector (froggy_slip.py), the motor program's detector endpoints and the laptop
app (app/froggy_detector_app.py). Run: python3 -m pytest -q test_slip.py (needs numpy and PyAV; the motor
program itself never does)."""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "app"))
import froggy_motor as fm  # noqa: E402
from test_motor import (LAB, SAMPLE_H264, _FakeZero, _get, _hub, _post, _saved,  # noqa: E402,F401
                        _trials_in_tmp, _wait)

np = pytest.importorskip("numpy")
pytest.importorskip("av")
import froggy_slip as fs  # noqa: E402
import froggy_detector_app as app  # noqa: E402

SLIP_DIR = os.path.join(HERE, "testdata", "slip")
CLIPS = ["slip_clean", "slip_creep", "slip_flyoff", "slip_flicker", "noslip_twitch", "noslip_flicker",
         "noslip_compress", "noslip_dropout", "noslip_empty"]


@pytest.fixture(scope="module")
def clips():
    """The synthetic H.264 set (made by tools/make_slip_clips.py if it is missing)."""
    if not all(os.path.exists(os.path.join(SLIP_DIR, c + ".h264")) for c in CLIPS):
        subprocess.run([sys.executable, os.path.join(HERE, "tools", "make_slip_clips.py"), "--out", SLIP_DIR],
                       check=True, timeout=600)
    return SLIP_DIR


def clip(name):
    return os.path.join(SLIP_DIR, name + ".h264")


# ---------------------------------------------------------------------------------------------------------------
# Detector, offline
# ---------------------------------------------------------------------------------------------------------------
def test_replay_suite_every_slip_within_5_frames_and_no_false_triggers(clips):
    r = subprocess.run([sys.executable, os.path.join(HERE, "tools", "slip_replay.py"), "--suite", clips],
                       capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("PASS") >= len(CLIPS)


@pytest.mark.parametrize("name", CLIPS)
def test_each_clip(clips, name):
    truth = fs.load_sidecar(clip(name))
    det = fs.run_file(clip(name), timing=truth.get("timing"))
    if truth["slip_frame"] is None:
        assert det.fired is None, det.fired
    else:
        assert det.fired is not None, det.health()
        late = det.fired["fire_seq"] - truth["slip_frame"]
        assert 0 <= late <= 5, late
        assert det.fired["onset_seq"] <= det.fired["fire_seq"]
    s = det.summary()
    sent = truth["frames"] - len(truth["dropped_frames"])
    assert sent - 15 <= s["frames"] <= sent      # after a hole the decoder waits for the next keyframe (max 15)
    assert len(s["trace"]["rows"]) == s["analysed"] and s["trace"]["columns"][:2] == ["t_s", "frame"]


def test_operator_box_always_wins(clips):
    truth = fs.load_sidecar(clip("slip_clean"))
    b = truth["frog_box"]
    for grow in (1.0, 1.5):                       # drawn snug, and drawn loose: shrunk to the frog either way
        w, h = b[2] * grow, b[3] * grow
        det = fs.run_file(clip("slip_clean"), box=[b[0] + b[2] / 2 - w / 2, b[1] + b[3] / 2 - h / 2, w, h])
        s = det.summary()
        assert s["box_source"] == "operator" and s["box"][2] < b[2]
        assert 0 <= det.fired["fire_seq"] - truth["slip_frame"] <= 5
    # a box on the empty drum, where automatic finding finds nothing: still never fires
    det = fs.run_file(clip("noslip_empty"), box=[0.55, 0.5, 0.25, 0.3])
    assert det.fired is None


def test_dropout_records_the_gap_and_never_fires(clips):
    truth = fs.load_sidecar(clip("noslip_dropout"))
    det = fs.run_file(clip("noslip_dropout"), timing=truth["timing"])
    assert det.fired is None and det.summary()["video_gaps"]


def test_settings_are_checked():
    with pytest.raises(KeyError):
        fs.merge_params({"no_such_setting": 1})
    assert fs.merge_params({"disp_frac": 0.2})["disp_frac"] == 0.2
    assert fs.valid_box([0.1, 0.1, 0.2, 0.2]) and not fs.valid_box([0.9, 0.9, 0.2, 0.2])
    assert not fs.valid_box("box") and not fs.valid_box([0.1, 0.1, 0, 0.2])


def test_framing_round_trip_and_decoder_resyncs_after_a_hole():
    import io
    pics = list(fs.pictures(fs.split_nals(open(SAMPLE_H264, "rb").read() + b"\x00\x00\x01")[0]))[:60]
    buf = io.BytesIO(b"".join(fs.frg_pack(p, 1.7e9 + i / 30.0, i, fs.FRG_KEY if k else 0)
                              for i, (p, k) in enumerate(pics)) + fs.frg_pack(b"", 1.7e9 + 3, 0, fs.FRG_KEEPALIVE))
    got = list(fs.frg_read(buf))
    assert len(got) == 61 and got[-1][3] & fs.FRG_KEEPALIVE and got[0][2] == 0
    dec = fs.H264Decoder(0.25)
    out = []
    for i, (p, t, seq, fl) in enumerate(got[:-1]):
        if 20 <= i < 24:                       # four pictures lost on the way
            continue
        out += dec.decode(p, t, seq, bool(fl & fs.FRG_KEY))
    assert out and out[0][0].shape == (480, 640)
    seqs = [s for _, _, s in out]
    assert seqs == sorted(seqs) and not set(range(20, 24)) & set(seqs)
    # nothing between the hole and the next keyframe is shown (no smeared pictures)
    keys = [i for i, (_, _, _, fl) in enumerate(got[:-1]) if fl & fs.FRG_KEY]
    nxt = min(k for k in keys if k >= 24)
    assert not set(range(24, nxt)) & set(seqs)


# ---------------------------------------------------------------------------------------------------------------
# The camera hub forwards the camera's own H.264 at /stream.h264
# ---------------------------------------------------------------------------------------------------------------
def test_hub_relays_framed_h264(tmp_path):
    z = _FakeZero()
    cam, _ = _hub(str(tmp_path), "tcp://127.0.0.1:%d" % z.port)
    srv = fm.make_camera_server(cam, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        _wait(lambda: cam.stats()["camera_found"], what="camera found")
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("GET", "/stream.h264")
        r = c.getresponse()
        assert r.status == 200 and r.getheader("Content-Type") == "application/x-froggy-h264"
        assert _wait(lambda: cam.stats()["h264_clients"] == 1, what="one app")
        dec = fs.H264Decoder(0.25)
        frames, first, lag = [], None, []
        for payload, epoch, seq, flags in fs.frg_read(r):
            if flags & fs.FRG_KEEPALIVE:
                continue
            if first is None:
                first = flags
            lag.append(time.time() - epoch)
            frames += dec.decode(payload, epoch, seq, bool(flags & fs.FRG_KEY))
            if len(frames) >= 45:
                break
        assert first & fs.FRG_KEY                  # an app always starts at a keyframe
        assert dec.errors == 0 and frames[0][0].shape == (480, 640)
        seqs = [s for _, _, s in frames]
        assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
        assert max(lag) < 0.25                     # stamped with the hub clock on arrival, forwarded at once
        r.close()
        c.close()
        _wait(lambda: cam.stats()["h264_clients"] == 0, what="app gone")
    finally:
        srv.shutdown()
        cam.stop()
        z.close()


def test_motor_program_needs_no_numpy_or_pyav():
    code = ("import sys; sys.modules['numpy'] = None; sys.modules['av'] = None; sys.modules['froggy_slip'] = None; "
            "import froggy_motor as fm; print(fm.DetectorLink().snapshot())")
    r = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "'connected': False" in r.stdout, r.stderr


# ---------------------------------------------------------------------------------------------------------------
# The motor program's side: heartbeat, auto slip, trace
# ---------------------------------------------------------------------------------------------------------------
class _Srv:
    """Dry-run motor program on the real clock with the fake encoder. cam_port: a camera hub to advertise."""

    def __init__(self, cam_port=None):
        cfg = fm.load_config("/nonexistent.toml")
        cfg["pins"]["ena"] = 24
        cfg["pins"]["enc_a"] = 5
        if cam_port:
            cfg.update(drum_camera_hub=True, cam_port=cam_port)
        self.cfg = cfg
        self.ctl = fm.Controller(cfg, fm.FakePi(cfg), out=lambda *a: None)
        self.srv = fm.make_server(self.ctl, "127.0.0.1", 0, True, log=lambda *a: None)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.stop = threading.Event()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.th = threading.Thread(target=self.ctl.serve, args=(self.stop,), daemon=True)
        self.th.start()

    def st(self):
        return json.loads(_get(self.base + "/api/status")[2])

    def wait(self, fn, timeout=10.0, what="condition"):
        t_end = time.time() + timeout
        while time.time() < t_end:
            if fn(self.st()):
                return
            time.sleep(0.05)
        raise AssertionError("timed out: " + what)

    def start_lab(self, rpm=120, accel_s=0.6):
        r = _post(self.base + "/api/speed", {"rpm": rpm, "accel_s": accel_s, "dir": "cw", "lab": LAB})
        assert r["ok"], r
        return self.st()["trial_id"]

    def epoch0(self):
        return json.loads(_get(self.base + "/api/trials/current")[2])["meta"]["start_epoch"]

    def beat(self, mode):
        return _post(self.base + "/api/detector/heartbeat", {"mode": mode, "app": "test", "video": True})

    def auto(self, tid, mode, onset, fire=None, **kw):
        body = {"source": "auto", "mode": mode, "trial_id": tid, "onset_epoch": onset, "fire_epoch": fire or onset,
                "onset_frame": 100, "fire_frame": 103, "disp_px": 9.0, "thr_px": 4.0, "score": 0.7,
                "reason": "moved"}
        body.update(kw)
        return _post(self.base + "/api/lab/slip", body)

    def close(self):
        self.stop.set()
        self.th.join(2)
        self.srv.shutdown()
        self.ctl.shutdown()


@pytest.fixture
def srv(_trials_in_tmp):
    s = _Srv()
    yield s
    s.close()


def test_shadow_auto_slip_is_recorded_and_never_stops_then_manual_still_works(srv, _trials_in_tmp):
    s = srv
    assert s.beat("shadow")["ok"]
    tid = s.start_lab()
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    time.sleep(0.6)                                       # well into the hold: the slip frame is at full speed
    s.beat("shadow")
    assert s.st()["detector"]["connected"] and s.st()["detector"]["mode"] == "shadow"
    r = s.auto(tid, "shadow", time.time() - 0.2)
    assert r["ok"], r
    a = r["auto_slip"]
    assert a["acted"] is False and a["mode"] == "shadow" and abs(a["rpm"] - 120) < 6 and a["phase"] == "hold"
    time.sleep(0.5)
    st = s.st()
    assert st["phase"] == "hold" and st["rpm_cmd"] > 100 and st["trial_id"] == tid       # still running
    assert st["detector"]["auto_slip"]["mode"] == "shadow"
    # a second report for the same trial is refused
    assert not s.auto(tid, "shadow", time.time())["ok"]
    s.beat("shadow")
    r = _post(s.base + "/api/lab/slip")                      # the operator's MARK SLIP
    assert r["ok"] and r["slip"]["slip_source"] == "encoder" and not r["slip"]["after_auto"]
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped by MARK SLIP")
    rec = _saved(_trials_in_tmp, tid)
    lab, m = rec["meta"]["lab"], rec["meta"]
    assert m["auto_slip"]["mode"] == "shadow" and not m["auto_slip"]["acted"]
    assert lab["auto_slip_rpm"] == a["rpm"] and lab["manual_slip_rpm"] is not None
    assert lab["slip_source"] == "encoder" and lab["slip_rpm"] == lab["manual_slip_rpm"]
    assert m["detector"]["connected_fraction"] > 0.5 and m["detector"]["modes"].get("shadow", 0) > 0
    assert any(e["kind"] == "auto_slip" for e in rec["events"])
    # spreadsheet columns
    row = [x for x in fm.lab_rows(s.ctl.trials) if x["trial_id"] == tid][0]
    assert row["auto_slip_mode"] == "shadow" and row["auto_slip_acted"] is False
    assert row["manual_slip_rpm"] == lab["manual_slip_rpm"] and row["detector_connected_fraction"] > 0.5
    csv_text = fm.lab_csv([row])
    assert "auto_slip_t_s" in csv_text.splitlines()[0] and "manual_slip_rpm" in csv_text.splitlines()[0]
    one = fm.trial_csv(rec)
    assert "# auto_slip.rpm" in one and "# detector.connected_fraction" in one


def test_active_auto_slip_stops_in_hold_and_manual_is_kept_apart(srv, _trials_in_tmp):
    s = srv
    s.beat("active")
    tid = s.start_lab()
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    r = s.auto(tid, "active", time.time() - 0.1)
    assert r["ok"] and r["auto_slip"]["acted"] is True
    st = s.st()
    assert st["phase"] == "stopping" and st["trial_lab"]["slip_source"] == "auto"
    assert st["detector"]["auto_slip"]["acted"]
    r = _post(s.base + "/api/lab/slip")                      # pressed late: stored, no second deceleration
    assert r["ok"] and r["slip"]["after_auto"] and s.st()["phase"] == "stopping"
    assert not _post(s.base + "/api/lab/slip")["ok"]         # but only once
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped")
    rec = _saved(_trials_in_tmp, tid)
    lab = rec["meta"]["lab"]
    assert lab["slip_source"] == "auto" and lab["slip_rpm"] == lab["auto_slip_rpm"] and lab["outcome"] == "slipped"
    assert lab["manual_slip_rpm"] is not None and lab["manual_slip_t_s"] > lab["slip_t_s"]
    stop = [e for e in rec["events"] if e["kind"] == "stop"][0]
    assert stop["source"] == "auto slip"


def test_active_auto_slip_does_nothing_outside_accel_and_hold(srv, _trials_in_tmp):
    s = srv
    tid = s.start_lab()
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    assert _post(s.base + "/api/stop")["ok"]
    s.wait(lambda st: st["phase"] == "stopping", what="stopping")
    r = s.auto(tid, "active", time.time())
    assert r["ok"] and r["auto_slip"]["acted"] is False and r["auto_slip"]["phase"] == "stopping"
    s.wait(lambda st: st["trial_id"] is None, what="at rest")
    # no trial running: refused, nothing moves
    r = s.auto(tid, "active", time.time())
    assert not r["ok"] and "not running" in r["error"]
    assert s.st()["rpm_cmd"] == 0


def test_auto_slip_speed_comes_from_the_frame_time_not_the_arrival(srv):
    s = srv
    tid = s.start_lab(rpm=120, accel_s=3.0)              # 40 rpm per second
    e0 = s.epoch0()
    s.wait(lambda st: st["rpm_cmd"] > 100, what="near the top")
    r = s.auto(tid, "shadow", e0 + 1.0, e0 + 1.1)
    a = r["auto_slip"]
    assert r["ok"] and abs(a["t_s"] - 1.0) < 0.01 and abs(a["rpm"] - 40) < 8, a
    assert "sample history" in a["rpm_source"] and a["delay_s"] > 1.0
    assert _post(s.base + "/api/stop")["ok"]


def test_detector_lost_mid_trial_never_stops_the_motor(srv, monkeypatch):
    s = srv
    monkeypatch.setattr(fm.DetectorLink, "TIMEOUT_S", 0.6)
    s.beat("active")
    tid = s.start_lab()
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    s.beat("active")
    assert s.st()["detector"]["connected"]
    time.sleep(1.2)                                       # the app died: no heartbeat
    st = s.st()
    assert not st["detector"]["connected"] and st["detector"]["lost_in_trial"]
    assert st["phase"] == "hold" and st["rpm_cmd"] > 100 and st["trial_id"] == tid
    assert _post(s.base + "/api/stop")["ok"]


def test_detector_requests_are_checked(srv):
    s = srv
    assert not s.beat("turbo")["ok"]
    tid = s.start_lab()
    assert not s.auto(tid, "off", time.time())["ok"]
    assert "trial_id" in s.auto("nope", "active", time.time())["error"]
    assert "epoch" in s.auto(tid, "active", 12.0)["error"]
    assert not s.auto(fm.new_trial_id(), "active", time.time())["ok"]
    st = s.st()
    assert st["trial_id"] == tid and st["trial_lab"].get("auto_slip_rpm") is None and st["phase"] in ("accel", "hold")
    # cross-origin pages cannot send a slip
    req = urllib.request.Request(s.base + "/api/lab/slip", method="POST", data=json.dumps(
        {"source": "auto", "mode": "active", "trial_id": tid, "onset_epoch": time.time(),
         "fire_epoch": time.time()}).encode(), headers={"Content-Type": "application/json",
                                                         "Origin": "http://evil.example"})
    try:
        urllib.request.urlopen(req, timeout=5)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    assert code == 403
    assert s.st()["phase"] != "stopping"
    assert _post(s.base + "/api/stop")["ok"]


def test_page_mode_request_reaches_a_running_app(srv, _trials_in_tmp):
    """2026-12-06: Off / Shadow / Active on the page. POST /api/detector/mode stores the request, the app's heartbeat
    reply carries it, the app switches and its next heartbeat confirms it (status shows the app's mode, the request is
    gone). Refused when no app is connected. Changing the mode during a trial never moves the motor."""
    s = srv
    r = _post(s.base + "/api/detector/mode", {"mode": "active"})
    assert not r["ok"] and "not running" in r["error"]                 # no detector app: nothing to switch
    assert not _post(s.base + "/api/detector/mode", {"mode": "turbo"})["ok"]
    core = app.Core(app.Settings(None), log=lambda m: None)
    core.set_address(s.base)
    core.search = False                                                  # this server only, never a real machine
    assert core._candidates() == [s.base]
    core.start()
    try:
        s.wait(lambda st: st["detector"].get("connected") and st["detector"].get("remote"), what="app connected")
        assert s.st()["detector"]["mode"] == "shadow" and s.st()["detector"]["request"] is None
        for want in ("active", "off", "shadow"):
            t0 = time.time()
            r = _post(s.base + "/api/detector/mode", {"mode": want})
            assert r["ok"] and r["request"]["mode"] == want, r
            s.wait(lambda st: st["detector"].get("mode") == want and st["detector"].get("request") is None,
                   timeout=5, what="app confirms %s" % want)
            assert core.mode == want and time.time() - t0 < 3.0
        # during a running trial: the mode follows, the motor does not
        tid = s.start_lab()
        s.wait(lambda st: st["phase"] == "hold", what="hold")
        for want in ("active", "off", "shadow"):
            assert _post(s.base + "/api/detector/mode", {"mode": want})["ok"]
            s.wait(lambda st: st["detector"].get("mode") == want, timeout=5, what=want)
            st = s.st()
            assert st["phase"] == "hold" and abs(st["rpm_cmd"] - 120) < 1 and st["trial_id"] == tid
        assert [m for _, m in core.trial_modes][-3:] == ["active", "off", "shadow"]
        assert _post(s.base + "/api/stop")["ok"]
    finally:
        core.stop()


def test_mode_request_old_and_new_app_and_server_mix(srv):
    """An old app (no remote_mode in its heartbeat) keeps working with the new server: the page's request is refused
    with a reason and its mode stays the truth. A new app with an old server (no request in the reply) never changes
    its mode. A request is carried out once, and a request nobody confirms runs out."""
    s = srv
    assert s.beat("shadow")["ok"]                                        # the old app's heartbeat
    st = s.st()["detector"]
    assert st["connected"] and st["remote"] is False and st["mode"] == "shadow"
    r = _post(s.base + "/api/detector/mode", {"mode": "active"})
    assert not r["ok"] and "too old" in r["error"]
    assert s.st()["detector"]["mode"] == "shadow" and s.st()["detector"]["request"] is None
    core = app.Core(app.Settings(None), log=lambda m: None)              # the new app against an old reply
    assert core.remote_request(None) is False and core.remote_request({}) is False
    assert core.remote_request({"mode": "turbo", "seq": 5}) is False and core.remote_request({"mode": "off", "seq": True}) is False
    assert core.mode == "shadow"
    assert core.remote_request({"mode": "off", "seq": 7}) is True and core.mode == "off"
    core.set_mode("active")                                              # changed in the app's own page afterwards
    assert core.remote_request({"mode": "off", "seq": 7}) is False and core.mode == "active"   # not carried out twice
    now = [50.0]
    link = fm.DetectorLink(clock=lambda: now[0])
    link.beat({"mode": "off", "remote_mode": True})
    req = link.request("active")
    assert link.beat({"mode": "off", "remote_mode": True}) == req      # until confirmed, every reply carries it
    assert link.snapshot()["request"]["mode"] == "active"
    assert link.beat({"mode": "active", "remote_mode": True, "request_seq": req["seq"]}) is None
    assert link.snapshot()["request"] is None and link.snapshot()["mode"] == "active"
    req2 = link.request("shadow")
    assert req2["seq"] > req["seq"]
    now[0] += 2.0
    link.beat({"mode": "active", "remote_mode": True})
    now[0] += fm.DetectorLink.REQUEST_S
    link.beat({"mode": "active", "remote_mode": True})
    assert link.snapshot()["request"] is None                           # nobody confirmed it: it ran out
    json.dumps(link.snapshot())


def test_mode_request_needs_the_pin_like_start_and_never_a_start_token(_trials_in_tmp):
    """With a control PIN, the page's mode buttons need it (as START does) but never a start token, also on a
    --locked server (it can only stop the drum); heartbeats stay open."""
    cfg = fm.load_config("/nonexistent.toml")
    ctl = fm.Controller(cfg, fm.FakePi(cfg), out=lambda *a: None)
    ctl.locked = True
    srv = fm.make_server(ctl, "127.0.0.1", 0, True, log=lambda *a: None, pin_gate=fm.PinGate("8642"))
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert _post(base + "/api/detector/heartbeat", {"mode": "shadow", "remote_mode": True})["ok"]
        r = _post(base + "/api/detector/mode", {"mode": "off"})
        assert not r["ok"] and r.get("pin_required")
        req = urllib.request.Request(base + "/api/pin", data=json.dumps({"pin": "8642"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as rr:
            cookie = rr.headers.get("Set-Cookie").split(";")[0]
        for want in ("off", "active", "shadow"):
            req = urllib.request.Request(base + "/api/detector/mode", data=json.dumps({"mode": want}).encode(),
                                         headers={"Content-Type": "application/json", "Cookie": cookie})
            with urllib.request.urlopen(req, timeout=5) as rr:
                j = json.loads(rr.read())
            assert j["ok"] and j["request"]["mode"] == want
    finally:
        srv.shutdown()
        ctl.shutdown()


def test_trace_upload_after_the_trial(srv, _trials_in_tmp, monkeypatch):
    s = srv
    tid = s.start_lab()
    det = {"version": fs.VERSION, "fired": None, "trace": {"columns": ["t_s"], "rows": [[0.0]]}}
    r = _post(s.base + "/api/detector/trace", {"trial_id": tid, "detector": det})
    assert not r["ok"] and "still running" in r["error"]
    assert _post(s.base + "/api/stop")["ok"]
    s.wait(lambda st: st["trial_id"] is None, what="at rest")
    _saved(_trials_in_tmp, tid)
    assert _post(s.base + "/api/detector/trace", {"trial_id": tid, "detector": det})["ok"]
    assert _saved(_trials_in_tmp, tid)["detector_trace"]["version"] == fs.VERSION
    assert not _post(s.base + "/api/detector/trace", {"trial_id": fm.new_trial_id(), "detector": det})["ok"]
    monkeypatch.setattr(fm, "DETECTOR_TRACE_MAX_BYTES", 50)
    assert not _post(s.base + "/api/detector/trace", {"trial_id": tid, "detector": det})["ok"]


# ---------------------------------------------------------------------------------------------------------------
# The laptop app against the dry-run motor program and a camera hub playing a clip
# ---------------------------------------------------------------------------------------------------------------
class _ClipHub:
    """/stream.h264 like the camera hub: keep-alives until go is set, then the clip at camera speed."""

    def __init__(self, path):
        self.path, self.go = path, threading.Event()
        self.sent = {}
        me = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def do_GET(self):
                if not self.path.startswith("/stream.h264"):
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/x-froggy-h264")
                self.end_headers()
                try:
                    while not me.go.wait(0.5):
                        self.wfile.write(fs.frg_pack(b"", time.time(), 0, fs.FRG_KEEPALIVE))
                    t0 = time.time()
                    for payload, t, seq, key in fs.file_pictures(me.path):
                        d = t0 + t - time.time()
                        if d > 0:
                            time.sleep(d)
                        me.sent[seq] = time.time()
                        self.wfile.write(fs.frg_pack(payload, me.sent[seq], seq, fs.FRG_KEY if key else 0))
                    while True:
                        time.sleep(0.5)
                        self.wfile.write(fs.frg_pack(b"", time.time(), 0, fs.FRG_KEEPALIVE))
                except OSError:
                    pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


def test_app_end_to_end_active_mode(clips, _trials_in_tmp, monkeypatch, tmp_path):
    monkeypatch.setenv("FROGGY_CAM_HUB", "1")
    hub = _ClipHub(clip("slip_clean"))
    s = _Srv(cam_port=hub.port)
    st = app.Settings(str(tmp_path / "settings.json"))
    st.d["mode"] = "active"
    core = app.Core(st, log=lambda m: None)
    page = app.make_page_server(core, 0)
    threading.Thread(target=page.serve_forever, daemon=True).start()
    pbase = "http://127.0.0.1:%d" % page.server_address[1]
    try:
        core.set_address(s.base)
        core.search = False                     # this server only, never a real machine
        core.start()
        _wait(lambda: core.machine == s.base and core.video["state"] in ("connecting", "live", "lost")
              and s.st()["detector"]["connected"], what="app found the machine")
        assert json.load(open(tmp_path / "settings.json"))["address"] == s.base     # remembered
        # the page: mode, box and address go through the app, never to the motor
        assert app.http_json(pbase + "/api/box", {"box": [0.9, 0.9, 0.5, 0.5]})[0] == 409
        assert app.http_json(pbase + "/api/mode", {"mode": "turbo"})[0] == 409
        code, j = app.http_json(pbase + "/api/state")
        assert code == 200 and j["mode"] == "active" and j["machine"]["state"] == "found"
        tid = s.start_lab()
        _wait(lambda: core.trial_id == tid, what="app saw the trial")
        assert app.http_json(pbase + "/api/box", {"box": [0.5, 0.5, 0.2, 0.2]})[0] == 409    # locked in a trial
        s.wait(lambda x: x["phase"] == "hold", what="hold")
        hub.go.set()
        s.wait(lambda x: x["detector"].get("auto_slip") is not None, timeout=15, what="auto slip")
        a = s.st()["detector"]["auto_slip"]
        assert a["acted"] and a["mode"] == "active" and 0 <= a["fire_frame"] - 100 <= 5
        assert a["delay_s"] < 0.5                           # hub stamp to arrival at the motor program
        assert s.st()["phase"] == "stopping"
        assert core.state()["slip"]["sent"] and core.state()["slip"]["reply"]["acted"]
        s.wait(lambda x: x["trial_id"] is None, what="at rest")
        _wait(lambda: core.uploads and core.uploads[-1]["ok"], timeout=15, what="trace uploaded")
        rec = _saved(_trials_in_tmp, tid)
        dt = rec["detector_trace"]
        assert dt["trial_id"] == tid and dt["fired"]["fire_seq"] == a["fire_frame"]
        assert abs(dt["fired"]["onset_t"] - a["t_s"]) < 0.01           # both on the trial clock
        assert len(dt["trace"]["rows"]) > 100 and dt["mode_changes"][0][1] == "active"
        assert rec["meta"]["detector"]["connected_fraction"] > 0.8
        # the page's picture
        r = urllib.request.urlopen(pbase + "/live.mjpg", timeout=5)
        assert r.headers["Content-Type"].startswith("multipart/x-mixed-replace")
        r.close()
    finally:
        core.stop()
        page.shutdown()
        hub.srv.shutdown()
        s.close()


def test_app_says_when_it_cannot_find_the_machine(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "CANDIDATES", ["http://127.0.0.1:9"])
    core = app.Core(app.Settings(None), log=lambda m: None)
    core.start()
    try:
        _wait(lambda: core.machine_state == "not found", what="not found")
        st = core.state()
        assert st["machine"]["tried"] == ["http://127.0.0.1:9"] and st["detector"]["state"] == "no machine"
        with pytest.raises(ValueError):
            core.set_address("   ")
        core.set_address("froggy.local:7895")
        assert core.typed == "http://froggy.local:7895"
    finally:
        core.stop()


def test_app_self_test_passes():
    r = subprocess.run([sys.executable, os.path.join(HERE, "app", "froggy_detector_app.py"), "--self-test"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "SELF-TEST PASSED" in r.stdout, r.stdout + r.stderr


def test_presence_gone_manual_records_only_auto_stops_and_demo_start_needs_present(srv, _trials_in_tmp):
    """2026-12-07, the Demo's server side: an object GONE report (detector "presence") in Manual (wire "shadow") is
    only recorded; in Auto (wire "active", what Demo uses) it stops the drum like a slip stop, recorded as presence.
    A Demo START (demo: true) is refused unless the app reports Presence, Auto, live video and PRESENT; the trial is
    then marked demo."""
    s = srv
    # Manual: recorded, the drum keeps going
    tid = s.start_lab()
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    s.beat("shadow")
    r = s.auto(tid, "shadow", time.time() - 0.1, reason="object gone", detector="presence")
    assert r["ok"] and r["auto_slip"]["acted"] is False and r["auto_slip"]["detector"] == "presence"
    time.sleep(0.3)
    assert s.st()["phase"] == "hold"
    assert _post(s.base + "/api/stop")["ok"]
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped")
    assert _saved(_trials_in_tmp, tid)["meta"]["auto_slip"]["detector"] == "presence"
    _post(s.base + "/api/lab/trial", {"id": tid, "outcome": "aborted", "save": True})
    # Demo START refused while the app is not in Demo, or has nothing locked on
    demo_lab = dict(LAB, frog_id="DEMO", notes="[demo] test")
    hb = {"mode": "active", "app": "test", "video": True, "kind": "presence", "remote_mode": True,
          "remote_kind": True}
    _post(s.base + "/api/detector/heartbeat", dict(hb, kind="slip", state="ready"))
    r = _post(s.base + "/api/speed", {"rpm": 120, "accel_s": 0.6, "dir": "cw", "lab": demo_lab, "demo": True})
    assert not r["ok"] and "not switched on" in r["error"]
    # Auto on the blue frog WITHOUT Demo: no START gate (Demo is a choice of its own on the page)
    _post(s.base + "/api/detector/heartbeat", dict(hb, state="no object"))
    assert _post(s.base + "/api/detector/mode", {"mode": "active", "kind": "presence", "demo": False})["ok"]
    assert s.st()["detector"]["demo"] is False
    r = _post(s.base + "/api/speed", {"rpm": 60, "accel_s": 0.6, "dir": "cw"})
    assert r["ok"], r
    assert _post(s.base + "/api/stop")["ok"]
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped")
    # Demo chosen on the page: now every START needs the frog locked on
    assert _post(s.base + "/api/detector/mode", {"mode": "active", "kind": "presence", "demo": True})["ok"]
    assert s.st()["detector"]["demo"] is True
    _post(s.base + "/api/detector/heartbeat", dict(hb, state="no object"))
    r = _post(s.base + "/api/speed", {"rpm": 120, "accel_s": 0.6, "dir": "cw", "lab": demo_lab, "demo": True})
    assert not r["ok"] and "FROG ON" in r["error"]
    # the Motor view too: while Demo is on, a plain speed run or ramp needs the object locked on as well
    r = _post(s.base + "/api/speed", {"rpm": 120, "accel_s": 0.6, "dir": "cw"})
    assert not r["ok"] and "FROG ON" in r["error"]
    r = _post(s.base + "/api/ramp", {"rpm": 120, "accel_s": 0.6, "hold_s": 1, "decel_s": 0.6, "dir": "cw"})
    assert not r["ok"] and "FROG ON" in r["error"]
    assert s.st()["trial_id"] is None and s.st()["rpm_cmd"] == 0
    # Auto (Demo): PRESENT, START, GONE stops the drum
    _post(s.base + "/api/detector/heartbeat", dict(hb, state="present"))
    r = _post(s.base + "/api/speed", {"rpm": 120, "accel_s": 0.6, "dir": "cw", "lab": demo_lab, "demo": True})
    assert r["ok"], r
    tid = s.st()["trial_id"]
    s.wait(lambda st: st["phase"] == "hold", what="hold")
    _post(s.base + "/api/detector/heartbeat", dict(hb, state="gone"))
    r = s.auto(tid, "active", time.time() - 0.1, reason="object gone", detector="presence")
    assert r["ok"] and r["auto_slip"]["acted"] is True
    st = s.st()
    assert st["phase"] == "stopping" and st["last_stop_reason"].startswith("Demo: frog gone")
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped")
    rec = _saved(_trials_in_tmp, tid)
    lab = rec["meta"]["lab"]
    assert lab["demo"] is True and lab["slip_source"] == "auto" and lab["slip_rpm"] == lab["auto_slip_rpm"]
    assert [e for e in rec["events"] if e["kind"] == "stop"][0]["source"] == "auto presence"
    pend = s.st()["lab_pending"]
    assert pend["demo"] is True and pend["slip_source"] == "auto"


def test_app_survives_a_detector_exception_and_stops_the_drum_in_auto(monkeypatch):
    """2026-12-07, seen live: a Presence detector exception took the app's video down for good. Now it is logged
    once, shown as "detector error" for a few seconds, the detector is rebuilt from the next picture and the video
    carries on; in Auto (Demo) during a trial with the drum turning the app asks the machine for a normal STOP."""
    import numpy as np
    logs, posts = [], []
    core = app.Core(app.Settings(None), log=logs.append)
    core.kind, core.mode, core.trial_id, core.machine = "presence", "active", "T1", "http://127.0.0.1:9"
    core.status = {"rpm_cmd": 200.0, "cam_port": 1}
    core.det = None
    monkeypatch.setattr(app, "http_json", lambda url, body, timeout=2.0: posts.append(url) or (200, {"ok": True}))
    calls = {"n": 0}
    real = app.fp.PresenceDetector.process

    def boom(self, *a, **k):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise IndexError("boolean index did not match indexed array")
        return real(self, *a, **k)
    monkeypatch.setattr(app.fp.PresenceDetector, "process", boom)
    grey = np.full((480, 640), 120, np.uint8)
    uv = (np.full((240, 320), 128, np.uint8), np.full((240, 320), 128, np.uint8))
    for i in range(4):
        core._on_frame(grey, 1000.0 + i / 30.0, i, None, uv)
    assert calls["n"] == 4                                  # rebuilt and called again on every picture
    assert core.health()["state"] == "detector error"
    assert sum("DETECTOR ERROR (carrying" in m for m in logs) == 1                 # logged once
    time.sleep(0.3)
    assert posts == ["http://127.0.0.1:9/api/stop"]           # Auto, trial, drum turning: one normal STOP
    assert core.preview is not None and core.preview[1] == 3  # the picture kept coming
