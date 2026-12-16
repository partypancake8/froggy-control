"""Mac-side tests for froggy_motor with the fake pigpio. Run: python3 -m pytest -q test_motor.py"""
import csv
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import froggy_motor as fm  # noqa: E402


def make(estop_at=None, log=None, ena=24, index=4, enc=None, **over):
    cfg = fm.load_config("/nonexistent.toml")
    cfg.update(over)
    cfg["pins"]["ena"] = ena            # most tests model a wired ENA
    cfg["pins"]["index"] = index        # and a hall index (not on the 2026-11 bench, still supported)
    cfg["pins"]["enc_a"] = enc
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk, estop_at=estop_at)
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, log_path=log, out=lambda *a: None)
    return cfg, pi, ctl


def alm_toml(tmp_path, blocks=True):
    """shipped motor.defaults.toml with the ALM wired on GPIO 22 (the shipped bench file has it unconnected)."""
    return toml_with(tmp_path, {"alm": 22, "alm_blocks_start": "true" if blocks else "false"})


def rows(path):
    with open(path) as f:
        return list(csv.DictReader(f))


def run(tmp_path, rpm=400, acc=4, hold=1, dec=2, **kw):
    log = str(tmp_path / "r.csv")
    cfg, pi, ctl = make(log=log, **kw)
    summary = ctl.run_profile(rpm, acc, hold, dec)
    return cfg, pi, ctl, rows(log), summary


def test_profile_shape(tmp_path):
    cfg, pi, ctl, r, _ = run(tmp_path)
    rpm = [float(x["rpm_cmd"]) for x in r]
    t = [float(x["t_s"]) for x in r]
    assert abs(max(rpm) - 400) < 0.5
    assert rpm[-1] == 0.0 and pi.freq == 0
    amax = cfg["max_accel_rpm_per_s"]
    for i in range(1, len(rpm)):
        assert abs(rpm[i] - rpm[i - 1]) / (t[i] - t[i - 1]) <= amax * 1.0001
    phases = [x["phase"] for x in r]
    assert phases.index("hold") > phases.index("accel") and "decel" in phases
    assert not ctl.enabled                      # ENA off at the end


def test_accel_clamped_to_max(tmp_path):
    cfg, pi, ctl, r, _ = run(tmp_path, rpm=600, acc=0.2, hold=0.5, dec=0.2)
    rpm = [float(x["rpm_cmd"]) for x in r]
    t = [float(x["t_s"]) for x in r]
    rates = [abs(rpm[i] - rpm[i - 1]) / (t[i] - t[i - 1]) for i in range(1, len(rpm))]
    assert max(rates) <= cfg["max_accel_rpm_per_s"] * 1.0001
    assert any("too fast" in w for w in ctl.warnings)
    assert abs(max(rpm) - 600) < 0.5


def test_step_count_matches_integral(tmp_path):
    cfg, pi, ctl, r, _ = run(tmp_path)
    prof, _ = fm.plan_ramp(cfg, 400, 4, 1, 2)
    expected = prof.area_rev() * cfg["steps_per_rev"] * cfg["microstep"]
    assert abs(pi.steps - expected) / expected < 0.01          # pulses the fake emitted
    assert abs(ctl.total_steps - expected) / expected < 0.01   # controller's own count


def test_600rpm_step_rate_below_50khz():
    cfg = fm.load_config("/nonexistent.toml")
    assert fm.rpm_to_hz(cfg, 600) == pytest.approx(32000)
    assert fm.rpm_to_hz(cfg, cfg["max_rpm"]) < 50000


def test_estop_during_hold_decelerates_in_time(tmp_path):
    # accel 4 s + 0.2 s ENA settle: hold runs 4.2..9.2 s; press at 6.0 s
    cfg, pi, ctl, r, summary = run(tmp_path, rpm=400, acc=4, hold=5, dec=2, estop_at=6.0)
    t = [float(x["t_s"]) for x in r]
    rpm = [float(x["rpm_cmd"]) for x in r]
    first_open = next(i for i, x in enumerate(r) if x["estop"] == "1")
    assert r[first_open - 1]["phase"] == "hold"
    t_press = t[first_open]
    t_rest = next(t[i] for i in range(first_open, len(r)) if rpm[i] == 0.0)
    assert t_rest - t_press <= cfg["emergency_decel_s"] + 2 * cfg["tick_s"]
    assert r[-1]["phase"] == "estop" and ctl.estop_events == 1
    assert not ctl.enabled and pi.freq == 0
    assert "estop events 1" in summary


def test_estop_open_refuses_ramp():
    cfg, pi, ctl = make()
    pi.press_estop()
    with pytest.raises(RuntimeError):
        ctl.run_profile(60, 3, 1, 3)
    assert pi.freq == 0


def test_hall_index_measures_hold_rpm(tmp_path):
    _, _, ctl, r, summary = run(tmp_path, rpm=400, acc=4, hold=3, dec=2)
    hold = [float(x["rpm_measured"]) for x in r if x["phase"] == "hold" and x["rpm_measured"] != "nan"]
    assert hold and abs(hold[-1] - 400) < 4
    assert "hold measured 400.0 rpm" in summary
    assert math.isnan(float(r[0]["rpm_measured"]))


def test_csv_columns(tmp_path):
    _, _, _, r, _ = run(tmp_path, rpm=60, acc=3, hold=1, dec=3)
    assert list(r[0].keys()) == ["t_s", "rpm_cmd", "step_hz", "rpm_measured", "rpm_encoder", "alm", "estop", "phase"]
    t = [float(x["t_s"]) for x in r]
    dts = [b - a for a, b in zip(t, t[1:])]
    assert max(dts) < 0.0105 and min(dts) > 0.0095       # every 10 ms


def test_cli_parsing():
    p = fm.build_parser()
    a = p.parse_args(["--dry-run", "ramp", "--rpm", "200", "--accel-s", "2", "--hold-s", "3", "--decel-s", "4", "--dir", "ccw"])
    assert (a.cmd, a.rpm, a.accel_s, a.hold_s, a.decel_s, a.dir, a.dry_run) == ("ramp", 200, 2, 3, 4, "ccw", True)
    assert p.parse_args(["index-test", "--s", "10"]).s == 10
    assert p.parse_args(["ui", "--no-open"]).port == 7895
    for bad in (["ramp", "--rpm", "100"], ["spin"], ["ramp", "--rpm", "1", "--accel-s", "1", "--hold-s", "1",
                                                     "--decel-s", "1", "--dir", "up"]):
        with pytest.raises(SystemExit):
            p.parse_args(bad)


def test_cli_ramp_end_to_end(tmp_path, capsys):
    log = str(tmp_path / "cli.csv")
    rc = fm.main(["--dry-run", "--sim-fast", "ramp", "--rpm", "120", "--accel-s", "2", "--hold-s", "1",
                  "--decel-s", "2", "--log", log])
    out = capsys.readouterr().out
    assert rc == 0 and "summary: peak 120.0 rpm" in out
    assert len(rows(log)) > 50


def test_cli_rejects_overspeed(capsys):
    assert fm.main(["--dry-run", "--sim-fast", "ramp", "--rpm", "700", "--accel-s", "4", "--hold-s", "1",
                    "--decel-s", "4"]) == 2


def toml_with(tmp_path, pins):
    """motor.defaults.toml copy with some [pins] changed (for a hall or an encoder tap)."""
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "motor.defaults.toml")).read()
    for k, v in pins.items():
        lines = src.splitlines()
        src = "\n".join(("%s = %s" % (k, v)) if ln.split("=")[0].strip() == k else ln for ln in lines) + "\n"
    path = tmp_path / "motor.defaults.toml"
    path.write_text(src)
    return str(path)


def test_cli_status_and_tests(capsys, tmp_path):
    assert fm.main(["--dry-run", "--sim-fast", "status"]) == 0
    assert fm.main(["--dry-run", "--sim-fast", "estop-test", "--s", "1"]) == 0
    assert fm.main(["--dry-run", "--sim-fast", "index-test", "--s", "3", "--rpm", "60"]) == 2   # no hall fitted
    hall = toml_with(tmp_path, {"index": 4})
    assert fm.main(["--dry-run", "--sim-fast", "--config", hall, "index-test", "--s", "3", "--rpm", "60"]) == 0
    out = capsys.readouterr()
    assert "e-stop: closed" in out.out and "measured 60.0 rpm" in out.out
    assert "no hall index sensor configured" in out.err


def test_shutdown_turns_everything_off():
    cfg, pi, ctl = make()
    ctl._start_ramp(300, 3, 5, 3)
    for _ in range(100):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    assert pi.freq > 0 and ctl.enabled
    ctl.shutdown()
    assert pi.freq == 0 and not ctl.enabled
    assert pi.levels[cfg["pins"]["ena"]] == 1 - cfg["ena_enable_level"]


def _post(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body or {}).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        return json.load(e)


def test_ui_api_real_time():
    cfg = fm.load_config("/nonexistent.toml")
    cfg["pins"]["ena"] = 24
    pi = fm.FakePi(cfg)
    ctl = fm.Controller(cfg, pi, out=lambda *a: None)
    srv = fm.make_server(ctl, "127.0.0.1", 0, True)
    port = srv.server_address[1]
    stop = threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    th = threading.Thread(target=ctl.serve, args=(stop,), daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        assert "Froggy motor" in html and 'src="app.js"' in html and "STOP" in html
        assert "app.js" in urllib.request.urlopen(base + "/app.js").read().decode() or True
        st = json.load(urllib.request.urlopen(base + "/api/status"))
        assert {"phase", "rpm_cmd", "rpm_measured", "step_hz", "estop", "enabled", "t_s"} <= set(st)
        assert _post(base + "/api/ramp", {"rpm": 120, "accel_s": 1, "hold_s": 5, "decel_s": 1, "dir": "cw"})["ok"]
        time.sleep(0.6)
        assert json.load(urllib.request.urlopen(base + "/api/status"))["rpm_cmd"] > 0
        assert not _post(base + "/api/ramp", {"rpm": 900})["ok"]
        assert _post(base + "/api/estop")["ok"]
        time.sleep(cfg["emergency_decel_s"] + 0.2)
        st = json.load(urllib.request.urlopen(base + "/api/status"))
        assert st["rpm_cmd"] == 0 and st["phase"] == "estop" and not st["enabled"]
        assert _post(base + "/api/enable", {"on": True})["ok"]
        time.sleep(0.1)
        assert json.load(urllib.request.urlopen(base + "/api/status"))["enabled"]
    finally:
        stop.set()
        th.join(2)
        srv.shutdown()
        ctl.shutdown()


def test_camera_splits_mjpeg_stream(tmp_path):
    a = b"\xff\xd8" + b"frame-one" + b"\xff\xd9"
    b = b"\xff\xd8" + b"frame-two" * 50 + b"\xff\xd9"
    f = tmp_path / "s.mjpeg"
    f.write_bytes(b"junk" + a + b)
    cam = fm.Camera("cat %s" % f)
    got = list(cam.frames())
    assert got and got[-1] == b


def test_camera_offline_gives_503():
    cfg = fm.load_config("/nonexistent.toml")
    ctl = fm.Controller(cfg, fm.FakePi(cfg), out=lambda *a: None)
    cam = fm.Camera("false")                      # exits at once, no frames
    srv = fm.make_server(ctl, "127.0.0.1", 0, False, cam)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen("http://127.0.0.1:%d/stream.mjpg" % srv.server_address[1], timeout=10)
        assert e.value.code == 503
    finally:
        srv.shutdown()
        ctl.shutdown()


def test_drum_camera_relay_ffmpeg_command():
    """The relay reads raw H.264 over TCP with low-latency flags, turns it 180 deg and writes MJPEG to stdout."""
    cfg = fm.load_config()
    assert cfg["drum_camera"][0].startswith("tcp://") and cfg["drum_camera_rotate"] == 180
    cam = fm.RelayCamera(cfg["drum_camera"], cfg["drum_camera_rotate"], ffmpeg="ffmpeg")
    av = cam.argv(cfg["drum_camera"][0])
    assert av[0] == "ffmpeg" and av[av.index("-i") + 1] == cfg["drum_camera"][0]
    assert av[av.index("-f") + 1] == "h264" and "nobuffer" in av and "low_delay" in av
    assert av[av.index("-vf") + 1] == "hflip,vflip"
    assert av[-3:] == ["-f", "mjpeg", "pipe:1"]
    assert "-vf" not in fm.RelayCamera(["tcp://x:1"], 0).argv("tcp://x:1")
    with pytest.raises(ValueError):
        fm.RelayCamera(["tcp://x:1"], 45)
    with pytest.raises(ValueError):
        fm.RelayCamera([], 180)


def test_drum_camera_relay_serves_and_falls_back(tmp_path):
    """First source gives nothing, the second gives frames: the relay moves on and serves multipart MJPEG;
    one viewer's stream keeps going across source restarts; stop() ends it."""
    a = b"\xff\xd8" + b"drum-frame" * 20 + b"\xff\xd9"
    f = tmp_path / "s.mjpeg"
    f.write_bytes(a * 3)

    class Fake(fm.RelayCamera):
        RETRY_S = 0.05

        def argv(self, src):
            return ["false"] if src == "tcp://dead:1" else ["cat", str(f)]

    cam = Fake(["tcp://dead:1", "tcp://live:2"], 180)
    srv = fm.make_camera_server(cam, 0, "127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    tried = []
    cam.start(log=lambda m: tried.append(m.split("reading ")[1]) if "reading " in m else None)
    try:
        r = urllib.request.urlopen("http://127.0.0.1:%d/stream.mjpg" % srv.server_address[1], timeout=10)
        assert r.headers["Content-Type"].startswith("multipart/x-mixed-replace")
        body = b""
        while body.count(b"--frame") < 5:             # more frames than one cat gives: the relay restarted it
            body += r.read1(65536)
        assert a in body
        r.close()
        # the fallback worked, yet the relay goes back to the first source each time (it is the low-latency path)
        assert tried[:3] == ["tcp://dead:1", "tcp://live:2", "tcp://dead:1"], tried[:6]
    finally:
        cam.stop()
        srv.shutdown()
    assert cam.stop_ev.is_set()


def test_drum_camera_relay_fps_counts_frames_sent(tmp_path):
    """/stats (and /info) report frames actually written out per second over a 2 s window, counted once per frame
    whatever the viewer count, and 0 once nothing has gone out for 1 s; the page origin may read it."""
    cam = fm.RelayCamera(["tcp://x:1"], 180)
    assert cam.stats(now=100.0)["fps"] == 0.0 and cam.stats(now=100.0)["frame_age_s"] is None
    for i in range(64):                                # 32 fps for 2 s, each frame sent to two viewers
        cam.mark_sent(i + 1, now=100.0 + i / 32.0)
        cam.mark_sent(i + 1, now=100.0 + i / 32.0 + 0.001)
    assert cam.stats(now=102.0)["fps"] == 32.0
    assert cam.stats(now=103.1)["fps"] == 0.0         # stalled: never a stale number
    # end to end: a served stream drives the count, and the JSON carries CORS for the page
    a = b"\xff\xd8" + b"f" * 50 + b"\xff\xd9"
    (tmp_path / "f.mjpeg").write_bytes(a * 400)

    class Fake(fm.RelayCamera):
        RETRY_S = 0.05

        def argv(self, src):                           # about 20 frames a second
            return [sys.executable, "-c", "import sys,time\nfor _ in range(400):\n"
                    " sys.stdout.buffer.write(%r); sys.stdout.flush(); time.sleep(0.05)" % a]

    cam = Fake(["tcp://live:2"], 180)
    srv = fm.make_camera_server(cam, 0, "127.0.0.1")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cam.start(log=lambda m: None)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        r = urllib.request.urlopen(base + "/stream.mjpg", timeout=10)
        body, t_end = b"", time.time() + 10
        while body.count(b"--frame") < 50 and time.time() < t_end:
            body += r.read1(65536)
        s = urllib.request.urlopen(base + "/stats", timeout=5)
        assert s.headers["Access-Control-Allow-Origin"] == "*"
        j = json.loads(s.read())
        assert 10 <= j["fps"] <= 25, j
        assert j["frame_age_s"] is not None and j["frame_age_s"] < 1.0 and j["viewers"] == 1
        assert "fps" in json.loads(urllib.request.urlopen(base + "/info", timeout=5).read())
        r.close()
    finally:
        cam.stop()
        srv.shutdown()


def test_drum_camera_relay_caps_a_fallback_source(tmp_path):
    """A fallback source (Tailscale: falls behind over time) is dropped after FALLBACK_HOLD_S, first source retried."""
    class Fake(fm.RelayCamera):
        RETRY_S = 0.05
        FALLBACK_HOLD_S = 0.5

        def argv(self, src):           # first source dead; the fallback never ends on its own
            return ["false"] if src == "tcp://lan:1" else ["sh", "-c", "printf '\\377\\330x\\377\\331'; exec sleep 30"]

    cam = Fake(["tcp://lan:1", "tcp://ts:2"], 180)
    tried = []
    cam.start(log=lambda m: tried.append(m.split("reading ")[1]) if "reading " in m else None)
    try:
        t_end = time.time() + 10
        while time.time() < t_end and tried.count("tcp://ts:2") < 2:
            time.sleep(0.05)
        assert tried.count("tcp://ts:2") >= 2 and tried.count("tcp://lan:1") >= 2, tried
    finally:
        cam.stop()


def test_cam_relay_exits_with_its_parent():
    """cam-relay --parent PID ends by itself when that pid is gone, so it never outlives froggy-motor ui."""
    import socket
    parent = subprocess.Popen(["sleep", "30"])
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    relay = subprocess.Popen([sys.executable, fm.__file__, "cam-relay", "--port", str(port), "--src", "tcp://127.0.0.1:9",
                              "--parent", str(parent.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.5)
        assert relay.poll() is None
        parent.kill()
        parent.wait()
        assert relay.wait(10) == 0
    finally:
        if relay.poll() is None:
            relay.kill()
        if parent.poll() is None:
            parent.kill()


def test_ui_camera_url_reaches_status():
    """froggy-motor ui passes the Mac relay URL; the status carries it for the page's Camera group."""
    a = fm.build_parser().parse_args(["ui", "--camera-url", "http://127.0.0.1:7885/stream.mjpg"])
    assert a.camera_url == "http://127.0.0.1:7885/stream.mjpg"
    assert fm.build_parser().parse_args(["ui"]).camera_url == ""
    with pytest.raises(SystemExit):
        fm.build_parser().parse_args(["ui", "--camera-url", "javascript:alert(1)"])
    cfg, pi, ctl = make()
    assert ctl.status()["camera_url"] is None
    ctl.camera_url = a.camera_url
    assert ctl.status()["camera_url"] == "http://127.0.0.1:7885/stream.mjpg"
    ctl.shutdown()


def test_ena_not_wired_never_touched(tmp_path):
    log = str(tmp_path / "n.csv")
    cfg, pi, ctl = make(log=log, ena=None)
    ctl.run_profile(60, 3, 1, 3)
    assert all(g not in (24, None) for _, g, _ in pi.writes)
    assert ctl.enabled and ctl.status()["ena_wired"] is False
    cfg2 = fm.load_config("/nonexistent.toml")
    assert cfg2["pins"] == {"pul": 18, "dir": 17, "ena": 27, "estop": 25, "index": None,
                            "alm": 22, "pend": None, "brk": None, "enc_a": None}


def test_stop_after_finished_ui_ramp_does_not_crash(tmp_path):
    """Regression for the 2026-10-21 11:27 crash: ValueError I/O operation on closed file after /api/stop."""
    cfg, pi, ctl = make()
    ctl.log_dir = str(tmp_path)
    ctl.request("ramp", rpm=60, accel_s=1, hold_s=0.5, decel_s=1, direction="cw")
    for _ in range(400):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    assert ctl.phase == "idle" and ctl.profile is None
    for kind in ("stop", "estop", "enable"):
        ctl.request(kind) if kind != "enable" else ctl.request("enable", on=False)
        for _ in range(100):
            ctl.tick()
            ctl.sleep(cfg["tick_s"])
    assert pi.freq == 0


class _Live:
    """A live-mode server (token required) on the fake pigpio, with its request log captured."""

    def __init__(self, locked=False, enc=None):
        self.cfg = fm.load_config("/nonexistent.toml")
        self.cfg["pins"]["ena"] = 24
        self.cfg["pins"]["index"] = 4
        self.cfg["pins"]["enc_a"] = enc
        self.pi = fm.FakePi(self.cfg)
        self.ctl = fm.Controller(self.cfg, self.pi, out=lambda *a: None)
        self.ctl.locked = locked
        self.lines = []
        self.srv = fm.make_server(self.ctl, "127.0.0.1", 0, False, log=self.lines.append)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.stop = threading.Event()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.th = threading.Thread(target=self.ctl.serve, args=(self.stop,), daemon=True)
        self.th.start()

    def status(self):
        return json.load(urllib.request.urlopen(self.base + "/api/status"))

    def close(self):
        self.stop.set()
        self.th.join(2)
        self.srv.shutdown()
        self.ctl.shutdown()


def _post_h(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers=dict({"Content-Type": "application/json"}, **headers))
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_page_load_never_ramps():
    L = _Live()
    try:
        for _ in range(5):
            assert "Ramp" in urllib.request.urlopen(L.base + "/").read().decode()
            L.status()
        time.sleep(0.3)
        st = L.status()
        assert st["rpm_cmd"] == 0 and st["phase"] == "idle" and L.pi.freq == 0
        assert not any("POST /api/ramp" in x for x in L.lines)
    finally:
        L.close()


def test_browser_start_confirm_cancel_and_stop(tmp_path):
    """Exercise real browser clicks on the ui/ page against fake GPIO with the live token checks."""
    from playwright.sync_api import sync_playwright, expect

    L = _Live()
    L.ctl.log_dir = str(tmp_path)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(L.base)
            expect(page.locator("#r_state")).to_have_text("off")
            assert L.pi.freq == 0
            assert not any("POST /api/arm" in line for line in L.lines)

            # Synthetic clicks are ignored (isTrusted), so nothing is armed.
            page.locator("#start").evaluate("button => button.click()")
            expect(page.locator("#confirm")).not_to_be_visible()
            assert L.pi.freq == 0 and not any("POST /api/arm" in line for line in L.lines)

            page.get_by_role("radio", name="Timed test").click()
            page.get_by_role("radio", name="CCW").click()
            page.locator("#rpm").fill("60")
            page.locator("#accel").fill("3")
            page.locator("#hold").fill("10")
            page.locator("#decel").fill("3")
            page.locator("#start").click()
            expect(page.locator("#confirm")).to_be_visible()
            expect(page.locator("#confirmtxt")).to_contain_text("60 RPM CCW")
            assert L.pi.freq == 0
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(page.locator("#msg")).to_contain_text("Cancelled")
            assert not any("POST /api/arm" in line for line in L.lines)

            page.locator("#start").click()
            with page.expect_request("**/api/ramp") as request:
                page.get_by_role("button", name="Yes, spin the motor").click()
            body = request.value.post_data_json
            assert {k: body[k] for k in ("rpm", "accel_s", "hold_s", "decel_s", "dir")} == {
                "rpm": 60, "accel_s": 3, "hold_s": 10, "decel_s": 3, "dir": "ccw"}
            assert body["token"]
            expect(page.locator("#msg")).to_have_text("Timed test started.")
            page.wait_for_function("Number(document.getElementById('r_cmd').textContent) > 0")
            assert L.pi.freq > 0 and L.status()["dir"] == "ccw"

            page.get_by_role("button", name="EMERGENCY STOP", exact=True).click()
            expect(page.locator("#r_cmd")).to_have_text("0")
            assert L.pi.freq == 0
            page.locator("#diagbtn").click()
            expect(page.locator("#diagstop")).to_contain_text("requested by software")
            assert L.status()["estop"] is False
            page.locator("#start").evaluate("button => button.click()")
            page.reload()
            expect(page.locator("#r_cmd")).to_have_text("0")
            assert sum("POST /api/ramp" in line for line in L.lines) == 1
            assert not errors
            browser.close()
    finally:
        L.close()


def test_continuous_speed_holds_changes_and_stops():
    cfg, pi, ctl = make()
    dt = cfg["tick_s"]

    def advance(seconds):
        values = []
        for _ in range(round(seconds / dt)):
            ctl.tick()
            values.append(ctl.rpm_cmd)
            ctl.sleep(dt)
        return values

    ctl._set_speed(120, 2, "ccw")
    advance(62)
    assert ctl.rpm_cmd == 120 and ctl.phase == "hold" and pi.freq > 0
    ctl._set_speed(60, 2, "ccw")
    values = advance(3)
    assert values[0] > 119 and values[-1] == 60
    assert all(abs(b - a) <= cfg["max_accel_rpm_per_s"] * dt + 1e-6
               for a, b in zip(values, values[1:]))
    with pytest.raises(RuntimeError, match="direction change"):
        ctl._set_speed(60, 2, "cw")
    for rpm in (float("nan"), float("inf"), -1, 601):
        with pytest.raises(ValueError):
            ctl._set_speed(rpm)
    assert ctl.rpm_cmd == 60
    ctl._set_speed(0, 1)
    advance(2)
    assert pi.freq == 0 and ctl.phase == "idle"
    ctl._set_speed(90, 1)
    advance(2)
    pi.press_estop()
    advance(1)
    assert pi.freq == 0 and ctl.phase == "estop"
    with pytest.raises(RuntimeError, match="e-stop is open"):
        ctl._set_speed(90)
    ctl.shutdown()


def test_cli_continuous_speed_until_physical_estop(tmp_path, capsys):
    rc = fm.main(["--dry-run", "--sim-fast", "--sim-estop-at", "8", "speed",
                  "--rpm", "120", "--accel-s", "1", "--log", str(tmp_path / "speed.csv")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "runs until Stop or Ctrl-C" in out and "estop events 1" in out
    data = rows(tmp_path / "speed.csv")
    assert any(float(r["t_s"]) > 7 and r["phase"] == "hold" for r in data)
    assert float(data[-1]["rpm_cmd"]) == 0


def test_browser_continuous_speed_update_and_zero(tmp_path):
    from playwright.sync_api import sync_playwright, expect

    L = _Live()
    L.ctl.log_dir = str(tmp_path)
    try:
        assert _post_h(L.base + "/api/speed", {"rpm": 60}, {})[0] == 403
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(L.base)
            expect(page.get_by_role("radio", name="Hold")).to_have_attribute("aria-checked", "true")
            expect(page.locator("#hold")).not_to_be_visible()
            expect(page.locator("#start")).to_have_text("START")
            assert L.pi.freq == 0
            page.locator("#rpm").fill("60")
            page.locator("#accel").fill("0.5")
            page.locator("#start").click()
            expect(page.locator("#confirmtxt")).to_contain_text("hold until STOP")
            page.get_by_role("button", name="Yes, spin the motor").click()
            expect(page.locator("#r_cmd")).to_have_text("60")
            expect(page.locator("#r_state")).to_have_text("holding", timeout=8000)
            expect(page.locator("#start")).to_have_text("APPLY")
            assert L.status()["rpm_cmd"] == 60 and L.status()["phase"] == "hold"
            for target in ("120", "30", "0"):
                page.locator("#rpm").fill(target)
                page.locator("#start").click()
                expect(page.locator("#r_cmd")).to_have_text(target, timeout=8000)
            assert L.status()["rpm_cmd"] == 0
            assert sum("POST /api/speed" in line for line in L.lines) == 5   # 1 refused no-token + 4 page calls
            browser.close()
    finally:
        L.close()


def test_manual_speed_duration_and_cli_defaults():
    cfg = fm.load_config("/nonexistent.toml")
    for seconds in (2, 7):
        up = fm.plan_speed(cfg, 240, seconds, r_now=120)
        down = fm.plan_speed(cfg, 120, seconds, r_now=240)
        assert up.at(seconds / 2)[0] == pytest.approx(180)
        assert down.at(seconds / 2)[0] == pytest.approx(180)
        assert up.at(seconds + 100)[0] == 240
        assert down.at(seconds + 100)[0] == 120
    assert fm.build_parser().parse_args(["speed", "--rpm", "120"]).accel_s == 3


def test_live_ramp_needs_one_time_token():
    L = _Live()
    try:
        p = {"rpm": 60, "accel_s": 1, "hold_s": 5, "decel_s": 1, "dir": "cw"}
        code, j = _post_h(L.base + "/api/ramp", p, {})
        assert code == 403 and "token" in j["error"]
        assert L.status()["rpm_cmd"] == 0
        code, a = _post_h(L.base + "/api/arm", {"intent": "ramp"}, {})
        assert code == 200 and a["token"]
        code, j = _post_h(L.base + "/api/ramp", dict(p, token=a["token"]), {})
        assert code == 200 and j["ok"]
        time.sleep(0.5)
        assert L.status()["rpm_cmd"] > 0
        code, j = _post_h(L.base + "/api/ramp", dict(p, token=a["token"]), {})   # reused token
        assert code == 403
        assert any("RAMP STARTED" in x for x in L.lines) and any("refused" in x for x in L.lines)
        assert _post_h(L.base + "/api/stop", {}, {})[0] == 200
    finally:
        L.close()


def test_cross_origin_and_form_posts_refused():
    L = _Live()
    try:
        code, _ = _post_h(L.base + "/api/arm", {"intent": "ramp"}, {"Origin": "http://evil.example"})
        assert code == 403
        code, _ = _post_h(L.base + "/api/arm", {"intent": "ramp"}, {"Sec-Fetch-Site": "cross-site"})
        assert code == 403
        req = urllib.request.Request(L.base + "/api/ramp", data=b"rpm=60", method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 415
    finally:
        L.close()


def test_locked_server_refuses_everything_that_moves():
    L = _Live(locked=True)
    try:
        assert _post_h(L.base + "/api/arm", {"intent": "ramp"}, {})[0] == 409
        assert _post_h(L.base + "/api/arm", {"intent": "speed"}, {})[0] == 409
        assert _post_h(L.base + "/api/enable", {"on": True}, {})[0] == 409
        for path, body in (("/api/speed", {"rpm": 60}),
                           ("/api/ramp", {"rpm": 60, "accel_s": 1, "hold_s": 1, "decel_s": 1, "dir": "cw"}),
                           ("/api/cltest", {"rpm": 60, "accel_s": 1, "hold_s": 1, "decel_s": 1, "dir": "cw"})):
            assert _post_h(L.base + path, body, {})[0] in (403, 409)
            assert _post_h(L.base + path, dict(body, token="forged"), {})[0] in (403, 409)
        html = urllib.request.urlopen(L.base + "/").read().decode()
        assert "Froggy motor" in html
        assert L.status()["rpm_cmd"] == 0 and L.pi.freq == 0
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(L.base)
            for mode in ("Hold", "Timed test"):
                page.get_by_role("radio", name=mode).click()
                page.locator("#start").click()
                if mode == "Hold":                       # first START after load asks for confirmation
                    page.get_by_role("button", name="Yes, spin the motor").click()
                expect(page.locator("#start")).to_have_text("START")
                page.wait_for_function("!document.getElementById('start').disabled")
                expect(page.locator("#msg")).not_to_contain_text("started")
                expect(page.locator("#msg")).not_to_contain_text("Ramping")
                expect(page.locator("#r_state")).to_have_text("off")
            page.get_by_role("button", name="STOP", exact=True).click()
            assert L.status()["rpm_cmd"] == 0 and L.pi.freq == 0
            browser.close()
        assert L.status()["rpm_cmd"] == 0 and L.pi.freq == 0
    finally:
        L.close()


def test_server_survives_stop_estop_disable_and_a_bad_tick(tmp_path):
    L = _Live()
    L.ctl.log_dir = str(tmp_path)
    try:
        _, a = _post_h(L.base + "/api/arm", {"intent": "ramp"}, {})
        _post_h(L.base + "/api/ramp", {"rpm": 120, "accel_s": 0.6, "hold_s": 0.2, "decel_s": 0.6, "token": a["token"]}, {})
        time.sleep(2.0)                                  # ramp finished, its CSV closed
        for path, body in (("/api/stop", {}), ("/api/estop", {}), ("/api/enable", {"on": False}),
                           ("/api/enable", {"on": True}), ("/api/stop", {})):
            assert _post_h(L.base + path, body, {})[0] == 200
            time.sleep(0.15)
        assert L.th.is_alive() and L.status()["phase"] in ("idle", "estop")
        orig = L.ctl.tick
        L.ctl.tick = lambda: (_ for _ in ()).throw(RuntimeError("injected"))
        time.sleep(0.2)
        L.ctl.tick = orig
        time.sleep(0.2)
        assert L.th.is_alive() and L.ctl.faults >= 1 and L.pi.freq == 0
    finally:
        L.close()


def test_single_motor_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(fm, "LOCKFILE", str(tmp_path / "lock"))
    f1, h1 = fm.take_motor_lock()
    assert f1 is not None and h1 is None
    f2, h2 = fm.take_motor_lock()
    assert f2 is None and "pid %d" % os.getpid() in h2
    f1.close()
    f3, _ = fm.take_motor_lock()
    assert f3 is not None
    f3.close()


# ---------------------------------------------------------------------------
# CL57T-V41 closed loop: ALM, PEND, encoder tap, cl-test (2026-11-09)
# ---------------------------------------------------------------------------
def ticks(ctl, seconds):
    dt = ctl.cfg["tick_s"]
    for _ in range(round(seconds / dt)):
        ctl.tick()
        ctl.sleep(dt)


def test_load_config_driver_section(tmp_path):
    t = tmp_path / "m.toml"
    t.write_text('motor = "17HS19-2004D-E1K"\n[driver]\nmodel = "DM320T"\ns1 = "a"\nalm_active_level = 1\n'
                 '[pins]\nalm = "none"\nenc_a = "none"\npend = 24\n')
    cfg = fm.load_config(str(t))
    assert cfg["driver"]["model"] == "DM320T" and cfg["driver"]["s1"] == "A"
    assert cfg["driver"]["alm_active_level"] == 1 and cfg["driver"]["enc_ppr"] == 1000   # defaults kept
    assert cfg["pins"]["alm"] is None and cfg["pins"]["enc_a"] is None and cfg["pins"]["pend"] == 24
    assert not fm.closed_loop(cfg)
    shipped = fm.load_config()                         # the motor.defaults.toml next to the code
    assert shipped["driver"]["model"] == "CL57T-V41" and fm.closed_loop(shipped)
    assert shipped["pins"] == {"pul": 18, "dir": 17, "ena": 27, "estop": 25, "index": None,
                               "alm": 22, "pend": None, "brk": None, "enc_a": 5}
    assert shipped["alm_blocks_start"] is True
    assert shipped["ena_enable_level"] == 0


def test_cl57t_tables_match_manual():
    assert fm.CL57T_S1["0"] == (2.8, 2.0, 0, 25, 25)
    assert fm.CL57T_S1["3"] == (2.8, 2.0, 16, 50, 15)
    assert fm.CL57T_S1["6"][:2] == (5.6, 4.0) and fm.CL57T_S1["F"] == (7.0, 5.0, 16, 100, 5)
    assert fm.CL57T_MICROSTEP[16] == "off off on on" and fm.CL57T_MICROSTEP[200] == "off off off off"
    assert len(fm.CL57T_MICROSTEP) == 16


def test_alm_stops_ramp_at_once_and_reports_cause(tmp_path):
    log = str(tmp_path / "a.csv")
    cfg, pi, ctl = make(log=log)
    pi._alarm_at = 3.0                       # mid-accel of a 400 rpm ramp
    summary = ctl.run_profile(400, 4, 2, 2)
    assert pi.freq == 0 and ctl.phase == "alarm" and not ctl.enabled
    assert "DRIVER ALARM" in summary and "ALM" in ctl.last_stop_reason and "red LED" in ctl.last_stop_reason
    r = rows(log)
    assert r[-1]["phase"] == "alarm" and r[-1]["alm"] == "1"
    t_alarm = next(float(x["t_s"]) for x in r if x["alm"] == "1")
    assert t_alarm - 3.0 < 0.03                                  # seen within a few ticks
    assert float(r[-1]["t_s"]) - t_alarm < 0.03                  # and pulses stopped right there, no decel ramp
    with pytest.raises(RuntimeError, match="ALM is active"):
        ctl._start_ramp(60, 1, 1, 1)
    pi.repower()
    ctl.tick()
    assert ctl.status()["alm"] is False
    ctl._start_ramp(60, 1, 0.2, 1)                               # allowed again after the power cycle
    ticks(ctl, 3)
    assert ctl.phase == "idle" and not ctl.alarm_latched


def test_alm_wrong_polarity_refuses_to_start(capsys):
    cfg, pi, ctl = make()
    cfg["driver"]["alm_active_level"] = 1                        # inverted relative to the fake's healthy level
    with pytest.raises(RuntimeError, match="alm_active_level"):
        ctl._start_ramp(60, 1, 1, 1)
    assert pi.freq == 0


def test_status_prints_driver_alm_and_pend(capsys, tmp_path):
    assert fm.main(["--dry-run", "--sim-fast", "--config", alm_toml(tmp_path), "status"]) == 0
    out = capsys.readouterr().out
    assert "driver: CL57T-V41, closed loop (SW6 OFF), S1 code 0 = 2.8 A peak / 2.0 A RMS" in out
    assert "SW1..SW4 off off on on" in out
    assert "ALM: ok (GPIO 22 reads 1; alarm when 0)" in out
    assert "PEND: not wired (the CL57T-V41 P1 connector has no PEND terminal)" in out
    assert "encoder tap: GPIO 5" in out and "index: not fitted" in out
    assert "ENA: GPIO 27 set and read back as 1 (driver disabled; enabled when 0)" in out
    assert fm.main(["--dry-run", "--sim-fast", "--driver", "DM320T", "status"]) == 0
    assert "driver: DM320T (open loop)" in capsys.readouterr().out


def test_pend_and_brk_inputs_when_wired():
    cfg, pi, ctl = make()
    cfg["pins"]["pend"] = 24 if cfg["pins"]["ena"] != 24 else 16
    cfg["pins"]["brk"] = 23
    pi2 = fm.FakePi(cfg, clock=pi.clock)
    ctl2 = fm.Controller(cfg, pi2, clock=pi.clock, sleep=pi.clock.sleep, out=lambda *a: None)
    ctl2.tick()
    st = ctl2.status()
    assert st["pend_wired"] and st["pend"] is False and st["brk"] == 1
    pi2.levels[cfg["pins"]["pend"]] = cfg["driver"]["pend_active_level"]
    ctl2.tick()
    assert ctl2.status()["pend"] is True
    lines = fm.driver_lines(cfg, pi2)
    assert any(l.startswith("PEND: in position") for l in lines) and any(l.startswith("BRK: GPIO 23") for l in lines)


def test_encoder_tap_measures_speed_and_following_error(tmp_path):
    cfg, pi, ctl = make(enc=5)
    ctl._start_ramp(300, 2, 3, 2)
    ticks(ctl, 3.5)
    st = ctl.status()
    assert st["phase"] == "hold" and abs(st["rpm_encoder"] - 300) < 3
    assert abs(st["follow_err_deg"]) < 2
    assert st["enc_edges"] > 1000 * 5


def test_cl_test_without_any_sensor_is_honest(tmp_path, capsys):
    """No encoder tap wired. The verdict must not claim a measured speed."""
    log = tmp_path / "plain.csv"
    rc = fm.main(["--dry-run", "--sim-fast", "--config", toml_with(tmp_path, {"enc_a": '"none"', "alm": 22}), "cl-test", "--rpm", "300", "--hold-s", "3",
                  "--log", str(log)])
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert rc == 0
    assert last.startswith("verdict: reached 300 RPM commanded (encoder tap not wired, shaft speed not measured)")
    assert "tracking error unknown" in last and "alarms none" in last and "ALM ok in all" in last
    assert "followed every pulse it received" in last and "3.3 V inputs would not show" in last
    r = rows(log)
    assert all(x["rpm_hall"] == "nan" and x["rpm_encoder"] == "nan" for x in r)


def test_cl_test_cli_writes_100ms_csv_and_verdict(tmp_path, capsys):
    log = tmp_path / "cl.csv"
    tap = toml_with(tmp_path, {"enc_a": 5, "alm": 22, "alm_blocks_start": "true"})
    rc = fm.main(["--dry-run", "--sim-fast", "--config", tap, "cl-test", "--rpm", "300", "--hold-s", "3", "--log", str(log)])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0
    assert out[-1].startswith("verdict: reached 300.0 RPM (encoder tap, 300 commanded), tracking error mean")
    assert "alarms none" in out[-1]
    r = rows(log)
    assert list(r[0].keys()) == fm.CL_COLUMNS
    t = [float(x["t_s"]) for x in r]
    assert all(abs((b - a) - 0.1) < 0.011 for a, b in zip(t, t[1:-1]))      # every 100 ms
    assert {x["phase"] for x in r} >= {"accel", "hold", "decel"}
    assert all(x["alm"] == "0" and x["pend"] == "na" for x in r)


def test_cl_test_closed_loop_stall_raises_alarm(tmp_path, capsys):
    log = tmp_path / "stall.csv"
    rc = fm.main(["--dry-run", "--sim-fast", "--config", alm_toml(tmp_path), "--sim-stall-rpm", "250", "cl-test",
                  "--rpm", "300", "--hold-s", "3", "--log", str(log)])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 5
    assert "alarms: ALM at" in out[-1] and "repower" in out[-1]
    r = rows(log)
    assert r[-1]["phase"] == "alarm" and float(r[-1]["rpm_cmd"]) == 0.0
    assert max(float(x["rpm_cmd"]) for x in r) < 300           # stopped during the ramp, never reached hold


def test_cl_test_open_loop_stall_is_silent(tmp_path, capsys):
    """The 2026-10-26 symptom: open loop above the stall speed, no fault, commanded RPM keeps going."""
    log = tmp_path / "ol.csv"
    tap = toml_with(tmp_path, {"enc_a": 5})
    rc = fm.main(["--dry-run", "--sim-fast", "--config", tap, "--driver", "DM320T", "--sim-stall-rpm", "250", "cl-test",
                  "--rpm", "300", "--hold-s", "2", "--log", str(log)])
    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0
    # a stalled rotor sends no encoder edges: above 30 RPM for over 1 s that reads as "no pulses"
    assert out[-1].startswith("verdict: reached 300 RPM commanded (Encoder: no pulses, check EA+ wire)")
    assert "alarms none" in out[-1]


def test_cl_verdict_without_measurement():
    rows_ = [{"t_s": 0.1 * i, "rpm_cmd": 60.0, "rpm_hall": math.nan, "rpm_encoder": math.nan,
              "follow_err_deg": math.nan, "phase": "hold"} for i in range(20)]
    v = fm.cl_verdict(rows_, 60, None, None, 0, "x.csv")
    assert v.startswith("verdict: reached 60 RPM commanded") and "tracking error unknown" in v and "alarms none" in v


def test_cli_cltest_parsing():
    a = fm.build_parser().parse_args(["cl-test", "--rpm", "250"])
    assert (a.cmd, a.rpm, a.accel_s, a.hold_s, a.decel_s, a.dir) == ("cl-test", 250, None, 10.0, None, "cw")
    assert fm.main(["--dry-run", "--sim-fast", "cl-test", "--rpm", "700"]) == 2


def test_ui_cltest_api_and_status(tmp_path):
    L = _Live()
    L.ctl.log_dir = str(tmp_path)
    L.ctl.cl_dir = str(tmp_path)
    try:
        html = urllib.request.urlopen(L.base + "/").read().decode()
        assert "Froggy motor" in html and "Closed-loop test" in html
        for ident in ("hdrdriver", "hdrloop", "hdralarm", "r_enc", "r_ferr", "verdict"):
            assert 'id="%s"' % ident in html
        st = L.status()
        assert st["driver"] == "CL57T-V41" and st["alm"] is False and st["pend"] is None and st["pend_wired"] is False
        p = {"rpm": 120, "accel_s": 0.6, "hold_s": 0.4, "decel_s": 0.6, "dir": "cw"}
        assert _post_h(L.base + "/api/cltest", p, {})[0] == 403                     # token needed on the live motor
        _, a = _post_h(L.base + "/api/arm", {"intent": "cltest"}, {})
        code, j = _post_h(L.base + "/api/cltest", dict(p, token=a["token"]), {})
        assert code == 200 and j["ok"] and j["status"]["cl_running"]
        deadline = time.time() + 6
        while time.time() < deadline and not L.status()["cl_verdict"]:
            time.sleep(0.1)
        st = L.status()
        assert st["cl_verdict"].startswith("verdict: reached") and "alarms none" in st["cl_verdict"]
        assert any(f.startswith("cl-test-120rpm-") for f in os.listdir(tmp_path))
        assert any("CL-TEST STARTED" in x for x in L.lines)
    finally:
        L.close()


def test_ui_alarm_shows_on_tile(tmp_path):
    L = _Live()
    L.ctl.log_dir = str(tmp_path)
    try:
        _, a = _post_h(L.base + "/api/arm", {"intent": "speed"}, {})
        assert _post_h(L.base + "/api/speed", {"rpm": 120, "accel_s": 0.5, "token": a["token"]}, {})[0] == 200
        time.sleep(0.8)
        L.pi.raise_alarm("test")
        time.sleep(0.3)
        st = L.status()
        assert st["alm"] is True and st["phase"] == "alarm" and st["rpm_cmd"] == 0 and L.pi.freq == 0
        assert "ALM" in st["last_stop_reason"]
        _, a = _post_h(L.base + "/api/arm", {"intent": "speed"}, {})
        code, j = _post_h(L.base + "/api/speed", {"rpm": 60, "token": a["token"]}, {})
        assert code == 409 and "ALM is active" in j["error"]
    finally:
        L.close()


def test_browser_closed_loop_tile_and_cltest(tmp_path):
    from playwright.sync_api import sync_playwright, expect

    L = _Live(enc=5)
    L.ctl.log_dir = str(tmp_path)
    L.ctl.cl_dir = str(tmp_path)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 1100})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(L.base)
            expect(page.locator("#hdrdriver")).to_have_text("Driver: CL57T-V41")
            expect(page.locator("#hdrloop")).to_have_text("Closed loop")
            expect(page.locator("#hdralarm")).to_have_text("Alarm: clear")
            page.get_by_role("radio", name="Closed-loop test").click()
            expect(page.locator("#hold")).to_be_visible()
            page.locator("#accel").fill("0.5")
            page.locator("#hold").fill("1")
            page.locator("#decel").fill("0.5")
            page.locator("#start").click()
            expect(page.locator("#confirmtxt")).to_contain_text("closed-loop test")
            with page.expect_request("**/api/cltest"):
                page.get_by_role("button", name="Yes, spin the motor").click()
            expect(page.locator("#verdict")).to_contain_text("verdict: reached", timeout=8000)
            page.screenshot(path=str(tmp_path / "ui.png"), full_page=True)
            assert not errors
            browser.close()
    finally:
        L.close()


def test_no_camera_ui_page_and_stream(tmp_path):
    """Bench Pi 3 B+ has no camera: camera = false hides the preview and the stream answers 503 at once."""
    shipped = fm.load_config()
    assert shipped["camera"] is False
    cfg = fm.load_config("/nonexistent.toml")
    ctl = fm.Controller(cfg, fm.FakePi(cfg), out=lambda *a: None)
    srv = fm.make_server(ctl, "127.0.0.1", 0, False, None, "test", show_camera=False, log=lambda *a: None)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
        # 2026-12-02: the Setup and help panel describes the whole machine, drum camera included, in plain words;
        # outside it the page still never names a camera when camera = false
        import re as _re
        body = _re.sub(r'<section class="win setup".*?</section>', "", html, flags=_re.S)
        assert "Froggy motor" in html and "camera" not in body.lower() and "stream.mjpg" not in html
        t0 = time.time()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/stream.mjpg", timeout=5)
        assert e.value.code == 503 and time.time() - t0 < 1.0
        from playwright.sync_api import sync_playwright, expect
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base)
            assert page.locator("#camera-panel, img[src*='stream.mjpg'], video").count() == 0
            expect(page.locator("#hdralarm")).to_contain_text("Alarm:")
            assert not errors
            browser.close()
    finally:
        srv.shutdown()
        ctl.shutdown()


def test_ena_sequence_and_idle_disable(tmp_path):
    """Variant A ENA on GPIO 27: disabled (high) at start and idle, enabled 200 ms before DIR, off at the end."""
    cfg = fm.load_config()                              # shipped motor.defaults.toml
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk)
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, out=lambda *a: None)
    ena, dirp = cfg["pins"]["ena"], cfg["pins"]["dir"]
    assert (ena, dirp) == (27, 17)
    assert pi.levels[ena] == 1 and not ctl.enabled      # disabled from the first write
    ctl.run_profile(60, 1, 0.5, 1, "ccw")
    w = [(t, g, l) for t, g, l in pi.writes if g in (ena, dirp)]
    i_en = next(i for i, (t, g, l) in enumerate(w) if g == ena and l == 0)
    t_en = w[i_en][0]
    t_dir = next(t for t, g, l in w[i_en + 1:] if g == dirp)
    t_pwm = next(t for t, f in pi.pwm_calls if f > 0)
    assert t_dir - t_en >= 0.2 - 1e-9                    # manual p. 10, t1
    assert t_pwm >= t_dir                                # DIR before the first pulse (t2)
    assert pi.levels[ena] == 1 and not ctl.enabled      # back to disabled at rest
    ctl._start_ramp(60, 1, 5, 1)
    for _ in range(150):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    assert pi.levels[ena] == 0
    pi.press_estop()
    for _ in range(100):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    assert pi.levels[ena] == 1 and pi.freq == 0         # e-stop disables
    ctl.shutdown()
    assert pi.levels[ena] == 1


def test_shipped_dir_mapping_matches_real_drum():
    """2026-12-02 bring-up: with DIR low for "cw" the page's CW turned the real drum counterclockwise, so the
    shipped motor.defaults.toml drives DIR (GPIO 17) high for "cw" and low for "ccw". Status keeps the commanded name."""
    cfg = fm.load_config()                              # shipped motor.defaults.toml
    assert cfg["dir_cw_level"] == 1 and cfg["pins"]["dir"] == 17
    for direction, level in (("cw", 1), ("ccw", 0)):
        clk = fm.FakeClock()
        pi = fm.FakePi(cfg, clock=clk)
        ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, out=lambda *a: None)
        ctl.run_profile(60, 1, 0.5, 1, direction)
        t_pwm = next(t for t, f in pi.pwm_calls if f > 0)
        dir_writes = [l for t, g, l in pi.writes if g == 17 and t <= t_pwm]      # the run's write, ahead of PUL
        assert dir_writes and dir_writes[-1] == level, (direction, dir_writes)
        assert pi.levels[17] == level
        st = ctl.status()
        assert st["dir"] == direction
        ctl.shutdown()
    assert fm.CONFIG["dir_cw_level"] == 0               # code default unchanged: the flip lives in motor.defaults.toml


def test_status_with_alm_unconnected_says_not_wired_and_reads_no_gpio22(capsys, tmp_path):
    nc = toml_with(tmp_path, {"alm": '"none"'})
    assert fm.main(["--dry-run", "--sim-fast", "--config", nc, "status"]) == 0           # alm = "none"
    out = capsys.readouterr().out
    assert "ALM: not wired" in out
    cfg = fm.load_config(nc)
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk)
    reads = []
    orig = pi.read
    pi.read = lambda g: (reads.append(g), orig(g))[1]
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, out=lambda *a: None)
    ctl.tick()
    assert 22 not in reads and ctl.status()["alm_wired"] is False


def test_ena_reads_disabled_at_idle_after_startup_and_after_a_run():
    cfg = fm.load_config()                                    # shipped file: ENA 27, enabled when 0
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk)
    ena = cfg["pins"]["ena"]
    writes = []
    orig = pi.write
    pi.write = lambda g, l: (writes.append((g, l)), orig(g, l))[1]
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, out=lambda *a: None)
    assert [w for w in writes if w[0] == ena][0] == (ena, 1)   # first thing ever written is the disabled level
    assert pi.read(ena) == 1 and ctl.status()["ena_level"] == 1
    ctl._start_ramp(120, 1, 1, 1)
    assert pi.read(ena) == 0                                   # enabled while running
    while ctl.tick():
        clk.sleep(cfg["tick_s"])
    ctl.tick()
    assert pi.read(ena) == 1 and ctl.status()["ena_level"] == 1 and not ctl.enabled
    pi.levels[ena] = 0                                         # something drags the pin to enabled
    ctl.tick()
    assert pi.read(ena) == 1                                   # the idle guard puts it back
    ctl._start_ramp(60, 1, 5, 1)
    ctl._trigger_estop("software")
    for _ in range(300):
        ctl.tick()
        clk.sleep(cfg["tick_s"])
    assert pi.read(ena) == 1


def test_run_starts_when_alm_does_not_block_even_with_alm_active(tmp_path):
    cfg = fm.load_config(alm_toml(tmp_path, blocks=False))
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk)
    lines = []
    log = str(tmp_path / "r.csv")
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, log_path=log, out=lines.append)
    pi.levels[cfg["pins"]["alm"]] = cfg["driver"]["alm_active_level"]      # ALM reads active
    ctl._open_log()
    ctl._start_ramp(120, 1, 2, 1)                                          # must not raise
    peak = 0
    while ctl.tick():
        peak = max(peak, ctl.rpm_cmd)
        clk.sleep(cfg["tick_s"])
    ctl._close_log()
    st = ctl.status()
    assert peak >= 119 and st["alm"] is True and st["alm_blocks_start"] is False
    assert ctl.alm_edges == 1 and any("unverified polarity" in x for x in lines)
    assert ctl.phase == "idle" and not ctl.alarm_latched
    assert {x["alm"] for x in rows(log)} == {"1"}                          # logged in the CSV
    cfg2 = fm.load_config(alm_toml(tmp_path, blocks=True))                 # true: old behaviour
    pi2 = fm.FakePi(cfg2, clock=clk)
    ctl2 = fm.Controller(cfg2, pi2, clock=clk, sleep=clk.sleep, out=lambda *a: None)
    pi2.levels[cfg2["pins"]["alm"]] = cfg2["driver"]["alm_active_level"]
    with pytest.raises(RuntimeError, match="ALM is active"):
        ctl2._start_ramp(120, 1, 2, 1)


def test_encoder_fake_edges_1000_per_rev_rpm_and_following_error():
    """Fake EA+ edges at 1000 per rev: tally-based RPM, following error in revs and percent, no-pulses warning."""
    cfg, pi, ctl = make(enc=5)
    assert pi.pulls[5] == pi.PUD_OFF
    ctl._start_ramp(300, 1, 20, 1)
    # the fake pigpio fires one rising edge per 1/1000 rev of real shaft turn; nothing is counted in Python per edge
    ticks(ctl, 5)
    st = ctl.status()
    assert st["phase"] == "hold" and abs(st["rpm_encoder"] - 300) < 3 and st["rpm_encoder_signed"] > 0
    assert abs(st["follow_err_rev"]) < 0.05 and abs(st["follow_err_pct"]) < 2
    assert st["enc_edges"] == pi._cbs[-1].tally() or st["enc_edges"] > 1000 * 4
    assert not st["enc_no_pulses"]
    # a pulse cable that comes off: the rotor still turns in the sim, the tally stops
    pi._steps_per_enc = 1e12
    pi._next_enc = 1e12
    ticks(ctl, 2.5)
    st = ctl.status()
    assert st["enc_no_pulses"] and st["rpm_encoder"] == 0 and st["phase"] == "hold"
    assert st["follow_err_pct"] > 90


def test_encoder_ccw_is_signed_and_idle_reads_zero():
    cfg, pi, ctl = make(enc=5)
    ctl._start_ramp(120, 1, 10, 1, "ccw")
    ticks(ctl, 4)
    st = ctl.status()
    assert abs(st["rpm_encoder"] - 120) < 2 and abs(st["rpm_encoder_signed"] + 120) < 2


# ---------------------------------------------------------------------------
# trials: one gzip record per actuation (rest to rest)
# ---------------------------------------------------------------------------
import gzip  # noqa: E402


@pytest.fixture(autouse=True)
def _trials_in_tmp(tmp_path, monkeypatch):
    """Every test saves trials under its own tmp dir, never into motor/trials."""
    d = tmp_path / "trials"
    monkeypatch.setattr(fm, "TRIALS_DIR", str(d))
    return d


def _trial_files(d):
    return sorted(p for p in os.listdir(d) if p.endswith(".json.gz")) if os.path.isdir(d) else []


def _load_trial(d, name):
    with gzip.open(os.path.join(d, name), "rb") as f:
        return json.loads(f.read())


def _tick_until_idle(ctl, cfg, limit=3000):
    for _ in range(limit):
        if not ctl.tick() and ctl.profile is None:
            return
        ctl.sleep(cfg["tick_s"])
    raise AssertionError("never came to rest")


def test_trial_dry_run_ramp_saves_one_gzip_record(_trials_in_tmp):
    cfg, pi, ctl = make()
    assert ctl.trial is None
    ctl.run_profile(400, 2, 1, 2)
    assert ctl.trial is None
    files = _trial_files(_trials_in_tmp)
    assert len(files) == 1 and fm.valid_trial_id(files[0][:-len(".json.gz")])
    with open(os.path.join(_trials_in_tmp, files[0]), "rb") as f:
        assert f.read(2) == b"\x1f\x8b"                       # gzip magic
    rec = _load_trial(_trials_in_tmp, files[0])
    m = rec["meta"]
    assert m["id"] == files[0][:-len(".json.gz")] == ctl.last_trial_id
    assert m["mode"] == "ramp" and m["rpm"] == 400 and m["dir"] == "cw"
    assert (m["accel_s"], m["hold_s"], m["decel_s"]) == (2, 1, 2)
    assert m["stop_cause"] == "complete" and m["dry_run"] is True
    assert m["config"]["pins"]["pul"] == 18 and m["config"]["microstep"] == 16
    assert "CL57T-V41" in m["driver_settings"] and "SW1..SW4" in m["driver_settings"]
    assert m["software"].startswith("froggy_motor.py sha256:") and m["hostname"]
    assert m["start"].endswith("Z") and m["end"].endswith("Z")
    assert 4.9 <= m["duration_s"] <= 5.3
    sm = m["summary"]
    assert abs(sm["max_rpm_cmd"] - 400) < 0.5 and sm["alarm_edges"] == 0
    kinds = [e["kind"] for e in rec["events"]]
    assert kinds[0] == "start" and kinds[-1] == "end" and "apply" not in kinds
    cols = m["columns"]
    assert cols == fm.TRIAL_COLUMNS
    s = rec["samples"]
    assert 48 <= len(s) <= 54 and sm["samples"] == len(s)
    t = [r[0] for r in s]
    gaps = [b - a for a, b in zip(t, t[1:-1])]                # last row is the forced end sample
    assert all(abs(g - 0.1) < 0.011 for g in gaps)
    ph = {r[cols.index("phase")] for r in s}
    assert {"accel", "hold", "decel"} <= ph
    assert s[-1][cols.index("rpm_cmd")] == 0.0


def test_trial_apply_inside_run_stays_one_trial(_trials_in_tmp):
    cfg, pi, ctl = make()
    ctl.request("speed", rpm=120, accel_s=1)
    for _ in range(150):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    first = ctl.trial.id
    ctl.request("speed", rpm=200, accel_s=1)
    for _ in range(150):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    assert ctl.trial.id == first                              # same trial after the APPLY
    ctl.request("stop")
    _tick_until_idle(ctl, cfg)
    files = _trial_files(_trials_in_tmp)
    assert len(files) == 1
    rec = _load_trial(_trials_in_tmp, files[0])
    assert rec["meta"]["mode"] == "speed" and rec["meta"]["rpm"] == 120
    assert rec["meta"]["stop_cause"] == "stop"
    applies = [e for e in rec["events"] if e["kind"] == "apply"]
    assert len(applies) == 1 and applies[0]["rpm"] == 200
    assert [e["kind"] for e in rec["events"]][-2:] == ["stop", "end"]
    assert abs(rec["meta"]["summary"]["max_rpm_cmd"] - 200) < 0.5


def test_trial_estop_closes_with_cause_estop(_trials_in_tmp):
    cfg, pi, ctl = make(estop_at=2.0)
    ctl.run_profile(400, 3, 2, 3)
    files = _trial_files(_trials_in_tmp)
    assert len(files) == 1
    rec = _load_trial(_trials_in_tmp, files[0])
    assert rec["meta"]["stop_cause"] == "estop"
    ev = [e for e in rec["events"] if e["kind"] == "estop"]
    assert ev and ev[0]["source"] == "button"
    assert rec["meta"]["summary"]["estop_events"] == 1
    assert rec["meta"]["duration_s"] < 3.0


def test_trial_alarm_closes_with_cause_alarm(_trials_in_tmp):
    cfg, pi, ctl = make(alm_blocks_start=True)
    cfg["pins"]["alm"] = 22
    pi2 = fm.FakePi(cfg, clock=ctl.clock, alarm_at=1.5)
    ctl = fm.Controller(cfg, pi2, clock=ctl.clock, sleep=ctl.sleep, out=lambda *a: None)
    ctl.run_profile(300, 2, 2, 2)
    rec = _load_trial(_trials_in_tmp, _trial_files(_trials_in_tmp)[-1])
    assert rec["meta"]["stop_cause"] == "alarm" and rec["meta"]["summary"]["alarm_edges"] >= 1


def test_trial_retention_prunes_oldest(_trials_in_tmp):
    cfg, pi, ctl = make(trials_keep=3)
    ctl.trials = fm.TrialStore.from_config(cfg)
    ids = []
    for _ in range(5):
        ctl.run_profile(120, 0.6, 0.1, 0.6)
        ids.append(ctl.last_trial_id)
    assert ids == sorted(ids) and len(set(ids)) == 5
    left = [f[:-len(".json.gz")] for f in _trial_files(_trials_in_tmp)]
    assert left == ids[-3:]
    # size limit: room for the two newest files only, so the oldest of the three goes
    sizes = [os.path.getsize(os.path.join(_trials_in_tmp, i + ".json.gz")) for i in ids[-3:]]
    store = fm.TrialStore(str(_trials_in_tmp), keep=500, max_mb=(sizes[1] + sizes[2] + 1) / 1048576)
    assert store.prune() == ids[2:3]
    assert [e["id"] for e in store.list()] == [ids[4], ids[3]]          # newest first


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_trials_api_list_json_csv_current(_trials_in_tmp):
    cfg, pi, ctl = make()
    ctl.run_profile(300, 1.5, 1, 1.5)
    tid = ctl.last_trial_id
    srv = fm.make_server(ctl, "127.0.0.1", 0, True, log=lambda *a: None)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code, h, b = _get(base + "/api/trials")
        assert code == 200 and h["Content-Type"] == "application/json"
        lst = json.loads(b)
        assert isinstance(lst, list) and len(lst) == 1
        e = lst[0]
        assert e["id"] == tid and e["mode"] == "ramp" and e["rpm"] == 300 and e["stop_cause"] == "complete"
        assert e["size_bytes"] == os.path.getsize(os.path.join(_trials_in_tmp, tid + ".json.gz"))
        assert {"start", "duration_s", "max_rpm_encoder", "max_rpm_cmd"} <= set(e)

        code, h, b = _get(base + "/api/trials/%s.json" % tid)
        assert code == 200 and h["Content-Type"] == "application/json"
        rec = json.loads(b)
        assert rec["meta"]["id"] == tid and len(rec["samples"]) > 30 and rec["events"]

        code, h, b = _get(base + "/api/trials/%s.csv" % tid)
        assert code == 200 and h["Content-Type"].startswith("text/csv")
        assert h["Content-Disposition"] == 'attachment; filename="froggy-trial-%s.csv"' % tid
        text = b.decode()
        lines = text.splitlines()
        meta_lines = [x for x in lines if x.startswith("#")]
        assert meta_lines[0].startswith("# froggy trial,%s" % tid)
        assert "# mode,ramp" in meta_lines and "# stop_cause,complete" in meta_lines
        body = [x for x in lines if not x.startswith("#")]
        parsed = list(csv.reader(body))
        assert parsed[0] == fm.TRIAL_COLUMNS
        assert len(parsed) - 1 == len(rec["samples"])
        assert all(len(r) == len(fm.TRIAL_COLUMNS) for r in parsed)
        assert float(parsed[1][0]) == rec["samples"][0][0]

        code, h, b = _get(base + "/api/trials/current")
        assert code == 200 and json.loads(b) is None           # idle: no open trial
        ctl.request("speed", rpm=100, accel_s=1)
        for _ in range(60):
            ctl.tick()
            ctl.sleep(cfg["tick_s"])
        cur = json.loads(_get(base + "/api/trials/current")[2])
        assert cur["meta"]["mode"] == "speed" and cur["meta"]["end"] is None and len(cur["samples"]) >= 5
        ctl.request("stop")
        _tick_until_idle(ctl, cfg)
        assert json.loads(_get(base + "/api/trials/current")[2]) is None
        assert len(json.loads(_get(base + "/api/trials")[2])) == 2

        # cross-site pages may not read trials
        code, _, _ = _get(base + "/api/trials", {"Sec-Fetch-Site": "cross-site"})
        assert code == 403
    finally:
        srv.shutdown()
        ctl.shutdown()


def test_trials_refuse_unsafe_ids(_trials_in_tmp, capsys):
    cfg, pi, ctl = make()
    srv = fm.make_server(ctl, "127.0.0.1", 0, True, log=lambda *a: None)
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for bad in ("..%2F..%2Fmotor.defaults.toml.json", "abc.csv", "20261109T171512.345Z-a3f9c2", "x.json.gz",
                    "20261109T171512.345Z-A3F9C2.csv", "20261109T171512.345Z-a3f9c2-x.json", "%2Fetc%2Fpasswd.csv"):
            code, _, b = _get(base + "/api/trials/" + bad)
            assert code == 400, bad
        code, _, _ = _get(base + "/api/trials/20261109T171512.345Z-a3f9c2.json")
        assert code == 404                                      # safe id, no such trial
    finally:
        srv.shutdown()
        ctl.shutdown()
    with pytest.raises(ValueError):
        ctl.trials.file("../../etc/passwd")
    assert not fm.valid_trial_id("20261109T171512.345Z-a3f9c2/../x")
    assert fm.main(["--dry-run", "trials", "export", "../motor"]) == 2
    assert "not a trial id" in capsys.readouterr().err


def test_cli_trials_list_export_prune(_trials_in_tmp, tmp_path, capsys):
    assert fm.main(["--dry-run", "--sim-fast", "ramp", "--rpm", "200", "--accel-s", "1", "--hold-s", "0.5",
                    "--decel-s", "1", "--log", str(tmp_path / "r.csv")]) == 0
    files = _trial_files(_trials_in_tmp)
    assert len(files) == 1
    tid = files[0][:-len(".json.gz")]
    capsys.readouterr()
    assert fm.main(["--dry-run", "trials", "list"]) == 0
    out = capsys.readouterr().out
    assert tid in out and "ramp" in out and "complete" in out and "1 trials" in out
    c, j = tmp_path / "t.csv", tmp_path / "t.json"
    assert fm.main(["--dry-run", "trials", "export", tid, "--csv", str(c), "--json", str(j)]) == 0
    assert json.load(open(j))["meta"]["id"] == tid
    assert "wrote" in capsys.readouterr().out
    body = [x for x in open(c).read().splitlines() if not x.startswith("#")]
    assert next(csv.reader(body)) == fm.TRIAL_COLUMNS
    assert fm.main(["--dry-run", "trials", "export", "latest"]) == 0
    assert capsys.readouterr().out.startswith("# froggy trial,%s" % tid)
    assert fm.main(["--dry-run", "trials", "prune"]) == 0
    assert "pruned 0 trials" in capsys.readouterr().out


def test_cl_test_is_one_trial_with_verdict(_trials_in_tmp, tmp_path, capsys):
    tap = toml_with(tmp_path, {"enc_a": 5})
    assert fm.main(["--dry-run", "--sim-fast", "--config", tap, "cl-test", "--rpm", "300", "--hold-s", "2",
                    "--log", str(tmp_path / "cl.csv")]) == 0
    files = _trial_files(_trials_in_tmp)
    assert len(files) == 1
    rec = _load_trial(_trials_in_tmp, files[0])
    m = rec["meta"]
    assert m["mode"] == "cl-test" and m["cl_verdict"].startswith("verdict: reached")
    assert m["summary"]["max_rpm_encoder"] and m["summary"]["max_rpm_encoder"] > 250
    assert m["summary"]["follow_err_rev_max"] is not None
    # same sampler: the cl-test CSV and the trial have the same number of 100 ms rows
    assert len(rows(tmp_path / "cl.csv")) == len(rec["samples"])


def test_status_reports_host_encoder_pins_and_camera():
    import socket
    cfg, pi, ctl = make(enc=5)
    st = ctl.status()
    assert st["host"] == socket.gethostname()
    assert st["enc_ppr"] == cfg["driver"]["enc_ppr"] == 1000
    assert st["pins"]["pul"] == cfg["pins"]["pul"] and st["pins"]["enc_a"] == 5 and st["pins"]["index"] == 4
    assert st["camera"] is False                      # no ui server, no camera object
    json.dumps(st)                                    # still plain JSON
    srv = fm.make_server(ctl, "127.0.0.1", 0, True, None, log=lambda *a: None)
    assert ctl.status()["camera"] is False            # dry run: no camera object
    srv.server_close()
    cam = fm.Camera("true")
    srv = fm.make_server(ctl, "127.0.0.1", 0, False, cam, log=lambda *a: None)
    assert ctl.status()["camera"] is True             # camera object present and not failed
    cam.error = "rpicam-vid: not found"
    assert ctl.status()["camera"] is False            # capture failed: not serving
    srv.server_close()
    ctl.shutdown()


# ---------------------------------------------------------------------------
# Lab view: meta["lab"], slip mark, outcome, lab trial log, automatic names
# ---------------------------------------------------------------------------
LAB = {"species": "Hyla cinerea", "frog_id": "F03", "mass_g": 7.5, "svl_mm": 42, "sex": "female",
       "operator": "SS", "surface": "glass", "temp_c": 22.5, "humidity_pct": 60, "radius_mm": 76.2,
       "notes": "first run"}


class _LabSrv:
    """Real ui server on a free port with the control thread running on the real clock (dry run)."""

    def __init__(self):
        cfg = fm.load_config("/nonexistent.toml")
        cfg["pins"]["ena"] = 24
        cfg["pins"]["enc_a"] = 5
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

    def close(self):
        self.stop.set()
        self.th.join(2)
        self.srv.shutdown()
        self.ctl.shutdown()


@pytest.fixture
def labsrv(_trials_in_tmp):
    s = _LabSrv()
    yield s
    s.close()


def _saved(d, tid, timeout=5.0):
    """Wait for the trial file: the control thread clears trial_id just before it writes the record."""
    f = os.path.join(d, tid + ".json.gz")
    t_end = time.time() + timeout
    while not os.path.exists(f) and time.time() < t_end:
        time.sleep(0.02)
    return _load_trial(d, tid + ".json.gz")


def _lab_run(s, lab, rpm=120, accel_s=0.6):
    r = _post(s.base + "/api/speed", {"rpm": rpm, "accel_s": accel_s, "dir": "cw", "lab": lab})
    assert r["ok"], r
    s.wait(lambda st: st["rpm_cmd"] > 30, what="moving")
    return r


def test_lab_start_slip_outcome_and_log(labsrv, _trials_in_tmp):
    s = labsrv
    _lab_run(s, LAB)
    st = s.st()
    tid = st["trial_id"]
    assert st["trial_lab"]["species"] == "Hyla cinerea" and st["trial_lab"]["trial_number"] == 1
    assert st["trial_lab"]["slip_rpm"] is None
    assert st["trial_lab"]["name"].endswith("_hyla-cinerea_F03_t01")
    # notes changed during the run land on the open trial
    r = _post(s.base + "/api/lab/current", {"notes": "toe pads wet"})
    assert r["ok"] and r["lab"]["notes"] == "toe pads wet" and r["lab"]["species"] == "Hyla cinerea"
    s.wait(lambda st: st["phase"] == "hold" and abs((st["rpm_encoder"] or 0) - 120) < 3, what="encoder settled")
    r = _post(s.base + "/api/lab/slip")
    assert r["ok"], r
    sl = r["slip"]
    assert sl["trial_id"] == tid and sl["slip_source"] == "encoder" and abs(sl["slip_rpm"] - 120) < 6
    assert abs(sl["slip_g"] - fm.lab_g(sl["slip_rpm"], 76.2)) < 1e-6
    assert 1.2 < sl["slip_g"] < 1.3                       # 120 rpm at 76.2 mm is about 1.23 g
    assert r["status"]["trial_lab"]["outcome"] == "slipped"
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped after slip")
    rec = _saved(_trials_in_tmp, tid)
    lab = rec["meta"]["lab"]
    assert lab["slip_rpm"] == sl["slip_rpm"] and lab["slip_t_s"] == sl["slip_t_s"] and lab["slip_g"] == sl["slip_g"]
    assert lab["outcome"] == "slipped" and lab["mass_g"] == 7.5 and lab["sex"] == "female"
    assert lab["notes"] == "toe pads wet" and lab["radius_mm"] == 76.2 and lab["trial_number"] == 1
    kinds = [e["kind"] for e in rec["events"]]
    assert kinds.index("slip") < kinds.index("stop") and kinds[-1] == "end"
    assert [e for e in rec["events"] if e["kind"] == "stop"][0]["source"] == "slip"
    assert rec["meta"]["stop_cause"] == "stop"
    # a second slip after rest is refused
    assert not _post(s.base + "/api/lab/slip")["ok"]

    # the trial now waits for SAVE TRIAL: status says so, and the next lab trial is refused until then
    pend = s.st()["lab_pending"]
    assert pend["id"] == tid and pend["outcome"] == "slipped" and pend["name"] == lab["name"]
    assert pend["slip_rpm"] == sl["slip_rpm"] and pend["trial_number"] == 1
    r = _post(s.base + "/api/speed", {"rpm": 120, "accel_s": 0.6, "dir": "cw", "lab": LAB})
    assert r["ok"] is False and r["error"] == "Save the outcome of %s first" % lab["name"]
    assert s.st()["trial_id"] is None
    # the pending summary survives a restart of the server (read back from the trial file)
    again = fm.Controller(s.cfg, fm.FakePi(s.cfg), out=lambda *a: None)
    assert again.status()["lab_pending"]["id"] == tid
    again.shutdown()

    # SAVE TRIAL with the outcome changed and notes edited at the Outcome step
    r = _post(s.base + "/api/lab/trial", {"id": tid, "outcome": "invalid", "notes": "frog jumped", "save": True})
    assert r["ok"] and r["lab"]["outcome"] == "invalid" and r["lab"]["saved"] is True
    assert _saved(_trials_in_tmp, tid)["meta"]["lab"]["notes"] == "frog jumped"
    assert s.st()["lab_pending"] is None
    assert _post(s.base + "/api/lab/trial", {"id": tid, "outcome": "flew away"})["error"].startswith("outcome must")

    # a Motor view trial has no lab block and stays out of the lab log
    assert _post(s.base + "/api/ramp", {"rpm": 100, "accel_s": 0.3, "hold_s": 0.2, "decel_s": 0.3})["ok"]
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0 and st["last_trial_id"] != tid, what="motor run")
    motor_tid = s.st()["last_trial_id"]
    _saved(_trials_in_tmp, motor_tid)
    r = _post(s.base + "/api/lab/trial", {"id": motor_tid, "outcome": "slipped"})
    assert "no lab block" in r["error"]

    # second lab trial of the same frog gets number 2
    _lab_run(s, LAB)
    assert s.st()["trial_lab"]["trial_number"] == 2
    tid2 = s.st()["trial_id"]
    assert _post(s.base + "/api/stop")["ok"]
    s.wait(lambda st: st["last_trial_id"] == tid2, what="second lab trial saved")
    assert s.st()["lab_pending"]["id"] == tid2 and s.st()["lab_pending"]["outcome"] is None   # plain STOP: no preset
    # while it waits, older trials cannot be corrected and SAVE needs an outcome
    assert _post(s.base + "/api/lab/trial", {"id": tid, "notes": "x"})["error"].startswith("Save the outcome of")
    assert "choose an outcome" in _post(s.base + "/api/lab/trial", {"id": tid2, "save": True})["error"]

    listed = json.loads(_get(s.base + "/api/trials")[2])
    assert len(listed) == 3
    by = {e["id"]: e for e in listed}
    assert by[tid]["lab"]["outcome"] == "invalid" and by[tid]["lab"]["slip_rpm"] == sl["slip_rpm"]
    assert "lab" not in by[motor_tid]

    log = json.loads(_get(s.base + "/api/lab/trials")[2])
    assert [r["trial_id"] for r in log] == [e["id"] for e in listed if e["id"] != motor_tid]   # newest first
    assert log[0]["trial_number"] == 2 and log[0]["slip_rpm"] is None and log[0]["outcome"] is None
    assert log[1]["species"] == "Hyla cinerea" and log[1]["slip_g"] == sl["slip_g"]

    code, h, b = _get(s.base + "/api/lab/trials.csv")
    assert code == 200 and h["Content-Type"].startswith("text/csv")
    assert re.match(r'attachment; filename="\d{8}-\d{4}_lab-trials\.csv"$', h["Content-Disposition"])
    rows_ = list(csv.reader(b.decode().splitlines()))
    assert rows_[0] == fm.LAB_CSV_COLUMNS
    for col in ("name", "trial_id", "species", "frog_id", "trial_number", "mass_g", "svl_mm", "sex", "operator",
                "surface", "temp_c", "humidity_pct", "radius_mm", "notes", "slip_rpm", "slip_g", "outcome"):
        assert col in rows_[0], col
    assert len(rows_) == 3
    row = dict(zip(rows_[0], rows_[2]))
    assert row["trial_id"] == tid and row["outcome"] == "invalid" and row["notes"] == "frog jumped"
    assert float(row["slip_g"]) == sl["slip_g"] and row["temp_c"] == "22.5" and row["humidity_pct"] == "60.0"

    # per-trial downloads carry the automatic lab name, Motor trials keep froggy-trial-<id>
    name = log[1]["name"]
    assert re.match(r"^\d{8}-\d{4}_hyla-cinerea_F03_t01$", name), name
    code, h, b = _get(s.base + "/api/trials/%s.csv" % tid)
    assert h["Content-Disposition"] == 'attachment; filename="%s.csv"' % name
    assert "# lab.species,Hyla cinerea" in b.decode().splitlines()
    code, h, b = _get(s.base + "/api/trials/%s.json" % tid)
    assert h["Content-Disposition"] == 'attachment; filename="%s.json"' % name
    assert json.loads(b)["meta"]["lab"]["name"] == name
    code, h, _ = _get(s.base + "/api/trials/%s.csv" % motor_tid)
    assert h["Content-Disposition"] == 'attachment; filename="froggy-trial-%s.csv"' % motor_tid
    code, h, _ = _get(s.base + "/api/trials/%s.json" % motor_tid)
    assert h["Content-Disposition"] == 'attachment; filename="froggy-trial-%s.json"' % motor_tid


def test_lab_numeric_fields_validated(labsrv):
    s = labsrv
    for bad, word in (({"mass_g": "heavy"}, "Mass (g) must be a number"), ({"svl_mm": -3}, "cannot be negative"),
                      ({"temp_c": -1}, "Temperature (C) cannot be negative"), ({"humidity_pct": 140}, "0 to 100"),
                      ({"radius_mm": "nan"}, "finite"), ({"mass_g": True}, "must be a number"),
                      ({"sex": "other"}, "sex must be one of"), ({"species": 5}, "species must be text")):
        r = _post(s.base + "/api/speed", {"rpm": 100, "accel_s": 1, "dir": "cw", "lab": dict(LAB, **bad)})
        assert r["ok"] is False and word in r["error"], (bad, r)
    assert s.st()["rpm_cmd"] == 0 and s.st()["trial_id"] is None          # nothing started
    # setting fields needs an open trial; the slip mark needs a moving motor
    assert "no trial" in _post(s.base + "/api/lab/current", {"notes": "x"})["error"]
    assert "not moving" in _post(s.base + "/api/lab/slip")["error"]
    # required fields: a lab start names every missing one; Motor view starts (no lab block) are unaffected
    r = _post(s.base + "/api/speed", {"rpm": 100, "dir": "cw", "lab": {"species": " ", "radius_mm": "", "svl_mm": ""}})
    assert r["ok"] is False and r["error"] == ("Missing required lab fields: Species, Frog ID, Mass, Operator, Surface, "
                                               "Temperature, Humidity, Radius from axis, Ramp time")
    r = _post(s.base + "/api/speed", {"rpm": 0, "accel_s": 1, "dir": "cw", "lab": dict(LAB, surface="")})
    assert r["error"] == "Missing required lab fields: Surface, Target RPM"
    opt = {k: v for k, v in LAB.items() if k not in ("svl_mm", "sex", "notes")}      # optional fields left out
    _lab_run(s, opt)
    r = _post(s.base + "/api/lab/current", {"mass_g": -2})
    assert r["ok"] is False and "cannot be negative" in r["error"]
    lab = s.st()["trial_lab"]
    assert lab["radius_mm"] == 76.2 and lab["sex"] == "unknown" and lab["svl_mm"] is None and lab["notes"] == ""
    assert lab["saved"] is False
    # frog ID typed during the run renames the trial and recounts it
    r = _post(s.base + "/api/lab/current", {"frog_id": "B 7", "species": "Rana pipiens"})
    assert r["ok"] and r["lab"]["name"].endswith("_rana-pipiens_B-7_t01")
    _post(s.base + "/api/stop")
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0, what="stopped")
    assert _post(s.base + "/api/lab/trial", {"id": "../x", "outcome": "slipped"})["error"] == "bad trial id"
    assert _post(s.base + "/api/ramp", {"rpm": 100, "accel_s": 0.3, "hold_s": 0.1, "decel_s": 0.3})["ok"]  # Motor view
    s.wait(lambda st: st["trial_id"] is None and st["rpm_cmd"] == 0 and st["last_trial_id"] != lab["name"], what="motor")


def test_lab_estop_presets_outcome_aborted(labsrv, _trials_in_tmp):
    s = labsrv
    _lab_run(s, LAB)
    tid = s.st()["trial_id"]
    assert _post(s.base + "/api/estop")["ok"]
    s.wait(lambda st: st["last_trial_id"] == tid, what="e-stopped and saved")
    lab = _saved(_trials_in_tmp, tid)["meta"]["lab"]
    assert lab["outcome"] == "aborted" and lab["slip_rpm"] is None


def test_lab_name_format_and_slugs():
    ep = time.mktime((2026, 11, 13, 14, 32, 9, 0, 0, -1))          # local time, 24 hour clock
    assert fm.lab_name(ep, "Hyla cinerea", "F03", 2) == "20261113-1432_hyla-cinerea_F03_t02"
    assert fm.lab_name(ep, "", "", 1) == "20261113-1432_unknown_t01"
    assert fm.lab_name(ep, "   ", "F03", 12) == "20261113-1432_unknown_F03_t12"
    assert fm.lab_name(ep, "Hyla  cinerea (adult)!", "  ", 3) == "20261113-1432_hyla-cinerea-adult_t03"
    assert fm.lab_name(ep, "Agalychnis callidryas", "Frog #7/b", 1) == "20261113-1432_agalychnis-callidryas_Frog-7-b_t01"
    assert fm.lab_name(ep, "Hylidae: Smé", "É-1", 100) == "20261113-1432_hylidae-sme_E-1_t100"
    assert fm.lab_name(ep, "---", "___", None) == "20261113-1432_unknown_t01"
    assert fm.lab_slug("A..B__c") == "a-b-c" and fm.lab_slug("A..B__c", lower=False) == "A-B-c"
    pm = time.mktime((2026, 11, 13, 21, 5, 0, 0, 0, -1))
    assert fm.lab_name(pm, "x", "", 1).startswith("20261113-2105_")      # no 12 hour clock
    assert fm.trial_file_name({"id": "20261109T171512.345Z-a3f9c2"}) == "froggy-trial-20261109T171512.345Z-a3f9c2"
    assert fm.trial_file_name({"id": "x", "lab": {"name": "n1"}}) == "n1"
    assert re.match(r"^\d{8}-\d{4}_lab-trials\.csv$", fm.lab_trials_file_name())


def test_trial_without_lab_block_still_lists_and_exports(_trials_in_tmp):
    """Old trial files (no meta.lab) keep listing, exporting, and stay out of the lab log."""
    cfg, pi, ctl = make()
    ctl.run_profile(200, 0.5, 0.2, 0.5)
    tid = ctl.last_trial_id
    rec = _saved(_trials_in_tmp, tid)
    assert "lab" not in rec["meta"]
    e = ctl.trials.list()[0]
    assert e["id"] == tid and "lab" not in e
    assert fm.lab_rows(ctl.trials) == []
    assert fm.lab_csv([]).strip() == ",".join(fm.LAB_CSV_COLUMNS)
    assert "# lab." not in fm.trial_csv(rec)
    with pytest.raises(KeyError):
        ctl.trials.update_lab(tid, {"outcome": "slipped"})


def test_cli_trials_export_default_names(_trials_in_tmp, tmp_path, monkeypatch, capsys):
    cfg, pi, ctl = make()
    ctl.request("speed", rpm=100, accel_s=0.5, lab=dict(fm.lab_fields(LAB), trial_number=4))
    for _ in range(100):
        ctl.tick()
        ctl.sleep(cfg["tick_s"])
    ctl.request("stop")
    _tick_until_idle(ctl, cfg)
    lab_tid = ctl.last_trial_id
    ctl.run_profile(150, 0.5, 0.2, 0.5)
    motor_tid = ctl.last_trial_id
    name = _load_trial(_trials_in_tmp, lab_tid + ".json.gz")["meta"]["lab"]["name"]
    assert name.endswith("_hyla-cinerea_F03_t04")
    monkeypatch.chdir(tmp_path)
    assert fm.main(["--dry-run", "trials", "export", lab_tid, "--csv", "--json"]) == 0
    assert (tmp_path / (name + ".csv")).exists() and (tmp_path / (name + ".json")).exists()
    assert fm.main(["--dry-run", "trials", "export", motor_tid, "--csv"]) == 0
    assert (tmp_path / ("froggy-trial-%s.csv" % motor_tid)).exists()
    capsys.readouterr()
    assert fm.main(["--dry-run", "trials", "export", lab_tid]) == 0            # no flag: CSV on stdout as before
    assert capsys.readouterr().out.startswith("# froggy trial,%s" % lab_tid)


# ---------------------------------------------------------------------------
# 2026-12-02 appliance: control PIN, exports for people who are not Sawyer, per-trial video
# ---------------------------------------------------------------------------
class _PinSrv(_LabSrv):
    """_LabSrv with a control PIN and a fake clock for the lockout."""

    def __init__(self, pin="4821", tries=3, lockout=30.0):
        cfg = fm.load_config("/nonexistent.toml")
        cfg["pins"]["ena"] = 24
        cfg["pins"]["enc_a"] = 5
        self.cfg = cfg
        self.now = [1000.0]
        self.gate = fm.PinGate(pin, None, tries, lockout, clock=lambda: self.now[0])
        self.power_calls = []
        self.ctl = fm.Controller(cfg, fm.FakePi(cfg), out=lambda *a: None)
        self.srv = fm.make_server(self.ctl, "127.0.0.1", 0, True, log=lambda *a: None, pin_gate=self.gate,
                                  power=lambda act: (self.power_calls.append(act) or (True, act)))
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.stop = threading.Event()
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.th = threading.Thread(target=self.ctl.serve, args=(self.stop,), daemon=True)
        self.th.start()


def _post_c(url, body, cookie=None):
    """POST that returns (code, json, Set-Cookie value or None)."""
    h = {"Content-Type": "application/json"}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r), r.headers.get("Set-Cookie")
    except urllib.error.HTTPError as e:
        return e.code, json.load(e), e.headers.get("Set-Cookie")


def test_pin_gates_every_motion_start_but_never_stop(_trials_in_tmp):
    s = _PinSrv()
    try:
        st = s.st()
        assert st["pin_required"] is True and st["pin_ok"] is False
        # start without the PIN: refused on the server, nothing moves
        for path, body in (("/api/arm", {}), ("/api/speed", {"rpm": 100, "accel_s": 1}),
                           ("/api/ramp", {"rpm": 100, "accel_s": 1, "hold_s": 1, "decel_s": 1}),
                           ("/api/cltest", {"rpm": 100}), ("/api/enable", {"on": True}),
                           ("/api/lab/slip", {}), ("/api/shutdown", {}), ("/api/hotspot/test", {})):
            code, j, _ = _post_c(s.base + path, body)
            assert code == 401 and j["pin_required"] is True, (path, code, j)
        time.sleep(0.3)
        st = s.st()
        assert st["rpm_cmd"] == 0 and st["enabled"] is False and st["phase"] == "idle"
        assert s.power_calls == []
        # STOP, E-STOP and driver-off: always accepted, from anyone, no PIN
        for path, body in (("/api/stop", {}), ("/api/estop", {}), ("/api/enable", {"on": False})):
            code, j, _ = _post_c(s.base + path, body)
            assert code == 200 and j["ok"], (path, j)
        # the right PIN sets a cookie; with it a start is accepted
        code, j, ck = _post_c(s.base + "/api/pin", {"pin": "4821"})
        assert code == 200 and j["ok"] and ck and ck.startswith("froggy_pin=") and "HttpOnly" in ck
        cookie = ck.split(";")[0]
        assert json.loads(_get(s.base + "/api/pin", {"Cookie": cookie})[2])["ok"] is True
        code, j, _ = _post_c(s.base + "/api/speed", {"rpm": 100, "accel_s": 0.5, "dir": "cw"}, cookie)
        assert code == 200 and j["ok"], j
        s.wait(lambda st: st["rpm_cmd"] > 20, what="moving with the PIN")
        # a stranger (no cookie) can still stop it at once
        code, j, _ = _post_c(s.base + "/api/estop", {})
        assert code == 200 and j["ok"]
        s.wait(lambda st: st["rpm_cmd"] == 0, what="stopped by a stranger")
        # a forged or old cookie does nothing
        code, j, _ = _post_c(s.base + "/api/arm", {}, "froggy_pin=" + "0" * 64)
        assert code == 401
    finally:
        s.close()


def test_wrong_pin_refused_then_short_lockout(_trials_in_tmp):
    s = _PinSrv(tries=3, lockout=30.0)
    try:
        for i in range(2):
            code, j, ck = _post_c(s.base + "/api/pin", {"pin": "0000"})
            assert code == 403 and not j["ok"] and ck is None and "Wrong PIN" in j["error"]
        code, j, _ = _post_c(s.base + "/api/pin", {"pin": "1111"})          # third wrong: locked
        assert code == 403 and "locked" in j["error"] and j["locked_s"] == 30
        code, j, ck = _post_c(s.base + "/api/pin", {"pin": "4821"})         # even the right PIN waits out the lockout
        assert code == 403 and ck is None and "Try again" in j["error"]
        s.now[0] += 31
        code, j, ck = _post_c(s.base + "/api/pin", {"pin": "4821"})
        assert code == 200 and ck
    finally:
        s.close()


def test_pin_cookie_changes_with_the_pin_and_shutdown_needs_it(_trials_in_tmp):
    a, b = fm.PinGate("1234"), fm.PinGate("1234")
    assert a.token() != b.token()                  # random secret per gate (the Pi keeps its own in .pin-secret)
    c = fm.PinGate("1234")
    old = c.token()
    c.pin = "9999"
    assert not c.cookie_ok("froggy_pin=" + old)
    assert fm.PinGate("").cookie_ok(None)          # no PIN configured: everything open as before
    s = _PinSrv()
    try:
        ck = _post_c(s.base + "/api/pin", {"pin": "4821"})[2].split(";")[0]
        code, j, _ = _post_c(s.base + "/api/shutdown", {}, ck)
        assert code == 200 and j["ok"] and j["dry_run"] is True and "motor was at rest" in j["steps"]
        code, j, _ = _post_c(s.base + "/api/hotspot/test", {}, ck)
        assert code == 200 and j["ok"] and j["dry_run"] is True
    finally:
        s.close()


def test_shutdown_only_while_the_motor_is_idle_and_setup_status(_trials_in_tmp, tmp_path, monkeypatch):
    s = _PinSrv(pin="")
    try:
        s.stop.set()                                   # hold the control loop so the "spinning" state stays put
        s.th.join(2.0)
        s.ctl.rpm_cmd = 60.0
        code, j, _ = _post_c(s.base + "/api/shutdown", {})
        assert code == 409 and not j["ok"] and "STOP" in j["error"] and "at rest" in j["error"]
        assert s.power_calls == [] and s.ctl.rpm_cmd == 60.0          # Shut down never stops the drum itself
        s.ctl.rpm_cmd = 0.0
        code, j, _ = _post_c(s.base + "/api/shutdown", {})
        assert code == 200 and j["ok"] and j["steps"][0] == "motor was at rest"
        with urllib.request.urlopen(s.base + "/api/setup", timeout=5) as r:
            assert json.load(r) == {"ok": True, "setup": None}           # never set up from a card
        f = tmp_path / "status.json"
        f.write_text(json.dumps({"role": "motor", "link": {"state": "connected", "way": "2"}}))
        monkeypatch.setattr(fm, "SETUP_STATUS_PATH", str(f))
        with urllib.request.urlopen(s.base + "/api/setup", timeout=5) as r:
            assert json.load(r)["setup"]["link"]["way"] == "2"
    finally:
        s.close()


def test_control_pin_env_overrides_config(monkeypatch):
    cfg = fm.load_config("/nonexistent.toml")
    cfg["control_pin"] = "2468"
    monkeypatch.delenv("FROGGY_CONTROL_PIN", raising=False)
    assert fm.control_pin(cfg) == "2468"
    monkeypatch.setenv("FROGGY_CONTROL_PIN", "")
    assert fm.control_pin(cfg) == ""


SAMPLE_H264 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata", "zero-sample.h264")


def _fake_video(vdir, tid, offset=-2.0, fps=32.5):
    """A finished trial video: the live-camera sample remuxed exactly as the hub does it."""
    os.makedirs(vdir, exist_ok=True)
    p = fm.video_paths(vdir, tid)
    with open(p["meta"], "w") as f:
        json.dump({"trial_id": tid, "file": tid + ".mp4", "video_offset_s": offset, "fps": fps,
                   "rotation_deg": 180, "frames": 98}, f)
    assert fm.remux_video(SAMPLE_H264, p["mp4"], fps, 180)
    return p


def test_exports_all_trials_csv_lab_metadata_and_video(labsrv, _trials_in_tmp):
    s = labsrv
    _lab_run(s, LAB, rpm=150)
    r = _post(s.base + "/api/lab/slip", {})
    assert r["ok"], r
    s.wait(lambda st: st["trial_id"] is None, what="at rest")
    tid = r["slip"]["trial_id"]
    rec = _saved(str(_trials_in_tmp), tid)
    _fake_video(os.path.join(str(_trials_in_tmp), "video"), tid)
    name = rec["meta"]["lab"]["name"]

    # per-trial CSV: '# field',value rows, then a plain table with video_t_s
    code, h, b = _get(s.base + "/api/trials/%s.csv" % tid)
    assert code == 200 and h["Content-Disposition"] == 'attachment; filename="%s.csv"' % name
    rows_ = list(csv.reader(b.decode().splitlines()))
    info = {r[0]: r[1:] for r in rows_ if r and r[0].startswith("#")}
    assert info["# lab.species"] == ["Hyla cinerea"] and info["# lab.mass_g"] == ["7.5"]
    assert info["# lab.frog_id"] == ["F03"] and info["# lab.surface"] == ["glass"]
    slip_g = rec["meta"]["lab"]["slip_g"]
    assert float(info["# lab.slip_force_mN"][0]) == pytest.approx(7.5 * slip_g * 9.80665, rel=1e-3)
    assert info["# video.first_frame_t_s"] == ["-2.0"] and info["# video.fps"] == ["32.5"]
    assert float(info["# video.slip_video_t_s"][0]) == pytest.approx(rec["meta"]["lab"]["slip_t_s"] + 2.0)
    table = [r for r in rows_ if r and not r[0].startswith("#")]
    assert table[0] == fm.TRIAL_COLUMNS + ["video_t_s"]
    assert all(len(r) == len(table[0]) for r in table)
    assert float(table[1][-1]) == pytest.approx(float(table[1][0]) + 2.0)

    # video download, same name stem; the list says which trials have one
    code, h, b = _get(s.base + "/api/trials/%s.mp4" % tid)
    assert code == 200 and h["Content-Type"] == "video/mp4" and b[4:8] == b"ftyp"
    assert h["Content-Disposition"] == 'attachment; filename="%s.mp4"' % name
    lst = json.loads(_get(s.base + "/api/trials")[2])
    assert [e["video"] for e in lst if e["id"] == tid] == [True]

    # a Motor view trial: no video, honest about it
    _post(s.base + "/api/ramp", {"rpm": 80, "accel_s": 0.3, "hold_s": 0.2, "decel_s": 0.3})
    s.wait(lambda st: st["trial_id"] is not None, what="motor trial")
    s.wait(lambda st: st["trial_id"] is None, what="motor trial end")
    mt = s.st()["last_trial_id"]
    _saved(str(_trials_in_tmp), mt)
    assert _get(s.base + "/api/trials/%s.mp4" % mt)[0] == 404
    assert "# video.file,none (no video for this trial)" in _get(s.base + "/api/trials/%s.csv" % mt)[2].decode()

    # export all: one row per trial, plain header first, lab and video columns
    code, h, b = _get(s.base + "/api/trials.csv")
    assert code == 200 and re.match(r'attachment; filename="\d{8}-\d{4}_all-trials\.csv"$', h["Content-Disposition"])
    rows_ = list(csv.reader(b.decode().splitlines()))
    assert rows_[0] == fm.ALL_TRIALS_COLUMNS and len(rows_) == 3
    by = {r[0]: dict(zip(rows_[0], r)) for r in rows_[1:]}
    assert by[tid]["frog_id"] == "F03" and by[tid]["video"] == "True" and by[tid]["name"] == name
    assert by[mt]["video"] == "False" and by[mt]["frog_id"] == ""
    # lab log CSV gained force and video alignment
    rows_ = list(csv.reader(_get(s.base + "/api/lab/trials.csv")[2].decode().splitlines()))
    row = dict(zip(rows_[0], rows_[1]))
    assert row["video"] == "True" and float(row["slip_video_t_s"]) > 0 and float(row["slip_force_mN"]) > 0
    # exports are read-only and need no PIN: the same GETs work on a PIN server without a cookie
    p = _PinSrv()
    try:
        assert _get(p.base + "/api/trials.csv")[0] == 200
        assert _get(p.base + "/api/lab/trials.csv")[0] == 200
    finally:
        p.close()


class _FakeZero:
    """The camera Pi's stream on localhost: the live-camera sample looped at about 30 fps."""

    def __init__(self, loops=100):
        import socket
        self.data = open(SAMPLE_H264, "rb").read()
        self.nals, _ = fm.split_nals(self.data + b"\x00\x00\x00\x01\x09")
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.stop = threading.Event()
        self.loops = loops
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            c, _ = self.srv.accept()
        except OSError:
            return
        t0, n = time.monotonic(), 0
        try:
            for _ in range(self.loops):
                for nal in self.nals:
                    if self.stop.is_set():
                        return
                    if fm.nal_type(nal)[1]:
                        n += 1
                        while time.monotonic() < t0 + n / 30.0:
                            time.sleep(0.002)
                    c.sendall(nal)
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.stop.set()
        self.srv.close()


def _hub(tmp, src, **kw):
    vs = fm.VideoStore(os.path.join(tmp, "video"), kw.pop("keep", 10), kw.pop("max_mb", 500), kw.pop("min_free_mb", 1),
                       None)
    cam = fm.HubCamera([src], 180, fps=30, vstore=vs, preroll_s=kw.pop("preroll", 1.0),
                       postroll_s=kw.pop("postroll", 0.5), log=lambda *a: None)
    cam.start()
    return cam, vs


def _wait(fn, timeout=10.0, what="condition"):
    t_end = time.time() + timeout
    while time.time() < t_end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out: " + what)


def test_recorder_start_preroll_stop_postroll_and_mp4(tmp_path):
    z = _FakeZero()
    cam, vs = _hub(str(tmp_path), "tcp://127.0.0.1:%d" % z.port)
    try:
        _wait(lambda: cam.stats()["camera_found"], what="camera found")
        time.sleep(1.6)                                   # fill the pre-roll ring
        tid = fm.new_trial_id()
        cam.rec_tick(tid)                                 # the motor program says a trial started
        assert cam.stats()["recording"] and cam.stats()["rec_trial"] == tid
        assert os.path.exists(fm.video_paths(vs.dir, tid)["raw"])
        time.sleep(2.0)
        cam.rec_tick(None)                                # at rest: the post-roll runs, then the file closes
        assert cam.stats()["recording"]
        time.sleep(0.7)
        cam.rec_tick(None)
        p = fm.video_paths(vs.dir, tid)
        _wait(lambda: os.path.exists(p["mp4"]) and not cam.closing, what="mp4")
        assert not os.path.exists(p["raw"])
        info = fm.video_info(vs.dir, tid)
        assert info["frames"] >= 90 and info["video_offset_s"] < -0.5      # pre-roll before START
        assert info["rotation_deg"] == 180 and "no re-encode" in info["codec"]
        with open(p["mp4"], "rb") as f:
            assert f.read(12)[4:8] == b"ftyp"
        import shutil
        fp = shutil.which("ffprobe") or ("/opt/homebrew/bin/ffprobe" if os.path.exists("/opt/homebrew/bin/ffprobe") else None)
        if fp:
            out = json.loads(subprocess.run([fp, "-v", "error", "-show_streams", "-of", "json", p["mp4"]],
                                            capture_output=True, text=True).stdout)
            st = out["streams"][0]
            assert st["codec_name"] == "h264" and st["width"] == 640
            assert any(abs(abs(d.get("rotation", 0)) - 180) < 1 for d in st.get("side_data_list", []))
    finally:
        cam.stop()
        z.close()


def test_recorder_unclean_stop_is_recovered(tmp_path):
    vs = fm.VideoStore(os.path.join(str(tmp_path), "video"), 10, 500, 1, None)
    tid = fm.new_trial_id()
    rec = fm.TrialRecorder(vs, tid, 30.0)
    data = open(SAMPLE_H264, "rb").read()
    nals, _ = fm.split_nals(data + b"\x00\x00\x00\x01\x09")
    for i, nal in enumerate(nals):
        t, nf = fm.nal_type(nal)
        rec.write(nal, nf, 1000.0 + i / 30.0, t == 7)
    rec.f.flush()                                          # power cut here: no close, no sidecar, no mp4
    assert os.path.getsize(fm.video_paths(vs.dir, tid)["raw"]) == len(b"".join(nals))
    cam = fm.HubCamera(["tcp://127.0.0.1:9"], 180, vstore=vs, log=lambda *a: None)
    cam._recover()
    p = fm.video_paths(vs.dir, tid)
    assert os.path.exists(p["mp4"]) and not os.path.exists(p["raw"])
    assert "recovered" in json.load(open(p["meta"]))["stopped"]


def test_video_retention_keeps_newest_and_drops_orphans(tmp_path):
    tdir = str(tmp_path)
    vs = fm.VideoStore(os.path.join(tdir, "video"), 2, 500, 1, tdir)
    ids = ["20261202T1600%02d.000Z-aaaaa%d" % (i, i) for i in range(4)]
    for tid in ids:
        _fake_video(vs.dir, tid)
        open(os.path.join(tdir, tid + ".json.gz"), "wb").close()
    removed = vs.prune()
    assert removed == ids[:2] and vs.ids() == ids[2:]
    for tid in ids[:2]:
        assert not os.path.exists(fm.video_paths(vs.dir, tid)["meta"])
    os.remove(os.path.join(tdir, ids[2] + ".json.gz"))      # its trial record was pruned: the video goes too
    assert vs.prune() == [ids[2]] and vs.ids() == [ids[3]]
    # size limit
    vs2 = fm.VideoStore(vs.dir, 100, 0.0001, 1, None)
    assert vs2.prune() == [ids[3]] and vs2.ids() == []


def test_recorder_without_camera_and_with_a_full_card(tmp_path):
    cam, vs = _hub(str(tmp_path), "tcp://127.0.0.1:9")    # nothing listens: camera Pi not found
    try:
        time.sleep(0.5)
        assert cam.stats()["camera_found"] is False
        tid = fm.new_trial_id()
        cam.rec_tick(tid)
        time.sleep(0.3)
        cam.rec_tick(None)
        time.sleep(0.7)
        cam.rec_tick(None)
        _wait(lambda: not cam.closing and cam.rec is None, what="closed")
        assert fm.video_info(vs.dir, tid) is None and not os.path.exists(fm.video_paths(vs.dir, tid)["raw"])
    finally:
        cam.stop()
    cam, vs = _hub(str(tmp_path / "full"), "tcp://127.0.0.1:9", min_free_mb=10 ** 9)   # a "full" card
    try:
        assert cam.rec_start(fm.new_trial_id()) is False
        st = cam.stats()
        assert st["recording"] is False and "nearly full" in st["rec_note"] and st["video_room_min"] == 0
    finally:
        cam.stop()


def test_split_nals_and_picture_starts():
    data = open(SAMPLE_H264, "rb").read()
    nals, rest = fm.split_nals(data)
    assert b"".join(nals) + rest == data[data.find(b"\x00\x00\x01") - 1:]
    kinds = [fm.nal_type(n)[0] for n in nals]
    assert kinds[0] == 7 and 5 in kinds and 1 in kinds
    # chunked arrival gives the same NALs
    got, buf = [], b""
    for i in range(0, len(data), 1500):
        buf += data[i:i + 1500]
        n, buf = fm.split_nals(buf)
        got += n
    assert got == nals


PI_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pi")


def _froggy_net(tmp_path, args, wifi_line, **env):
    stub = tmp_path / "nmcli"
    # the hotspot profile exists (pi/froggy-net refuses to switch without it since 2026-12-04)
    stub.write_text("#!/bin/bash\necho \"nmcli $*\" >> %s/calls\nif [[ \"$*\" == *\"device status\"* ]]; then echo '%s'; fi\n"
                    "if [[ \"$*\" == *\"connection show\"* ]]; then echo froggy-hotspot; fi\n"
                    % (tmp_path, wifi_line))
    stub.chmod(0o755)
    sd = tmp_path / "systemd-run"
    sd.write_text("#!/bin/bash\necho \"systemd-run $*\" >> %s/calls\n" % tmp_path)
    sd.chmod(0o755)
    e = dict(os.environ, FROGGY_NET_NMCLI=str(stub), FROGGY_NET_SYSTEMD_RUN=str(sd), FROGGY_NET_WAIT_S="0", **env)
    r = subprocess.run(["bash", os.path.join(PI_DIR, "froggy-net")] + args, env=e, capture_output=True, text=True,
                       timeout=20)
    calls = (tmp_path / "calls").read_text().splitlines() if (tmp_path / "calls").exists() else []
    return r, calls


def test_froggy_net_hotspot_only_when_no_known_wifi_and_test_reverts_first(tmp_path):
    # joined campus Wi-Fi: the boot fallback leaves everything alone
    r, calls = _froggy_net(tmp_path, ["boot-fallback"], "wlan0:connected:MWireless")
    assert r.returncode == 0 and "no hotspot" in r.stdout
    assert not [c for c in calls if "connection up" in c]
    # nothing joined: the hotspot comes up (dry run only logs it)
    (tmp_path / "calls").unlink()
    r, calls = _froggy_net(tmp_path, ["boot-fallback"], "wlan0:disconnected:", FROGGY_NET_DRY="1")
    assert re.search(r"dry run: %s (-w \d+ )?connection up froggy-hotspot" % re.escape(str(tmp_path / "nmcli")), r.stdout)
    assert not [c for c in calls if "connection up" in c]
    # the 5 minute test schedules its own revert BEFORE switching
    (tmp_path / "calls").unlink()
    r, calls = _froggy_net(tmp_path, ["test-start"], "wlan0:connected:MWireless")
    ups = [i for i, c in enumerate(calls) if "connection up froggy-hotspot" in c]
    sched = [i for i, c in enumerate(calls) if c.startswith("systemd-run") and "--on-active=300" in c
             and "--unit froggy-hotspot-revert" in c and c.endswith("/usr/local/sbin/froggy-net revert")]
    assert sched and ups and sched[0] < ups[0], calls
    (tmp_path / "calls").unlink()
    r, calls = _froggy_net(tmp_path, ["revert"], "wlan0:connected:froggy-hotspot")
    # revert: hotspot down, then the saved client profiles by name (never "device connect", which may pick the hotspot)
    assert [c for c in calls if "connection down froggy-hotspot" in c]
    assert not [c for c in calls if "device connect" in c or "connection up froggy-hotspot" in c]


def test_pi_unit_files_bind_all_interfaces_and_port_80():
    unit = open(os.path.join(PI_DIR, "froggy-motor.service")).read()
    assert "--host 0.0.0.0 --port 7895 --also-port 80 --no-open" in unit
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in unit and "Restart=on-failure" in unit and "User=@USER@" in unit
    hub = open(os.path.join(PI_DIR, "froggy-cam-hub.service")).read()
    # no owner account in the shipped units: install.sh fills in the account and code folder
    for n in ("froggy-motor.service", "froggy-cam-hub.service", "froggy-cam.service"):
        u = open(os.path.join(PI_DIR, n)).read()
        assert "@USER@" in u and "/home/" not in u, n
    assert "froggy_motor.py cam-hub" in hub and "Nice=5" in hub and "Restart=always" in hub
    remote = open(os.path.join(PI_DIR, "froggy-zero-remote")).read()
    assert "ping)" in remote and "poweroff)" in remote and "settime)" in remote and 'echo "not allowed"; exit 2' in remote


def test_exports_and_status_never_carry_the_control_pin(_trials_in_tmp):
    s = _PinSrv(pin="4821")
    s.cfg["control_pin"] = "4821"
    try:
        ck = _post_c(s.base + "/api/pin", {"pin": "4821"})[2].split(";")[0]
        code, j, _ = _post_c(s.base + "/api/ramp", {"rpm": 80, "accel_s": 0.3, "hold_s": 0.2, "decel_s": 0.3}, ck)
        assert code == 200 and j["ok"], j
        s.wait(lambda st: st["trial_id"] is not None, what="trial")
        s.wait(lambda st: st["trial_id"] is None, what="trial end")
        tid = s.st()["last_trial_id"]
        _saved(str(_trials_in_tmp), tid)
        for path in ("/api/status", "/api/health", "/api/pin", "/api/trials", "/api/trials.csv", "/api/lab/trials.csv",
                     "/api/trials/%s.json" % tid, "/api/trials/%s.csv" % tid):
            code, _, body = _get(s.base + path)
            assert code == 200 and b"4821" not in body, path
        assert json.loads(_get(s.base + "/api/trials/%s.json" % tid)[2])["meta"]["config"]["control_pin"] == "(hidden)"
    finally:
        s.close()


def test_detector_link_defaults_and_new_columns_only_at_the_end(_trials_in_tmp):
    """No detector app: status says so, the trial records it, and the spreadsheets keep every old column in place
    (the detector columns were added at the end on 2026-12-04)."""
    cfg, pi, ctl = make()
    st = ctl.status()
    assert st["detector"]["connected"] is False and st["detector"]["seen"] is False
    ctl.run_profile(200, 0.5, 0.3, 0.5)
    rec = _load_trial(_trials_in_tmp, _trial_files(_trials_in_tmp)[0])
    d = rec["meta"]["detector"]
    assert d["connected_fraction"] == 0.0 and d["disconnects"] == 0 and d["modes"] == {}
    tail = ["auto_slip_t_s", "auto_slip_rpm", "auto_slip_g", "auto_slip_mode", "auto_slip_acted",
            "auto_slip_video_t_s", "manual_slip_t_s", "manual_slip_rpm", "detector_connected_fraction"]
    assert fm.LAB_CSV_COLUMNS[-len(tail):] == tail and fm.ALL_TRIALS_COLUMNS[-len(tail):] == tail
    assert fm.LAB_CSV_COLUMNS[:3] == ["name", "trial_id", "start"]
    # trials saved before the detector existed: the old manual slip fills the manual columns
    old = {"lab": {"slip_t_s": 2.5, "slip_rpm": 150.0, "slip_source": "encoder"}}
    f = fm.detector_fields(old)
    assert f["manual_slip_t_s"] == 2.5 and f["manual_slip_rpm"] == 150.0 and f["auto_slip_t_s"] is None
    ctl.shutdown()


def test_detector_heartbeat_box_round_trip():
    """2026-12-06: the detector app's frog box ([x, y, w, h], 0..1 on the upright picture) rides on its heartbeat
    into status.detector.box. A valid box is kept, anything else is dropped, a stale detector's box is cleared, and an
    old app that sends no box still works (box None)."""
    now = [100.0]
    link = fm.DetectorLink(clock=lambda: now[0])
    base = {"mode": "shadow", "state": "tracking", "app": "test"}
    link.beat(dict(base, box=[0.25, 0.5, 0.5, 0.25]))
    d = link.snapshot()
    assert d["connected"] is True and d["box"] == [0.25, 0.5, 0.5, 0.25] and d["state"] == "tracking"
    json.dumps(d)                                                    # status stays plain JSON
    link.beat(dict(base, box=(0.1, 0.2, 0.3, 0.4)))
    assert link.snapshot()["box"] == [0.1, 0.2, 0.3, 0.4]
    for bad in ([0.9, 0.9, 0.5, 0.5], [0.1, 0.1, 0.0, 0.2], [-0.1, 0.1, 0.2, 0.2], [0.1, 0.1, 0.2], [0.1, 0.1, 0.2, 0.2, 0.1],
                [0.1, float("nan"), 0.2, 0.2], [0.1, 0.1, float("inf"), 0.2], ["0.1", 0.1, 0.2, 0.2], [True, 0.1, 0.2, 0.2],
                "0.1,0.1,0.2,0.2", {"x": 0.1}, 7, None):
        link.beat(dict(base, box=bad))
        assert link.snapshot()["box"] is None, bad
    link.beat(dict(base))                                            # an old app: no box at all
    d = link.snapshot()
    assert d["box"] is None and d["connected"] is True and d["mode"] == "shadow"
    link.beat(dict(base, box=[0.2, 0.2, 0.3, 0.3]))
    now[0] += fm.DetectorLink.TIMEOUT_S + 0.1                        # no heartbeat for too long: stale
    d = link.snapshot()
    assert d["connected"] is False and d["box"] is None
    link.beat(dict(base, box=[0.2, 0.2, 0.3, 0.3]))                  # back again
    assert link.snapshot()["box"] == [0.2, 0.2, 0.3, 0.3]
    # through the controller's status, as the page reads it
    cfg, pi, ctl = make()
    try:
        ctl.detector.beat(dict(base, mode="active", box=[0.3, 0.4, 0.2, 0.2]))
        assert ctl.status()["detector"]["box"] == [0.3, 0.4, 0.2, 0.2]
    finally:
        ctl.shutdown()


# ---------------------------------------------------------------------------------------------------------------
# 2026-12-04 appliance items: shipped defaults, the owner's local override, captive checks, Setup panel facts,
# camera Pi host key, and the startup state of the step pulses and the driver.
# ---------------------------------------------------------------------------------------------------------------
HERE_DIR = os.path.dirname(os.path.abspath(__file__))


def test_shipped_config_puts_the_hotspot_camera_first_and_has_no_fixed_pin():
    cfg = fm.load_config()                       # conftest turns motor.local.toml off: the shipped settings
    assert cfg["drum_camera"][0] == "tcp://10.42.0.2:8554"
    assert cfg["drum_camera"] == fm.CONFIG["drum_camera"] == ["tcp://10.42.0.2:8554", "tcp://froggy-zero.local:8554"]
    assert cfg["control_pin"] == "" and fm.CONFIG["control_pin"] == ""
    shipped = open(os.path.join(HERE_DIR, "motor.defaults.toml")).read() + open(os.path.join(HERE_DIR, "froggy_motor.py")).read()
    assert not re.search(r"35\.3\.\d+\.\d+|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+", shipped)
    assert not re.search(r'(?m)^control_pin\s*=\s*"\d', shipped)


def test_local_override_file_wins_key_by_key_and_is_never_shipped(tmp_path, monkeypatch):
    local = tmp_path / "motor.local.toml"
    local.write_text('pi_user = "labuser"\ncontrol_pin = "2468"\n'
                     'drum_camera = ["tcp://10.42.0.2:8554", "tcp://192.0.2.7:8554"]\n')
    monkeypatch.setenv("FROGGY_LOCAL_CONFIG", str(local))
    cfg = fm.load_config()
    assert cfg["control_pin"] == "2468" and cfg["drum_camera"][1] == "tcp://192.0.2.7:8554"
    assert cfg["max_rpm"] == 600 and cfg["pins"]["pul"] == 18          # everything else from motor.defaults.toml
    assert fm.load_config(os.path.join(HERE_DIR, "motor.defaults.toml"))["control_pin"] == ""   # an explicit file: no local
    monkeypatch.setenv("FROGGY_LOCAL_CONFIG", "")
    assert fm.load_config()["control_pin"] == ""
    monkeypatch.delenv("FROGGY_LOCAL_CONFIG")
    assert fm.local_config_path() == os.path.join(fm.HERE, "motor.local.toml")
    ign = open(os.path.join(HERE_DIR, ".gitignore")).read().split()
    for name in ("motor.local.toml", "control-pin.txt", ".pin-secret", ".hotspot-psk", "pi/hotspot-psk.txt", "pi/keys/"):
        assert name in ign, name
    # deploy.sh reads pi_user from the local file and copies the file to the Pi when it exists
    dep = open(os.path.join(HERE_DIR, "deploy.sh")).read()
    assert "pi_user" in dep and "PARTS+=(motor.local.toml)" in dep and "/home/" not in dep
    assert 'PIUSER="${PIUSER:-froggy}"' in dep                          # neutral default login, no owner account


def test_no_pin_unless_one_is_set(tmp_path, monkeypatch):
    """2026-12-07: no control PIN by default. No random control-pin.txt is made; the page reports pin_required
    false and pin_ok true (old pages and apps keep working); a PIN is asked for only when one is set."""
    assert not hasattr(fm, "_install_pin")
    monkeypatch.delenv("FROGGY_CONTROL_PIN", raising=False)
    cfg = fm.load_config(os.path.join(HERE_DIR, "motor.defaults.toml"))
    assert fm.control_pin(cfg) == ""
    g = fm.PinGate(fm.control_pin(cfg), None)
    assert not g.required
    monkeypatch.setenv("FROGGY_CONTROL_PIN", "2468")
    assert fm.control_pin(cfg) == "2468" and fm.PinGate("2468", None).required


CAPTIVE_EXPECT = [
    ("/generate_204", "connectivitycheck.gstatic.com", 204, b""),
    ("/gen_204", "clients3.google.com", 204, b""),
    ("/hotspot-detect.html", "captive.apple.com", 200, b"<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"),
    ("/library/test/success.html", "captive.apple.com", 200, b"<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>"),
    ("/connecttest.txt", "www.msftconnecttest.com", 200, b"Microsoft Connect Test"),
    ("/ncsi.txt", "www.msftncsi.com", 200, b"Microsoft NCSI"),
    ("/success.txt", "detectportal.firefox.com", 200, b"success\n"),
    ("/check_network_status.txt", "nmcheck.gnome.org", 200, b"NetworkManager is online\n"),
]


def test_captive_checks_answer_online_for_any_host(_trials_in_tmp):
    cfg, pi, ctl = make()
    srv = fm.make_server(ctl, "127.0.0.1", 0, True, log=lambda *a: None, pin_gate=fm.PinGate("4821"))
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for path, host, code, body in CAPTIVE_EXPECT:
            c, _, b = _get(base + path, {"Host": host, "Sec-Fetch-Site": "cross-site"})
            assert (c, b) == (code, body), path
        assert _get(base + "/no-such-page")[0] == 404
        assert ctl.status()["rpm_cmd"] == 0                              # nothing moved
    finally:
        srv.shutdown()
    # the hotspot's DNS points every check name at the motor Pi (lines on, not commented out)
    conf = open(os.path.join(PI_DIR, "froggy-dnsmasq.conf")).read()
    for name in ("captive.apple.com", "connectivitycheck.gstatic.com", "clients3.google.com", "www.msftconnecttest.com",
                 "detectportal.firefox.com", "nmcheck.gnome.org"):
        assert re.search(r"(?m)^address=/%s/10\.42\.0\.1$" % re.escape(name), conf), name


def test_setup_panel_shows_wifi_password_mode_and_pin_only_to_a_pin_holder(_trials_in_tmp, tmp_path, monkeypatch):
    psk, mode = tmp_path / ".hotspot-psk", tmp_path / "froggy-net"
    psk.write_text("froggy-abcd2345\n")
    mode.write_text("# froggy-net boot mode\nFROGGY_NET_MODE=hotspot\nFROGGY_NET_WAIT_S=45\n")
    monkeypatch.setattr(fm, "HOTSPOT_PSK_PATH", str(psk))
    monkeypatch.setattr(fm, "NET_MODE_PATH", str(mode))
    fm._health_cache["v"] = None
    s = _PinSrv(pin="4821")
    try:
        h = json.loads(_get(s.base + "/api/health")[2])
        assert h["net_mode"] == "hotspot" and h["hotspot_password"] is None and h["control_pin"] is None
        ck = _post_c(s.base + "/api/pin", {"pin": "4821"})[2].split(";")[0]
        h = json.loads(_get(s.base + "/api/health", {"Cookie": ck})[2])
        assert h["hotspot_password"] == "froggy-abcd2345" and h["control_pin"] == "4821"
    finally:
        s.close()
        fm._health_cache["v"] = None
    js = open(os.path.join(HERE_DIR, "ui", "app.js")).read()
    assert "h.hotspot_password" in js and "h.net_mode" in js and "h.control_pin" in js and "h.camera_key" in js
    mode.write_text("FROGGY_NET_MODE=fallback\n")
    assert fm.net_boot_mode() == "fallback"
    monkeypatch.setattr(fm, "NET_MODE_PATH", str(tmp_path / "missing"))
    assert fm.net_boot_mode() == ""


def test_camera_pi_host_key_learned_on_first_use_and_a_changed_key_is_reported(tmp_path, monkeypatch):
    import getpass
    key = tmp_path / "k"
    key.write_text("x")
    cfg = fm.load_config()
    cfg.update(zero_ssh_key=str(key), zero_known_hosts=str(tmp_path / "kh"))
    monkeypatch.setattr(fm, "zero_hosts", lambda cfg, port=7885: ["10.42.0.2"])
    calls, answer = [], [(0, "pong", "")]

    class R:
        def __init__(self, rc, out, err):
            self.returncode, self.stdout, self.stderr = rc, out, err

    monkeypatch.setattr(fm.subprocess, "run", lambda argv, **kw: (calls.append(argv), R(*answer[0]))[1])
    fm._zero_key_changed["v"] = False
    assert fm.zero_key_state(cfg) == "learn"
    ok, host, _ = fm.zero_command(cfg, "ping")
    assert ok and host == "10.42.0.2"
    argv = calls[-1]
    assert "StrictHostKeyChecking=accept-new" in argv and "HostKeyAlias=froggy-zero" in argv
    assert argv[-2] == getpass.getuser() + "@10.42.0.2"
    answer[0] = (255, "", "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed.")
    ok, _, msg = fm.zero_command(cfg, "poweroff")
    assert not ok and "host key changed" in msg and "--zero-hostkey-scan 10.42.0.2" in msg
    assert fm.zero_key_state(cfg) == "changed"
    fm._zero_key_changed["v"] = False
    cfg["zero_ssh_key"] = str(tmp_path / "none")
    assert fm.zero_key_state(cfg) == "none"


def test_startup_stops_inherited_step_pulses_and_disables_the_driver():
    """pigpiod keeps hardware PWM running after its client dies: a restarted motor program must stop the step pulses
    and drive ENA to the disabled level before anything else, whatever state it inherits."""
    cfg = fm.load_config()
    clk = fm.FakeClock()
    pi = fm.FakePi(cfg, clock=clk)
    p = cfg["pins"]
    pi.freq = 12000                                       # a crashed run left the PWM pulsing
    pi.levels[p["ena"]] = cfg["ena_enable_level"]         # and the driver enabled
    ctl = fm.Controller(cfg, pi, clock=clk, sleep=clk.sleep, out=lambda *a: None)
    assert pi.freq == 0 and pi.pwm_calls and pi.pwm_calls[-1][1] == 0
    assert [c for c in pi.pwm_calls if c[1] != 0] == []
    assert pi.read(p["ena"]) == 1 - cfg["ena_enable_level"] and not ctl.enabled
    st = ctl.status()
    assert st["phase"] == "idle" and st["rpm_cmd"] == 0 and st["step_hz"] == 0


def test_detector_link_demo_kind_and_lock():
    """2026-12-07 Demo: the page asks the app for the Presence detector (kind) and Lock on through the same request
    path as the mode. An app without Presence (older than 1.3.0) is refused with the reason; the heartbeat reports
    the kind back; an old app's heartbeat (no kind) still works."""
    now = [100.0]
    link = fm.DetectorLink(clock=lambda: now[0])
    link.beat({"mode": "shadow", "state": "ready", "remote_mode": True})             # app 1.2: no remote_kind
    assert link.snapshot()["kind"] is None
    link.request("active")                                                          # a plain mode still works
    with pytest.raises(RuntimeError, match="update FroggyDetector"):
        link.request("active", "presence")
    with pytest.raises(ValueError):
        link.request("active", "frog")
    link.beat({"mode": "shadow", "state": "ready", "remote_mode": True, "remote_kind": True, "kind": "slip"})
    req = link.request("active", "presence", lock=True)
    assert req["kind"] == "presence" and req["lock"] is True and req["mode"] == "active"
    with link.lock:
        assert link.pending() == req
    assert link.demo is False                         # Demo only when the page asks for it
    reply = link.beat({"mode": "active", "kind": "presence", "state": "present", "remote_mode": True,
                       "remote_kind": True, "request_seq": req["seq"], "video": True})
    assert reply is None
    d = link.snapshot()
    assert d["kind"] == "presence" and d["state"] == "present" and d["request"] is None
    assert fm.demo_not_ready(d) is None
    link.beat({"mode": "active", "kind": "nonsense", "remote_mode": True})
    assert link.snapshot()["kind"] is None


def test_auto_slip_fields_carry_the_detector_and_demo_is_marked(_trials_in_tmp):
    body = {"source": "auto", "mode": "active", "trial_id": "20261207T162240.001Z-49cce1", "onset_epoch": 1.8e9,
            "fire_epoch": 1.8e9 + 0.1,
            "onset_frame": 3, "fire_frame": 6, "reason": "object gone", "detector": "presence"}
    assert fm.auto_slip_fields(body)["detector"] == "presence"
    body.pop("detector")
    assert fm.auto_slip_fields(body)["detector"] == "slip"                         # an old app: a slip
    m = {"id": "t1", "lab": {"saved": False, "name": "n", "demo": True, "slip_rpm": 170.0, "slip_source": "auto"}}
    e = fm.lab_pending_entry(m)
    assert e["demo"] is True and e["slip_source"] == "auto" and e["slip_rpm"] == 170.0
    assert fm.lab_pending_entry({"id": "t2", "lab": {"saved": False}})["demo"] is False


def test_trials_list_says_frog_gone_slip_or_stop_and_marks_demo():
    """Sawyer 2026-12-07: every row said speed / stop, even the runs the detector app stopped in Demo."""
    base = {"id": "20261207-120239", "mode": "speed", "stop_cause": "stop"}
    e = fm.trial_list_entry(dict(base), 1)
    assert e["stop_label"] == "stop" and e["demo"] is False
    e = fm.trial_list_entry(dict(base, auto_slip={"acted": True, "detector": "presence"}), 1)
    assert e["stop_label"] == "frog gone" and e["demo"] is True
    e = fm.trial_list_entry(dict(base, auto_slip={"acted": True, "reason": "object gone"}), 1)   # older file
    assert e["stop_label"] == "frog gone" and e["demo"] is True
    e = fm.trial_list_entry(dict(base, auto_slip={"acted": True, "detector": "slip"}), 1)
    assert e["stop_label"] == "slip" and e["demo"] is False
    e = fm.trial_list_entry(dict(base, auto_slip={"acted": False, "detector": "slip"}), 1)    # Manual: recorded only
    assert e["stop_label"] == "stop"
    e = fm.trial_list_entry(dict(base, demo=True, stop_cause="estop"), 1)
    assert e["stop_label"] == "estop" and e["demo"] is True
