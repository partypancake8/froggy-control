"""Headless browser tests for the Results view (ui/results.js) on the real dry-run server.

The dry-run motor program serves ui/ itself and reads its trials from a temporary copy of testdata/results/, so the
page lists exactly three known trials. Nothing here moves anything: the test fails on any POST from the page.

    cd motor && python3 -m pytest -q ui/test_results_ui.py
"""
import csv
import io
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

import pytest
from playwright.sync_api import sync_playwright

UI = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.dirname(UI)
SHOTS = os.path.join(UI, "screenshots")
FIX = os.path.join(MOTOR, "testdata", "results")
SIM_AUTO = "20261207T013550.273Z-74fbd7"     # detector slip at 9.052 s, 89.12 rpm, 5 g, r 76.2 mm, ramp 30 s
LAB_MARK = "20261113T153228.846Z-1cfe4c"     # encoder slip at 4.294 s, 41.28 rpm, 22 g
MOTOR_T = "20261109T221845.316Z-760064"      # Motor view trial: no mass, no slip; peak 250.14 rpm (encoder)
BUSY_PORTS = {7895, 7885, 8554, 7896, 7897, 7887, 8564, 7898, 7906, 7998, 7999}

# Worked by hand for SIM_AUTO (89.12 rpm, r = 76.2 mm, m = 5 g):
#   w = 89.12 * 2 pi / 60 = 9.3326 rad/s, w^2 = 87.098, a = 87.098 * 0.0762 = 6.6369 m/s^2 = 0.6768 g,
#   F = 0.005 kg * 6.6369 = 0.033184 N = 33.18 mN; with 10 g it doubles to 66.37 mN
HAND_A, HAND_G, HAND_MN, HAND_N = 6.6369, 0.6768, 33.18, 0.033184


def free_port():
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        if p not in BUSY_PORTS:
            return p


@pytest.fixture(scope="module")
def server():
    td = tempfile.mkdtemp(prefix="froggy-results-trials-")
    for n in os.listdir(FIX):
        if n.endswith(".json.gz"):
            shutil.copy(os.path.join(FIX, n), os.path.join(td, n))
    port = free_port()
    os.makedirs(SHOTS, exist_ok=True)
    log = open(os.path.join(UI, ".results-server.log"), "w")
    env = dict(os.environ, FROGGY_TRIALS_DIR=td, FROGGY_CONTROL_PIN="", FROGGY_LOCAL_CONFIG="")
    proc = subprocess.Popen([sys.executable, "froggy_motor.py", "--dry-run", "ui", "--no-open", "--port", str(port)],
                            cwd=MOTOR, stdout=log, stderr=subprocess.STDOUT, env=env)
    base = "http://127.0.0.1:%d" % port
    try:
        t_end = time.time() + 20
        while True:
            try:
                urllib.request.urlopen(base + "/api/status", timeout=1).read()
                break
            except Exception:
                if time.time() > t_end:
                    raise
                time.sleep(0.2)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(td, ignore_errors=True)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


class P:
    def __init__(self, browser, base, w=1280, h=860, theme="light", url="/index.html", clear=True):
        self.ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1, accept_downloads=True)
        self.page = self.ctx.new_page()
        self.posts, self.errors = [], []
        self.page.on("request", lambda r: self.posts.append(r.url) if r.method != "GET" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(base + "/index.html")
        self.page.evaluate("localStorage.setItem('froggy-theme', %r);%s" % (
            theme, "localStorage.removeItem('froggy-view');localStorage.removeItem('froggy-results-inputs');" if clear else ""))
        self.page.goto(base + url)
        self.page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")

    def num(self, sel):
        return float(self.page.locator(sel).inner_text().strip())

    def pick(self, tid):
        self.page.click("#restbody tr[data-id='%s']" % tid)
        self.page.wait_for_function("window.froggyResults.rec && window.froggyResults.rec.meta.id === %r" % tid)

    def close(self):
        self.ctx.close()
        assert not self.errors, self.errors
        assert self.posts == [], self.posts      # the Results view never sends anything


def test_results_view_from_the_switch_and_trial_list(browser, server):
    p = P(browser, server)
    page = p.page
    seg = page.locator("#viewseg [data-view]")
    assert [seg.nth(i).inner_text().strip() for i in range(seg.count())] == ["Motor", "Lab", "Results"]
    assert page.locator("#respanel").is_hidden()
    page.click("#viewseg [data-view=results]")
    assert page.locator("#respanel").is_visible()
    assert page.locator("#control").is_hidden() and page.locator("#labpanel").is_hidden()
    assert page.locator("#viewseg [data-view=results]").get_attribute("aria-checked") == "true"
    assert page.locator("#viewseg [data-view=motor]").get_attribute("aria-checked") == "false"
    page.wait_for_function("document.querySelectorAll('#restbody tr[data-id]').length === 3")
    ids = page.eval_on_selector_all("#restbody tr[data-id]", "rs => rs.map(r => r.dataset.id)")
    assert ids == [SIM_AUTO, LAB_MARK, MOTOR_T]                                    # newest first
    first = page.locator("#restbody tr[data-id='%s']" % SIM_AUTO).inner_text()
    assert "slipped" in first and "94" in first and "20261206-2035_simulated_SIM_t02" in first
    assert "2026-12-0" in first                                                     # date and time
    motor_row = page.locator("#restbody tr[data-id='%s']" % MOTOR_T).inner_text()
    assert "stopped" in motor_row and "250" in motor_row and MOTOR_T in motor_row
    # one E-STOP, at the top of the right column of this view too
    assert page.locator("#estop").count() == 1 and page.locator("#respanel #resside .estopwrap #estop").is_visible()
    # back to Motor and Lab: the Results panel goes away and the E-STOP goes home
    page.click("#viewseg [data-view=motor]")
    assert page.locator("#respanel").is_hidden() and page.locator("#control").is_visible()
    assert page.locator(".colside #estop").count() == 1
    assert page.locator("#viewseg [data-view=results]").get_attribute("aria-checked") == "false"
    page.click("#viewseg [data-view=results]")
    page.click("#viewseg [data-view=lab]")
    assert page.locator("#respanel").is_hidden() and page.locator("#labpanel").is_visible()
    assert page.locator("#labside .estopwrap").count() == 1
    # the choice is remembered, and ?view=results opens it directly
    page.click("#viewseg [data-view=results]")
    page.reload()
    page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    assert page.locator("#respanel").is_visible() and page.locator("#labpanel").is_hidden()
    page.goto(server + "/index.html?view=motor")
    page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    assert page.locator("#respanel").is_hidden() and page.locator("#control").is_visible()
    page.goto(server + "/index.html?view=results")
    assert page.locator("#respanel").is_visible()
    p.close()


def test_holding_force_numbers_match_hand_worked_values(browser, server):
    p = P(browser, server, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO)
    assert page.locator("#rs_mass").input_value() == "5" and page.locator("#rs_radius").input_value() == "76.2"
    assert "from the trial" in page.locator("#rs_massfrom").inner_text()
    assert page.locator("#rs_rpml").inner_text() == "Speed at release"
    assert p.num("#rs_rpm") == pytest.approx(89.1, abs=0.05)
    assert page.locator("#rs_force").inner_text() == "0.0332"                      # N, 3 significant figures
    assert p.num("#rs_force") == pytest.approx(HAND_N, abs=1e-4)                   # N
    assert p.num("#rs_acc") == pytest.approx(HAND_A, abs=0.005)                    # m/s^2
    assert float(page.locator("#rs_accs").inner_text().split()[0]) == pytest.approx(HAND_G, abs=1e-3)   # g
    assert p.num("#rs_bw") == pytest.approx(HAND_G, abs=0.005)                    # body weights = a / g
    assert p.num("#rs_trel") == pytest.approx(9.05, abs=0.005)
    assert p.num("#rs_ramp") == pytest.approx(30.0)
    assert p.num("#rs_delay") == pytest.approx(9.465 - 9.052, abs=1e-3)            # detector stop delay
    assert "F = m" in page.locator("#rs_formula").inner_text()
    # the page's own sums agree with the hand numbers to full precision too
    res = page.evaluate("window.froggyResults.res")
    assert res["force_N"] == pytest.approx(HAND_N, abs=1e-6) and res["g"] == pytest.approx(HAND_G, abs=1e-4)
    # changing mass and radius recomputes at once: twice the mass, twice the force; twice the radius, twice again
    page.fill("#rs_mass", "10")
    assert p.num("#rs_force") == pytest.approx(2 * HAND_N, abs=2e-4)
    assert "typed" in page.locator("#rs_massfrom").inner_text()
    page.fill("#rs_radius", "152.4")
    assert p.num("#rs_force") == pytest.approx(4 * HAND_N, abs=5e-4)
    assert p.num("#rs_bw") == pytest.approx(2 * HAND_G, abs=0.01)
    p.close()


def test_speed_graph_with_release_marked_and_force_graph(browser, server):
    p = P(browser, server, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO)
    page.wait_for_function("window.froggyResults.plots.length === 2")
    info = page.evaluate("""() => window.froggyResults.plots.map(u => ({
        xmin: u.scales.x.min, xmax: u.scales.x.max, ymin: u.scales.y.min, ymax: u.scales.y.max,
        xlabel: u.axes[0].label, ylabel: u.axes[1].label, n: u.data[0].length, series: u.series.slice(1).map(s => s.label),
        relx: u.valToPos(9.052, 'x'), w: u.bbox.width / (window.devicePixelRatio || 1)}))""")
    speed, force = info
    assert speed["ylabel"] == "speed (rpm)" and speed["series"] == ["Commanded", "Measured"]
    assert force["ylabel"] == "force (N)" and force["xlabel"] == "seconds into trial (s)"
    for c in info:
        assert c["xmin"] == 0 and c["ymin"] == 0 and c["n"] == 101          # axes start at 0, whole trial
        assert c["xmax"] == pytest.approx(9.942, abs=1e-3)
    assert speed["ymax"] >= 93.56                                               # the peak fits
    # release marked on both graphs at 9.052 s
    for sel in ("#rs_c1", "#rs_c2"):
        assert float(page.get_attribute(sel, "data-release-t")) == pytest.approx(9.052)
        x = float(page.get_attribute(sel, "data-release-x"))
        assert 0 < x < speed["w"] and x == pytest.approx(speed["relx"], abs=1)
    assert "Release at 9.05 s" in page.locator("#rs_relnote").inner_text()
    # the force curve reaches the hand worked force at the release sample (encoder speed there)
    fmax = page.evaluate("Math.max.apply(null, window.froggyResults.plots[1].data[1].filter(v => v != null))")
    assert fmax == pytest.approx(0.005 * (93.56 * 2 * math.pi / 60) ** 2 * 0.0762, rel=1e-3)
    # canvas really has the red dashed release line: sample the column at the marker
    red = page.evaluate("""() => { const c = document.querySelector('#rs_c1 canvas'), u = window.froggyResults.plots[0];
        const x = Math.round(u.valToPos(9.052, 'x', true)), ctx = c.getContext('2d');
        const d = ctx.getImageData(x - 1, u.bbox.top, 3, u.bbox.height).data; let n = 0;
        for (let i = 0; i < d.length; i += 4) if (d[i] > 120 && d[i + 1] < 80 && d[i + 2] < 80) n++; return n; }""")
    assert red > 20
    p.close()


def test_no_mass_and_no_release_trial(browser, server):
    p = P(browser, server, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % MOTOR_T)
    p.pick(MOTOR_T)
    assert page.locator("#rs_mass").input_value() == ""
    assert page.locator("#rs_radius").input_value() == "76.2"
    assert "default" in page.locator("#rs_radfrom").inner_text()
    assert page.locator("#rs_force").inner_text() == "enter mass"
    assert "N per gram" in page.locator("#rs_forces").inner_text()
    assert page.locator("#rs_rpms").inner_text() == "no release recorded, showing peak"
    assert p.num("#rs_rpm") == pytest.approx(250.1, abs=0.05)
    per_g = float(page.locator("#rs_forces").inner_text().split()[0])
    assert per_g == pytest.approx((250.14 * 2 * math.pi / 60) ** 2 * 0.0762 / 1000, rel=5e-3)   # 1 g at a m/s^2 = a/1000 N
    assert page.locator("#rs_c2").get_attribute("data-y") == "g"
    assert page.evaluate("window.froggyResults.plots[1].axes[1].label") == "accel (g)"
    assert page.locator("#rs_delay").inner_text() == "--"
    # a typed mass is remembered for trials that record none
    page.fill("#rs_mass", "3")
    assert p.num("#rs_force") > 0
    p.pick(SIM_AUTO)
    assert page.locator("#rs_mass").input_value() == "5"                     # the trial's own mass wins
    p.pick(MOTOR_T)
    assert page.locator("#rs_mass").input_value() == "3" and "typed earlier" in page.locator("#rs_massfrom").inner_text()
    p.close()


def test_download_csv(browser, server):
    p = P(browser, server, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO)
    with page.expect_download() as dl:
        page.click("#rs_csv")
    d = dl.value
    assert d.suggested_filename == "20261206-2035_simulated_SIM_t02_results.csv"
    rows = list(csv.reader(io.StringIO(open(d.path(), encoding="utf-8").read())))
    assert rows[0] == ["t_s", "rpm_cmd", "rpm_encoder", "rpm_used", "accel_m_s2", "accel_g", "force_N"]
    assert len(rows) == 102
    t, rpm, f = float(rows[50][0]), float(rows[50][3]), float(rows[50][6])
    assert t > 0 and f == pytest.approx(0.005 * (rpm * 2 * math.pi / 60) ** 2 * 0.0762, abs=1e-6)
    p.close()


def _fits(page, w, h):
    over = page.evaluate("[document.documentElement.scrollWidth - document.documentElement.clientWidth,"
                         " document.documentElement.scrollHeight - document.documentElement.clientHeight]")
    assert over[0] <= 0 and over[1] <= 0, "page scrolls at %dx%d: %r" % (w, h, over)
    for sel in ("#respick", "#resnums", "#resgraphs", "#resinfo", "#estop"):
        b = page.locator(sel).bounding_box()
        assert b and b["x"] >= 0 and b["y"] >= 0 and b["x"] + b["width"] <= w + 0.5 and b["y"] + b["height"] <= h + 0.5, (sel, b)
    for sel in ("#rs_c1", "#rs_c2"):
        assert page.locator(sel).bounding_box()["height"] >= 120, sel
    # no tile value cut off by its box
    cut = page.evaluate("""() => Array.from(document.querySelectorAll('#respanel .rsval b')).filter(b => b.scrollWidth > b.clientWidth + 1).map(b => b.id)""")
    assert cut == [], cut
    # the formula is one plain line
    assert page.evaluate("(() => { const f = document.getElementById('rs_formula');"
                         " return f.getBoundingClientRect().height < 1.6 * parseFloat(getComputedStyle(f).lineHeight); })()")


@pytest.mark.parametrize("w,h,theme", [(1280, 860, "light"), (1280, 860, "dark"), (1440, 900, "light"), (1920, 1080, "light")])
def test_fits_without_scrolling_and_screenshots(browser, server, w, h, theme):
    p = P(browser, server, w, h, theme, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO if theme == "light" else MOTOR_T)
    page.wait_for_timeout(300)
    page.screenshot(path=os.path.join(SHOTS, "results-%dx%d-%s.png" % (w, h, theme)))
    _fits(page, w, h)
    html = page.content()
    assert "—" not in html and "–" not in html                          # no em or en dashes
    p.close()


def test_phone_width_stacks(browser, server):
    p = P(browser, server, 390, 844, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO)
    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert over <= 0
    assert page.locator("#rs_c1").bounding_box()["height"] >= 200
    page.screenshot(path=os.path.join(SHOTS, "results-390x844-light.png"), full_page=True)
    p.close()


# ---------------------------------------------------------------------------------------------------------------
# frog gone pictures (froggy_snaps.py): before (frog on) and after (frog gone), or one plain line
# ---------------------------------------------------------------------------------------------------------------
import base64  # noqa: E402
import json  # noqa: E402

sys.path.insert(0, MOTOR)
import froggy_snaps  # noqa: E402


def _post(url, body):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _shots_ok(page):
    page.wait_for_function("document.getElementById('rs_shots').getAttribute('data-shots') === '1'", timeout=10000)
    page.wait_for_function("['present','gone'].every(w => { const i = document.getElementById('rs_img_' + w);"
                           " return i && i.complete && i.naturalWidth === 640 && i.naturalHeight === 480; })", timeout=10000)
    for w in ("present", "gone"):
        b = page.locator("#rs_img_" + w).bounding_box()
        assert b["width"] > 150 and b["height"] > 100, (w, b)


def _no_shots(page):
    page.wait_for_function("document.getElementById('rs_shots').getAttribute('data-shots') === '0'", timeout=10000)
    assert page.locator("#rs_shots img").count() == 0                            # never a broken picture
    assert page.locator("#rs_noshot").inner_text().startswith("No frog gone picture saved for this trial")


def test_gone_pictures_shown_and_plain_line_without(browser, server):
    np = pytest.importorskip("numpy")
    pytest.importorskip("av")
    yy, xx = np.indices((480, 640))
    grey = ((xx // 40 + yy // 40) % 2 * 80 + 60).astype(np.uint8)
    uv = (np.full((240, 320), 128, np.uint8), np.full((240, 320), 128, np.uint8))
    frames = {}
    for w, t, col in (("present", 9.02, froggy_snaps.GREEN), ("gone", 9.456, froggy_snaps.RED)):
        jpg = froggy_snaps.encode_jpeg(grey, uv, 180, [0.35, 0.3, 0.3, 0.3], col)
        frames[w] = {"jpeg": base64.b64encode(jpg).decode(), "t_s": t, "frame": 1, "box": [0.35, 0.3, 0.3, 0.3]}
    code, j = _post(server + "/api/detector/frames", {"trial_id": SIM_AUTO, "frames": frames})
    assert code == 200 and j["ok"], j
    code, j = _post(server + "/api/detector/frames", {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": "x" * 10}}})
    assert code == 400
    p = P(browser, server, url="/index.html?view=results")
    page = p.page
    page.wait_for_selector("#restbody tr[data-id='%s']" % SIM_AUTO)
    p.pick(SIM_AUTO)
    _shots_ok(page)
    # captions: the frame time and the drum speed at that time (from the trial's own samples)
    gone = page.locator("#rs_cap_gone").inner_text()
    assert gone.startswith("Frog gone at ") and gone.endswith(" 9.46 s"), gone
    assert abs(float(gone.split("at ")[1].split(" rpm")[0]) - 93.5) < 1.5, gone
    assert page.locator("#rs_cap_present").inner_text().endswith(" 9.02 s")
    assert "Before: frog on" in page.locator("#rs_shot_present").inner_text()
    assert "After: frog gone" in page.locator("#rs_shot_gone").inner_text()
    _fits(page, 1280, 860)
    page.screenshot(path=os.path.join(SHOTS, "results-pictures-1280x860-light.png"))
    p.pick(LAB_MARK)                                                              # an older trial: one plain line
    _no_shots(page)
    p.close()


def _rig_port():
    return free_port()


def test_demo_run_with_the_real_app_saves_the_gone_pictures(browser, tmp_path):
    """A simulated Demo run end to end: dry-run motor program, simulated camera with the blue eraser, camera hub and
    the real detector app. The app sends the pictures when the trial ends; the Results view shows them for that trial,
    and an older trial (copied in) shows the plain line."""
    page_port, cam, hub, det = (_rig_port() for _ in range(4))
    out = []
    with open(os.path.join(MOTOR, "motor.defaults.toml")) as f:
        for line in f:
            key = line.split("=", 1)[0].strip()
            if key == "drum_camera":
                line = 'drum_camera = ["tcp://127.0.0.1:%d"]\n' % cam
            elif key == "cam_port":
                line = "cam_port = %d\n" % hub
            elif key == "drum_camera_hub":
                line = "drum_camera_hub = true\n"
            out.append(line)
    tmp = str(tmp_path)
    cfg = os.path.join(tmp, "motor-demo.toml")
    open(cfg, "w").writelines(out)
    trials = os.path.join(tmp, "trials")
    os.makedirs(trials)
    shutil.copy(os.path.join(FIX, LAB_MARK + ".json.gz"), trials)
    env = dict(os.environ, FROGGY_CAM_HUB="1", FROGGY_LOCAL_CONFIG="", FROGGY_TRIALS_DIR=trials, PYTHONUNBUFFERED="1")
    env.pop("FROGGY_CONTROL_PIN", None)
    base = "http://127.0.0.1:%d" % page_port
    settings = os.path.join(tmp, "detector-settings.json")
    json.dump({"mode": "shadow", "kind": "slip"}, open(settings, "w"))
    log = open(os.path.join(tmp, "rig.log"), "w")
    cmds = [
        [sys.executable, "froggy_motor.py", "--dry-run", "--config", cfg, "ui", "--host", "127.0.0.1", "--port",
         str(page_port), "--no-open"],
        [sys.executable, os.path.join("tools", "frogsim_camera.py"), "--port", str(cam), "--status", base + "/api/status",
         "--object", "blue51", "--leave-rpm", "150", "--leave-speed", "0.6", "--appear-s", "2"],
        [sys.executable, "froggy_motor.py", "--config", cfg, "cam-hub", "--host", "127.0.0.1", "--port", str(hub),
         "--src", "tcp://127.0.0.1:%d" % cam, "--status-url", base + "/api/status", "--video-dir-trials", trials],
        [sys.executable, os.path.join("app", "froggy_detector_app.py"), "--address", "127.0.0.1:%d" % page_port,
         "--port", str(det), "--no-browser", "--no-search", "--settings", settings],
    ]
    procs = [subprocess.Popen(c, cwd=MOTOR, env=env, stdout=log, stderr=subprocess.STDOUT) for c in cmds]

    def status():
        try:
            with urllib.request.urlopen(base + "/api/status", timeout=3) as r:
                return json.loads(r.read())
        except OSError:
            return {"detector": {}}

    def wait(fn, timeout, what):
        t_end = time.time() + timeout
        while time.time() < t_end:
            v = fn()
            if v:
                return v
            time.sleep(0.2)
        raise AssertionError("timed out waiting for " + what)
    try:
        wait(lambda: status()["detector"].get("connected"), 60, "detector app connected")
        code, j = _post(base + "/api/detector/mode", {"mode": "active", "kind": "presence"})      # Demo on
        assert code == 200, j
        wait(lambda: status()["detector"].get("kind") == "presence" and status()["detector"].get("state") == "present",
             60, "Demo: frog on")
        code, j = _post(base + "/api/speed", {"rpm": 300, "accel_s": 6, "dir": "cw", "demo": True})
        assert code == 200, j
        tid = wait(lambda: status().get("trial_id"), 10, "the demo trial started")
        wait(lambda: not status().get("trial_id") and status().get("phase") == "idle", 60, "frog gone and drum at rest")
        wait(lambda: os.path.isfile(os.path.join(trials, "frames", tid + ".gone.jpg")), 30, "pictures stored")
        with urllib.request.urlopen(base + "/api/frames/%s.json" % tid, timeout=3) as r:
            m = json.loads(r.read())
        assert m["gone"]["bytes"] <= froggy_snaps.MAX_JPEG_BYTES and m["present"]["t_s"] < m["gone"]["t_s"]
        p = P(browser, base, url="/index.html?view=results")
        page = p.page
        page.wait_for_selector("#restbody tr[data-id='%s']" % tid, timeout=15000)
        p.pick(tid)
        _shots_ok(page)
        cap = page.locator("#rs_cap_gone").inner_text()
        rpm = float(cap.split("at ")[1].split(" rpm")[0])
        assert cap.startswith("Frog gone at ") and 100 <= rpm <= 300, cap
        page.screenshot(path=os.path.join(SHOTS, "results-demo-pictures-1280x860.png"))
        p.pick(LAB_MARK)
        _no_shots(page)
        p.close()
    finally:
        for pr in procs:
            if pr.poll() is None:
                pr.terminate()
        for pr in procs:
            try:
                pr.wait(10)
            except subprocess.TimeoutExpired:
                pr.kill()
        log.close()
