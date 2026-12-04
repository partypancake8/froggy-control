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

VERSION = "1.0.0"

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
    "min_mask_frac": 0.20,    # at least this fraction of the box must be still frog pixels to lock on
    "search_px": 8.0,         # how far the frog may move between two analysed frames (reference pixels)
    "gap_s": 0.25,            # no frame for this long = the video dropped out (never a slip by itself)
    "template_alpha": 0.02,   # slow template update while the frog sits still (posture, lighting drift)
    "box_margin": 0.15,       # an automatic box is the still region plus this margin on each side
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
}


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
def _flicker_free(stack):
    """Divide out each frame's overall brightness (flicker, auto exposure) before looking at change over time."""
    m = stack.reshape(stack.shape[0], -1).mean(axis=1)
    m = np.where(m < 1.0, 1.0, m)
    return stack * (m.mean() / m)[:, None, None]


def still_map(stack, still_frac):
    """(std over time, threshold): pixels with std below the threshold are still."""
    s = _flicker_free(stack).std(axis=0)
    ref = float(np.percentile(s, 75))
    return s, max(3.0, still_frac * ref)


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


def find_frog(stack, params=None):
    """Propose the frog box from frames of a turning drum. stack: (N, H, W) float32 working pictures.
    Returns (box in working pixels or None, details dict)."""
    p = merge_params(params) if params is None or "scale" not in params else params
    n, H, W = stack.shape
    f = 2 if W >= 200 else 1                      # find on a half-size picture: fast and smooths noise
    small = stack[:, :H // f * f, :W // f * f].reshape(n, H // f, f, W // f, f).mean(axis=(2, 4))
    std, thr = still_map(small, p["still_frac"])
    mean = small.mean(axis=0)
    still = _open(std < thr, 1)
    h, w = still.shape
    cands = []
    for area, ys, xs in _components(still):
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
        if why is None:
            # the frog looks the same at the start and the end of the window; background near the drum axis only
            # moves slowly, so it can pass the stillness test, but it has turned by the end of the window
            q = max(2, n // 6)
            a0 = small[:q, ys, xs].mean(axis=0)
            sim = min(_ncc(a0, small[n // 2 - q // 2:n // 2 - q // 2 + q, ys, xs].mean(axis=0)),
                      _ncc(a0, small[-q:, ys, xs].mean(axis=0)))
            med = float(np.median(std[ys, xs]))
            if med > 0.5 * thr:
                why = "only partly still (slow background near the drum axis)"
            elif sim < 0.6:
                why = "turns over time (background near the drum axis)"
        cands.append({"area": int(area), "box": [int(x0), int(y0), int(bw), int(bh)], "contrast": round(contrast, 1),
                      "texture": round(texture, 1),
                      "median_change": round(float(np.median(std[ys, xs])), 2), "rejected": why})
    ok = [c for c in cands if c["rejected"] is None]
    details = {"candidates": sorted(cands, key=lambda c: -c["area"])[:8], "still_threshold": round(thr, 2)}
    if not ok:
        return None, details
    best = max(ok, key=lambda c: c["area"] * (1.0 + min(c["contrast"] + c["texture"], 60.0) / 30.0))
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
        std, thr = still_map(stack, self.p["still_frac"])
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
        mask = frog_mask(std[y0:y0 + bh, x0:x0 + bw] < thr)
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

    def _track(self, frame):
        bh, bw = self.T.shape
        H, W = frame.shape
        r = int(math.ceil(self.p["search_px"] * self.k() * (3 if self.after_gap else 1)))
        self.after_gap = False
        cx, cy = int(round(self.pos[0])), int(round(self.pos[1]))
        xa, xb = max(0, cx - r), min(W - bw, cx + r)
        ya, yb = max(0, cy - r), min(H - bh, cy + r)
        if xb < xa or yb < ya:
            return math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1]), 0.0
        win = frame[ya:yb + bh, xa:xb + bw]
        views = np.lib.stride_tricks.sliding_window_view(win, (bh, bw))      # (ny, nx, bh, bw)
        P = views[:, :, self.M]                                              # (ny, nx, n)
        n = P.shape[-1]
        sd = P.std(axis=-1)
        ncc = (P @ self.tn) / (n * np.maximum(sd, 1e-6))
        ncc[sd < 1e-6] = 0.0
        iy, ix = np.unravel_index(int(np.argmax(ncc)), ncc.shape)
        best = float(ncc[iy, ix])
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
            if best > 0.8 and self.thr and math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1]) < 0.3 * self.thr:
                a_ = self.p["template_alpha"]
                patch = frame[ya + iy:ya + iy + bh, xa + ix:xa + ix + bw]
                pm = patch[self.M].mean()
                self.T = (1 - a_) * self.T + a_ * (patch * (self.T[self.M].mean() / max(pm, 1.0)))
                self._norm_template()
        disp = math.hypot(self.pos[0] - self.pos0[0], self.pos[1] - self.pos0[1])
        return disp, best

    def _decide(self, disp, score, t, seq):
        if self.fired is not None:
            return False
        self.over = self.over + 1 if disp > self.thr else 0
        self.low = self.low + 1 if score < self.lost_thr else 0
        reason = None
        if self.over >= self.p["confirm_frames"]:
            reason = "moved"
        elif self.low >= self.p["lost_frames"]:
            reason = "left the box"
        if reason is None:
            return False
        onset_i = self._onset_index()
        row = self.trace[onset_i] if onset_i is not None and onset_i < len(self.trace) else None
        onset_t, onset_seq = (row[0], row[1]) if row else (t, seq)
        if onset_i is None or onset_i >= len(self.trace):
            onset_t, onset_seq = t, seq
        k = self.k()
        self.fired = {"reason": reason, "fire_t": round(t, 3), "fire_seq": seq, "onset_t": onset_t,
                      "onset_seq": onset_seq, "disp_px": round(disp / k, 2), "score": round(score, 3),
                      "thr_px": round(self.thr / k, 2)}
        self.state = "fired"
        self.note = "SLIP DETECTED: frog %s" % reason
        return True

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

    def __init__(self, gap_s=0.25):
        import av
        self.av = av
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
        for f in frames:
            out.append((grey_of(f), t, seq))
        return out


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
