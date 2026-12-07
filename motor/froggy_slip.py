#!/usr/bin/env python3
"""froggy_slip: automatic frog finding and slip detection for the Froggy Turntable.

Runs on the operator's laptop (the Froggy Detector app, app/froggy_detector_app.py) and in the offline replay tool
(tools/slip_replay.py). Nothing here runs on the Raspberry Pis; froggy_motor.py never imports this file.

The camera turns WITH the drum, so in the picture the frog stays still while the room seen through the clear acrylic
sweeps past. That gives the two ideas this file is built on:
  1. Finding the frog: over about a second of a turning drum, the frog's pixels barely change while the background
     pixels change a lot. The largest compact still region that does not touch the picture edge (the drum's own
     frame, spokes and the lens edge touch it or are thin) is the proposed frog box. An operator's box always wins.
  2. Detecting the slip: the frog's still pixels at lock time are the template. Every frame the template is found
     again near where it was (normalised cross-correlation, so brightness flicker cancels). The slip fires when the
     body has moved more than a threshold scaled to the box size for N frames in a row, or when the template cannot
     be found any more (the frog left the box) for a few frames in a row.

Dependencies: numpy for the detector; PyAV (av) only to decode H.264 (H264Decoder, iter_file). No OpenCV.
"""
from __future__ import annotations

import collections
import json
import math
import os
import struct
import time

try:
    import numpy as np
except ImportError:          # pragma: no cover - the app and the tools require numpy; importing still works
    np = None

VERSION = "1.2.0"

# Thresholds and settings. Pixel values are in "reference pixels": pixels of a 320 x 240 working picture (the camera's
# 640 x 480 halved). A cheaper scale (4: 160 x 120) converts them automatically.
DEFAULTS = {
    "scale": 2,               # 640 x 480 camera picture -> 320 x 240 working picture (4: 160 x 120, about 4x cheaper)
    "every": 1,               # analyse every Nth frame (2: half the work, half the time resolution)
    "rotate": 180,            # the drum camera is mounted upside down; the box is drawn on the upright picture
    "disp_frac": 0.12,        # slip threshold: this fraction of the box's shorter side ...
    "disp_min_px": 3.0,       # ... but never less than this many reference pixels
    "confirm_frames": 2,      # frames in a row over the threshold before the slip fires
    "lost_score": 0.45,       # match score (normalised correlation, 1 = perfect) below which the frog is "not there"
    "lost_frames": 3,         # frames in a row "not there" before the slip fires (frog left the box)
    "motion_min": 3.0,        # mean grey-level change per frame meaning the drum is turning (needed to find the frog)
    "find_frames": 24,        # frames of a turning drum used to find the frog and build its template
    "still_frac": 0.35,       # a pixel is "still" when its change over time is below this fraction of the moving ones
    "still_frac_drum": 0.45,  # the same once the drum's own parts are recognised (see drum_mask): the room is then seen
                              # through the cage's black canvas, motion-blurred, so it changes less from frame to frame
    "min_mask_frac": 0.20,    # at least this fraction of the box must be still frog pixels to lock on
    "search_px": 8.0,         # how far the frog may move between two analysed frames (reference pixels)
    "gap_s": 0.25,            # no frame for this long = the video dropped out (never a slip by itself)
    "template_alpha": 0.02,   # slow template update while the frog sits still (posture, lighting drift)
    "box_margin": 0.15,       # an automatic box is the still region plus this margin on each side
    "slip_speed": 1.2,        # a slip moves faster than this many frog sizes per second (a step is slower)
    "big_move": 3.0,          # a move this many thresholds away fires whatever its speed (creep, a long slide)
    "settle_s": 0.4,          # a slow move that stops for this long was the frog's own step: follow it there
    # where the drum axis lands in the upright picture (fractions of width and height). The room turns about this
    # point, so background near it moves slowly. froggy-cad V12.8: lens on the axis, tilted 55 degrees towards the
    # tube wall, 194 degree equidistant fisheye -> 55 degrees above the centre = (0.5, 0.122).
    "axis_x": 0.5,
    "axis_y": 0.122,
    # the drum's own parts in the upright picture (they turn with the camera, so they are still like the frog and
    # touch it where the frog sits next to the slotted top's window or a post): never frog. "auto" = the froggy-cad
    # V12.8 render through the camera's pose, testdata/frog-assets/camera/drum_mask.npy, if it is there; "" = none;
    # or the path of a .npy boolean picture (any size, upright), e.g. made from a spin of the empty drum.
    "drum_mask": "auto",
    "drum_mask_grow": 2.0,    # grow the drum mask by this many reference pixels (camera mounting tolerance)
}

PARAM_HELP = {
    "disp_frac": "slip threshold as a fraction of the box's shorter side",
    "disp_min_px": "smallest slip threshold, reference pixels (320 x 240 picture)",
    "confirm_frames": "frames in a row over the threshold before the slip fires",
    "lost_score": "match score under which the frog counts as gone (0..1)",
    "lost_frames": "frames in a row with the frog gone before the slip fires",
    "motion_min": "background change per frame meaning the drum turns (grey levels)",
    "scale": "2 = 320 x 240 analysis, 4 = 160 x 120 (cheaper)",
    "every": "analyse every Nth frame",
    "slip_speed": "slip speed, frog sizes per second (slower moves are steps, unless big)",
    "big_move": "a move this many thresholds away always fires",
    "settle_s": "seconds a slow move must stay put before the frog's new place is accepted",
    "drum_mask": "the drum's own parts, never frog: auto, none (empty) or a .npy path",
    "still_frac_drum": "still_frac once the drum's parts are recognised in the picture",
}


DRUM_MASK_AUTO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata", "frog-assets", "camera",
                              "drum_mask.npy")
_MASKS = {}


def drum_mask(p, shape):
    """Boolean (h, w) mask of the drum's own parts at a working picture size, or None."""
    src = p.get("drum_mask", "")
    path = DRUM_MASK_AUTO if src == "auto" else src
    if not path or not os.path.exists(path):
        return None
    h, w = int(shape[0]), int(shape[1])
    key = (path, h, w, float(p.get("drum_mask_grow", 0.0)))
    if key not in _MASKS:
        m = np.load(path).astype(bool)
        H0, W0 = m.shape
        ys = (np.arange(h) * H0) // h
        xs = (np.arange(w) * W0) // w
        fy, fx = max(1, H0 // h), max(1, W0 // w)
        out = np.zeros((h, w), bool)
        for dy in range(fy):                     # any drum pixel in the block counts
            for dx in range(fx):
                out |= m[np.minimum(ys + dy, H0 - 1)][:, np.minimum(xs + dx, W0 - 1)]
        r = int(round(float(p.get("drum_mask_grow", 0.0)) * w / 320.0))
        if r > 0:
            pad = np.pad(out, r)
            g = out.copy()
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    g |= pad[r + dy:r + dy + h, r + dx:r + dx + w]
            out = g
        _MASKS[key] = out
    return _MASKS[key]


def _apply_drum_mask(p, std, thr):
    """std with the drum's own parts marked as moving, when the mask fits this camera: the parts it marks must be
    still in these frames (a different camera pose, or a picture without those parts, leaves them moving: then the
    mask is not used)."""
    dm = drum_mask(p, std.shape)
    # (on the true camera nearly all of them are within twice the stillness threshold, on a picture without
    # them about half are: a clear gap)
    if dm is None or not dm.any() or float((std[dm] < 2.0 * thr).mean()) < 0.8:
        return std, None
    return np.where(dm, 100.0 * thr, std), dm


def still_with_drum(p, stack):
    """still_map with the drum's own parts taken out (they are never the frog) and, when they fit this camera, used
    as the brightness reference (lit by the LED ring that turns with the camera, they change only with the
    exposure and the lamps' flicker, which is what has to be divided out). Returns (std, thr, drum mask or None)."""
    std, thr = still_map(stack, p["still_frac"])
    std2, dm = _apply_drum_mask(p, std, thr)
    if dm is None:
        return std, thr, None
    inner = dm.copy()                       # away from the mask's grown edge: only the parts themselves
    inner[1:-1, 1:-1] = dm[1:-1, 1:-1] & dm[:-2, 1:-1] & dm[2:, 1:-1] & dm[1:-1, :-2] & dm[1:-1, 2:]
    std, thr = still_map(stack, p["still_frac_drum"], inner if inner.sum() > 100 else dm)
    return np.where(dm, 100.0 * thr, std), thr, dm


def merge_params(over=None):
    p = dict(DEFAULTS)
    for k, v in (over or {}).items():
        if k not in DEFAULTS:
            raise KeyError("unknown detector setting %r" % k)
        p[k] = type(DEFAULTS[k])(v)
    p["scale"] = int(p["scale"]) if int(p["scale"]) in (1, 2, 4) else 2
    p["every"] = max(1, int(p["every"]))
    return p


# ---------------------------------------------------------------------------------------------------------------
# Picture preparation
# ---------------------------------------------------------------------------------------------------------------
def prepare(gray, scale=2, rotate=180):
    """Camera grey picture (H x W uint8, camera orientation) -> upright float32 working picture."""
    g = np.asarray(gray)
    if scale > 1:
        h, w = g.shape[0] // scale * scale, g.shape[1] // scale * scale
        g = g[:h, :w].reshape(h // scale, scale, w // scale, scale).mean(axis=(1, 3), dtype=np.float32)
    else:
        g = g.astype(np.float32)
    r = int(rotate) % 360
    if r == 180:
        g = g[::-1, ::-1]
    elif r == 90:
        g = np.rot90(g, -1)
    elif r == 270:
        g = np.rot90(g, 1)
    return np.ascontiguousarray(g, dtype=np.float32)


def box_to_px(box, w, h):
    """Normalised (x, y, w, h) on the upright picture -> integer working pixels, clipped inside the picture."""
    x, y, bw, bh = [float(v) for v in box]
    x0 = int(round(min(max(x, 0.0), 1.0) * w))
    y0 = int(round(min(max(y, 0.0), 1.0) * h))
    x1 = int(round(min(max(x + bw, 0.0), 1.0) * w))
    y1 = int(round(min(max(y + bh, 0.0), 1.0) * h))
    if x1 - x0 < 4 or y1 - y0 < 4:
        raise ValueError("box is too small")
    return x0, y0, x1 - x0, y1 - y0


def px_to_box(px, w, h):
    x0, y0, bw, bh = px
    return [round(x0 / w, 4), round(y0 / h, 4), round(bw / w, 4), round(bh / h, 4)]


def valid_box(box):
    try:
        x, y, w, h = [float(v) for v in box]
    except (TypeError, ValueError):
        return False
    return all(math.isfinite(v) for v in (x, y, w, h)) and 0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= 1 and \
        0.01 <= h <= 1 and x + w <= 1.0001 and y + h <= 1.0001


# ---------------------------------------------------------------------------------------------------------------
# Frog finding
# ---------------------------------------------------------------------------------------------------------------
def _flicker_free(stack, ref=None):
    """Divide out each frame's overall brightness (flicker, auto exposure) before looking at change over time.
    ref: pixels known to hold still (the drum's own parts) to measure it on; else the whole picture, whose mean also
    moves a little as brighter and darker parts of the room sweep through it."""
    if ref is not None and ref.any():
        m = stack[:, ref].mean(axis=1)
    else:
        m = stack.reshape(stack.shape[0], -1).mean(axis=1)
    m = np.where(m < 1.0, 1.0, m)
    return stack * (m.mean() / m)[:, None, None]


def still_map(stack, still_frac, ref=None):
    """(change map, threshold): pixels whose change is below the threshold are still. The change is the median of
    the frame-to-frame differences (after the overall brightness is divided out): the light on the frog drifts as
    the drum turns (the room's lamps and windows go round it), which is slow from one frame to the next, while the
    background sweeps past and changes a lot every frame."""
    ff = _flicker_free(stack, ref)
    d = np.median(np.abs(np.diff(ff, axis=0)), axis=0)
    sd = ff.std(axis=0)
    # still by either measure: small frame-to-frame change, or small change over the whole window (a frog with
    # little texture of its own is still by the second even where noise makes the first look busy)
    d_thr = max(1.5, still_frac * float(np.percentile(d, 75)))
    s_thr = max(3.0, still_frac * float(np.percentile(sd, 75)))
    return np.minimum(d / d_thr, sd / s_thr), 1.0


def _open(mask, r=1):
    """Binary opening (erode then dilate) with a (2r+1) square, numpy only."""
    def shift_all(m, fn, init):
        out = m.copy()
        p = np.pad(m, r, constant_values=init)
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                out = fn(out, p[r + dy:r + dy + m.shape[0], r + dx:r + dx + m.shape[1]])
        return out
    return shift_all(shift_all(mask, np.logical_and, False), np.logical_or, False)


def _components(mask):
    """4-connected components of a boolean mask: list of (area, ys, xs). Plain Python flood fill (small pictures)."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    flat = mask.ravel()
    out = []
    for start in np.flatnonzero(flat):
        if seen.flat[start]:
            continue
        stack = [int(start)]
        seen.flat[start] = True
        pix = []
        while stack:
            i = stack.pop()
            pix.append(i)
            y, x = divmod(i, w)
            for j, ok in ((i - 1, x > 0), (i + 1, x < w - 1), (i - w, y > 0), (i + w, y < h - 1)):
                if ok and flat[j] and not seen.flat[j]:
                    seen.flat[j] = True
                    stack.append(j)
        a = np.array(pix)
        out.append((len(pix), a // w, a % w))
    return out


def _ncc(a, b):
    a = a - a.mean()
    b = b - b.mean()
    d = math.sqrt(float((a * a).sum()) * float((b * b).sum()))
    return float((a * b).sum()) / d if d > 1e-9 else 0.0


def frog_mask(still_box):
    """The frog's own still pixels inside a box: the largest compact still region after removing thin still
    structures (drum rims, wires), grown back by a pixel. Static drum parts that cross the box would otherwise pin
    the match to the drum instead of the frog."""
    opened = _open(still_box, 1)
    comps = _components(opened)
    if not comps:
        return np.zeros_like(still_box)
    area, ys, xs = max(comps, key=lambda c: c[0])
    m = np.zeros_like(still_box)
    m[ys, xs] = True
    grown = m.copy()
    grown[1:] |= m[:-1]
    grown[:-1] |= m[1:]
    grown[:, 1:] |= m[:, :-1]
    grown[:, :-1] |= m[:, 1:]
    return grown & still_box


def _rotate_template(T, M, ang):
    """Template and mask turned by ang (radians) about their centre (bilinear; pixels from outside are dropped)."""
    h, w = T.shape
    cy, cx = (h - 1) / 2.0, (w - 1) / 2.0
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    c, s = math.cos(ang), math.sin(ang)
    sx = c * (xx - cx) + s * (yy - cy) + cx
    sy = -s * (xx - cx) + c * (yy - cy) + cy
    ok = (sx >= 0) & (sy >= 0) & (sx <= w - 1.001) & (sy <= h - 1.001)
    x0 = np.clip(sx.astype(np.int32), 0, w - 2)
    y0 = np.clip(sy.astype(np.int32), 0, h - 2)
    fx, fy = np.clip(sx - x0, 0, 1), np.clip(sy - y0, 0, 1)
    T2 = (T[y0, x0] * (1 - fx) * (1 - fy) + T[y0, x0 + 1] * fx * (1 - fy) + T[y0 + 1, x0] * (1 - fx) * fy +
          T[y0 + 1, x0 + 1] * fx * fy).astype(np.float32)
    Mf = M.astype(np.float32)
    M2 = (Mf[y0, x0] * (1 - fx) * (1 - fy) + Mf[y0, x0 + 1] * fx * (1 - fy) + Mf[y0 + 1, x0] * (1 - fx) * fy +
          Mf[y0 + 1, x0 + 1] * fx * fy) > 0.99
    return T2, M2 & ok


def find_frog(stack, params=None):
    """Propose the frog box from frames of a turning drum. stack: (N, H, W) float32 working pictures.
    Returns (box in working pixels or None, details dict)."""
    p = merge_params(params) if params is None or "scale" not in params else params
    n, H, W = stack.shape
    f = 2 if W >= 200 else 1                      # find on a half-size picture: fast and smooths noise
    small = stack[:, :H // f * f, :W // f * f].reshape(n, H // f, f, W // f, f).mean(axis=(2, 4))
    std, thr, dm = still_with_drum(p, small)        # the drum's own parts are never the frog
    mean = small.mean(axis=0)
    still = _open(std < thr, 1)
    h, w = still.shape
    cands = []
    comps = _components(still)
    return _pick_frog(stack, small, std, thr, mean, still, comps, p, f, strict=False)


def _pick_frog(stack, small, std, thr, mean, still, comps, p, f, strict):
    n, H, W = stack.shape
    h, w = still.shape
    cands = []
    extra = []
    for area, ys, xs in comps:
        # a big frog that touches a drum bar or the lens edge is joined to it: cut it off with a wider opening
        if (ys.min() <= 1 or xs.min() <= 1 or ys.max() >= h - 2 or xs.max() >= w - 2) and area >= 0.004 * h * w:
            sub = np.zeros_like(still)
            sub[ys, xs] = True
            for r in (2, 3, 4):
                parts = [c for c in _components(_open(sub, r)) if not (c[1].min() <= 1 or c[2].min() <= 1 or
                         c[1].max() >= h - 2 or c[2].max() >= w - 2) and c[0] >= 0.0025 * h * w]
                if parts:
                    extra += parts
                    break
    for area, ys, xs in comps + extra:
        y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
        bw, bh = x1 - x0 + 1, y1 - y0 + 1
        why = None
        if y0 <= 1 or x0 <= 1 or y1 >= h - 2 or x1 >= w - 2:
            why = "touches the picture edge (drum frame or lens edge)"
        elif area < 0.0025 * h * w:
            why = "too small"
        elif area > 0.20 * h * w:
            why = "too large"
        elif area / float(bw * bh) < 0.30 or max(bw, bh) > 4 * min(bw, bh):
            why = "thin or ring shaped (drum part)"
        inside = mean[ys, xs]
        ring = mean[max(0, y0 - 3):y1 + 4, max(0, x0 - 3):x1 + 4]
        rmask = np.ones(ring.shape, bool)
        rmask[ys - max(0, y0 - 3), xs - max(0, x0 - 3)] = False
        contrast = abs(float(inside.mean()) - float(ring[rmask].mean())) if rmask.any() else 0.0
        texture = float(inside.std())
        if why is None and contrast < 6.0 and texture < 6.0:
            why = "plain patch with no contrast (background that happens to be uniform)"
        sim = 1.0
        if why is None:
            # the frog looks the same at the start and the end of the window; background near the drum axis only
            # moves slowly, so it can pass the stillness test, but it has turned by the end of the window
            q = max(2, n // 6)
            a0 = small[:q, ys, xs].mean(axis=0)
            sim = min(_ncc(a0, small[n // 2 - q // 2:n // 2 - q // 2 + q, ys, xs].mean(axis=0)),
                      _ncc(a0, small[-q:, ys, xs].mean(axis=0)))
            med = float(np.median(std[ys, xs]))
            # slow background: round where the drum axis lands (the camera's setting), and round the picture centre
            # (a camera looking straight along the axis, as the older test clips are drawn)
            axes = ((p["axis_x"] * (w - 1), p["axis_y"] * (h - 1)), (0.5 * (w - 1), 0.5 * (h - 1)))
            if med > 0.7 * thr:
                why = "only partly still (slow background near the drum axis)"
            elif sim < 0.6 or (any(x0 <= ax <= x1 and y0 <= ay <= y1 for ax, ay in axes) and
                               (sim < 0.8 or med > 0.45 * thr)):
                why = "turns over time (background near the drum axis)"
        cands.append({"area": int(area), "box": [int(x0), int(y0), int(bw), int(bh)], "contrast": round(contrast, 1),
                      "texture": round(texture, 1),
                      "median_change": round(float(np.median(std[ys, xs])), 2), "similar": round(sim, 3),
                      "rejected": why})
    ok = [c for c in cands if c["rejected"] is None]
    details = {"candidates": sorted(cands, key=lambda c: -c["area"])[:8], "still_threshold": round(thr, 2)}
    def on_axis(c):
        x0_, y0_, bw_, bh_ = c["box"]
        return any(x0_ <= ax <= x0_ + bw_ and y0_ <= ay <= y0_ + bh_ for ax, ay in
                   ((p["axis_x"] * (w - 1), p["axis_y"] * (h - 1)), (0.5 * (w - 1), 0.5 * (h - 1))))
    if not strict and (not ok or any(on_axis(c) and c["similar"] < 0.85 for c in ok)):
        # a frog that sits over the drum axis joins the slow background there: look again at its own clearly
        # still core, cut at a stricter level
        core = [c for c in _components(_open(std < 0.6 * thr, 1)) if c[0] >= 0.0025 * h * w]
        box2, det2 = _pick_frog(stack, small, std, thr, mean, still, core, p, f, strict=True)
        if box2 is not None:
            det2["candidates"] = details["candidates"] + det2["candidates"]
            det2["strict"] = True
            return box2, det2
    if not ok:
        return None, details
    # the frog: big, with contrast or texture, and clearly still (low change, the same at the start and the end);
    # slow background near the drum axis is only just still and has changed a little by the end of the window
    best = max(ok, key=lambda c: c["area"] * (1.0 + min(c["contrast"] + c["texture"], 60.0) / 30.0) *
               max(0.05, c["similar"] - 0.5) * max(0.05, 1.2 - c["median_change"] / max(thr, 1e-6)))
    x0, y0, bw, bh = best["box"]
    m = p["box_margin"]
    X0 = max(0, int(math.floor((x0 - m * bw) * f)))
    Y0 = max(0, int(math.floor((y0 - m * bh) * f)))
    X1 = min(W, int(math.ceil((x0 + bw + m * bw) * f)))
    Y1 = min(H, int(math.ceil((y0 + bh + m * bh) * f)))
    return (X0, Y0, X1 - X0, Y1 - Y0), details


# ---------------------------------------------------------------------------------------------------------------
# The detector
# ---------------------------------------------------------------------------------------------------------------
class SlipDetector:
    """Feed it upright working pictures with their times. It never touches the network or the motor: the caller
    decides what a fired slip does (shadow: log, active: ask the motor to decelerate)."""

    def __init__(self, params=None, box=None):
        if np is None:
            raise RuntimeError("numpy is not installed")
        self.p = merge_params(params)
        self.op_box = list(box) if box else None
        self.reset()

    # ----- setup -----
    def reset(self):
        self.buf = collections.deque(maxlen=int(self.p["find_frames"]))
        self.motion = collections.deque(maxlen=int(self.p["find_frames"]))
        self.prev_small = None
        self.state = "waiting"           # waiting -> tracking -> fired ; "no frog" while finding fails
        self.note = "waiting for the drum to turn"
        self.box = None                  # working pixels (x0, y0, w, h) of the locked box
        self.box_source = None
        self.find_details = None
        self.T = self.M = self.tn = None
        self.pos0 = self.pos = None
        self.thr = None
        self.base_score = None
        self.lost_thr = None
        self.over = self.low = 0
        self.fired = None
        self.trace = []                  # [t, seq, disp, score]
        self.last_t = None
        self.after_gap = False
        self.gaps = []                   # (t_from, t_to)
        self.n_in = self.n_done = 0
        self.proc_ms = collections.deque(maxlen=300)
        self.size = None
        self.last = {"disp": None, "score": None}
        self.hist = collections.deque(maxlen=40)    # (t, x, y, score) of the last analysed frames
        self.recent = collections.deque(maxlen=int(self.p["find_frames"]))   # last pictures, for a re-lock
        self.vel = (0.0, 0.0)                        # working pixels per second
        self.frog_px = None                          # frog size (working pixels) for the speed test
        self.peak_speed = 0.0                        # fastest speed since the frog left its place (sizes / s)
        self.settled_since = None
        self.moves = []                              # accepted own moves of the frog: (t, dx, dy) reference pixels
        self.turned = 0.0                            # how far the template has been turned with the frog (rad)
        self.recent_speed = collections.deque([0.0], maxlen=5)
        self.dim = 0                                 # frames in a row matching clearly worse than at lock time

    def set_box(self, box):
        """Operator box (normalised, upright picture) or None for automatic. Re-locks on the next frames."""
        if box is not None and not valid_box(box):
            raise ValueError("box must be [x, y, w, h] inside 0..1")
        self.op_box = list(box) if box else None
        trace, gaps = self.trace, self.gaps
        self.reset()
        self.trace, self.gaps = trace, gaps

    def k(self):
        """Reference pixels -> working pixels."""
        return (self.size[1] / 320.0) if self.size else 1.0

    def box_norm(self):
        if self.box is None or self.size is None:
            return None
        return px_to_box(self.box, self.size[1], self.size[0])

    # ----- per frame -----
    def process(self, frame, t, seq=None):
        """frame: upright float32 working picture. t: seconds (any clock, but the same for every frame).
        Returns a small dict; 'fire' is True on the one frame where the slip fires."""
        t0 = time.perf_counter()
        self.n_in += 1
        if self.size is None:
            self.size = frame.shape
        gap = self.last_t is not None and t - self.last_t > self.p["gap_s"]
        if gap:
            self.gaps.append((round(self.last_t, 3), round(t, 3)))
            self.over = self.low = 0
            self.prev_small = None
            self.after_gap = True
            self.hist.clear()
            self.vel = (0.0, 0.0)
            if self.state in ("waiting", "no frog"):
                self.buf.clear()
                self.motion.clear()
        self.last_t = t
        if self.n_in % self.p["every"] and not gap:
            return {"state": self.state, "fire": False, "skipped": True}
        small = frame[::4, ::4]
        if self.prev_small is not None:
            self.motion.append(float(np.abs(small - self.prev_small).mean()))
        self.prev_small = small
        fire = False
        disp = score = None
        if self.state in ("waiting", "no frog"):
            self.buf.append(frame)
            if len(self.buf) == self.buf.maxlen and len(self.motion) >= self.buf.maxlen // 2:
                if float(np.median(self.motion)) >= self.p["motion_min"]:
                    self._lock()
                else:
                    self.note = "waiting for the drum to turn"
        else:
            disp, score = self._track(frame)
            self.recent.append(frame)
            fire = self._decide(disp, score, t, seq)
        self.trace.append([round(t, 3), seq, None if disp is None else round(disp, 2),
                           None if score is None else round(score, 3)])
        self.last = {"disp": disp, "score": score}
        self.n_done += 1
        self.proc_ms.append((time.perf_counter() - t0) * 1000.0)
        return {"state": self.state, "fire": fire, "disp": disp, "score": score, "thr": self.thr}

    def _lock(self):
        stack = np.stack(self.buf)
        H, W = stack.shape[1:]
        if self.op_box:
            try:
                box = box_to_px(self.op_box, W, H)
            except ValueError:
                self.state, self.note = "no frog", "the drawn box is too small"
                return
            src = "operator"
        else:
            box, self.find_details = find_frog(stack, self.p)
            if box is None:
                self.state, self.note = "no frog", "no frog found: draw a box around the frog"
                self.buf.clear()        # look again over the next second
                return
            src = "auto"
        x0, y0, bw, bh = box
        std, thr, dm = still_with_drum(self.p, stack)
        if src == "operator":
            # an operator's box is usually drawn loose: it only has to contain the frog. The tracked box is shrunk
            # to the frog's still body (the largest still region once thin drum parts are opened away) plus the
            # usual margin, so the slip threshold scales with the frog, not with how generously the box was drawn.
            comps = _components(_open(std[y0:y0 + bh, x0:x0 + bw] < thr, 2))
            if not comps or max(c[0] for c in comps) < 30:
                self.state, self.note = "no frog", "nothing still inside the box: is the frog in it?"
                self.buf.clear()
                return
            _, ys, xs = max(comps, key=lambda c: c[0])
            mx = int(round(self.p["box_margin"] * (xs.max() - xs.min() + 1)))
            my = int(round(self.p["box_margin"] * (ys.max() - ys.min() + 1)))
            nx0, ny0 = max(x0, x0 + int(xs.min()) - mx), max(y0, y0 + int(ys.min()) - my)
            nx1, ny1 = min(x0 + bw, x0 + int(xs.max()) + 1 + mx), min(y0 + bh, y0 + int(ys.max()) + 1 + my)
            x0, y0, bw, bh = box = (int(nx0), int(ny0), int(nx1 - nx0), int(ny1 - ny0))
        # the template: the frog's clearly still pixels (a stricter cut than finding uses, so the quiet background
        # round the frog does not join it and hold the match at the frog's old place once it has gone)
        sd = _flicker_free(stack[:, y0:y0 + bh, x0:x0 + bw]).std(axis=0)
        sd_all = _flicker_free(stack, dm).std(axis=0)
        if dm is not None:
            sd = np.where(dm[y0:y0 + bh, x0:x0 + bw], 1e6, sd)
        frac = self.p["still_frac"] if dm is None else self.p["still_frac_drum"]
        mask = frog_mask(sd < max(3.0, frac * float(np.percentile(sd_all, 75))))
        for cut in (0.6 * thr, thr):
            if mask.mean() >= self.p["min_mask_frac"]:
                break
            mask = frog_mask(std[y0:y0 + bh, x0:x0 + bw] < cut)
        if mask.mean() < self.p["min_mask_frac"] or mask.sum() < 30:
            self.state, self.note = "no frog", "nothing still inside the box: is the frog in it?"
            self.buf.clear()
            return
        region = stack[:, y0:y0 + bh, x0:x0 + bw]
        T = _flicker_free(region).mean(axis=0)
        self.box, self.box_source = box, src
        self.T, self.M = T, mask
        self._norm_template()
        self.pos0 = self.pos = (float(x0), float(y0))
        k = self.k()
        self.thr = max(self.p["disp_min_px"] * k, self.p["disp_frac"] * min(bw, bh))
        self.frog_px = max(4.0, 0.5 * (bw + bh) / (1.0 + 2.0 * self.p["box_margin"]))
        scores = [self._ncc_at(f, x0, y0) for f in self.buf]
        self.base_score = float(np.median(scores))
        self.lost_thr = min(self.p["lost_score"], 0.5 * self.base_score)
        self.state = "tracking"
        self.note = "tracking the frog (%s box)" % src
        self.buf.clear()

    def _norm_template(self):
        tm = self.T[self.M]
        self.tn = ((tm - tm.mean()) / (tm.std() + 1e-6)).astype(np.float32)

    def _ncc_at(self, frame, x, y):
        bh, bw = self.T.shape
        x, y = int(round(x)), int(round(y))
        if x < 0 or y < 0 or y + bh > frame.shape[0] or x + bw > frame.shape[1]:
            return 0.0
        p = frame[y:y + bh, x:x + bw][self.M]
        sd = p.std()
        return float(np.dot(p - p.mean(), self.tn) / (len(p) * sd)) if sd > 1e-6 else 0.0

    def _ncc_map(self, frame, xa, xb, ya, yb, M, tn):
        bh, bw = M.shape
        win = frame[ya:yb + bh, xa:xb + bw]
        views = np.lib.stride_tricks.sliding_window_view(win, (bh, bw))      # (ny, nx, bh, bw)
        P = views[:, :, M]                                                   # (ny, nx, n)
        n = P.shape[-1]
        sd = P.std(axis=-1)
        ncc = (P @ tn) / (n * np.maximum(sd, 1e-6))
        ncc[sd < 1e-6] = 0.0
        return ncc

    def _track(self, frame, depth=0):
        bh, bw = self.T.shape
        H, W = frame.shape
        # a fast slide moves far between two frames: the search reaches further for a bigger frog (a sliding frog
        # moves in frog sizes, not in pixels) and for a frog that is already moving
        dt = (1.0 / 30.0) * self.p["every"]
        base = max(self.p["search_px"] * self.k(), 0.25 * (self.frog_px or 0.0)) + math.hypot(*self.vel) * dt
        r = int(math.ceil(min(base, 32.0 * self.k()) * (3 if self.after_gap else 1)))
        self.after_gap = False
        cx, cy = int(round(self.pos[0])), int(round(self.pos[1]))
        xa, xb = max(0, cx - r), min(W - bw, cx + r)
        ya, yb = max(0, cy - r), min(H - bh, cy + r)
        if xb < xa or yb < ya:
            return math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1]), 0.0
        ncc = self._ncc_map(frame, xa, xb, ya, yb, self.M, self.tn)
        # of nearly equal matches take the nearest (a plain patch or a repeated texture must not make it jump)
        gy, gx = np.mgrid[ya:yb + 1, xa:xb + 1]
        pen = 0.04 * ((gx - self.pos[0]) ** 2 + (gy - self.pos[1]) ** 2) / float(max(r, 1) ** 2)
        iy, ix = np.unravel_index(int(np.argmax(ncc - pen)), ncc.shape)
        best = float(ncc[iy, ix])
        d_home = math.hypot(xa + ix - self.pos0[0], ya + iy - self.pos0[1])
        if best < 0.75 and self.thr and d_home < 0.5 * self.thr and depth < 3 and abs(self.turned) < 1.2:
            # the frog may be turning on the spot: try the template turned a little each way
            for ang in (0.12, -0.12):
                T2, M2 = _rotate_template(self.T, self.M, ang)
                if M2.sum() < 30:
                    continue
                tm = T2[M2]
                tn2 = ((tm - tm.mean()) / (tm.std() + 1e-6)).astype(np.float32)
                x0r, x1r = max(xa, xa + ix - 3), min(xb, xa + ix + 3)
                y0r, y1r = max(ya, ya + iy - 3), min(yb, ya + iy + 3)
                n2 = self._ncc_map(frame, x0r, x1r, y0r, y1r, M2, tn2)
                jy, jx = np.unravel_index(int(np.argmax(n2)), n2.shape)
                if float(n2[jy, jx]) > best + 0.06:
                    self.T, self.M, self.tn = T2, M2, tn2
                    self.turned += ang
                    return self._track(frame, depth + 1)
        fx, fy = float(ix), float(iy)
        if 0 < ix < ncc.shape[1] - 1:        # sub-pixel: parabola through the peak and its neighbours
            a, b, c = ncc[iy, ix - 1], ncc[iy, ix], ncc[iy, ix + 1]
            d = a - 2 * b + c
            if d < 0:
                fx += 0.5 * (a - c) / d
        if 0 < iy < ncc.shape[0] - 1:
            a, b, c = ncc[iy - 1, ix], ncc[iy, ix], ncc[iy + 1, ix]
            d = a - 2 * b + c
            if d < 0:
                fy += 0.5 * (a - c) / d
        if best >= self.lost_thr:
            self.pos = (xa + fx, ya + fy)
            # follow slow changes of the frog's look (posture, turning on the spot, light): quickly while it is at
            # its place and not moving fast, slowly otherwise; never while it is sliding
            d_ = math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1])
            slow = math.hypot(*self.vel) < 0.3 * self.p["slip_speed"] * (self.frog_px or 1.0)
            a_ = None
            if self.thr and best > 0.8 and d_ < 0.3 * self.thr:
                a_ = self.p["template_alpha"]
            elif self.thr and best > 0.55 and d_ < 0.35 * self.thr and slow:
                a_ = 0.08                    # turning on the spot or changing posture: follow it
            if a_:
                patch = frame[ya + iy:ya + iy + bh, xa + ix:xa + ix + bw]
                pm = patch[self.M].mean()
                self.T = (1 - a_) * self.T + a_ * (patch * (self.T[self.M].mean() / max(pm, 1.0)))
                self._norm_template()
        disp = math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1])
        return disp, best

    def _decide(self, disp, score, t, seq):
        """Fire on a whole-body slip, not on the frog's own steps and turns. A slip is fast (the frog is thrown
        outwards at several body lengths per second within a frame or two) or big; a step or a turn is slow and
        short, and the frog sits still afterwards, so it is locked on again at its new place and pose."""
        if self.fired is not None:
            return False
        self.hist.append((t, self.pos[0], self.pos[1], score))
        size = self.frog_px or 1.0
        # speed over two frames (quick) and over three frames (steadier: one-frame differences of a small frog are
        # mostly match noise)
        def vel(n):
            if len(self.hist) > n and self.hist[-1][0] > self.hist[-1 - n][0]:
                (t0, x0, y0, _), (t1, x1, y1, _) = self.hist[-1 - n], self.hist[-1]
                return (x1 - x0) / (t1 - t0), (y1 - y0) / (t1 - t0)
            return 0.0, 0.0
        vx, vy = vel(2)
        if score >= self.lost_thr:
            self.vel = (vx, vy)
        speed = math.hypot(vx, vy) / size                                     # frog sizes per second
        speed3 = math.hypot(*vel(3)) / size if len(self.hist) > 3 else speed
        fast = speed3 >= self.p["slip_speed"]
        if disp > 0.35 * self.thr:
            self.peak_speed = max(self.peak_speed, speed3 if score >= self.lost_thr else 0.0)
        else:
            self.peak_speed = 0.0
        self.over = self.over + 1 if disp > self.thr else 0
        self.low = self.low + 1 if score < self.lost_thr else 0
        prev = self._disp_at(-2) if len(self.hist) >= 2 else 0.0
        reason = None
        h = self.hist
        # fast moves seen with a good match (a poor match that jumps is not a frog moving)
        good = score >= max(0.5, (self.base_score or 1.0) - 0.3)
        self.recent_speed.append(speed3 if good else 0.0)
        self.dim = self.dim + 1 if score < (self.base_score or 1.0) - 0.22 else 0
        if self.over >= 1 and speed >= 1.5 * self.p["slip_speed"] and score >= 0.6 and \
                (prev > 0.3 * self.thr or disp > 1.5 * self.thr):
            reason = "moved"                                  # thrown off: very fast, clearly the frog
        elif self.over >= 1 and fast and score >= 0.5 and \
                (self.over >= self.p["confirm_frames"] or prev > 0.5 * self.thr):
            reason = "moved"
        elif len(h) >= 3 and prev > self.thr and h[-2][3] >= 0.6 and disp < 0.5 * self.thr and \
                score < min(h[-2][3], h[-3][3]) - 0.05 and self.peak_speed >= self.p["slip_speed"]:
            reason = "left the box"                           # it went too fast to follow; only its old place matches
        elif disp > self.p["big_move"] * self.thr and self.over >= self.p["confirm_frames"]:
            reason = "moved"
        elif self.dim >= 2 and max(self.recent_speed) >= self.p["slip_speed"] and disp > 0.5 * self.thr:
            reason = "left the box"                           # moved fast and no longer looks like the frog
        elif len(h) >= 4 and sorted(x[3] for x in list(h)[-4:])[1] < min(0.55, (self.base_score or 1.0) - 0.3) \
                and (self.base_score or 0.0) >= 0.8:
            reason = "left the box"                           # gone (pulled off the wall): nothing like it is there
        elif self.low >= self.p["lost_frames"] or (self.low >= 2 and (self.peak_speed >= self.p["slip_speed"] or
                                                                    prev > self.thr)):
            reason = "left the box"
        if reason is None:
            self._maybe_relock(disp, t)
            return False
        onset_i = self._onset_index()
        row = self.trace[onset_i] if onset_i is not None and onset_i < len(self.trace) else None
        onset_t, onset_seq = (row[0], row[1]) if row else (t, seq)
        if onset_i is None or onset_i >= len(self.trace):
            onset_t, onset_seq = t, seq
        k = self.k()
        self.fired = {"reason": reason, "fire_t": round(t, 3), "fire_seq": seq, "onset_t": onset_t,
                      "onset_seq": onset_seq, "disp_px": round(disp / k, 2), "score": round(score, 3),
                      "thr_px": round(self.thr / k, 2), "speed": round(speed, 2)}
        self.state = "fired"
        self.note = "SLIP DETECTED: frog %s" % reason
        return True

    def _maybe_relock(self, disp, t):
        """The frog stepped, turned or shifted and now sits still again (its position has not changed for
        settle_s, it never moved fast): take its new place and its new look as the reference."""
        n = max(6, int(round(self.p["settle_s"] * 30.0 / self.p["every"])))
        if len(self.hist) < n or len(self.recent) < n:
            return
        last = list(self.hist)[-n:]
        if last[-1][0] - last[0][0] < 0.8 * self.p["settle_s"]:
            return
        xs = [h[1] for h in last]
        ys = [h[2] for h in last]
        sc = sorted(h[3] for h in last)
        steady = max(xs) - min(xs) < 0.3 * self.thr and max(ys) - min(ys) < 0.3 * self.thr and sc[0] >= self.lost_thr
        if not steady or self.peak_speed >= self.p["slip_speed"]:
            return
        degraded = sc[len(sc) // 2] < (self.base_score or 1.0) - 0.15
        if disp < 0.35 * self.thr and not degraded:
            return
        stack = np.stack(list(self.recent)[-n:])
        bh, bw = self.T.shape
        x0, y0 = int(round(self.pos[0])), int(round(self.pos[1]))
        H, W = stack.shape[1:]
        if x0 < 0 or y0 < 0 or x0 + bw > W or y0 + bh > H:
            return
        std, thr, dm = still_with_drum(self.p, stack)
        mask = frog_mask(std[y0:y0 + bh, x0:x0 + bw] < 0.6 * thr)
        if mask.mean() < self.p["min_mask_frac"]:
            mask = frog_mask(std[y0:y0 + bh, x0:x0 + bw] < thr)
        if mask.mean() < self.p["min_mask_frac"] or mask.sum() < 30:
            return
        k = self.k()
        self.moves.append((round(t, 3), round((self.pos[0] - self.pos0[0]) / k, 2),
                           round((self.pos[1] - self.pos0[1]) / k, 2)))
        self.T = _flicker_free(stack[:, y0:y0 + bh, x0:x0 + bw]).mean(axis=0)
        self.M = mask
        self._norm_template()
        self.pos0 = self.pos = (float(x0), float(y0))
        self.peak_speed = 0.0
        self.over = self.low = 0
        self.hist.clear()
        self.note = "tracking the frog (%s box, locked again after it moved by itself)" % self.box_source

    def _disp_at(self, i):
        """Displacement from the frog's place at hist[i]."""
        _, x, y, _ = self.hist[i]
        return math.hypot(x - self.pos0[0], y - self.pos0[1])

    def _onset_index(self):
        """Index into trace (the current frame is not appended yet) of the first frame of the slip: walking back
        from now, the frame after the last one where the frog was still at its place and well matched."""
        lim = 0.25 * self.thr
        i = len(self.trace)            # the current frame
        j = i - 1
        while j >= 0:
            d, s = self.trace[j][2], self.trace[j][3]
            if d is None:
                break
            if d <= lim and s is not None and s >= self.lost_thr:
                break
            j -= 1
        return j + 1

    # ----- reporting -----
    def health(self):
        pm = list(self.proc_ms)
        return {"state": self.state, "note": self.note, "frames": self.n_in, "analysed": self.n_done,
                "proc_ms_mean": round(sum(pm) / len(pm), 2) if pm else None,
                "proc_ms_max": round(max(pm), 2) if pm else None,
                "thr_px": None if self.thr is None else round(self.thr / self.k(), 2),
                "box": self.box_norm() if self.box else (self.op_box if self.op_box else None),
                "box_source": self.box_source or ("operator" if self.op_box else None),
                "gaps": len(self.gaps)}

    def summary(self, t_offset=0.0):
        """Everything worth keeping with the trial: settings, box, the fire, and the per-frame trace."""
        k = self.k()
        rows = [[round(r[0] - t_offset, 3), r[1], None if r[2] is None else round(r[2] / k, 2), r[3]]
                for r in self.trace]
        pm = list(self.proc_ms)
        fired = dict(self.fired) if self.fired else None
        if fired:
            for key in ("fire_t", "onset_t"):
                fired[key] = round(fired[key] - t_offset, 3)
        return {"version": VERSION, "params": dict(self.p), "box": self.box_norm(), "box_source": self.box_source,
                "work_size": None if self.size is None else [self.size[1], self.size[0]],
                "thr_px": None if self.thr is None else round(self.thr / k, 2),
                "base_score": None if self.base_score is None else round(self.base_score, 3),
                "lost_score_used": None if self.lost_thr is None else round(self.lost_thr, 3),
                "fired": fired, "frames": self.n_in, "analysed": self.n_done,
                "proc_ms_mean": round(sum(pm) / len(pm), 2) if pm else None,
                "proc_ms_p95": round(sorted(pm)[int(0.95 * (len(pm) - 1))], 2) if pm else None,
                "video_gaps": [[round(a - t_offset, 3), round(b - t_offset, 3)] for a, b in self.gaps],
                "trace": {"columns": ["t_s", "frame", "disp_px", "score"], "rows": rows}}


# ---------------------------------------------------------------------------------------------------------------
# H.264: Annex-B splitting, the hub's framed relay stream, and decoding with PyAV
# ---------------------------------------------------------------------------------------------------------------
def split_nals(buf):
    """Annex-B bytes -> (complete NAL units with start codes, unfinished rest). Same rule as the camera hub."""
    starts = []
    i = buf.find(b"\x00\x00\x01")
    while i >= 0:
        starts.append(i - 1 if i > 0 and buf[i - 1] == 0 else i)
        i = buf.find(b"\x00\x00\x01", i + 3)
    if not starts:
        return [], bytes(buf[-3:])
    return [bytes(buf[starts[k]:starts[k + 1]]) for k in range(len(starts) - 1)], bytes(buf[starts[-1]:])


def nal_type(nal):
    k = 4 if nal[:4] == b"\x00\x00\x00\x01" else 3
    if len(nal) <= k:
        return -1, False
    t = nal[k] & 0x1F
    return t, t in (1, 5) and len(nal) > k + 1 and bool(nal[k + 1] & 0x80)


def pictures(nals):
    """Group NAL units into pictures: (payload bytes, keyframe). Parameter sets ride with the next slice."""
    pend, key = [], False
    for nal in nals:
        t, first = nal_type(nal)
        if t in (1, 5) and first and any(nal_type(x)[0] in (1, 5) for x in pend):
            yield b"".join(pend), key
            pend, key = [], False
        pend.append(nal)
        key = key or t in (5, 7)
    if pend:
        yield b"".join(pend), key


# The camera hub's /stream.h264: a sequence of packets, each one picture: 25 byte header then Annex-B bytes.
FRG_MAGIC = b"FRGP"
FRG_HEAD = struct.Struct("<4sIdQB")       # magic, payload length, hub wall clock (s), hub frame number, flags
FRG_KEY = 1                               # flags: picture starts with SPS / IDR
FRG_KEEPALIVE = 4                         # empty packet sent when the camera is silent


def frg_pack(payload, epoch, seq, flags):
    return FRG_HEAD.pack(FRG_MAGIC, len(payload), float(epoch), int(seq), int(flags)) + payload


def frg_read(stream):
    """Packets from a file-like object: yields (payload, epoch, seq, flags) until the stream ends."""
    while True:
        head = _read_exact(stream, FRG_HEAD.size)
        if head is None:
            return
        magic, n, epoch, seq, flags = FRG_HEAD.unpack(head)
        if magic != FRG_MAGIC:
            raise ValueError("not a froggy camera stream")
        payload = _read_exact(stream, n) if n else b""
        if payload is None:
            return
        yield payload, epoch, seq, flags


def _read_exact(stream, n):
    out = b""
    while len(out) < n:
        chunk = stream.read(n - len(out))
        if not chunk:
            return None
        out += chunk
    return out


class H264Decoder:
    """One picture in, its grey camera picture out (no frame delay: baseline H.264 has no B-frames and the
    decoder runs without frame threading). After a hole in the stream it waits for the next keyframe, so a
    dropout shows as missing frames, never as smeared garbage that could look like a moving frog."""

    def __init__(self, gap_s=0.25, chroma=False):
        import av
        self.av = av
        # chroma=True (the app, for the Presence detector and its colour picture): every decoded picture's colour
        # planes are kept too, in self.chroma_out (aligned with decode()'s list: (U, V) uint8, camera orientation,
        # half size). The grey pictures, and so the slip detector, are exactly the same either way.
        self.chroma = chroma
        self.chroma_out = []
        self.ctx = av.CodecContext.create("h264", "r")
        self.ctx.thread_type = "SLICE"
        try:
            self.ctx.flags |= getattr(av.codec.context.Flags, "low_delay", 0) or 0
        except Exception:
            pass
        self.gap_s = gap_s
        self.synced = False
        self.last_seq = self.last_t = None
        self.dropped = 0
        self.errors = 0

    def decode(self, payload, t, seq, key):
        """Returns a list of (grey uint8 H x W in camera orientation, t, seq)."""
        hole = (self.last_seq is not None and seq is not None and seq != self.last_seq + 1) or \
               (self.last_t is not None and t - self.last_t > self.gap_s)
        self.last_seq, self.last_t = seq, t
        if hole:
            self.synced = False
        if not self.synced:
            if not key:
                self.dropped += 1
                return []
            self.synced = True
        try:
            frames = self.ctx.decode(self.av.Packet(payload))
        except Exception:
            self.errors += 1
            self.synced = False
            return []
        out = []
        self.chroma_out = []
        for f in frames:
            out.append((grey_of(f), t, seq))
            if self.chroma:
                self.chroma_out.append(chroma_of(f))
        return out


def chroma_of(frame):
    """The two colour planes (U, V) of a decoded 4:2:0 PyAV frame as uint8 arrays (half size, no conversion), or
    None for a picture without them."""
    if len(frame.planes) < 3:
        return None
    out = []
    for k in (1, 2):
        pl = frame.planes[k]
        h, w = (frame.height + 1) // 2, (frame.width + 1) // 2
        out.append(np.frombuffer(pl, np.uint8).reshape(-1, pl.line_size)[:h, :w])
    return out[0], out[1]


def grey_of(frame):
    """The luma plane of a decoded PyAV frame as an H x W uint8 array (no colour conversion)."""
    pl = frame.planes[0]
    a = np.frombuffer(pl, np.uint8).reshape(frame.height, pl.line_size)
    return a[:, :frame.width]


def file_pictures(path, fps=30.0, timing=None):
    """Pictures of a recorded video: (payload Annex-B, t, seq, keyframe). Raw .h264 is split like the hub does; an
    MP4 (the hub's trial videos) is converted back to Annex-B by stream copy. Times are frame number / fps unless a
    timing sidecar gives [seq, t] per picture (the synthetic clips use that to script dropouts)."""
    times = None
    if timing:
        times = [(int(s), float(t)) for s, t in timing]
    if path.lower().endswith((".mp4", ".mov", ".m4v")):
        import av
        with av.open(path) as c:
            st = c.streams.video[0]
            rate = float(st.average_rate or fps or 30.0)
            fps = rate if not timing else fps
            bsf = av.BitStreamFilterContext("h264_mp4toannexb", st)
            n = 0
            for pkt in c.demux(st):
                for out in bsf.filter(pkt):
                    data = bytes(out)
                    nals, rest = split_nals(data + b"\x00\x00\x01")
                    key = any(nal_type(x)[0] in (5, 7) for x in nals) or bool(out.is_keyframe)
                    s, t = times[n] if times and n < len(times) else (n, n / fps)
                    yield data, t, s, key
                    n += 1
        return
    with open(path, "rb") as f:
        data = f.read()
    nals, rest = split_nals(data + b"\x00\x00\x01")
    for n, (payload, key) in enumerate(pictures(nals)):
        s, t = times[n] if times and n < len(times) else (n, n / fps)
        yield payload, t, s, key


def run_file(path, params=None, box=None, fps=30.0, timing=None, on_frame=None):
    """Replay one recorded video through the exact live code path: pictures -> H264Decoder -> prepare ->
    SlipDetector. Returns the detector (its .fired, .trace and .summary())."""
    p = merge_params(params)
    det = SlipDetector(p, box)
    dec = H264Decoder(p["gap_s"])
    for payload, t, seq, key in file_pictures(path, fps, timing):
        for grey, ft, fseq in dec.decode(payload, t, seq, key):
            r = det.process(prepare(grey, p["scale"], p["rotate"]), ft, fseq)
            if on_frame:
                on_frame(r, ft, fseq, det)
    det.decoder_dropped = dec.dropped
    return det


def load_sidecar(path):
    """<clip>.json next to a synthetic clip: truth and timing."""
    j = os.path.splitext(path)[0] + ".json"
    if os.path.exists(j):
        with open(j) as f:
            return json.load(f)
    return None
