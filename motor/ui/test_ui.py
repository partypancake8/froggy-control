"""Headless browser tests for the Froggy motor page (ui/index.html).

Starts the real dry-run API server (froggy_motor.py --dry-run ui) on a free port and a tiny static server that
serves this folder and forwards /api/* to it, so the page talks to the real routes exactly as it will on the Pi.

    cd motor && python3 -m pytest -q ui/test_ui.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest
from playwright.sync_api import sync_playwright

UI = os.path.dirname(os.path.abspath(__file__))
HERE_DIR = os.path.dirname(UI)
MOTOR = os.path.dirname(UI)
SHOTS = os.path.join(UI, "screenshots")
os.makedirs(SHOTS, exist_ok=True)   # not in the repo (ignored): a fresh checkout has no screenshots folder
def _pick_api_port():
    """A free local port for this run's dry-run API server (two test runs at once never share one; FROGGY_UI_TEST_PORT
    picks one by hand). Never a port of the real machine or of a page someone runs."""
    if os.environ.get("FROGGY_UI_TEST_PORT"):
        return int(os.environ["FROGGY_UI_TEST_PORT"])
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        if p not in (7885, 7887, 7895, 7896, 7897, 7898, 7999, 8554, 8564):
            return p


API_PORT = _pick_api_port()      # dry-run API server for these tests
MOVE_CALLS = ("/api/arm", "/api/speed", "/api/ramp", "/api/cltest", "/api/enable")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def get_json(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


PUMP = []     # open playwright pages: sleeping through one lets its request events dispatch (sync API)


def wait_for(fn, timeout=15.0, step=0.1, what="condition"):
    t_end = time.time() + timeout
    last = None
    while time.time() < t_end:
        last = fn()
        if last:
            return last
        if PUMP:
            PUMP[-1].wait_for_timeout(step * 1000)
        else:
            time.sleep(step)
    raise AssertionError("timed out waiting for %s (last=%r)" % (what, last))


@pytest.fixture(scope="module")
def api():
    port = API_PORT
    log = open(os.path.join(SHOTS, "..", ".api-server.log"), "w")
    trials_dir = tempfile.mkdtemp(prefix="froggy-ui-trials-")     # keep test trials out of motor/trials/
    env = dict(os.environ, FROGGY_TRIALS_DIR=trials_dir, FROGGY_CONTROL_PIN="")   # PIN flow has its own test
    proc = subprocess.Popen([sys.executable, "froggy_motor.py", "--dry-run", "ui", "--no-open", "--port", str(port)],
                            cwd=MOTOR, stdout=log, stderr=subprocess.STDOUT, env=env)
    base = "http://127.0.0.1:%d" % port
    try:
        wait_for(lambda: _alive(base), timeout=20, what="dry-run API server")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        import shutil
        shutil.rmtree(trials_dir, ignore_errors=True)


def _alive(base):
    try:
        return get_json(base + "/api/status")
    except Exception:
        return None


@pytest.fixture(scope="module")
def site(api):
    """Static server for ui/ that forwards /api/* to the dry-run server (same origin for the page)."""

    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=UI, **k)

        def log_message(self, *a):
            pass

        def _proxy(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else None
            hdrs = {}
            if self.headers.get("Content-Type"):
                hdrs["Content-Type"] = self.headers["Content-Type"]
            req = urllib.request.Request(api + self.path, data=body, method=method, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    code, data, rh = r.status, r.read(), r.headers
            except urllib.error.HTTPError as e:
                code, data, rh = e.code, e.read(), e.headers
            self.send_response(code)
            self.send_header("Content-Type", rh.get("Content-Type") or "application/json")
            if rh.get("Content-Disposition"):
                self.send_header("Content-Disposition", rh["Content-Disposition"])
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/api/"):
                return self._proxy("GET")
            return super().do_GET()

        def do_POST(self):
            if self.path.startswith("/api/"):
                return self._proxy("POST")
            self.send_error(404)

    srv = ThreadingHTTPServer(("127.0.0.1", free_port()), H)
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None     # a page closing mid-poll resets its socket: not a test failure
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield "http://127.0.0.1:%d" % srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


class Page:
    def __init__(self, browser, site, w=1440, h=900):
        self.ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
        self.page = self.ctx.new_page()
        self.posts = []
        self.errors = []
        self.page.on("request", self._req)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        PUMP.append(self.page)
        self.page.goto(site + "/index.html")
        self.page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")

    def _req(self, r):
        if r.method == "POST":
            path = "/" + r.url.split("/", 3)[3].split("?")[0]
            self.posts.append((path, json.loads(r.post_data or "{}")))

    def text(self, sel):
        return self.page.locator(sel).inner_text().strip()

    def close(self):
        if self.page in PUMP:
            PUMP.remove(self.page)
        self.ctx.close()
        assert not self.errors, self.errors


@pytest.fixture
def pg(browser, site, api):
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="motor at rest before test")
    p = Page(browser, site)
    yield p
    p.close()
    get_json(api + "/api/stop", {})


def test_no_motion_on_load_or_reload(pg, api):
    pg.page.wait_for_timeout(1200)
    pg.page.reload()
    pg.page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    pg.page.wait_for_timeout(1200)
    assert [p for p, _ in pg.posts] == [], pg.posts
    st = get_json(api + "/api/status")
    assert st["phase"] in ("idle", "estop") and st["rpm_cmd"] == 0
    assert pg.text("#start") == "START"


def test_single_control_area(pg):
    for sel in ("#start", "#stop", "#estop", "input[type=range]", "#rpm", "#modeseg", "#dirseg", "#accel"):
        assert pg.page.locator(sel).count() == 1, sel
    assert pg.page.locator("section.control").count() == 1
    assert pg.page.locator("details").count() == 0
    html = pg.page.content()
    assert "—" not in html and "–" not in html


def test_start_ramps_to_rpm_apply_then_stop(pg, api):
    page = pg.page
    page.fill("#rpm", "250")
    page.click("#dirseg button[data-dir=ccw]")
    page.fill("#accel", "1")
    page.click("#start")
    assert page.locator("#confirm").is_visible()
    assert pg.posts == [], "first START must only open the confirmation"
    page.click("#confirmyes")
    wait_for(lambda: len(pg.posts) >= 2, what="arm + speed posts")
    (p1, b1), (p2, b2) = pg.posts[:2]
    assert p1 == "/api/arm"
    assert p2 == "/api/speed"
    assert b2["rpm"] == 250 and b2["dir"] == "ccw" and b2["accel_s"] == 1 and isinstance(b2.get("token"), str)

    wait_for(lambda: (lambda s: s["phase"] == "hold" and abs(s["rpm_cmd"] - 250) < 0.5)(get_json(api + "/api/status")),
             what="server holding 250 rpm")
    page.wait_for_function("document.getElementById('r_state').textContent === 'holding'")
    assert pg.text("#r_cmd") == "250"
    # the encoder readout comes from rpm_encoder and settles onto the commanded speed
    page.wait_for_function("Math.abs(parseFloat(document.getElementById('r_enc').textContent) - 250) < 5", timeout=5000)
    assert pg.text("#start") == "APPLY"
    assert page.locator("#dirseg button[data-dir=cw]").is_disabled()

    # APPLY: new speed without stopping, no second confirmation
    pg.posts.clear()
    page.fill("#rpm", "150")
    page.click("#start")
    assert not page.locator("#confirm").is_visible()
    wait_for(lambda: len(pg.posts) >= 2, what="apply posts")
    assert [p for p, _ in pg.posts[:2]] == ["/api/arm", "/api/speed"] and pg.posts[1][1]["rpm"] == 150
    wait_for(lambda: abs(get_json(api + "/api/status")["rpm_cmd"] - 150) < 0.5, what="server at 150 rpm")

    pg.posts.clear()
    page.click("#stop")
    wait_for(lambda: pg.posts, what="stop post")
    assert pg.posts[0][0] == "/api/stop"
    wait_for(lambda: (lambda s: s["rpm_cmd"] == 0 and s["phase"] == "idle")(get_json(api + "/api/status")),
             what="server ramped to zero")
    page.wait_for_function("document.getElementById('r_state').textContent === 'off'")
    assert pg.text("#start") == "START"
    assert float(pg.text("#r_elapsed")) > 1.0


def test_emergency_stop(pg, api):
    page = pg.page
    page.fill("#rpm", "200")
    page.fill("#accel", "1")
    page.click("#start")
    page.click("#confirmyes")
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] > 20, what="motor moving")
    pg.posts.clear()
    pg.page.wait_for_timeout(300)
    pg.posts.clear()
    page.click("#estop")
    wait_for(lambda: pg.posts, what="estop post")
    assert pg.posts[0][0] == "/api/estop"
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="motor stopped by e-stop")
    page.wait_for_function("document.getElementById('r_state').textContent === 'e-stop'")


def test_timed_and_closed_loop_modes(pg, api):
    page = pg.page
    assert not page.locator("#hold").is_visible()
    page.click("#modeseg button[data-mode=cltest]")
    assert page.locator("#hold").is_visible() and page.locator("#decel").is_visible()
    page.fill("#rpm", "120")
    page.fill("#accel", "0.5")
    page.fill("#hold", "1")
    page.fill("#decel", "0.5")
    page.click("#start")
    page.click("#confirmyes")
    wait_for(lambda: len(pg.posts) >= 2, what="cltest posts")
    path, body = pg.posts[1]
    assert path == "/api/cltest" and body["rpm"] == 120 and body["hold_s"] == 1 and body["decel_s"] == 0.5
    page.wait_for_function("document.getElementById('verdict').textContent.indexOf('Closed-loop test verdict') === 0",
                           timeout=20000)
    st = get_json(api + "/api/status")
    assert st["cl_verdict"] and st["cl_verdict"] in pg.text("#verdict")

    page.click("#modeseg button[data-mode=ramp]")
    pg.posts.clear()
    page.fill("#hold", "0.5")
    page.click("#start")       # already confirmed on this page load
    wait_for(lambda: len(pg.posts) >= 2, what="ramp posts")
    assert pg.posts[1][0] == "/api/ramp" and pg.posts[1][1]["hold_s"] == 0.5
    wait_for(lambda: (lambda s: s["phase"] == "idle" and s["rpm_cmd"] == 0)(get_json(api + "/api/status")),
             timeout=15, what="timed test finished")


def test_readouts_bind_encoder_fields(browser, site, api):
    base = get_json(api + "/api/status")
    fake = dict(base, phase="hold", rpm_cmd=300.0, target_rpm=300.0, enabled=True, rpm_encoder=287.6,
                follow_err_rev=1.25, follow_err_pct=4.2, enc_no_pulses=True, estop=False,
                alarm_latched=False, cl_verdict="PASS: tracked within 0.4 %", t_s=base["t_s"])
    p = Page.__new__(Page)
    p.ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    p.page = p.ctx.new_page()
    p.posts, p.errors = [], []
    p.page.on("request", p._req)
    p.page.on("pageerror", lambda e: p.errors.append(str(e)))
    PUMP.append(p.page)
    p.page.route("**/api/status", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(fake)))
    p.page.goto(site + "/index.html")
    p.page.wait_for_function("document.getElementById('r_enc').textContent === '288'")
    assert p.text("#r_cmd") == "300"
    assert p.text("#r_ferr") == "1.25"
    assert "4.2 %" in p.text("#r_ferrpct")
    assert p.text("#r_state") == "holding"
    assert p.text("#r_drv") == "enabled"
    assert p.text("#r_estop") == "OK"
    assert p.page.locator("#nopulses").is_visible()
    assert "PASS: tracked within 0.4 %" in p.text("#verdict")
    assert p.text("#start") == "APPLY"
    p.page.click("#diagbtn")
    assert '"rpm_encoder": 287.6' in p.text("#rawjson")
    assert p.posts == []
    p.close()


def test_drum_camera_url_fills_camera_group(browser, site, api):
    """status.camera_url (the Mac relay) puts that MJPEG stream in the Camera group; no motor call is made."""
    p = Page.__new__(Page)
    p.ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    p.page = p.ctx.new_page()
    p.posts, p.errors = [], []
    p.page.on("request", p._req)
    p.page.on("pageerror", lambda e: p.errors.append(str(e)))
    PUMP.append(p.page)
    p.page.set_content("<body style='margin:0;background:#3a7'></body>")
    jpg = p.page.screenshot(type="jpeg", clip={"x": 0, "y": 0, "width": 64, "height": 36})
    hits = []
    boot = ["relay-1"]

    class M(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            hits.append(self.path)
            if self.path.startswith("/info"):
                b = json.dumps({"boot": boot[0], "seq": 1}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg))
                    self.wfile.write(jpg + b"\r\n")
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                pass

    msrv = ThreadingHTTPServer(("127.0.0.1", 0), M)
    msrv.daemon_threads = True
    threading.Thread(target=msrv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/stream.mjpg" % msrv.server_address[1]
    try:
        fake = dict(get_json(api + "/api/status"), camera=False, camera_url=url)
        p.page.route("**/api/status", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(fake)))
        p.page.goto(site + "/index.html")
        p.page.wait_for_function("document.getElementById('camwrap').getAttribute('data-cam') === 'live'")
        assert p.page.get_attribute("#cam", "src") == url
        assert p.page.locator("#cam").is_visible() and not p.page.locator("#camlbl").is_visible()
        box, grp = p.page.locator("#cam").bounding_box(), p.page.locator("#camgrp").bounding_box()
        assert grp["x"] <= box["x"] and box["x"] + box["width"] <= grp["x"] + grp["width"] + 1
        # the relay restarts (new boot in /info): the page reopens the stream instead of freezing on the last frame
        wait_for(lambda: any(h.startswith("/info") for h in hits), what="page polls the relay /info")
        boot[0] = "relay-2"
        p.page.wait_for_function("document.getElementById('cam').getAttribute('src').indexOf('t=') > 0", timeout=8000)
        assert p.page.get_attribute("#cam", "src").startswith(url + "?t=")
        assert hits and p.posts == [] and not p.errors
    finally:
        p.close()
        msrv.shutdown()


# screenshots and exports for review: FROGGY_UI_OUT, else a folder in the system temp directory (any machine, CI too)
APPLIANCE_OUT = os.environ.get("FROGGY_UI_OUT") or os.path.join(tempfile.gettempdir(), "froggy-appliance")


def _lum(rgb):
    import re as _re
    v = [int(x) / 255.0 for x in _re.findall(r"\d+", rgb)[:3]]
    v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


def _contrast(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _crop(page, name):
    """Zoomed crop of the picture's top right corner (chips), kept for result.txt (3x device pixels)."""
    os.makedirs(APPLIANCE_OUT, exist_ok=True)
    b = page.locator("#camwrap").bounding_box()
    page.screenshot(path=os.path.join(APPLIANCE_OUT, name), scale="device",
                    clip={"x": b["x"] + b["width"] - 170, "y": b["y"], "width": 170, "height": 60})


def test_camera_fps_readout_in_picture_corner(browser, site, api):
    """The relay's fps shows as "N fps" inside the camera picture's top right corner in both views, follows the
    relay each second, reads 0 when it reports 0, and hides when the relay cannot be reached; no motor call."""
    p = Page.__new__(Page)
    p.ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=3)
    p.page = p.ctx.new_page()
    p.posts, p.errors = [], []
    p.page.on("request", p._req)
    p.page.on("pageerror", lambda e: p.errors.append(str(e)))
    PUMP.append(p.page)
    p.page.set_content("<body style='margin:0;background:#3a7'></body>")
    jpg = p.page.screenshot(type="jpeg", clip={"x": 0, "y": 0, "width": 64, "height": 48})
    fps = [31.6]

    class M(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/info"):
                if fps[0] is None:
                    self.send_error(500)
                    return
                b = json.dumps({"boot": "relay-1", "seq": 1, "fps": fps[0], "frame_age_s": 0.02}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for _ in range(300):
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg))
                    self.wfile.write(jpg + b"\r\n")
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                pass

    msrv = ThreadingHTTPServer(("127.0.0.1", 0), M)
    msrv.daemon_threads = True
    threading.Thread(target=msrv.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/stream.mjpg" % msrv.server_address[1]

    TOK = {"--c-lit": None, "--c-amber": None, "--c-red": None}

    def chip():
        """(class, token name whose colour the chip shows); also checks text contrast >= 4.5 and the 1.2x size."""
        cls = p.page.evaluate("document.getElementById('camfps').className").split()[-1]
        cs = p.page.evaluate("(() => { const c = getComputedStyle(document.getElementById('camfps'));"
                             " return [c.backgroundColor, c.color, c.fontSize, c.paddingLeft]; })()")
        for k in TOK:
            TOK[k] = p.page.evaluate("(() => { const d = document.createElement('i'); d.style.color = 'var(%s)';"
                                     " document.body.appendChild(d); const v = getComputedStyle(d).color; d.remove();"
                                     " return v; })()" % k)
        tok = [k for k, v in TOK.items() if v == cs[0]]
        assert tok, (cs, TOK)
        assert _contrast(cs[0], cs[1]) >= 4.5, cs
        assert cs[2] == "15.6px" and cs[3] == "7.2px", cs
        return cls, tok[0]

    def corner_ok():
        c, f = p.page.locator("#camwrap").bounding_box(), p.page.locator("#camfps").bounding_box()
        assert f and c and f["width"] > 0
        gap_r = c["x"] + c["width"] - (f["x"] + f["width"])
        gap_t = f["y"] - c["y"]
        assert 0 <= gap_r <= 12 and 0 <= gap_t <= 12, (c, f)

    try:
        fake = dict(get_json(api + "/api/status"), camera=False, camera_url=url)
        p.page.route("**/api/status", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps(fake)))
        p.page.goto(site + "/index.html")
        p.page.wait_for_function("document.getElementById('camwrap').getAttribute('data-cam') === 'live'")
        p.page.wait_for_function("document.getElementById('camfps').textContent === '32 fps'", timeout=5000)
        assert p.page.locator("#camfps").is_visible()
        assert p.page.evaluate("document.getElementById('camfps').closest('#camwrap') !== null")
        corner_ok()
        assert chip() == ("lvl-ok", "--c-lit")
        fps[0] = 0.0
        p.page.wait_for_function("document.getElementById('camfps').textContent === '0 fps'", timeout=5000)
        assert chip() == ("lvl-bad", "--c-red")
        fps[0] = 28.2
        p.page.wait_for_function("document.getElementById('camfps').textContent === '28 fps'", timeout=5000)
        assert chip() == ("lvl-ok", "--c-lit")
        fps[0] = 26.4                                   # just under 27: hysteresis keeps it green (no flicker)
        p.page.wait_for_function("document.getElementById('camfps').textContent === '26 fps'", timeout=5000)
        assert chip() == ("lvl-ok", "--c-lit")
        fps[0] = 20.0
        p.page.wait_for_function("document.getElementById('camfps').textContent === '20 fps'", timeout=5000)
        assert chip() == ("lvl-warn", "--c-amber")
        _crop(p.page, "fps-chip-amber.png")
        fps[0] = 9.6
        p.page.wait_for_function("document.getElementById('camfps').textContent === '10 fps'", timeout=5000)
        assert chip() == ("lvl-bad", "--c-red")
        _crop(p.page, "fps-chip-red.png")
        fps[0] = 31.0
        p.page.wait_for_function("document.getElementById('camfps').textContent === '31 fps'", timeout=5000)
        assert chip() == ("lvl-ok", "--c-lit")
        _crop(p.page, "fps-chip-green.png")
        p.page.click("#viewseg button[data-view=lab]")
        assert p.page.locator("#viewseg button[data-view=lab]").get_attribute("aria-checked") == "true"
        p.page.wait_for_timeout(300)
        assert p.page.locator("#camfps").is_visible()
        corner_ok()
        p.page.evaluate("document.documentElement.setAttribute('data-theme', 'light')")      # day theme: same chip
        assert chip() == ("lvl-ok", "--c-lit")
        fps[0] = None                                  # relay unreachable: no number at all, never a stale one
        p.page.wait_for_function("document.getElementById('camfps').hidden === true", timeout=5000)
        assert p.posts == [] and not p.errors
    finally:
        p.close()
        msrv.shutdown()


def test_phone_width_and_screenshots(browser, site, api):
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="rest")
    os.makedirs(SHOTS, exist_ok=True)
    desk = Page(browser, site, 1440, 900)
    desk.page.fill("#rpm", "300")
    desk.page.fill("#accel", "2")
    desk.page.click("#start")
    desk.page.click("#confirmyes")
    desk.page.wait_for_function("document.getElementById('r_state').textContent === 'holding'", timeout=15000)
    desk.page.wait_for_timeout(2000)
    desk.page.screenshot(path=os.path.join(SHOTS, "ui-1440x900.png"))
    desk.close()        # one renderer at a time (the Mac's ccmemguard caps headless Chrome processes); motor keeps holding

    phone = Page(browser, site, 390, 844)
    phone.page.wait_for_function("document.getElementById('r_state').textContent === 'holding'")
    phone.page.wait_for_timeout(1000)
    over = phone.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert over <= 0, "horizontal scroll at 390 px: %d px" % over
    wide = phone.page.evaluate("""[...document.querySelectorAll('body *')].filter(e => {
        const r = e.getBoundingClientRect(); return r.width > 0 && (r.right > 390.5 || r.left < -0.5);
    }).map(e => e.tagName + '#' + e.id + '.' + e.className).slice(0, 5)""")
    assert wide == [], wide
    for sel in ("#start", "#stop", "#estop", "#confirmyes", "#modeseg button", "#accel"):
        loc = phone.page.locator(sel).first
        if loc.is_visible():
            assert loc.bounding_box()["height"] >= 56, sel
    phone.page.screenshot(path=os.path.join(SHOTS, "ui-390x844.png"))
    phone.page.screenshot(path=os.path.join(SHOTS, "ui-390-fullpage.png"), full_page=True)
    phone.page.click("#stop")
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="stopped after screenshots")
    phone.close()
    for f in ("ui-1440x900.png", "ui-390x844.png"):
        assert os.path.getsize(os.path.join(SHOTS, f)) > 10000


def test_connection_field_reports_link_loss(browser, site, api):
    """Title-bar link field: CONNECTED with the host, then DISCONNECTED in red after 5 s of failed polls; START locks."""
    p = Page(browser, site, 1440, 900)
    page = p.page
    page.wait_for_function("document.getElementById('connfield').dataset.link === 'ok'")
    assert p.text("#conntxt").startswith("CONNECTED ")
    assert not page.locator("#cmdlink").is_visible()
    page.route("**/api/status", lambda r: r.abort())
    page.wait_for_function("document.getElementById('connfield').dataset.link === 'retry'", timeout=4000)
    assert p.text("#conntxt").startswith("RECONNECTING, last status ")
    page.wait_for_function("document.getElementById('connfield').dataset.link === 'down'", timeout=8000)
    assert p.text("#conntxt").startswith("DISCONNECTED from ")
    assert page.locator("#start").is_disabled()
    assert "DISCONNECTED" in p.text("#cmdlink")
    page.unroute("**/api/status")
    page.wait_for_function("document.getElementById('connfield').dataset.link === 'ok'", timeout=5000)
    assert not page.locator("#start").is_disabled()
    assert [x for x, _ in p.posts] == []
    p.close()


def test_trials_list_csv_and_pdf_export(browser, site, api):
    """A finished timed test shows in the Trials table; Export CSV downloads the server CSV, Export PDF builds a PDF."""
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="rest")
    p = Page(browser, site, 1920, 1080)
    page = p.page
    page.evaluate("localStorage.setItem('froggy-theme','dark')")
    r = get_json(api + "/api/ramp", {"rpm": 180, "accel_s": 0.5, "hold_s": 1.0, "decel_s": 0.5, "dir": "cw"})
    assert r["ok"], r
    page.wait_for_function("document.querySelector('#tbody tr.rec') !== null", timeout=5000)   # open trial on top
    assert "recording" in page.locator("#tbody tr.rec").inner_text()
    wait_for(lambda: (lambda s: s["phase"] == "idle" and s["rpm_cmd"] == 0 and s["trial_id"] is None
                      and s["last_trial_id"])(get_json(api + "/api/status")), timeout=15, what="timed test finished")
    tid = get_json(api + "/api/status")["last_trial_id"]
    listed = get_json(api + "/api/trials")
    assert listed and listed[0]["id"] == tid
    row = page.locator("#tbody tr[data-id='%s']" % tid)
    row.wait_for(timeout=5000)
    page.wait_for_function("!document.querySelector('#tbody tr.rec')", timeout=5000)
    cells = [c.strip() for c in row.inner_text().split("\t")]
    assert cells[1] == "ramp" and cells[2].startswith("180") and cells[4] == "complete", cells
    # 2026-12-02: exports no longer wait for a click; with nothing selected they use the newest saved trial
    assert not page.locator("#t_csv").is_disabled() and not page.locator("#t_pdf").is_disabled()
    assert page.locator("#t_show").is_disabled() and page.locator("#t_vid").is_disabled()      # dry run: no video
    page.wait_for_function("document.getElementById('tmsg').textContent.indexOf('newest trial') >= 0", timeout=5000)
    row.click()
    assert row.get_attribute("aria-selected") == "true"
    assert not page.locator("#t_csv").is_disabled()

    with page.expect_download() as dl:
        page.click("#t_csv")
    d = dl.value
    assert d.suggested_filename == "froggy-trial-%s.csv" % tid
    text = open(d.path()).read()
    lines = text.splitlines()
    assert lines[0].startswith("# froggy trial,%s" % tid)          # '# field',value rows since 2026-12-02
    assert all(l.startswith("#") for l in lines[:5])
    header = next(l for l in lines if not l.startswith("#"))
    assert header.startswith("t_s,rpm_cmd,rpm_target,rpm_encoder"), header

    page.click("#t_show")
    page.wait_for_function("!document.getElementById('t_live').hidden")
    assert tid in p.text("#trendttl")
    page.wait_for_timeout(400)
    page.screenshot(path=os.path.join(SHOTS, "hmi3-show-1920x1080.png"))
    page.click("#t_live")
    page.wait_for_function("document.getElementById('t_live').hidden")

    with page.expect_download() as dl2:
        page.click("#t_pdf")
    assert dl2.value.suggested_filename == "froggy-trial-%s.pdf" % tid
    head = page.evaluate("window.__lastPdf && String.fromCharCode.apply(null, Array.from(window.__lastPdf.slice(0, 5)))")
    assert head == "%PDF-", head
    size = page.evaluate("window.__lastPdf.length")
    assert size > 20000, size                    # two chart images inside
    with open(dl2.value.path(), "rb") as f:
        assert f.read(5) == b"%PDF-"
    dl2.value.save_as(os.path.join(SHOTS, "hmi3-trial-report.pdf"))     # kept for a look at the layout
    page.wait_for_function("document.getElementById('tmsg').textContent.indexOf('PDF saved') === 0")
    page.screenshot(path=os.path.join(SHOTS, "hmi3-pdf-1920x1080.png"))
    page.click("#tbody tr[data-id='%s']" % tid)
    page.wait_for_timeout(300)
    page.screenshot(path=os.path.join(SHOTS, "hmi3-1920x1080.png"))
    assert [x for x, _ in p.posts] == []        # the page sent nothing that moves the motor
    p.close()


# ---------------------------------------------------------------------------
# Lab view and the Data cluster clipping fix
# ---------------------------------------------------------------------------
import re  # noqa: E402

CLIP_JS = """(id) => {
    const s = document.getElementById(id), vv = s.parentNode, rv = vv.parentNode;
    const a = s.getBoundingClientRect(), b = vv.getBoundingClientRect(), c = rv.getBoundingClientRect();
    return {text: s.textContent, span_bottom: a.bottom, vv_bottom: b.bottom, rv_bottom: c.bottom,
            vv_over: vv.scrollHeight - vv.clientHeight, span_right: a.right, vv_right: b.right};
}"""


def _not_clipped(page, sel_id):
    m = page.evaluate(CLIP_JS, sel_id)
    assert m["vv_over"] <= 0, m                         # nothing inside the value box overflows it (descenders)
    assert m["span_bottom"] <= m["vv_bottom"] + 0.5 and m["vv_bottom"] <= m["rv_bottom"], m
    assert m["span_right"] <= m["vv_right"] + 0.5, m
    return m


def _fresh(browser, site, w, h, theme="dark", url="/index.html"):
    p = Page(browser, site, w, h)
    p.page.evaluate("localStorage.setItem('froggy-theme', %r); localStorage.removeItem('froggy-view');"
                    "localStorage.removeItem('froggy-lab-fields')" % theme)
    p.page.goto(site + url)
    p.page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    return p


def test_state_text_not_clipped_and_motor_screenshots(browser, site, api):
    """The motor state 'ramping' keeps its descenders at 1440 and 1920 in both themes; numeric cells keep line-height 1."""
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="rest")
    assert get_json(api + "/api/speed", {"rpm": 300, "accel_s": 60, "dir": "cw"})["ok"]     # slow ramp: stays 'ramping'
    try:
        for w, h, theme in ((1920, 1080, "dark"), (1440, 900, "light"), (1440, 900, "dark"), (1920, 1080, "light")):
            p = _fresh(browser, site, w, h, theme)
            page = p.page
            page.wait_for_function("document.getElementById('r_state').textContent === 'ramping'", timeout=5000)
            _not_clipped(page, "r_state")
            for num_id in ("r_cmd", "r_enc", "r_elapsed"):
                assert page.evaluate("getComputedStyle(document.getElementById(%r)).lineHeight" % num_id) == \
                    page.evaluate("getComputedStyle(document.getElementById(%r)).fontSize" % num_id)
            for word in ("stopping", "holding", "e-stop"):        # the other text states fit too
                page.evaluate("document.getElementById('r_state').textContent = %r" % word)
                _not_clipped(page, "r_state")
            if (w, theme) == (1920, "dark"):
                page.wait_for_function("document.getElementById('r_state').textContent === 'ramping'", timeout=2000)
                page.locator("section.rt").first.screenshot(path=os.path.join(SHOTS, "lab1-motor-state-ramping.png"))
                page.screenshot(path=os.path.join(SHOTS, "lab1-motor-1920.png"))
                assert page.locator("#labpanel").is_hidden() and page.locator("#control").is_visible()
            p.close()
    finally:
        get_json(api + "/api/stop", {})
        wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, timeout=20, what="stopped")


def test_view_switch_and_lab_groups(browser, site, api):
    p = _fresh(browser, site, 1440, 900)
    page = p.page
    seg = page.locator("#viewseg button")
    assert seg.count() == 2 and [seg.nth(i).inner_text().strip() for i in range(2)] == ["Motor", "Lab"]
    box = page.locator("#viewseg").bounding_box()
    assert box["y"] < 40 and page.locator("header .tb-right #viewseg").count() == 1     # right-hand group of the header
    assert page.locator("#viewseg button[data-view=motor]").get_attribute("aria-checked") == "true"
    assert page.locator("#labpanel").is_hidden()
    page.click("#viewseg button[data-view=lab]")
    assert page.locator("#labpanel").is_visible() and page.locator("#control").is_hidden()
    for cap in ("1 Subject", "2 Conditions", "3 Trial", "4 Outcome", "Live", "Trend", "Trial log", "Camera", "Emergency stop"):
        assert page.locator("#labpanel h2.cap", has_text=re.compile("^%s$" % cap)).count() == 1, cap
    for sel in ("#lab_species", "#lab_frog_id", "#lab_mass_g", "#lab_svl_mm", "#lab_sex", "#lab_operator", "#lab_surface",
                "#lab_temp_c", "#lab_humidity_pct", "#lab_radius_mm", "#lab_notes", "#labrpm", "#labramp", "#labdirseg",
                "#labstart", "#labstop", "#labslip", "#labsave", "#labnewfrog", "#labmissing", "#labsum",
                "#lv_rpm", "#lv_g", "#lv_elapsed", "#lv_state", "#lv_slip", "#lv_num"):
        assert page.locator(sel).count() == 1, sel
    # exactly one notes field in the Lab view, and it belongs to the trial (step 3), not to Conditions
    assert page.locator("#labpanel textarea").count() == 0
    assert page.locator("#labpanel label", has_text=re.compile("Notes")).count() == 1
    assert page.locator("#labtrial #lab_notes").count() == 1 and page.locator("#labcond #lab_notes").count() == 0
    assert page.locator("#lab_radius_mm").input_value() == "76.2"
    assert page.locator("#lab_species").get_attribute("list") == "labspecies"
    assert page.locator("#lab_surface").get_attribute("list") == "labsurfaces"
    # one E-STOP, one chart and one camera: moved into the Lab view, not copied
    for sel in ("#estop", "#chart", "#cam", "#stop", "section.control"):
        assert page.locator(sel).count() == 1, sel
    for sel in ("#estop", "#chart", "#camgrp"):
        assert page.locator("#labpanel " + sel).count() == 1 and page.locator(sel).is_visible(), sel
    assert page.locator("#labside .estopwrap").count() == 1                 # E-STOP at the top of the right column
    assert page.locator("#labslip").is_disabled()                            # nothing moving
    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert over <= 0, "horizontal scroll at 1440: %d px" % over
    html = page.content()
    assert "—" not in html and "–" not in html
    # the choice persists; ?view= overrides it
    page.reload()
    page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    assert page.locator("#labpanel").is_visible()
    page.goto(site + "/index.html?view=motor")
    page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")
    assert page.locator("#labpanel").is_hidden() and page.locator("#control").is_visible()
    assert page.locator("main.panel:not(.labpanel) #estop").count() == 1      # E-STOP back home
    page.click("#viewseg button[data-view=lab]")
    page.click("#viewseg button[data-view=motor]")
    assert page.locator(".colside #estop").count() == 1 and page.locator("#control").is_visible()  # right column, both views
    assert [x for x, _ in p.posts] == []
    p.close()


REQUIRED = ("Species", "Frog ID", "Mass", "Operator", "Surface", "Temperature", "Humidity")
FILL = (("#lab_species", "Hyla cinerea"), ("#lab_frog_id", "F07"), ("#lab_mass_g", "7.2"), ("#lab_operator", "SS"),
        ("#lab_surface", "acrylic"), ("#lab_temp_c", "22"), ("#lab_humidity_pct", "55"))
STEPS = ("#labsubject", "#labcond", "#labtrial", "#labout")


def _steps(page):
    return [page.evaluate("(s) => ['step-now','step-done','step-next'].find(c => document.querySelector(s).classList.contains(c))", s)
            for s in STEPS]


def _stars(page):
    """Labels whose red asterisk is showing."""
    return page.evaluate("""[...document.querySelectorAll('#labpanel .frow')].filter(r => {
        const q = r.querySelector('.req'); return q && !q.hidden && getComputedStyle(q).display !== 'none'; })
        .map(r => r.querySelector('.flbl').firstChild.textContent.trim())""")


def _outcome_buttons_ok(page):
    boxes = page.evaluate("""[...document.querySelectorAll('#laboutseg button')].map(b => {
        const r = b.getBoundingClientRect(); return [b.textContent.trim(), r.width, r.height, b.scrollWidth <= b.clientWidth]; })""")
    assert [b[0] for b in boxes] == ["slipped", "held to max", "aborted", "invalid"]
    assert len({round(b[1]) for b in boxes}) == 1 and len({round(b[2]) for b in boxes}) == 1, boxes   # equal size
    assert all(b[2] < 40 and b[3] for b in boxes), boxes                                             # one line, no overflow


def _sim_off(page):
    """Dry-run pages start with "Simulation: skip required fields" on; the real required-field flow needs it off."""
    page.wait_for_function("!document.getElementById('simband').hidden", timeout=5000)
    assert page.locator("#simskip").is_checked()
    page.uncheck("#simskip")
    assert not page.locator("#simskip").is_checked()


def test_lab_required_fields_and_step_flow(browser, site, api):
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="rest")
    p = _fresh(browser, site, 1920, 1080, "dark", "/index.html?view=lab")
    page = p.page
    page.wait_for_timeout(500)
    _sim_off(page)

    # 1. empty: red asterisks on every required field, START locked, the missing list next to it, step 1 is current
    assert _stars(page) == ["Species", "Frog ID", "Mass", "Operator", "Surface", "Temperature", "Humidity"]
    assert page.locator(".frow[data-row=svl_mm] .req").count() == 0 and page.locator(".frow[data-row=sex] .req").count() == 0
    assert page.locator("#labstart").is_disabled()
    assert p.text("#labmissing") == "Missing: " + ", ".join(REQUIRED)
    assert _steps(page) == ["step-now", "step-next", "step-next", "step-next"]
    star = page.locator(".frow[data-row=species] .req")
    assert star.evaluate("e => getComputedStyle(e).color") == page.evaluate(
        "getComputedStyle(document.documentElement).getPropertyValue('--bad').trim()").replace("#ff5c5c", "rgb(255, 92, 92)")
    _outcome_buttons_ok(page)
    page.screenshot(path=os.path.join(SHOTS, "lab2-empty-1920.png"))

    # 2. filling in: stars go away one by one, an invalid number keeps its star, steps advance left to right
    for sel, val in FILL[:4]:
        page.fill(sel, val)
    assert _steps(page)[:2] == ["step-done", "step-now"]
    page.fill("#lab_mass_g", "abc")
    assert "Mass" in _stars(page) and "Mass" in p.text("#labmissing")
    assert _steps(page)[0] == "step-now"
    page.fill("#lab_mass_g", "7.2")
    page.fill("#lab_radius_mm", "")
    assert p.text("#labmissing") == "Missing: Surface, Temperature, Humidity, Radius from axis"
    page.fill("#lab_radius_mm", "76.2")
    page.fill("#labrpm", "0")
    assert "Target RPM" in _stars(page) and p.text("#labmissing").endswith("Target RPM")
    page.fill("#labrpm", "240")
    page.fill("#labramp", "8")
    for sel, val in FILL[4:]:
        page.fill(sel, val)
    page.fill("#lab_notes", "first note")
    assert _stars(page) == [] and p.text("#labmissing") == "Ready" and not page.locator("#labstart").is_disabled()
    assert _steps(page) == ["step-done", "step-done", "step-now", "step-next"]
    assert p.text("#labsum") == "Hyla cinerea, F07, 7.2 g, acrylic, 22 C, 55 %, 76.2 mm radius, SS"
    # New frog clears frog ID, mass, SVL and sex in one press
    page.fill("#lab_svl_mm", "41")
    page.select_option("#lab_sex", "female")
    page.click("#labnewfrog")
    assert [page.locator(s).input_value() for s in ("#lab_frog_id", "#lab_mass_g", "#lab_svl_mm", "#lab_sex")] == ["", "", "", "unknown"]
    assert page.locator("#lab_species").input_value() == "Hyla cinerea"
    assert page.locator("#labstart").is_disabled() and p.text("#labmissing") == "Missing: Frog ID, Mass"
    page.fill("#lab_frog_id", "F07")
    page.fill("#lab_mass_g", "7.2")
    assert re.match(r"^\d{8}-\d{4}_hyla-cinerea_F07_t01$", p.text("#labname"))
    assert p.text("#lv_num") == "1" and p.text("#lv_slip") == "" and p.text("#lv_elapsed") == "0.0"
    page.screenshot(path=os.path.join(SHOTS, "lab2-ready-1920.png"))

    # 3. running: inputs locked, only MARK SLIP, STOP and E-STOP act
    page.click("#labstart")
    page.click("#confirmyes")
    page.wait_for_function("document.getElementById('lv_state').textContent === 'ramping'", timeout=8000)
    st = get_json(api + "/api/status")
    tid, name = st["trial_id"], st["trial_lab"]["name"]
    assert st["trial_lab"]["notes"] == "first note"
    for sel in ("#lab_species", "#lab_frog_id", "#lab_mass_g", "#lab_surface", "#lab_temp_c", "#lab_radius_mm",
                "#lab_sex", "#labrpm", "#labramp", "#labnewfrog", "#labdirseg button[data-dir=ccw]", "#labstart"):
        assert page.locator(sel).is_disabled(), sel
    assert not page.locator("#lab_notes").is_disabled()          # notes may still be typed during the run
    assert _steps(page) == ["step-done", "step-done", "step-now", "step-next"]
    page.wait_for_function("!document.getElementById('labslip').disabled && parseFloat(document.getElementById('lv_rpm').textContent) > 40",
                           timeout=5000)
    assert p.text("#labname") == name and p.text("#lv_num") == "1"
    assert p.text("#labmissing").startswith("Running")
    _not_clipped(page, "lv_state")
    page.screenshot(path=os.path.join(SHOTS, "lab2-running-1920.png"))
    p.posts.clear()
    page.click("#labslip")
    wait_for(lambda: p.posts, what="slip post")
    assert p.posts[0][0] == "/api/lab/slip"

    # 4. at rest: the flow is on Outcome, preset to slipped; START waits for SAVE TRIAL
    page.wait_for_function("document.getElementById('labout').classList.contains('step-now')", timeout=15000)
    assert _steps(page) == ["step-done", "step-done", "step-done", "step-now"]
    assert page.locator("#laboutseg button[data-out=slipped]").get_attribute("aria-checked") == "true"
    assert page.locator("#labstart").is_disabled()
    assert p.text("#labmissing") == "Save the outcome of %s first" % name
    assert "Outcome of " + name in p.text("#labouttxt")
    assert page.locator("#labout #lab_notes").count() == 1 and page.locator("#lab_notes").input_value() == "first note"
    assert p.text("#lv_num") == "1" and p.text("#lv_slip") != "" and p.text("#labname") == name        # the current trial
    for sel in ("#lab_species", "#labrpm"):
        assert page.locator(sel).is_disabled(), sel
    _outcome_buttons_ok(page)
    page.wait_for_function("document.querySelector(\"#labbody tr[data-id='%s']\") !== null" % tid, timeout=5000)
    page.screenshot(path=os.path.join(SHOTS, "lab2-outcome-1920.png"))
    # a reload lands on the same step: the step comes from server status (the browser only remembers field values)
    page.reload()
    page.wait_for_function("document.getElementById('labout').classList.contains('step-now')", timeout=5000)
    _sim_off(page)
    assert page.locator("#lab_notes").input_value() == "first note"
    assert p.text("#labmissing") == "Save the outcome of %s first" % name
    page.locator("#labbody tr[data-id='%s']" % tid).click()                  # the log is closed while an outcome waits
    assert "Save the outcome" in p.text("#labtmsg")
    p.posts.clear()
    page.click("#laboutseg button[data-out='held to max']")
    page.fill("#lab_notes", "toe pads dry")
    assert p.posts == []                                                      # nothing is saved until SAVE TRIAL
    page.click("#labsave")
    wait_for(lambda: p.posts, what="save post")
    assert p.posts[0] == ("/api/lab/trial", {"id": tid, "outcome": "held to max", "notes": "toe pads dry", "save": True})

    # back to step 1 for the next trial: same frog, notes cleared, the number advances, live values reset
    page.wait_for_function("!document.getElementById('labout').classList.contains('step-now')", timeout=5000)
    page.wait_for_function("document.getElementById('labname').textContent.endsWith('_t02')", timeout=5000)
    assert get_json(api + "/api/status")["lab_pending"] is None
    assert page.locator("#labtrial #lab_notes").count() == 1 and page.locator("#lab_notes").input_value() == ""
    assert p.text("#lv_num") == "2" and p.text("#lv_slip") == "" and p.text("#lv_elapsed") == "0.0"
    row = page.locator("#labbody tr[data-id='%s']" % tid)
    page.wait_for_function("document.querySelector(\"#labbody tr[data-id='%s']\").textContent.indexOf('held to max') >= 0" % tid,
                           timeout=5000)
    cells = [c.strip() for c in row.inner_text().split("\t")]
    assert cells[0].replace("\n", "") == name and cells[7] == "held to max" and cells[8] == "toe pads dry"

    # mostly one way: a past trial is corrected from the Trial log at rest; the next trial's notes are kept aside
    page.fill("#lab_species", "Hyla cinerea")
    page.fill("#lab_notes", "draft for t02")
    row.click()
    page.wait_for_function("document.getElementById('labsavelbl').textContent === 'SAVE CORRECTION'", timeout=3000)
    assert page.locator("#labout #lab_notes").count() == 1 and page.locator("#lab_notes").input_value() == "toe pads dry"
    page.click("#labcancel")
    assert page.locator("#labtrial #lab_notes").count() == 1 and page.locator("#lab_notes").input_value() == "draft for t02"
    row.click()
    page.click("#laboutseg button[data-out=invalid]")
    page.click("#labsave")
    page.wait_for_function("document.querySelector(\"#labbody tr[data-id='%s']\").textContent.indexOf('invalid') >= 0" % tid,
                           timeout=5000)
    assert page.locator("#lab_notes").input_value() == "draft for t02"
    assert "Correction saved" in p.text("#laboutmsg")

    # downloads use the automatic name in both views
    row.click()
    page.wait_for_function("!document.getElementById('t_live').hidden", timeout=5000)
    assert name in p.text("#trendttl")
    with page.expect_download() as dl:
        page.click("#lab_tcsv")
    assert dl.value.suggested_filename == name + ".csv"
    with page.expect_download() as dl2:
        page.click("#lab_csv")
    assert re.match(r"^\d{8}-\d{4}_lab-trials\.csv$", dl2.value.suggested_filename)
    lines = open(dl2.value.path()).read().splitlines()
    assert lines[0].startswith("name,trial_id,start,species,frog_id,trial_number,mass_g,svl_mm,sex,operator,surface")
    assert lines[0].count("notes") == 1
    assert any(l.startswith(name + "," + tid) and ",invalid," in l for l in lines[1:])
    page.click("#labcancel")
    page.click("#t_live")
    page.click("#viewseg button[data-view=motor]")
    page.locator("#tbody tr[data-id='%s']" % tid).click()
    with page.expect_download() as dl3:
        page.click("#t_csv")
    assert dl3.value.suggested_filename == name + ".csv"
    with page.expect_download() as dl4:
        page.click("#t_pdf")
    assert dl4.value.suggested_filename == name + ".pdf"
    page.wait_for_function("document.getElementById('tmsg').textContent.indexOf('PDF saved') === 0")

    # Lab STOP and E-STOP behave as in the Motor view
    page.click("#viewseg button[data-view=lab]")
    assert get_json(api + "/api/speed", {"rpm": 150, "accel_s": 0.5, "dir": "cw"})["ok"]
    page.wait_for_function("document.getElementById('lv_state').textContent === 'holding'", timeout=10000)
    p.posts.clear()
    page.click("#labstop")
    wait_for(lambda: p.posts, what="stop post")
    assert p.posts[0][0] == "/api/stop"
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, timeout=15, what="lab STOP")
    assert get_json(api + "/api/speed", {"rpm": 150, "accel_s": 0.5, "dir": "cw"})["ok"]
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] > 20, what="moving")
    p.posts.clear()
    page.click("#estop")
    wait_for(lambda: p.posts, what="estop post")
    assert p.posts[0][0] == "/api/estop"
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="e-stopped")
    page.wait_for_function("document.getElementById('lv_state').textContent === 'e-stop'")
    # Motor view runs stay out of the lab log and never put the Lab flow on Outcome
    page.wait_for_timeout(600)
    assert page.locator("#labbody tr").count() == len(get_json(api + "/api/lab/trials"))
    assert get_json(api + "/api/status")["lab_pending"] is None
    assert page.locator("#labsubject").get_attribute("class").find("step-done") >= 0
    p.close()


def test_lab_view_1440_screenshot(browser, site, api):
    p = _fresh(browser, site, 1440, 900, "dark", "/index.html?view=lab")
    page = p.page
    page.wait_for_function("document.querySelectorAll('#labbody tr[data-id]').length > 0", timeout=5000)
    _sim_off(page)
    assert len(_stars(page)) == 7 and page.locator("#labstart").is_disabled()
    over = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert over <= 0, over
    # every group box sits inside the window and no two group boxes overlap
    boxes = page.evaluate("""[...document.querySelectorAll('#labpanel .grp')].map(e => {
        const r = e.getBoundingClientRect(); return [e.id || e.className, r.left, r.top, r.right, r.bottom]; })""")
    for n, l, t, r, b in boxes:
        assert l >= 0 and r <= 1440 and b <= 900, (n, l, t, r, b)
    for i, a in enumerate(boxes):
        for c in boxes[i + 1:]:
            assert a[3] <= c[1] + 0.5 or c[3] <= a[1] + 0.5 or a[4] <= c[2] + 0.5 or c[4] <= a[2] + 0.5, (a, c)
    # nothing inside a group box spills out of it
    spill = page.evaluate("""[...document.querySelectorAll('#labpanel .grp')].flatMap(g => {
        const R = g.getBoundingClientRect();
        return [...g.querySelectorAll('button,input,select,.pv,.rv,.labmissing,.tblwrap')].filter(e => {
            const r = e.getBoundingClientRect(); return r.width && (r.bottom > R.bottom + 0.5 || r.right > R.right + 0.5); })
            .map(e => (g.id || g.className) + ' > ' + (e.id || e.className)); })""")
    assert spill == [], spill
    tw = page.evaluate("[document.querySelector('#lablog .tblwrap').scrollWidth, document.querySelector('#lablog .tblwrap').clientWidth]")
    assert tw[0] <= tw[1], tw                                  # the trial log fits without a sideways scroll
    _outcome_buttons_ok(page)
    page.screenshot(path=os.path.join(SHOTS, "lab2-empty-1440.png"))
    p.close()


# 2026-12-04: the E-STOP must never sit on top of the Setup and help or Diagnostics window (or anything else), and the
# Trend strip must never run into the trial log. Measured from bounding boxes in both views at three window sizes.
BOX_JS = """sel => [...document.querySelectorAll(sel)].filter(e => e.getClientRects().length).map(e => {
    const r = e.getBoundingClientRect();
    return {n: e.id || e.className, l: r.left, t: r.top, r: r.right, b: r.bottom}; })"""


def _boxes(page, sel):
    return page.evaluate(BOX_JS, sel)


def _box(page, sel):
    b = _boxes(page, sel)
    assert len(b) == 1, (sel, b)
    return b[0]


def _overlap(a, b):
    return a["l"] < b["r"] - 0.5 and b["l"] < a["r"] - 0.5 and a["t"] < b["b"] - 0.5 and b["t"] < a["b"] - 0.5


def _estop_on_top(page):
    """The E-STOP itself answers a click at its centre and near its four edges (nothing is drawn over it)."""
    return page.evaluate("""() => { const e = document.getElementById('estop'), r = e.getBoundingClientRect();
        const pts = [[.5, .5], [.5, .12], [.5, .88], [.12, .5], [.88, .5]];
        return pts.every(([x, y]) => e.contains(document.elementFromPoint(r.left + x * r.width, r.top + y * r.height))); }""")


TBTN_JS = """() => [].map.call(document.querySelectorAll('#trials .tbtns button'), function (b) {
    var r = b.getBoundingClientRect(), g = document.createRange(); g.selectNodeContents(b);
    var c = g.getBoundingClientRect(), vis = getComputedStyle(b).display !== 'none';
    return {id: b.id, vis: vis, l: r.left, t: r.top, r: r.right, b: r.bottom, cl: c.left, cr: c.right,
            over: b.scrollWidth > b.clientWidth + 0.5}; })"""


@pytest.mark.parametrize("w,h", [(1280, 860), (1440, 960), (1512, 945), (1728, 1080), (2400, 1300), (1024, 768), (390, 844)])
def test_trials_buttons_fit_inside_their_borders(browser, site, api, w, h):
    """Sawyer 2026-12-07: "All trials CSV" stuck out of its button and the row wrapped raggedly. Every Trials button's
    content stays inside its own border, and the five buttons sit in one row."""
    p = _fresh(browser, site, w, h, "dark", "/index.html?view=motor")
    page = p.page
    page.wait_for_timeout(300)
    bs = [b for b in page.evaluate(TBTN_JS) if b["vis"]]
    assert len(bs) == 5, bs
    for b in bs:
        assert not b["over"], (w, h, b)
        assert b["cl"] >= b["l"] - 0.5 and b["cr"] <= b["r"] + 0.5, (w, h, b)        # icon and label inside the border
    rows = sorted(set(round(b["t"]) for b in bs))
    assert len(rows) <= 2, (w, h, bs)
    for t in rows:                                    # no ragged wrap: every row spans the whole button area
        rb = [b for b in bs if round(b["t"]) == t]
        assert abs(min(b["l"] for b in rb) - min(b["l"] for b in bs)) < 1 and abs(max(b["r"] for b in rb) - max(b["r"] for b in bs)) < 1, (w, h, bs)
    if _box(page, "#trials")["r"] - _box(page, "#trials")["l"] >= 500:
        assert len(rows) == 1, (w, h, bs)             # a wide box: all five in one row
    trials = _box(page, "#trials")
    assert all(b["l"] >= trials["l"] - 0.5 and b["r"] <= trials["r"] + 0.5 for b in bs), (w, h, bs, trials)


@pytest.mark.parametrize("w,h", [(1280, 860), (1440, 960), (1024, 768), (390, 844), (1440, 1080)])
def test_estop_and_trend_clear_of_other_groups(browser, site, api, w, h):
    grid = w >= 1100 and h >= 840                         # the fixed desktop grid; otherwise stacked with a docked E-STOP bar
    for view in ("motor", "lab"):
        p = _fresh(browser, site, w, h, "dark", "/index.html?view=" + view)
        page = p.page
        page.wait_for_timeout(300)                           # chart sized to its box
        es = _box(page, ".estopwrap")
        btn = _box(page, "#estop")
        assert btn["l"] >= 0 and btn["t"] >= 0 and btn["r"] <= w and btn["b"] <= h, (view, w, h, btn)
        assert btn["b"] - btn["t"] >= 60 and btn["r"] - btn["l"] >= 120, (view, w, h, btn)     # still the big button
        assert _estop_on_top(page), (view, w, h)
        panel = "#labpanel" if view == "lab" else "main.panel:not(.labpanel)"
        log = _box(page, "#lablog" if view == "lab" else "#trials")
        trend = _box(page, "section.trend")
        assert not _overlap(trend, log), (view, w, h, trend, log)
        # the chart and the table stay inside their own group boxes
        for inner, outer in (("section.trend .chartbox", trend), ("section.trend canvas", trend),
                             ("section.trend .trendhead", trend), (".tblwrap", log)):
            for b in _boxes(page, "%s %s" % (panel, inner) if inner == ".tblwrap" else inner):
                if inner == ".tblwrap" and not (b["t"] >= log["t"] - 0.5 and b["l"] >= log["l"] - 0.5):
                    continue                                 # another group's table
                assert b["b"] <= outer["b"] + 0.5 and b["r"] <= outer["r"] + 0.5 and b["t"] >= outer["t"] - 0.5, \
                    (view, w, h, inner, b, outer)
        grps = [g for g in _boxes(page, panel + " .grp") if "estopwrap" not in g["n"] or grid]
        if grid:
            # every group box inside the window, no two overlapping, nothing spilling out of a group
            for g in grps:
                assert g["l"] >= 0 and g["t"] >= 0 and g["r"] <= w + 0.5 and g["b"] <= h + 0.5, (view, w, h, g)
            for i, a in enumerate(grps):
                for c in grps[i + 1:]:
                    assert not _overlap(a, c), (view, w, h, a, c)
            spill = page.evaluate("""p => [...document.querySelectorAll(p + ' .grp')].flatMap(g => {
                const R = g.getBoundingClientRect();
                return [...g.querySelectorAll('button,input,select,p,.pv,.rv,.lbox,.lamp,.tblwrap,.chartbox,canvas')]
                    .filter(e => { const r = e.getBoundingClientRect();
                        return r.width && (r.bottom > R.bottom + 0.5 || r.right > R.right + 0.5); })
                    .map(e => (g.id || g.className) + ' > ' + (e.id || e.className || e.outerHTML.slice(0, 80))); })""", panel)
            assert spill == [], (view, w, h, spill)
        else:
            # docked bar: every group can scroll fully clear of it
            page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
            page.wait_for_timeout(100)
            es = _box(page, ".estopwrap")
            last = _box(page, ".statusbar")
            assert last["b"] <= es["t"] + 0.5, (view, w, h, last, es)
            assert _estop_on_top(page), (view, w, h)
        # Setup and help, then Diagnostics: the window opens clear of the E-STOP, which stays fully clickable
        for btn_id, win_id, close_id in (("#setupbtn", "#setupbody", "#setupclose"), ("#diagbtn", "#diagbody", "#diagclose")):
            page.evaluate("window.scrollTo(0, 0)")
            page.click(btn_id)
            page.wait_for_selector(win_id, state="visible")
            win = _box(page, win_id)
            es = _box(page, ".estopwrap")
            assert not _overlap(win, es), (view, w, h, win_id, win, es)
            assert win["l"] >= 0 and win["r"] <= w and win["b"] <= h, (view, w, h, win_id, win)
            assert _estop_on_top(page), (view, w, h, win_id)
            if (view, w, h) == ("lab", 1280, 860) and win_id == "#setupbody":
                page.screenshot(path=os.path.join(SHOTS, "layout-lab-1280x860-setup.png"))
            page.click(close_id)
            page.wait_for_selector(win_id, state="hidden")
        page.screenshot(path=os.path.join(SHOTS, "layout-%s-%dx%d.png" % (view, w, h)))
        p.close()


# ---------------------------------------------------------------------------
# 2026-12-06: simulation band and "skip required fields" (dry run only), the automatic slip detection mode, and the
# detector's box over the picture
# ---------------------------------------------------------------------------
def _patch_status(page, over):
    """The real /api/status with fields replaced: over is a dict or a function returning one (read on every poll)."""
    def h(route):
        try:
            r = route.fetch()
            j = r.json()
            j.update(over() if callable(over) else over)
            route.fulfill(response=r, json=j)
        except Exception:          # the page closed mid-poll
            pass
    page.route("**/api/status", h)


def _close_routed(p):
    """Close a page whose /api/status is routed: drop the routes first so no handler outlives the context."""
    try:
        p.page.unroute_all(behavior="ignoreErrors")
    except Exception:
        pass
    p.close()


def _ctx_page(browser, w=1440, h=900):
    p = Page.__new__(Page)
    p.ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
    p.page = p.ctx.new_page()
    p.posts, p.errors = [], []
    p.page.on("request", p._req)
    p.page.on("pageerror", lambda e: p.errors.append(str(e)))
    PUMP.append(p.page)
    return p


def _open(p, site, url, theme="dark"):
    p.page.goto(site + "/index.html")
    p.page.evaluate("localStorage.setItem('froggy-theme', %r); localStorage.removeItem('froggy-view');"
                    "localStorage.removeItem('froggy-lab-fields')" % theme)
    p.page.goto(site + url)
    p.page.wait_for_function("document.getElementById('hdrdriver').textContent.indexOf('...') < 0")


def test_simulation_band_and_skip_required_fields(browser, site, api):
    """Dry run: a SIMULATION band under the title bar in both views and themes; with "Simulation: skip required fields"
    on (the default) START goes with every required field empty, the server gets SIM placeholders, the name and notes
    carry the sim marker, typed values are kept; unticked, the normal required-field check is back."""
    get_json(api + "/api/stop", {})
    wait_for(lambda: get_json(api + "/api/status")["rpm_cmd"] == 0, what="rest")
    assert get_json(api + "/api/status")["lab_pending"] is None
    for theme in ("dark", "light"):
        for view in ("motor", "lab"):
            p = _fresh(browser, site, 1440, 900, theme, "/index.html?view=" + view)
            page = p.page
            page.wait_for_function("!document.getElementById('simband').hidden", timeout=5000)
            band, hdr = _box(page, "#simband"), _box(page, "header.titlebar")
            assert abs(band["t"] - hdr["b"]) <= 1 and band["l"] <= 0.5 and band["r"] >= 1440 - 0.5, (band, hdr)
            assert p.text("#simtxt") == "SIMULATION: no motor is connected, nothing moves"
            assert page.locator("#drybadge").is_visible() and page.locator("#simskip").is_checked()
            assert page.locator("label[for=simskip]").inner_text().strip() == "Simulation: skip required fields"
            fg, bg = page.evaluate("[getComputedStyle(simband).color, getComputedStyle(simband).backgroundColor]")
            assert _contrast(fg, bg) >= 7, (theme, fg, bg)
            assert page.locator("#simband use").get_attribute("href").endswith("#ti-flask")
            if view == "motor" and theme == "dark":
                page.screenshot(path=os.path.join(SHOTS, "sim-motor-1440.png"))
            p.close()

    p = _fresh(browser, site, 1440, 900, "dark", "/index.html?view=lab")
    page = p.page
    page.wait_for_function("!document.getElementById('simband').hidden", timeout=5000)
    page.wait_for_timeout(300)
    for sel, _ in FILL:
        assert page.locator(sel).input_value() == ""
    # every required field empty, yet START is open; no red asterisks; the line next to START says simulation
    assert not page.locator("#labstart").is_disabled()
    assert _stars(page) == []
    assert p.text("#labmissing") == "Ready (simulation, SIM placeholders)"
    assert re.match(r"^\d{8}-\d{4}_simulated_SIM_t\d\d$", p.text("#labname")), p.text("#labname")
    assert p.text("#labsum").startswith("SIMULATED, SIM, 5 g")
    page.screenshot(path=os.path.join(SHOTS, "sim-lab-1440.png"))
    # typed values are kept; the frog ID gains the SIM marker, so the trial name carries it too
    page.fill("#lab_species", "Hyla cinerea")
    page.fill("#lab_frog_id", "F07")
    page.fill("#lab_mass_g", "abc")                    # unusable: replaced by the placeholder, never sent as typed
    page.fill("#lab_notes", "drum check")
    assert re.match(r"^\d{8}-\d{4}_hyla-cinerea_F07-SIM_t01$", p.text("#labname")), p.text("#labname")
    p.posts.clear()
    page.click("#labstart")
    page.click("#confirmyes")
    wait_for(lambda: [x for x in p.posts if x[0] == "/api/speed"], what="lab start post")
    body = [x for x in p.posts if x[0] == "/api/speed"][0][1]
    lab = body["lab"]
    assert body["rpm"] == 300 and body["accel_s"] == 30
    assert lab["species"] == "Hyla cinerea" and lab["frog_id"] == "F07-SIM" and lab["mass_g"] == "5"
    assert lab["operator"] == "simulation" and lab["surface"] == "SIMULATED surface"
    assert lab["temp_c"] == "22" and lab["humidity_pct"] == "50" and lab["radius_mm"] == "76.2"
    assert lab["notes"] == "[sim] simulated trial, not real data: drum check"
    wait_for(lambda: get_json(api + "/api/status")["trial_id"], what="trial running")
    st = get_json(api + "/api/status")
    tid, name = st["trial_id"], st["trial_lab"]["name"]
    assert "_F07-SIM_" in name and st["trial_lab"]["notes"].startswith("[sim]")
    get_json(api + "/api/stop", {})
    page.wait_for_function("document.getElementById('labout').classList.contains('step-now')", timeout=20000)
    # the outcome note is edited without the marker: the page keeps [sim] in front
    page.click("#laboutseg button[data-out=invalid]")
    page.fill("#lab_notes", "edited after the run")
    p.posts.clear()
    page.click("#labsave")
    wait_for(lambda: p.posts, what="save post")
    assert p.posts[0] == ("/api/lab/trial", {"id": tid, "outcome": "invalid", "notes": "[sim] edited after the run", "save": True})
    wait_for(lambda: get_json(api + "/api/status")["lab_pending"] is None, what="saved")
    row = [r for r in get_json(api + "/api/lab/trials") if r["trial_id"] == tid][0]
    assert row["frog_id"] == "F07-SIM" and row["operator"] == "simulation" and row["notes"].startswith("[sim]")
    # unticked: the normal check is back at once
    page.wait_for_function("!document.getElementById('labout').classList.contains('step-now')", timeout=5000)
    page.fill("#lab_mass_g", "")
    page.uncheck("#simskip")
    assert page.locator("#labstart").is_disabled()
    assert p.text("#labmissing") == "Missing: Mass, Operator, Surface, Temperature, Humidity"
    page.check("#simskip")
    assert not page.locator("#labstart").is_disabled()
    p.close()


def test_real_machine_page_has_no_simulation(browser, site, api):
    """A status without dry_run (the real machine): no band, no checkbox, required fields block START exactly as before,
    even if the hidden checkbox element is ticked by script."""
    p = _ctx_page(browser, 1440, 900)
    page = p.page
    try:
        _patch_status(page, {"dry_run": False})
        _open(p, site, "/index.html?view=lab")
        page.wait_for_timeout(600)
        assert page.locator("#simband").is_hidden() and page.locator("#drybadge").is_hidden()
        assert not page.locator("#simskip").is_visible()
        assert page.evaluate("document.body.hasAttribute('data-sim')") is False
        assert page.locator("#labstart").is_disabled()
        assert p.text("#labmissing") == "Missing: " + ", ".join(REQUIRED)
        assert _stars(page) == list(REQUIRED)
        page.screenshot(path=os.path.join(SHOTS, "real-lab-no-sim-1440.png"))
        page.evaluate("simskip.checked = true; simskip.dispatchEvent(new Event('change'))")
        page.wait_for_timeout(300)
        assert page.locator("#labstart").is_disabled() and p.text("#labmissing") == "Missing: " + ", ".join(REQUIRED)
        page.fill("#lab_species", "Hyla cinerea")
        assert p.text("#labmissing").startswith("Missing: Frog ID")
        for sel, val in FILL:
            page.fill(sel, val)
        assert p.text("#labmissing") == "Ready" and not page.locator("#labstart").is_disabled()
        assert "SIM" not in p.text("#labname") and p.text("#labsum").startswith("Hyla cinerea, F07, 7.2 g")
        page.click("#viewseg button[data-view=motor]")
        assert page.locator("#simband").is_hidden()
        assert [x for x, _ in p.posts] == []
    finally:
        _close_routed(p)


DET_TXT = {"off": "SLIP DETECTION: OFF",
           "paused": "SLIP DETECTION: OFF",
           "shadow": "SLIP DETECTION: MANUAL",
           "active": "SLIP DETECTION: AUTO"}
DET_IC = {"off": "#ti-camera-off", "shadow": "#ti-movie", "active": "#ti-alert-octagon"}


def test_slip_detection_mode_indicator(browser, site, api):
    """The Lab view shows auto slip detection as a mode: OFF, SHADOW or ACTIVE in text, icon and colour, live from
    status.detector, OFF whenever the detector's report is older than 3 s, and the status bar agrees."""
    det = {"detector": {"connected": False, "seen": False}}
    p = _ctx_page(browser, 1440, 900)
    page = p.page
    try:
        _patch_status(page, lambda: det)
        _open(p, site, "/index.html?view=lab")

        def shows(mode, txt=None):
            page.wait_for_function("document.getElementById('detmode').getAttribute('data-mode') === %r" % mode, timeout=5000)
            page.wait_for_function("document.getElementById('detmodetxt').textContent === %r" % (txt or DET_TXT[mode]),
                                   timeout=5000)
            assert page.locator("#detmodeic use").get_attribute("href").endswith(DET_IC[mode])
            assert page.locator("#detmode").is_visible()
            return page.evaluate("getComputedStyle(detmode).backgroundColor + '|' + getComputedStyle(detmode).borderTopStyle")

        looks = {"off": shows("off")}
        assert p.text("#hdrdet") == "Detector: OFF, no detector app"
        assert p.text("#labdet") == "No detector app: froggy-sim starts it."
        b, s = _box(page, "#detmode"), _box(page, "#labstart")
        assert 0 <= s["t"] - b["b"] <= 12 and b["l"] <= s["l"] + 1                     # right above START
        assert b["b"] - b["t"] >= 40                                                       # large
        det["detector"] = {"connected": True, "seen": True, "mode": "shadow", "age_s": 0.4, "video": True, "state": "ready"}
        looks["shadow"] = shows("shadow")
        assert p.text("#hdrdet") == "Detector: MANUAL (you stop the drum)"
        det["detector"] = dict(det["detector"], mode="active")
        looks["active"] = shows("active")
        assert p.text("#hdrdet") == "Detector: AUTO (stops the drum)"
        page.screenshot(path=os.path.join(SHOTS, "detector-active-lab-1440.png"))
        assert len(set(looks.values())) == 3, looks                                         # three distinct looks
        for mode in ("shadow", "active"):
            fg, bg = page.evaluate("[getComputedStyle(detmode).color, getComputedStyle(detmode).backgroundColor]") \
                if mode == "active" else (None, None)
            if fg:
                assert _contrast(fg, bg) >= 4.5, (fg, bg)
        # an old heartbeat on the server: never Active
        det["detector"] = dict(det["detector"], age_s=3.4)
        shows("off")
        assert "too old" in p.text("#labdet")
        det["detector"] = dict(det["detector"], age_s=0.2)
        shows("active")
        det["detector"] = {"connected": True, "seen": True, "mode": "off", "age_s": 0.3, "video": True}
        shows("off", DET_TXT["paused"])
        assert p.text("#hdrdet") == "Detector: OFF, detector connected"
        det["detector"] = {"connected": False, "seen": True, "age_s": 9.0}
        shows("off")
        # the page itself stops getting status: the last Active report ages out to OFF on its own
        det["detector"] = {"connected": True, "seen": True, "mode": "active", "age_s": 0.1, "video": True}
        shows("active")
        page.unroute("**/api/status")
        page.route("**/api/status", lambda r: r.abort())
        t0 = time.time()
        shows("off")
        assert time.time() - t0 < 4.5
        assert [x for x, _ in p.posts] == []
    finally:
        _close_routed(p)


def _mjpeg_server(browser, w, h, color="#3a7"):
    """A tiny MJPEG relay with a known picture size (jpeg made by the headless browser), plus its /info."""
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=1)
    pg = ctx.new_page()
    pg.set_content("<body style='margin:0;background:%s'></body>" % color)
    jpg = pg.screenshot(type="jpeg")
    ctx.close()

    class M(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/info"):
                bb = json.dumps({"boot": "relay-1", "seq": 1}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(bb)))
                self.end_headers()
                self.wfile.write(bb)
                return
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                for _ in range(600):
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg))
                    self.wfile.write(jpg + b"\r\n")
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError):
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), M)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/stream.mjpg" % srv.server_address[1]


def test_detector_box_overlay_on_the_picture(browser, site, api):
    """status.detector.box ([x, y, w, h], 0..1 on the upright picture) is drawn over the shown picture, letterbox
    included: tracking in green with "FROG, tracking", SLIP in red after the detector fired, cleared when stale."""
    msrv, url = _mjpeg_server(browser, 320, 180)                 # 16:9 picture in the 4:3 box: bars above and below
    box = [0.25, 0.5, 0.5, 0.25]
    det = {"camera": False, "camera_url": url,
           "detector": {"connected": True, "seen": True, "mode": "active", "age_s": 0.2, "video": True,
                        "state": "tracking", "box": box}}
    p = _ctx_page(browser, 1440, 900)
    page = p.page
    try:
        _patch_status(page, lambda: det)
        _open(p, site, "/index.html?view=lab")
        page.wait_for_function("document.getElementById('camwrap').getAttribute('data-cam') === 'live'", timeout=8000)
        page.wait_for_function("!document.getElementById('detbox').hidden", timeout=5000)

        def expected():
            return page.evaluate("""b => { const w = camwrap, r = w.getBoundingClientRect(), cl = w.clientLeft, ct = w.clientTop;
                const W = w.clientWidth, H = w.clientHeight, nw = cam.naturalWidth, nh = cam.naturalHeight;
                const k = Math.min(W / nw, H / nh), dw = nw * k, dh = nh * k, ox = (W - dw) / 2, oy = (H - dh) / 2;
                return {nw: nw, nh: nh, l: r.left + cl + ox + b[0] * dw, t: r.top + ct + oy + b[1] * dh,
                        r: r.left + cl + ox + (b[0] + b[2]) * dw, b: r.top + ct + oy + (b[1] + b[3]) * dh, oy: oy}; }""", box)

        def check():
            e, d = expected(), _box(page, "#detbox")
            assert e["nw"] == 320 and e["nh"] == 180 and e["oy"] > 10, e          # really letterboxed
            for k in ("l", "t", "r", "b"):
                assert abs(e[k] - d[k]) <= 1, (k, e, d)
            # independent of the page's maths: the box's centre sits at the picture's (0.5, 0.625)
            c = page.locator("#camwrap").bounding_box()
            W, H = c["width"] - 2, c["height"] - 2
            dh = W * 180 / 320
            assert abs((d["l"] + d["r"]) / 2 - (c["x"] + 1 + W / 2)) <= 1
            assert abs((d["t"] + d["b"]) / 2 - (c["y"] + 1 + (H - dh) / 2 + 0.625 * dh)) <= 1

        check()
        assert page.locator("#detbox").get_attribute("data-kind") == "track"
        assert p.text("#detboxtag") == "FROG, tracking, Auto"
        page.locator("#camgrp").screenshot(path=os.path.join(SHOTS, "detector-box-tracking.png"))
        # the Motor view's smaller picture: the box follows it
        page.click("#viewseg button[data-view=motor]")
        page.wait_for_timeout(300)
        check()
        page.click("#viewseg button[data-view=lab]")
        page.wait_for_timeout(300)
        check()
        det["detector"] = dict(det["detector"], state="fired")
        page.wait_for_function("document.getElementById('detbox').getAttribute('data-kind') === 'slip'", timeout=5000)
        assert p.text("#detboxtag") == "SLIP, Auto"
        check()
        assert page.evaluate("getComputedStyle(detbox).borderTopColor") != page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--c-lit')")
        page.locator("#camgrp").screenshot(path=os.path.join(SHOTS, "detector-box-slip.png"))
        det["detector"] = dict(det["detector"], age_s=3.5)                     # stale: gone
        page.wait_for_function("document.getElementById('detbox').hidden", timeout=5000)
        det["detector"] = dict(det["detector"], age_s=0.1, state="tracking")
        page.wait_for_function("!document.getElementById('detbox').hidden", timeout=5000)
        det["detector"] = {"connected": False, "seen": True, "age_s": 6.0, "box": box, "state": "tracking"}   # dropped out
        page.wait_for_function("document.getElementById('detbox').hidden", timeout=5000)
        det["detector"] = {"connected": True, "seen": True, "mode": "shadow", "age_s": 0.1, "state": "tracking",
                           "box": [0.9, 0.9, 0.5, 0.5]}                         # not a valid box: nothing drawn
        page.wait_for_timeout(600)
        assert page.locator("#detbox").is_hidden()
        assert [x for x, _ in p.posts] == []
    finally:
        _close_routed(p)
        msrv.shutdown()


def test_detector_heartbeat_box_reaches_the_page(browser, site, api):
    """End to end through the real dry-run server: the detector app's heartbeat (POST /api/detector/heartbeat with
    its box, as app/froggy_detector_app.py sends it once a second) makes /api/status carry status.detector.box, and
    the page draws that box over the picture. Only the camera picture is stood in (no camera on a laptop); the
    detector fields come from the server untouched. When the heartbeats stop, the server drops the box."""
    msrv, url = _mjpeg_server(browser, 640, 480)
    box = [0.3125, 0.4, 0.25, 0.2]
    beat = {"mode": "shadow", "app": "froggy-detector test", "state": "tracking", "note": "test", "video": True,
            "fps": 15.0, "box_source": "auto", "trial_id": None, "box": box}
    stop = threading.Event()

    def beats():
        while not stop.is_set():
            try:
                get_json(api + "/api/detector/heartbeat", beat)
            except Exception:
                pass
            stop.wait(0.5)

    th = threading.Thread(target=beats, daemon=True)
    th.start()
    p = _ctx_page(browser, 1440, 900)
    page = p.page
    try:
        wait_for(lambda: get_json(api + "/api/status")["detector"].get("box") == box, what="box in /api/status")
        _patch_status(page, {"camera": False, "camera_url": url})     # the picture only
        _open(p, site, "/index.html?view=lab")
        page.wait_for_function("document.getElementById('camwrap').getAttribute('data-cam') === 'live'", timeout=8000)
        page.wait_for_function("!document.getElementById('detbox').hidden", timeout=5000)
        assert p.text("#detboxtag") == "FROG, tracking, Manual"
        d, c = _box(page, "#detbox"), page.locator("#camwrap").bounding_box()
        W, H = c["width"] - 2, c["height"] - 2
        k = min(W / 640, H / 480)
        ox, oy = c["x"] + 1 + (W - 640 * k) / 2, c["y"] + 1 + (H - 480 * k) / 2
        for got, want in ((d["l"], ox + box[0] * 640 * k), (d["t"], oy + box[1] * 480 * k),
                          (d["r"], ox + (box[0] + box[2]) * 640 * k), (d["b"], oy + (box[1] + box[3]) * 480 * k)):
            assert abs(got - want) <= 1.5, (d, c)
        page.locator("#camgrp").screenshot(path=os.path.join(SHOTS, "detector-box-from-heartbeat.png"))
        beat["box"] = [0.9, 0.9, 0.5, 0.5]                                     # an invalid box: the server drops it
        wait_for(lambda: get_json(api + "/api/status")["detector"].get("box") is None, what="invalid box dropped")
        page.wait_for_function("document.getElementById('detbox').hidden", timeout=5000)
        beat["box"] = box
        page.wait_for_function("!document.getElementById('detbox').hidden", timeout=5000)
        stop.set()
        th.join(3)
        wait_for(lambda: get_json(api + "/api/status")["detector"].get("connected") is False, timeout=6,
                 what="detector stale")
        assert get_json(api + "/api/status")["detector"].get("box") is None
        page.wait_for_function("document.getElementById('detbox').hidden", timeout=5000)
        assert [x for x, _ in p.posts] == []
    finally:
        stop.set()
        _close_routed(p)
        msrv.shutdown()


def _det_btn(page, mode, what):
    return page.evaluate("(function(){var b=document.querySelector('#detbtns button[data-det=%s]');"
                         "return b ? b.%s : null})()" % (mode, what))


def test_detection_mode_buttons_switch_the_running_detector_app(browser, site, api, tmp_path):
    """2026-12-06, "no button to do live slip detection?": Off / Auto / Manual in the Lab view's detection
    box, end to end: the real dry-run server and the real detector app (app/froggy_detector_app.py, headless, its
    own settings file) as a separate process. A press posts /api/detector/mode; the app picks the request up from its
    heartbeat reply and switches (its own /api/state says so); the page shows the mode the app confirms. Without an
    app the buttons are disabled and the box says how to start it; while a request waits, the box says so."""
    p = _ctx_page(browser, 1440, 900)
    page = p.page
    proc, log = None, None
    det_port = free_port()

    def app_mode():
        try:
            return get_json("http://127.0.0.1:%d/api/state" % det_port).get("mode")
        except Exception:
            return None

    def checked():
        return page.evaluate("Array.prototype.map.call(document.querySelectorAll('#detbtns button[data-det]'), function (b) {"
                             "return b.dataset.det + ':' + b.getAttribute('aria-checked') + ':' + b.disabled }).join(' ')")
    try:
        wait_for(lambda: not get_json(api + "/api/status")["detector"].get("connected"), timeout=8, what="no app yet")
        _open(p, site, "/index.html?view=lab")
        page.wait_for_function("document.getElementById('labdet').textContent.indexOf('No detector app: froggy-sim starts it.') === 0",
                               timeout=8000)
        assert page.evaluate("document.getElementById('labdet').scrollWidth <= document.getElementById('labdet').clientWidth")
        assert p.text("#detmodetxt") == DET_TXT["off"]
        assert checked() == "off:true:true active:false:true shadow:false:true", checked()
        settings = tmp_path / "detector-settings.json"
        settings.write_text(json.dumps({"mode": "shadow"}))
        log = open(str(tmp_path / "detector.log"), "w")
        proc = subprocess.Popen([sys.executable, os.path.join(MOTOR, "app", "froggy_detector_app.py"), "--address", api,
                                 "--port", str(det_port), "--no-browser", "--no-search", "--settings", str(settings)],
                                cwd=MOTOR, stdout=log, stderr=subprocess.STDOUT)
        page.wait_for_function("document.getElementById('detmode').getAttribute('data-mode') === 'shadow'", timeout=20000)
        assert app_mode() == "shadow"
        assert checked() == "off:false:false active:false:false shadow:true:false", checked()
        assert p.text("#labdet") == "Slip detector: connected, Manual (you stop the drum), no picture"
        for want in ("active", "off", "shadow"):
            page.click("#detbtns button[data-det=%s]" % want)
            wait_for(lambda: app_mode() == want, timeout=8, what="the app in %s" % want)
            page.wait_for_function("document.querySelector('#detbtns button[data-det=%s]').getAttribute('aria-checked') "
                                   "=== 'true'" % want, timeout=6000)
            page.wait_for_function("document.getElementById('detmode').getAttribute('data-mode') === %r" % want,
                                   timeout=6000)
            assert p.text("#detmodetxt") == DET_TXT["paused" if want == "off" else want]
            assert get_json(api + "/api/status")["detector"]["request"] is None
            if want == "active":
                page.locator("#detmode").screenshot(path=os.path.join(SHOTS, "detector-buttons-active.png"))
        assert p.text("#hdrdet") == "Detector: MANUAL (you stop the drum)"
        sent = [b["mode"] for x, b in p.posts if x == "/api/detector/mode"]
        assert sent == ["active", "off", "shadow"], p.posts
        assert not [x for x, _ in p.posts if x in MOVE_CALLS]
        assert get_json(api + "/api/status")["rpm_cmd"] == 0
        proc.terminate()
        proc.wait(10)
        proc = None
        page.wait_for_function("document.getElementById('labdet').textContent.indexOf('No detector app: froggy-sim starts it.') === 0",
                               timeout=8000)
        assert checked() == "off:true:true active:false:true shadow:false:true", checked()
        # a request the app has not confirmed yet: outlined, and said in words; an old app: disabled with the reason
        det = {"detector": {"connected": True, "seen": True, "mode": "shadow", "age_s": 0.2, "video": True,
                            "remote": True, "request": {"mode": "active", "seq": 9, "age_s": 4.0}}}
        _patch_status(page, lambda: det)
        page.wait_for_function("document.getElementById('labdet').textContent.indexOf('Requested AUTO, waiting') === 0",
                               timeout=5000)
        assert _det_btn(page, "active", "getAttribute('data-pending')") == "1"
        assert checked() == "off:false:false active:false:false shadow:true:false", checked()
        det["detector"] = dict(det["detector"], remote=False, request=None)
        page.wait_for_function("document.getElementById('labdet').textContent.indexOf('Old detector app: update FroggyDetector to switch it from here.') === 0", timeout=5000)
        assert checked() == "off:false:true active:false:true shadow:true:true", checked()
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        if log:
            log.close()
        _close_routed(p)


# ---------------------------------------------------------------------------
# 2026-12-02 appliance: the page served straight from the motor program (as on the Pi), with a control PIN
# ---------------------------------------------------------------------------
sys.path.insert(0, MOTOR)
import froggy_motor as fm  # noqa: E402

PIN = "2468"
EXPORTS = os.path.join(APPLIANCE_OUT, "exports")


@pytest.fixture(scope="module")
def pin_api():
    """A second dry-run server with a control PIN; the page is loaded from it directly, like http://froggy.local/."""
    port = free_port()
    log = open(os.path.join(SHOTS, "..", ".api-server-pin.log"), "w")
    trials_dir = tempfile.mkdtemp(prefix="froggy-ui-pin-trials-")
    env = dict(os.environ, FROGGY_TRIALS_DIR=trials_dir, FROGGY_CONTROL_PIN=PIN)
    proc = subprocess.Popen([sys.executable, "froggy_motor.py", "--dry-run", "ui", "--no-open", "--port", str(port)],
                            cwd=MOTOR, stdout=log, stderr=subprocess.STDOUT, env=env)
    base = "http://127.0.0.1:%d" % port
    try:
        wait_for(lambda: _alive(base), timeout=20, what="dry-run API server with PIN")
        yield base, trials_dir
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        import shutil
        shutil.rmtree(trials_dir, ignore_errors=True)


def post_c(url, body, cookie=None):
    h = {"Content-Type": "application/json"}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read()), r.headers.get("Set-Cookie")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read()), e.headers.get("Set-Cookie")


def test_pin_prompt_setup_panel_and_shutdown(browser, pin_api):
    base, _ = pin_api
    post_c(base + "/api/stop", {})
    p = Page(browser, base)
    page = p.page
    try:
        # Setup and help: one line per part, the address to type, help text
        page.click("#setupbtn")
        page.wait_for_function("document.querySelectorAll('#hrows .hrow').length >= 4", timeout=8000)
        rows = p.text("#hrows")
        assert "Motor box" in rows and "Control PIN" in rows and "locked: the first START asks for it" in rows
        assert "Camera Pi" in rows and p.text("#h_addr").startswith("http://127.0.0.1:")
        assert "How to shut down" in p.text("#setupbody") and "Safe" not in p.text("#setupbody")
        page.wait_for_timeout(300)
        page.screenshot(path=os.path.join(APPLIANCE_OUT, "setup-panel.png"))
        page.click("#setupclose")
        # START without the PIN: the server refuses, the page asks for it; nothing moved
        page.fill("#rpm", "120")
        page.fill("#accel", "0.5")
        page.click("#start")
        page.click("#confirmyes")
        page.wait_for_function("!document.getElementById('pindlg').hidden", timeout=5000)
        assert p.posts and p.posts[0][0] == "/api/arm"
        st = get_json(base + "/api/status")
        assert st["rpm_cmd"] == 0 and st["phase"] == "idle" and st["pin_ok"] is False
        page.wait_for_timeout(200)
        page.screenshot(path=os.path.join(APPLIANCE_OUT, "pin-prompt.png"))
        page.fill("#pinfield", "1111")
        page.click("#pinok")
        page.wait_for_function("document.getElementById('pinmsg').textContent.indexOf('Wrong PIN') === 0", timeout=5000)
        assert get_json(base + "/api/status")["rpm_cmd"] == 0
        page.fill("#pinfield", PIN)
        page.click("#pinok")
        page.wait_for_function("document.getElementById('pindlg').hidden", timeout=5000)
        wait_for(lambda: get_json(base + "/api/status")["rpm_cmd"] > 20, what="started after the PIN")
        assert [x for x, _ in p.posts].count("/api/arm") == 2          # the refused one, then the repeat
        # another device with no PIN: EMERGENCY STOP works at once and no PIN is asked
        q = Page(browser, base)
        q.page.click("#estop")
        wait_for(lambda: get_json(base + "/api/status")["rpm_cmd"] == 0, what="stranger's E-STOP")
        assert q.page.locator("#pindlg").is_hidden() and [x for x, _ in q.posts] == ["/api/estop"]
        q.close()
        post_c(base + "/api/stop", {})
        # Shut down (dry run: reports the steps, turns nothing off)
        page.click("#setupbtn")
        page.click("#h_off")
        assert page.locator("#askdlg").is_visible() and "Wait for the page to say it is safe" in p.text("#asktxt")
        page.click("#askyes")
        page.wait_for_function("!document.getElementById('offdlg').hidden", timeout=5000)
        assert "Dry run" in p.text("#offtxt") and p.text("#offbig") == "Nothing was turned off."
        assert "/api/shutdown" in [x for x, _ in p.posts]
        assert get_json(base + "/api/status")["phase"] in ("idle", "estop")
    finally:
        p.close()


def test_exports_from_both_views_served_by_the_motor_program(browser, pin_api):
    """Trial CSV, PDF and Video from the Lab and Motor views, plus all-trials CSV, without the PIN and without a click
    on a row first (the newest trial is used). The video is the live-camera sample remuxed as the hub does it."""
    base, trials_dir = pin_api
    os.makedirs(EXPORTS, exist_ok=True)
    ck = post_c(base + "/api/pin", {"pin": PIN})[2].split(";")[0]
    lab = {"species": "Hyla cinerea", "frog_id": "F07", "mass_g": 6.2, "svl_mm": 40, "sex": "male", "operator": "SS",
           "surface": "glass", "temp_c": 22.0, "humidity_pct": 55, "radius_mm": 76.2, "notes": "ui export test"}
    code, r, _ = post_c(base + "/api/speed", {"rpm": 120, "accel_s": 0.5, "dir": "cw", "lab": lab}, ck)
    assert code == 200 and r["ok"], r
    wait_for(lambda: get_json(base + "/api/status")["phase"] == "hold", what="lab run holding")
    code, r, _ = post_c(base + "/api/lab/slip", {}, ck)
    assert r["ok"], r
    tid = r["slip"]["trial_id"]
    wait_for(lambda: get_json(base + "/api/status")["trial_id"] is None, what="at rest")
    code, r, _ = post_c(base + "/api/lab/trial", {"id": tid, "outcome": "slipped", "save": True}, ck)
    assert r["ok"], r
    vdir = os.path.join(trials_dir, "video")
    os.makedirs(vdir, exist_ok=True)
    vp = fm.video_paths(vdir, tid)
    with open(vp["meta"], "w") as f:
        json.dump({"trial_id": tid, "file": tid + ".mp4", "video_offset_s": -2.0, "fps": 32.4, "rotation_deg": 180,
                   "frames": 98}, f)
    assert fm.remux_video(os.path.join(MOTOR, "testdata", "zero-sample.h264"), vp["mp4"], 32.4, 180)
    name = get_json(base + "/api/trials/" + tid + ".json")["meta"]["lab"]["name"]

    p = Page(browser, base)              # a fresh device: no PIN cookie
    page = p.page
    got = {}

    def dl(sel, key):
        with page.expect_download(timeout=15000) as d:
            page.click(sel)
        out = os.path.join(EXPORTS, key + "-" + d.value.suggested_filename)
        d.value.save_as(out)
        got[key] = (d.value.suggested_filename, out)
        return d.value.suggested_filename, open(out, "rb").read()

    try:
        page.click("#viewseg button[data-view=lab]")
        page.wait_for_function("document.querySelector(\"#labbody tr[data-id='%s']\") !== null" % tid, timeout=8000)
        page.wait_for_function("!document.getElementById('lab_tvid').disabled", timeout=5000)
        assert not page.locator("#lab_tcsv").is_disabled() and not page.locator("#lab_tpdf").is_disabled()
        assert "newest trial" in p.text("#labtmsg") and page.locator("#labbody tr[aria-selected=true]").count() == 0
        n, b = dl("#lab_tcsv", "lab-csv")
        assert n == name + ".csv"
        rows = list(__import__("csv").reader(b.decode().splitlines()))
        assert rows[0][:2] == ["# froggy trial", tid]
        info = {r[0]: r[1] for r in rows if r and r[0].startswith("#") and len(r) > 1}
        assert info["# lab.frog_id"] == "F07" and info["# lab.mass_g"] == "6.2" and float(info["# lab.slip_force_mN"]) > 0
        assert info["# video.file"] == name + ".mp4" and float(info["# video.slip_video_t_s"]) > 2
        hdr = next(r for r in rows if r and not r[0].startswith("#"))
        assert hdr[0] == "t_s" and hdr[-1] == "video_t_s"
        n, b = dl("#lab_tpdf", "lab-pdf")
        assert n == name + ".pdf" and b[:5] == b"%PDF-" and b.count(b"/Type /Page") - b.count(b"/Type /Pages") >= 1
        n, b = dl("#lab_tvid", "lab-video")
        assert n == name + ".mp4" and b[4:8] == b"ftyp"
        # 2026-12-06: Download video on the picture itself gives the same server-recorded file, playable
        assert page.locator("#camvid").is_visible() and not page.locator("#camvid").is_disabled()
        assert p.text("#camvid") == "Download video"
        page.locator("#camgrp").screenshot(path=os.path.join(SHOTS, "camera-download-video.png"))
        n, b = dl("#camvid", "camera-video")
        assert n == name + ".mp4" and b[4:8] == b"ftyp" and b == open(vp["mp4"], "rb").read()
        import shutil as _sh
        probe = subprocess.run([_sh.which("ffprobe") or "true", "-v", "error", "-show_entries", "format=duration:stream=codec_name,width,height",
                                "-of", "json", got["camera-video"][1]], capture_output=True, text=True, timeout=30)
        if probe.returncode == 0:
            info = json.loads(probe.stdout)
            assert float(info["format"]["duration"]) > 1 and info["streams"][0]["codec_name"] == "h264", info
            got["camera-video-probe"] = [len(b), float(info["format"]["duration"]),
                                         info["streams"][0]["width"], info["streams"][0]["height"]]
        n, b = dl("#lab_csv", "lab-all")
        assert re.match(r"^\d{8}-\d{4}_lab-trials\.csv$", n) and b.decode().splitlines()[0].startswith("name,trial_id")
        page.click("#viewseg button[data-view=motor]")
        page.wait_for_function("document.querySelector(\"#tbody tr[data-id='%s']\") !== null" % tid, timeout=8000)
        page.wait_for_function("!document.getElementById('t_vid').disabled", timeout=5000)
        n, b = dl("#t_csv", "motor-csv")
        assert n == name + ".csv" and b.startswith(b"# froggy trial,")
        n, b = dl("#t_pdf", "motor-pdf")
        assert n == name + ".pdf" and b[:5] == b"%PDF-"
        n, b = dl("#t_vid", "motor-video")
        assert n == name + ".mp4" and b[4:8] == b"ftyp"
        n, b = dl("#t_all", "motor-all")
        assert re.match(r"^\d{8}-\d{4}_all-trials\.csv$", n)
        assert b.decode().splitlines()[0].split(",") == fm.ALL_TRIALS_COLUMNS
        assert not [x for x, _ in p.posts]          # downloads sent nothing and needed no PIN
        assert page.locator("#pindlg").is_hidden()
    finally:
        p.close()
    with open(os.path.join(EXPORTS, "ui-export-files.json"), "w") as f:
        json.dump(got, f, indent=1)


# ---------------------------------------------------------------------------------------------------------------------
# Demo (2026-12-07): the Presence detector watches the blue eraser; START at the normal ramp time and max rpm; the drum
# stops when the box is gone. End to end: the dry-run server, the simulated drum camera with the 51 mm blue square,
# the camera hub and the real detector app (headless), driven only from the control page.
# ---------------------------------------------------------------------------------------------------------------------
def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _demo_rig(tmp):
    page, cam, hub, det = (_free_port() for _ in range(4))
    out = []
    with open(os.path.join(HERE_DIR, "motor.toml")) as f:
        for line in f:
            key = line.split("=", 1)[0].strip()
            if key == "drum_camera":
                line = 'drum_camera = ["tcp://127.0.0.1:%d"]\n' % cam
            elif key == "cam_port":
                line = "cam_port = %d\n" % hub
            elif key == "drum_camera_hub":
                line = "drum_camera_hub = true\n"
            out.append(line)
    cfg = os.path.join(tmp, "motor-demo.toml")
    open(cfg, "w").writelines(out)
    trials = os.path.join(tmp, "trials")
    os.makedirs(trials)
    env = dict(os.environ, FROGGY_CAM_HUB="1", FROGGY_LOCAL_CONFIG="", FROGGY_TRIALS_DIR=trials, PYTHONUNBUFFERED="1")
    env.pop("FROGGY_CONTROL_PIN", None)
    status = "http://127.0.0.1:%d/api/status" % page
    settings = os.path.join(tmp, "detector-settings.json")
    json.dump({"mode": "shadow", "kind": "slip"}, open(settings, "w"))       # the app comes up as usual: no Demo
    log = open(os.path.join(tmp, "rig.log"), "w")
    cmds = [
        [sys.executable, "froggy_motor.py", "--dry-run", "--config", cfg, "ui", "--host", "127.0.0.1", "--port",
         str(page), "--no-open"],
        [sys.executable, os.path.join("tools", "frogsim_camera.py"), "--port", str(cam), "--status", status,
         "--object", "blue51", "--leave-rpm", "150", "--leave-speed", "0.6", "--appear-s", "2"],
        [sys.executable, "froggy_motor.py", "--config", cfg, "cam-hub", "--host", "127.0.0.1", "--port", str(hub),
         "--src", "tcp://127.0.0.1:%d" % cam, "--status-url", status, "--video-dir-trials", trials],
        [sys.executable, os.path.join("app", "froggy_detector_app.py"), "--address", "127.0.0.1:%d" % page, "--port",
         str(det), "--no-browser", "--no-search", "--settings", settings],
    ]
    procs = [subprocess.Popen(c, cwd=HERE_DIR, env=env, stdout=log, stderr=subprocess.STDOUT) for c in cmds]
    return page, det, procs, trials


def _status(port):
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=3) as r:
            return json.loads(r.read())
    except OSError:
        return {"detector": {}}


def test_demo_end_to_end_with_the_detector_app(browser, tmp_path):
    """Sawyer 2026-12-07: "a demo option that looks for that eraser, you can start at ramp time and max rpm as
    normal and stops when box is gone". Demo is switched on the control page only (the app follows); START waits for
    PRESENT; the trial needs no frog fields and is saved marked demo; the drum stops when the object is gone and the
    page says "Frog gone at N rpm, stopped" in large text; Demo off returns the app to the slip detector in its old mode. No PIN,
    and the words Shadow / Active are never shown."""
    page_port, det_port, procs, trials = _demo_rig(str(tmp_path))
    p = _ctx_page(browser, 1280, 860)
    page = p.page
    try:
        wait_for(lambda: _status(page_port)["detector"].get("connected"), 60, what="detector app connected")
        page.goto("http://127.0.0.1:%d/index.html" % page_port)
        page.evaluate("localStorage.clear()")
        page.goto("http://127.0.0.1:%d/index.html?view=lab" % page_port)
        page.wait_for_function("document.getElementById('detbtns').getAttribute('data-demo') === '0' && "
                               "!document.getElementById('demobtn').disabled", timeout=20000)
        body = page.inner_text("body")
        assert "Shadow" not in body and "Active" not in body and "SHADOW" not in body and "ACTIVE" not in body
        assert "PIN" not in body
        page.fill("#labrpm", "300")
        page.fill("#labramp", "6")
        page.click("#demobtn")
        # the app's own heartbeat switches the page to Demo (never just the request); Off / Auto / Manual stay
        # visible and usable, only Demo is checked
        page.wait_for_function("document.getElementById('detmode').getAttribute('data-mode') === 'demo'", timeout=20000)
        for d in ("off", "active", "shadow"):
            assert page.locator("#detbtns button[data-det=%s]" % d).is_visible()
            assert page.get_attribute("#detbtns button[data-det=%s]" % d, "aria-checked") == "false"
        assert page.get_attribute("#demobtn", "aria-checked") == "true"
        st = _status(page_port)["detector"]
        assert st["kind"] == "presence" and st["mode"] == "active"
        # the eraser is put down after 2 s and locked on by itself: PRESENT, START enabled, the box on the picture
        h_off = _box(page, "#detmode")
        page.wait_for_function("document.getElementById('detmodetxt').textContent === 'DEMO: FROG ON, ready'",
                               timeout=40000)
        page.wait_for_function("!document.getElementById('labstart').disabled", timeout=10000)
        assert p.text("#labmissing") == "Ready (Demo: stops when the frog is gone)"
        page.wait_for_function("!document.getElementById('detbox').hidden", timeout=10000)
        assert p.text("#detboxtag") == "FROG"
        page.screenshot(path=os.path.join(SHOTS, "demo-ready-lab-1280x860.png"))
        one = "(function (e) { return e.scrollWidth <= e.clientWidth && e.getBoundingClientRect().height < 30 })(%s)"
        assert page.evaluate(one % "document.getElementById('detmodetxt')"), "the Demo heading must stay one line"
        h_on = _box(page, "#detmode")
        assert h_on["b"] - h_on["t"] <= h_off["b"] - h_off["t"] + 1, (h_on, h_off)      # the box never grows
        assert page.evaluate("document.documentElement.scrollHeight <= 860"), "the Lab view must fit 1280 x 860"
        page.click("#labstart")
        page.wait_for_selector("#confirm:not([hidden])", timeout=5000)
        assert "DEMO" in p.text("#confirmtxt") and "frog is gone" in p.text("#confirmtxt")
        page.click("#confirmyes")
        wait_for(lambda: _status(page_port).get("trial_id"), 10, what="the demo trial started")
        # the object lets go at 150 rpm: GONE, the drum stops like a slip stop, the page says so in large text
        page.wait_for_function("document.getElementById('detmodetxt').textContent.indexOf('Frog gone at ') === 0",
                               timeout=40000)
        assert page.evaluate(one % "document.getElementById('detmodetxt')")
        h_g = _box(page, "#detmode")
        assert h_g["b"] - h_g["t"] <= h_off["b"] - h_off["t"] + 1, (h_g, h_off)
        head = p.text("#detmodetxt")
        assert head.endswith(" rpm, stopped"), head
        rpm = float(head.split("at ")[1].split(" rpm")[0])
        assert 100 <= rpm <= 300, head
        page.screenshot(path=os.path.join(SHOTS, "demo-gone-lab-1280x860.png"))
        wait_for(lambda: not _status(page_port).get("trial_id") and _status(page_port)["phase"] == "idle", 30,
                 what="drum at rest")
        # saved at once, marked demo, never as frog data; the speed at GONE is the trial's slip speed
        wait_for(lambda: _status(page_port).get("lab_pending") is None, 15, what="demo trial saved")
        with urllib.request.urlopen("http://127.0.0.1:%d/api/lab/trials" % page_port, timeout=3) as r:
            rows = json.loads(r.read())
        row = rows[0]
        assert row["frog_id"] == "DEMO" and row["notes"].startswith("[demo]") and "object" not in row["species"].lower() and row["outcome"] == "slipped"
        assert abs(float(row["slip_rpm"]) - rpm) < 1.0 and row["slip_source"] == "auto"
        assert p.text("#detmodetxt").startswith("Frog gone at ")              # stays shown until the next START
        # the Motor view has the same choice, Demo checked there too; Manual there leaves Demo for the slip detector
        page.click(".titlebar button[data-view=motor]")
        page.wait_for_selector("#detbtnsm", state="visible", timeout=5000)
        assert page.get_attribute("#detbtnsm .demobtn", "aria-checked") == "true"
        assert p.text("#detmodetxtm").startswith("Frog gone at ")       # the big frog state line, in Motor too
        assert page.get_attribute("#detmodem", "data-mode") == "demo"
        page.screenshot(path=os.path.join(SHOTS, "demo-gone-motor-1280x860.png"))
        assert page.evaluate("document.documentElement.scrollHeight <= 860"), "the Motor view must fit 1280 x 860"
        page.click("#detbtnsm button[data-det=shadow]")
        page.wait_for_function("document.querySelector('#detbtnsm button[data-det=shadow]').getAttribute('aria-checked') "
                               "=== 'true'", timeout=20000)
        assert page.get_attribute("#detbtnsm .demobtn", "aria-checked") == "false"
        page.wait_for_function("document.getElementById('detmodetxtm').textContent === 'SLIP DETECTION: MANUAL'",
                               timeout=20000)
        assert page.get_attribute("#detbtns button[data-det=shadow]", "aria-checked") == "true"
        page.click(".titlebar button[data-view=lab]")
        page.wait_for_function("document.getElementById('detmodetxt').textContent === 'SLIP DETECTION: MANUAL'",
                               timeout=20000)
        st = _status(page_port)["detector"]
        assert st["kind"] == "slip" and st["mode"] == "shadow"
        assert not any(x == "/api/pin" for x, _ in p.posts)
    finally:
        try:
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


def test_demo_start_refused_on_the_server_unless_present(api):
    """The server refuses a Demo START (body demo: true) unless the detector app reports Presence, Auto, live video
    and PRESENT: the drum never ramps with nothing watching, whatever the page says."""
    det = {"connected": False}
    assert "detector app running" in fm.demo_not_ready(det)
    det = {"connected": True, "kind": "slip", "mode": "active", "video": True, "state": "present"}
    assert "not switched on" in fm.demo_not_ready(det)
    det.update(kind="presence", video=False)
    assert "no camera picture" in fm.demo_not_ready(det)
    det.update(video=True, state="no object")
    assert "FROG ON" in fm.demo_not_ready(det)
    det.update(state="present")
    assert fm.demo_not_ready(det) is None
