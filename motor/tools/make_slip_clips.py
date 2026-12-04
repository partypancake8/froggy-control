#!/usr/bin/env python3
"""Make the synthetic slip test clips: H.264 like the drum camera sends it (640 x 480, 30 fps, about 1.8 Mbit/s,
baseline, a keyframe with SPS/PPS every 15 frames, picture mounted upside down).

The scene copies what the co-rotating camera sees: the room (a real frame from the camera Pi) turning about the
picture centre at the drum's speed, with motion blur; the drum's own parts (lens edge, two spokes, the disc ring,
bolts) standing still; and a frog-shaped textured blob standing still until its scripted slip.

    python3 tools/make_slip_clips.py                 # all clips into testdata/slip/
    python3 tools/make_slip_clips.py --only slip_clean --out /tmp/x

Each clip gets <name>.h264 and <name>.json (the truth: slip frame or none, frog box, timing when frames are
missing). Needs numpy and PyAV (pip install numpy av). About 1 MB per clip.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
B = os.path.dirname(HERE)
sys.path.insert(0, B)
import froggy_slip as fs  # noqa: E402

W, H, FPS = 640, 480, 30
CX, CY = 320.0, 240.0
FROG_C = (440.0, 318.0)          # frog centre on the upright picture
FROG_ANGLE = math.radians(-25)   # body axis

# name: (kind, slip frame or None, settings)
CLIPS = {
    "slip_clean":       ("clean slide", 100, {"accel": 4.0}),
    "slip_creep":       ("slow creep then slide", 100, {"creep": 0.08, "creep_from": 50, "accel": 3.0}),
    "slip_flyoff":      ("sudden fly-off", 105, {"jump": 40.0}),
    "slip_flicker":     ("clean slide with flicker and 600 kbit/s", 100, {"accel": 4.0, "flicker": 0.18, "kbps": 600}),
    "noslip_twitch":    ("limb twitch, breathing, a late frame and a dropped frame", None,
                         {"twitch": [(60, 80), (110, 125)], "late": 50, "drop": [130]}),
    "noslip_flicker":   ("brightness flicker", None, {"flicker": 0.20}),
    "noslip_compress":  ("heavy compression, 300 kbit/s", None, {"kbps": 300}),
    "noslip_dropout":   ("0.5 s stream dropout mid keyframe group", None, {"drop": list(range(80, 95))}),
    "noslip_empty":     ("empty drum (no frog)", None, {"empty": True}),
    # bundled in the app for --self-test (app/selftest/); only made with --only selftest_slip
    "selftest_slip":    ("clean slide, short and small (app self-test)", 100, {"accel": 4.0, "frames": 115}),
}


def room_image(sample):
    """Grey room picture from the real camera sample (upright), padded by reflection so it can turn freely."""
    import av
    img = None
    dec = fs.H264Decoder(gap_s=10.0)
    for i, (payload, t, seq, key) in enumerate(fs.file_pictures(sample)):
        for g, _, _ in dec.decode(payload, t, seq, key):
            img = g[::-1, ::-1].astype(np.float32)
        if i >= 30 and img is not None:
            break
    if img is None:
        raise SystemExit("cannot decode %s" % sample)
    del av
    pad = 260
    return np.pad(img, pad, mode="reflect"), pad


def static_scene(rng):
    """(value, mask) of the drum parts that turn with the camera, so they stand still in the picture."""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.hypot(xx - CX, yy - CY)
    val = np.zeros((H, W), np.float32)
    m = np.zeros((H, W), bool)
    edge = r > 300                                            # lens edge / drum wall, dark and grainy
    val[edge] = 25 + 10 * rng.standard_normal(edge.sum())
    m |= edge
    ring = np.abs(r - 118) < 3.0                               # the clear disc's rim
    val[ring] = 200
    m |= ring
    for ang in (math.radians(125), math.radians(300)):        # two spokes from the edge towards the middle
        ux, uy = math.cos(ang), math.sin(ang)
        along = (xx - CX) * ux + (yy - CY) * uy
        across = np.abs(-(xx - CX) * uy + (yy - CY) * ux)
        sp = (along > 150) & (across < 13)
        val[sp] = 150 + 30 * (1 - across[sp] / 13)
        m |= sp
    for k in range(6):                                         # bolt heads
        a = k * math.pi / 3 + 0.3
        bx, by = CX + 205 * math.cos(a), CY + 205 * math.sin(a)
        b = np.hypot(xx - bx, yy - by) < 5
        val[b] = 215
        m |= b
    return val, m


def frog_layer(dx, dy, breath, twitch, rng_tex):
    """(value, mask) of the frog moved by (dx, dy) px; breath scales the body, twitch moves one hind foot."""
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    ca, sa = math.cos(FROG_ANGLE), math.sin(FROG_ANGLE)
    u = ((xx - FROG_C[0] - dx) * ca + (yy - FROG_C[1] - dy) * sa)
    v = (-(xx - FROG_C[0] - dx) * sa + (yy - FROG_C[1] - dy) * ca)
    s = 1.0 + breath
    body = (u / (34 * s)) ** 2 + (v / (20 * s)) ** 2 < 1
    head = (u - 32) ** 2 + v ** 2 < 15 ** 2
    m = body | head
    legs = [((-20, 12), (-44, 34), (-30, 46)), ((-20, -12), (-44, -34), (-30 + twitch, -46 - twitch)),
            ((18, 14), (30, 30), (40, 34)), ((18, -14), (30, -30), (40, -34))]
    for p0, p1, p2 in legs:
        for a, b in ((p0, p1), (p1, p2)):
            ax, ay = a
            bx, by = b
            L = math.hypot(bx - ax, by - ay)
            t = np.clip(((u - ax) * (bx - ax) + (v - ay) * (by - ay)) / (L * L), 0, 1)
            d = np.hypot(u - (ax + t * (bx - ax)), v - (ay + t * (by - ay)))
            m |= d < 4.0
        m |= np.hypot(u - p2[0], v - p2[1]) < 5.0
    # skin: darker back with pale spots, fixed to the frog (moves with it)
    ui = np.clip((u + 80).astype(int), 0, rng_tex.shape[1] - 1)
    vi = np.clip((v + 80).astype(int), 0, rng_tex.shape[0] - 1)
    val = 70 + rng_tex[vi, ui] - 0.25 * np.abs(v)
    return val.astype(np.float32), m


def frog_box(rng_tex):
    _, m = frog_layer(0, 0, 0, 0, rng_tex)
    ys, xs = np.nonzero(m)
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    mx, my = 0.15 * (x1 - x0), 0.15 * (y1 - y0)
    return [round((x0 - mx) / W, 4), round((y0 - my) / H, 4), round((x1 - x0 + 2 * mx) / W, 4),
            round((y1 - y0 + 2 * my) / H, 4)]


def render(name, kind, slip, cfg, room, pad, out_dir, n_frames=150, seed=7):
    import av
    n_frames = cfg.get("frames", n_frames)
    rng = np.random.default_rng(seed)
    tex_rng = np.random.default_rng(3)
    tex = tex_rng.standard_normal((160, 160)).astype(np.float32)
    k = np.ones(7, np.float32) / 7
    tex = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), 1, tex)
    tex = np.apply_along_axis(lambda r: np.convolve(r, k, "same"), 0, tex)
    tex = np.where(tex > 0.25, 55.0, 0.0) + 8 * tex          # pale blotches on a darker skin
    sval, smask = static_scene(rng)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    rx, ry = xx - CX, yy - CY
    rh, rw = room.shape
    ccx, ccy = rw / 2.0, rh / 2.0
    path = os.path.join(out_dir, name + ".h264")
    cont = av.open(path, "w", format="h264")
    st = cont.add_stream("libx264", rate=FPS)
    st.width, st.height, st.pix_fmt = W, H, "yuv420p"
    kbps = int(cfg.get("kbps", 1800))
    st.bit_rate = kbps * 1000
    st.options = {"profile": "baseline", "preset": "veryfast",
                  "x264-params": "keyint=15:min-keyint=15:scenecut=0:repeat-headers=1:bframes=0:sliced-threads=0:"
                                 "rc-lookahead=0:vbv-maxrate=%d:vbv-bufsize=%d" % (kbps, kbps)}
    ang = 0.0
    out_dir_vec = np.array(FROG_C) - np.array([CX, CY])
    out_dir_vec /= np.linalg.norm(out_dir_vec)
    disp = 0.0
    for n in range(n_frames):
        t = n / FPS
        rpm = 40.0 + 30.0 * t                                 # the trial's ramp
        w = rpm / 60.0 * 2 * math.pi                           # rad/s
        acc = np.zeros((H, W), np.float32)
        for sub in range(3):                                   # exposure about 40 % of the frame time: blur
            a = ang + w * (sub / 3.0) * 0.4 / FPS
            ca, sa = math.cos(a), math.sin(a)
            sx = ca * rx + sa * ry + ccx
            sy = -sa * rx + ca * ry + ccy
            x0 = np.clip(sx.astype(np.int32), 0, rw - 2)
            y0 = np.clip(sy.astype(np.int32), 0, rh - 2)
            fx, fy = sx - x0, sy - y0
            acc += (room[y0, x0] * (1 - fx) * (1 - fy) + room[y0, x0 + 1] * fx * (1 - fy) +
                    room[y0 + 1, x0] * (1 - fx) * fy + room[y0 + 1, x0 + 1] * fx * fy)
        img = acc / 3.0
        ang += w / FPS
        img = np.where(smask, sval, img)
        # scripted frog motion (pixels on the 640 x 480 picture)
        if slip is not None and "creep" in cfg and cfg["creep_from"] <= n < slip:
            disp += cfg["creep"]
        if slip is not None and n >= slip:
            if "jump" in cfg:
                disp += cfg["jump"] * (n - slip + 1)
            else:
                kk = n - slip
                disp_slide = 0.5 * cfg["accel"] * kk * kk
                disp = (cfg.get("creep", 0) * (slip - cfg.get("creep_from", slip))) + disp_slide
        if not cfg.get("empty"):
            breath = 0.02 * math.sin(2 * math.pi * 1.5 * t)
            twitch = 0.0
            for a_, b_ in cfg.get("twitch", []):
                if a_ <= n < b_:
                    twitch = 8.0 * math.sin(2 * math.pi * (n - a_) / 8.0)
            fv, fm = frog_layer(disp * out_dir_vec[0], disp * out_dir_vec[1], breath, twitch, tex)
            img = np.where(fm, fv, img)
        if cfg.get("flicker"):
            g = 1.0 + cfg["flicker"] * (0.6 * math.sin(2 * math.pi * 7.3 * t) + 0.4 * rng.uniform(-1, 1))
            img = img * g
        img = img + 2.0 * rng.standard_normal(img.shape)
        cam = np.clip(img, 0, 255).astype(np.uint8)[::-1, ::-1]     # the camera is mounted upside down
        fr = av.VideoFrame.from_ndarray(np.ascontiguousarray(cam), format="gray").reformat(format="yuv420p")
        for pkt in st.encode(fr):
            cont.mux(pkt)
    for pkt in st.encode():
        cont.mux(pkt)
    cont.close()
    drop = set(cfg.get("drop", []))
    timing = None
    if drop or cfg.get("late") is not None:
        with open(path, "rb") as f:
            data = f.read()
        nals, _ = fs.split_nals(data + b"\x00\x00\x01")
        pics = list(fs.pictures(nals))
        keep, timing = [], []
        for i, (payload, key) in enumerate(pics):
            if i in drop:
                continue
            keep.append(payload)
            t = i / FPS + (0.06 if cfg.get("late") == i else 0.0)
            timing.append([i, round(t, 4)])
        with open(path, "wb") as f:
            f.write(b"".join(keep))
    truth = {"name": name, "kind": kind, "slip_frame": slip, "slip_t_s": None if slip is None else round(slip / FPS, 4),
             "fps": FPS, "frames": n_frames, "frog_box": None if cfg.get("empty") else frog_box(tex),
             "dropped_frames": sorted(drop), "late_frame": cfg.get("late"), "bitrate_kbps": kbps,
             "timing": timing, "orientation": "camera (upside down); detector rotate = 180"}
    with open(os.path.join(out_dir, name + ".json"), "w") as f:
        json.dump(truth, f, indent=1)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=os.path.join(B, "testdata", "slip"))
    ap.add_argument("--only", action="append", default=None, help="clip name (repeat)")
    ap.add_argument("--sample", default=os.path.join(B, "testdata", "zero-sample.h264"),
                    help="real camera sample used for the room picture")
    ap.add_argument("--frames", type=int, default=150)
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    room, pad = room_image(a.sample)
    for name, (kind, slip, cfg) in CLIPS.items():
        if (a.only and name not in a.only) or (not a.only and name.startswith("selftest")):
            continue
        p = render(name, kind, slip, cfg, room, pad, a.out, a.frames)
        print("%-18s %7.0f KB  %s" % (name, os.path.getsize(p) / 1024, kind))
    return 0


if __name__ == "__main__":
    sys.exit(main())
