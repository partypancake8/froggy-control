"""Tests for frogsim (the simulated frog) and its camera stream.

    python3 -m pytest test_frogsim.py -q

Physics: the speed at which a frog lets go matches the m w^2 r load against its adhesion; a sliding frog lags the
rotation (Coriolis); the truth record has every field the score tool uses. Stream: tools/frogsim_camera.py serves raw
Annex-B H.264 exactly like the camera Pi (a new client's first bytes are SPS, PPS, IDR; 640 x 480 pictures).
Camera geometry: the room moves in the picture exactly as a lab-fixed point projected through the CAD camera pose
(lens on the drum axis, tilted 55 degrees, equidistant fisheye) for both drum directions, CW moving it left across the
lower picture; anything on the drum stays put; the drum's parts come from the CAD render, not drawn shapes.
The rendering tests need Blender (headless, never a window) and PyAV; they are skipped when either is missing.
"""
import math
import os
import socket
import subprocess
import sys
import time

import pytest

np = pytest.importorskip("numpy")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import frogsim as F  # noqa: E402


def _frog(face="top", mode="clean", seed=0, **kw):
    rng = np.random.default_rng(seed)
    f = F.sample_frog(rng, face=face, surface="dry", mode=mode, **kw)
    return f, rng


def _ramp_onset_rpm(f, rng, rpm0=20.0, rate=15.0, max_s=40.0):
    """Ramp slowly with no voluntary behaviour; the drum speed at the whole-body slip onset."""
    def rpm_fn(t):
        return rpm0 + rate * t
    sim, frames = F.simulate(f, rng, rpm_fn, max_s, behaviours=[])
    t = sim.events["t_slip_onset"]
    assert t is not None, "the frog never slipped on a ramp to %.0f rpm" % rpm_fn(max_s)
    return rpm_fn(t), sim, frames


def test_slip_speed_matches_m_omega2_r_top_face():
    """Top face (shear): the frog lets go when m w^2 r reaches its shear capacity."""
    for seed in range(4):
        f, rng = _frog("top", "clean", seed)
        f["breath_amp"] = 0.0
        pred = F.predicted_slip_rpm(f)
        rpm, sim, _ = _ramp_onset_rpm(f, rng, rpm0=0.3 * pred, rate=max(5.0, 0.05 * pred))
        w = rpm * 2 * math.pi / 60
        load = f["m"] * w * w * f["radius_m"]
        s, _ = F.capacities(f)
        assert abs(rpm - pred) / pred < 0.12, (seed, rpm, pred)
        assert 0.75 < load / s < 1.25, (seed, load, s)


def test_slip_speed_scales_with_radius():
    """Same frog, twice the radius: m w^2 r says it lets go at 1/sqrt(2) of the speed."""
    f1, rng1 = _frog("top", "clean", 7)
    f2 = dict(f1, pads={k: dict(v) for k, v in f1["pads"].items()}, belly=dict(f1["belly"]))
    f2["radius_m"] = 2 * f1["radius_m"]
    p1, p2 = F.predicted_slip_rpm(f1), F.predicted_slip_rpm(f2)
    assert abs(p2 / p1 - 1 / math.sqrt(2)) < 1e-6
    r1, _, _ = _ramp_onset_rpm(f1, rng1, rpm0=0.3 * p1, rate=0.05 * p1)
    r2, _, _ = _ramp_onset_rpm(f2, np.random.default_rng(7), rpm0=0.3 * p2, rate=0.05 * p2)
    assert abs(r2 / r1 - 1 / math.sqrt(2)) < 0.08, (r1, r2)


def test_wall_frog_needs_adhesion_and_feels_gravity():
    f, rng = _frog("wall", "clean", 3)
    s, a = F.capacities(f)
    pred = F.predicted_slip_rpm(f)
    w = pred * 2 * math.pi / 60
    # at the predicted speed the combined shear (gravity) + pull-off (m w^2 r) criterion is exactly used up
    crit = math.hypot(f["m"] * F.G / s, f["m"] * w * w * f["radius_m"] / a)
    assert abs(crit - 1.0) < 1e-6


@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_coriolis_makes_the_slide_lag_the_rotation(sign):
    """A frog sliding outward on the top face is pushed against the turning direction: for a drum turning towards
    +y (positive speed) it drifts to -y, for the other direction to +y."""
    f, rng = _frog("top", "clean", 11)
    f["rk"] = 0.3
    pred = F.predicted_slip_rpm(f)

    def rpm_fn(t):
        return sign * min(1.05 * pred, 0.9 * pred + 0.5 * pred * t)
    sim = F.FrogSim(f, rng, [])
    dt = 1.0 / (F.FPS * sim.SUB)
    t = 0.0
    p_on = None
    while t < 6.0:
        w = rpm_fn(t) * 2 * math.pi / 60
        al = (rpm_fn(t + 1e-3) - rpm_fn(t - 1e-3)) / 2e-3 * 2 * math.pi / 60
        sim.step(dt, w, al)
        t += dt
        if sim.events["t_slip_onset"] is not None and p_on is None:
            p_on = sim.p.copy()
        if p_on is not None and (sim.p[0] - p_on[0] > 0.01 or sim.phase == "gone"):
            break
    assert p_on is not None, "no slip"
    d = sim.p - p_on
    assert d[0] > 0.005, d                       # outward
    assert sign * d[1] < -0.1 * d[0], d          # lags the rotation


def test_failure_modes_behave():
    """Partial: a pad lets go before the body; stick-slip: catches again; fly-off: leaves the plate fast."""
    seen = {}
    for seed in range(400, 460):
        tr = F.make_trial(seed, kind="slip", face="top")
        sim, frames = F.run_physics(tr)
        seen.setdefault(tr["frog"]["mode"], []).append(sim.events)
    part = seen["partial"]
    assert any(e["pad_releases"] and e["pad_releases"][0][0] < e["t_slip_onset"] for e in part)
    assert any(e["t_restick"] for e in seen["stickslip"])
    fly = [e for e in seen["flyoff"] if e["t_flyoff"] is not None]
    assert fly and all(e["t_flyoff"] >= e["t_slip_onset"] for e in fly)


def test_noslip_trials_stay_put_while_still():
    tr = F.make_trial(5, kind="noslip")
    tr["behaviours"] = []
    sim, frames = F.run_physics(tr)
    assert sim.events["t_slip_onset"] is None
    assert max(math.hypot(*fr["p"]) for fr in frames) < 0.05 * tr["frog"]["L"]


def _blender_ok():
    try:
        import av  # noqa: F401
    except ImportError:
        return False
    return F.blender_path() is not None


needs_blender = pytest.mark.skipif(not _blender_ok(), reason="Blender or PyAV not available")

TRUTH_FIELDS = ["name", "kind", "mode", "noslip", "slip", "face", "surface", "mass_g", "length_cm", "radius_m",
                "rpm_fail_pred", "fps", "frames", "events", "t_out_of_picture", "slip_frame", "slip_t_s",
                "move5_frame", "move12_frame", "pad_release_frame", "voluntary", "body_length_px", "frog_box",
                "rpm", "per_frame", "timing"]


@needs_blender
def test_truth_fields_and_clip():
    import froggy_slip as fs
    r = F.FrogRenderer()
    try:
        tr = F.make_trial(100003)
        sent, truth, _ = F.render_trial(tr, r)
    finally:
        r.close()
    for k in TRUTH_FIELDS:
        assert k in truth, k
    assert truth["frames"] == len(truth["per_frame"]["rows"])
    if truth["slip"]:
        assert truth["slip_frame"] is not None and truth["slip_t_s"] is not None
        assert truth["move5_frame"] is None or truth["move5_frame"] >= truth["slip_frame"] - 1
        if truth["move12_frame"] is not None:
            assert truth["move12_frame"] >= truth["move5_frame"]
    x, y, w, h = truth["frog_box"]
    assert 0 <= x < 1 and 0 <= y < 1 and 0 < w < 1 and 0 < h < 1
    # the clip decodes through the detector's own path, at the camera's size
    dec = fs.H264Decoder(10.0)
    n = 0
    for _, t, payload, key in sent[:40]:
        for grey, _, _ in dec.decode(payload, t, n, key):
            assert grey.shape == (480, 640)
            n += 1
    assert n >= 30


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@needs_blender
def test_camera_stream_framing_like_the_camera_pi():
    import froggy_slip as fs
    port = _free_port()
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "tools", "frogsim_camera.py"), "--port", str(port),
                          "--rpm", "80", "--seed", "2"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        s = None
        t_end = time.time() + 60
        while time.time() < t_end:
            try:
                s = socket.create_connection(("127.0.0.1", port), timeout=5)
                break
            except OSError:
                time.sleep(0.3)
        assert s is not None, "the simulated camera never listened"
        s.settimeout(10)
        buf = b""
        t0 = time.time()
        while len(buf) < 400000 and time.time() - t0 < 6:
            d = s.recv(65536)
            if not d:
                break
            buf += d
        s.close()
        # no header of any kind: Annex-B from the first byte, starting at a keyframe (SPS, PPS, IDR)
        assert buf[:4] == b"\x00\x00\x00\x01" and buf[4] & 0x1F == 7, buf[:8]
        nals, rest = fs.split_nals(buf)
        types = [fs.nal_type(n)[0] for n in nals]
        assert types[0] == 7 and types[1] == 8 and 5 in types[2:4], types[:6]    # SPS, PPS, (SEI), IDR
        assert types.count(5) >= 2                   # an IDR every 15 pictures
        dec = fs.H264Decoder(10.0)
        n = 0
        for i, (payload, key) in enumerate(fs.pictures(nals)):
            for grey, _, _ in dec.decode(payload, i / 30.0, i, key):
                assert grey.shape == (480, 640)
                n += 1
        assert n >= 30, n
    finally:
        p.terminate()
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)


# ------------------------------------------------------------------------------------------------------------------
# camera geometry (froggy-cad V12.8 pose)
# ------------------------------------------------------------------------------------------------------------------
def test_camera_pose_is_the_cad_pose():
    """Lens on the drum axis, optical axis 55 degrees off it, picture level, 194 degrees across 640 px."""
    f = F.CAM_R[2]
    assert abs(math.degrees(math.acos(f[2])) - 55.0) < 0.05
    assert abs(F.LENS_M[0]) < 1e-9 and abs(F.LENS_M[1]) < 1e-9
    assert abs(F.CAM_R[0][2]) < 1e-6                      # picture right is horizontal (sensor long side level)
    assert F.CAM_R[1][2] > 0.8                            # upright: picture up leans towards the drum top
    assert abs(F.F_PX - 320.0 / math.radians(97.0)) < 1e-9
    u, v, th = F.project_dir(f)
    assert abs(u - 320) < 1e-6 and abs(v - 240) < 1e-6
    # the drum axis (straight up) lands above the centre, 55 degrees out: everything turns about this point
    u, v, _ = F.project_dir([0.0, 0.0, 1.0])
    assert abs(u - 320) < 1e-6 and abs(v - (240 - F.F_PX * math.radians(55))) < 1e-3


def _dot_bg(D0):
    """Background tables for a black panorama with one bright dot at lab direction D0 and no drum parts."""
    c, r = F.pano_colrow(np.asarray(D0))
    jj, ii = np.mgrid[0:F.PANO_H, 0:F.PANO_W].astype(np.float64)
    dc = (ii + 0.5 - c + F.PANO_W / 2) % F.PANO_W - F.PANO_W / 2
    pano = 250.0 * np.exp(-(dc ** 2 + (jj + 0.5 - r) ** 2) / (2 * 2.0 ** 2))
    return F.bg_tables(pano, np.zeros((F.H, F.W), np.float32), np.zeros((F.H, F.W), np.float32))


def _centroid(img):
    m = img > 0.3 * img.max()
    ys, xs = np.nonzero(m)
    w = img[ys, xs]
    return float((xs + 0.5) @ w / w.sum()), float((ys + 0.5) @ w / w.sum())


@pytest.mark.parametrize("direction", ["cw", "ccw"])
@pytest.mark.parametrize("pixel", [(320, 330), (450, 260), (320, 20)])
def test_room_moves_as_the_cad_projection_of_a_room_point(direction, pixel):
    """A lab-fixed point seen at the pixel at drum angle 0 is found, after the drum turns, exactly where the
    analytic projection of that point through the CAD camera pose (turned about the drum axis) puts it."""
    D0 = F.pixel_rays()[pixel[1], pixel[0]]
    B = _dot_bg(D0)
    sgn = 1.0 if direction == "cw" else -1.0            # tools/frogsim_camera.py: positive speed = the page's cw
    img0 = F.background_frame(0.0, 0.0, B=B)
    x0, y0 = _centroid(img0)
    assert abs(x0 - (pixel[0] + 0.5)) < 0.6 and abs(y0 - (pixel[1] + 0.5)) < 0.6
    for theta in (0.1, 0.25, 0.4):
        th = sgn * theta
        x, y = _centroid(F.background_frame(th, 0.0, B=B))
        u, v, _ = F.project_lab(D0, th)
        assert math.hypot(x - u, y - v) < 0.75, (direction, theta, (x, y), (u, v))
    # the physical direction: CW (clockwise seen from above) pans the camera to its right, so below the point where
    # the drum axis lands (320, 59) the room moves left; above it (and so mirrored) it moves right. CCW: the reverse.
    u, v, _ = F.project_lab(D0, sgn * 0.1)
    below = pixel[1] > 240 - F.F_PX * math.radians(55)
    assert (u - x0) * sgn * (1 if below else -1) < -1.0, (direction, pixel, u, x0)


def test_drum_parts_line_up_with_the_projection():
    """The CAD render of the drum (Blender fisheye) agrees with frogsim's own projection: just inside the slotted
    drum top's clear window (r 56.4 mm) the picture is open, just outside it the black PETG ring covers it."""
    B = F.background()
    z = 0.1882                                           # underside of fp_drum_top_slotted
    inside = outside = n = 0
    for a in np.linspace(-1.2, 1.2, 25) + math.atan2(F.CAM_AXIS[1], F.CAM_AXIS[0]):
        e = np.array([math.cos(a), math.sin(a), 0.0])
        ui, vi, _ = F.project(e * 0.050 + [0, 0, z])
        uo, vo, _ = F.project(e * 0.063 + [0, 0, z])
        if not (0 <= ui < F.W and 0 <= vi < F.H and 0 <= uo < F.W and 0 <= vo < F.H):
            continue
        n += 1
        inside += B["salpha"][int(vi), int(ui)] < 0.5
        outside += B["salpha"][int(vo), int(uo)] > 0.5
    assert n >= 15 and inside >= 0.8 * n and outside >= 0.8 * n, (n, inside, outside)


class _NoFrog:
    def render(self, pose, px):
        raise AssertionError("no frog in this test")


def _scene(face="top"):
    rng = np.random.default_rng(5)
    f = F.sample_frog(rng, face=face, surface="dry", mode="clean", length_cm=5.0)
    f["radius_m"] = 0.045
    sc = {"seed": 3, "station_angle": 0.3, "t_exp": 0.0, "t_readout": 0.0, "noise": 0.0, "shot": 0.0,
          "light": 0.0, "smear": 0.0, "glints": 0, "flicker": 0.0}
    return f, rng, sc


def test_a_point_on_the_drum_stays_fixed_in_the_picture():
    """Everything that turns with the camera keeps its pixel at any drum angle: the drum's own parts, a frog's
    station; the room behind does not."""
    f, rng, sc = _scene("top")
    s = F.Scene(f, sc, _NoFrog())
    st = F.FrogSim(f, rng, []).frame()
    st["phase"] = "gone"
    a = s.render(dict(st, theta=0.0), 0).astype(int)
    b = s.render(dict(st, theta=1.3), 1).astype(int)
    sa = F.background()["salpha"]
    fixed = sa > 0.999
    assert fixed.mean() > 0.2
    assert np.abs(a - b)[fixed].max() <= 1
    assert np.abs(a - b)[sa < 0.01].mean() > 5.0           # the room did move
    for face in ("top", "wall"):
        f, rng, sc = _scene(face)
        s = F.Scene(f, sc, _NoFrog())
        p = np.array([0.004, -0.003])
        assert np.allclose(s.to_img(p, 0.0), s.to_img(p, 0.0))
        P = s.plane_to_drum(p, 0.0)                         # drum frame: no drum angle enters at all
        u, v, _ = F.project(P)
        assert abs(u - s.to_img(p, 0.0)[0]) < 1e-9 and abs(v - s.to_img(p, 0.0)[1]) < 1e-9
        q, ok = s.rays_to_plane(F.pixel_rays()[int(v), int(u)][None], 0.0)
        assert ok[0] and np.hypot(*(q[0] - p)) < 1.0 / s.px_per_m      # the ray back through that pixel hits p


def test_no_invented_drum_parts():
    """The old made-up ring, spokes, bolt dots and drawn lens circle are gone: the still layer is the CAD render."""
    assert not hasattr(F, "static_scene") and not hasattr(F, "room_polar") and not hasattr(F, "LENS_R_PX")
    sys.modules.pop("make_slip_clips", None)
    f, rng, sc = _scene("top")
    s = F.Scene(f, sc, _NoFrog())
    st = F.FrogSim(f, rng, []).frame()
    st["phase"] = "gone"
    img = s.render(st, 0).astype(float)
    assert "make_slip_clips" not in sys.modules
    # every pixel of the still layer is the CAD render through the lens (times the lens circle), nothing drawn
    B = F.background()
    fixed = B["salpha"] > 0.999
    want = np.clip(B["sval"] * B["circle"], 0, 255)
    assert np.abs(img - np.round(want))[fixed].max() <= 1.0
    src = open(os.path.join(F.CAM_ASSETS, "SOURCES.txt")).read()
    assert "froggy_v12_8.glb" in src and os.path.exists(F.STATIC_PNG)


@needs_blender
@pytest.mark.parametrize("face", ["top", "wall"])
def test_frog_stays_put_in_the_picture_while_the_drum_turns(face):
    f, rng, sc = _scene(face)
    r = F.FrogRenderer()
    try:
        s = F.Scene(f, sc, r)
        st = F.FrogSim(f, rng, []).frame()
        a = s.render(dict(st, theta=0.0), 0).astype(int)
        b = s.render(dict(st, theta=2.0), 1).astype(int)
    finally:
        r.close()
    c = s.to_img(np.zeros(2), 0.0)
    x, y = int(c[0]), int(c[1])
    core = (slice(y - 3, y + 4), slice(x - 3, x + 4))
    assert np.abs(a - b)[core].max() <= 2, (face, c)


def _plain_frame(s, st):
    """What a frame is with nothing on the acrylic: the room (times the auto exposure), the CAD drum parts, the lens
    circle. Noise and flicker are off in these tests."""
    th = st["theta"]
    img = s.room_frame(th, st["omega"]) * (1.0 + 0.15 * 0.06 * math.sin(th + 1.3))
    sa = s.B["salpha"]
    img = (img * (1 - sa) + s.B["sval"] * sa) * s.B["circle"]
    return np.clip(img, 0, 255).astype(np.uint8)


def test_dry_frame_has_no_drops_smears_or_glints():
    """The default (dry) picture: no droplet, smear or glint sprites on the acrylic, in the scored trials and in the
    live camera froggy-sim runs (the round blobs seen on 2026-12-06 were invented drops: now wet trials only)."""
    sys.path.insert(0, os.path.join(HERE, "tools"))
    import frogsim_camera as FC
    for seed in range(12):
        tr = F.make_trial(seed, surface="dry")
        sc = tr["scene"]
        assert (sc["glints"], sc["smear"], sc["drops"]) == (0, 0.0, 0), sc
        rng = np.random.default_rng(seed)
        f = F.sample_frog(rng, surface="dry")
        live = FC.live_scene(rng, f)
        assert (live["glints"], live["smear"], live["drops"]) == (0, 0.0, 0), live
    assert F.acrylic(None) == {"glints": 0, "smear": 0.0, "drops": 0}
    # the camera's own default is dry
    assert '"--surface", choices=["dry", "wet"], default="dry"' in open(FC.__file__).read()
    tr = F.make_trial(3, surface="dry")
    f, sc = tr["frog"], dict(tr["scene"], noise=0.0, shot=0.0, flicker=0.0)
    s = F.Scene(f, sc, _NoFrog())
    assert s.drops is None and s.drop_list == [] and s.glints == [] and float(s.smear.max()) == 0.0
    st = F.FrogSim(f, np.random.default_rng(0), []).frame()
    st["phase"] = "gone"
    for th in (0.0, 1.1, 2.6):
        got = s.render(dict(st, theta=th), 0).astype(int)
        s.ae = 1.0
        assert np.abs(got - _plain_frame(s, dict(st, theta=th)).astype(int)).max() <= 1, th


def test_wet_drops_are_few_small_and_spread_over_the_acrylic():
    """Wet trials only: a few small drops through the true projection, spread over the surface, not piled on the
    frog; together they touch well under one percent of the picture."""
    seen = 0
    for seed in range(8):
        tr = F.make_trial(seed, surface="wet")
        assert tr["scene"]["drops"] == 1
        f, sc = tr["frog"], dict(tr["scene"], noise=0.0, shot=0.0, flicker=0.0, smear=0.0, glints=0)
        s = F.Scene(f, sc, _NoFrog())
        d = s.drop_list
        if not d:
            continue
        seen += 1
        assert 1 <= len(d) <= 10, len(d)
        assert all(x["r_px"] <= 6.0 and 0.0005 <= x["radius_m"] <= 0.0015 for x in d), d
        iy, ix, rim, hl = s.drops
        moved = (iy != s.yy.astype(np.int32)) | (ix != s.xx.astype(np.int32)) | (rim > 0) | (hl > 0)
        assert moved.mean() < 0.01, moved.mean()
        c = s.to_img(np.zeros(2), 0.0)
        near = sum(1 for x in d if math.hypot(x["px"][0] - c[0], x["px"][1] - c[1]) < 25)
        assert near <= max(1, len(d) // 3), (near, len(d))
        if len(d) >= 3:
            P = np.array([x["px"] for x in d])
            assert np.ptp(P[:, 0]) + np.ptp(P[:, 1]) > 60, P
    assert seen >= 6


# ------------------------------------------------------------------------------------------------------------------
# objects on the top face for the Presence detector (the Demo): the 51 mm blue eraser is the plain object
# ------------------------------------------------------------------------------------------------------------------
def test_blue_eraser_object_is_51_mm_square_and_blue_in_the_h264_colour_planes():
    import numpy as np
    import froggy_slip as fs
    spec = F.OBJECTS["blue51"]
    assert spec["shape"] == "rect" and spec["size_m"] == (0.051, 0.051) and spec["uv"][0] > 15
    tr = F.make_object_trial(3, kind="blue51", leave=False, duration=3.0)
    sent, truth, _ = F.render_object_trial(tr)
    dec = fs.H264Decoder(10.0, chroma=True)
    last = None
    for seq, t, payload, key in sent:
        pics = dec.decode(payload, t, seq, key)
        if pics:
            last = (pics[-1][0], dec.chroma_out[-1])
    grey, (u, v) = last
    x, y, w, h = truth["object_box"]          # upright, 0..1; the stream is upside down (camera orientation)
    cx, cy = int((1 - (x + w / 2)) * 320), int((1 - (y + h / 2)) * 240)
    du, dv = float(u[cy, cx]) - 128.0, float(v[cy, cx]) - 128.0
    assert du > 15 and dv < -5, (du, dv)     # blue where the eraser is ...
    assert abs(float(np.median(u)) - 128.0) < 3   # ... grey elsewhere


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_blue_eraser_leave_to_gone_and_no_false_gone(seed):
    """The 51 mm blue square through the live code path (H.264 -> colour decode -> PresenceDetector): locked on by
    itself while the drum stands, GONE within 0.25 s of leaving the view while the drum turns, and never GONE when it
    stays on (the drum ramping the same way)."""
    import json
    import tempfile
    import froggy_presence as fp
    out = {}
    for leave in (True, False):
        tr = F.make_object_trial(seed, kind="blue51", leave=leave, leave_rpm=150.0, rate=60.0)
        sent, truth, _ = F.render_object_trial(tr)
        path = os.path.join(tempfile.mkdtemp(), "obj.h264")
        with open(path, "wb") as f:
            f.write(b"".join(p for _, _, p, _ in sent))
        states = []
        det = fp.run_file(path, None, timing=truth["timing"], turning=lambda t: F.object_trial_rpm(tr, t) > 0.5,
                          on_frame=lambda r, t, s, d: states.append((t, r["state"], r["fire"])))
        locked = [t for t, st, _ in states if st == "present"]
        fired = [t for t, _, f in states if f]
        assert locked and locked[0] < tr["t_spin"], (leave, locked[:3])
        if leave:
            ev = truth["events"]
            assert fired, json.dumps(ev)
            lat = fired[0] - ev["t_out_of_view"]
            assert -0.15 <= lat <= 0.25, (fired[0], ev)
            out[leave] = lat
        else:
            assert not fired, fired
    print("leave to GONE (out of view to GONE) %.3f s" % out[True])
