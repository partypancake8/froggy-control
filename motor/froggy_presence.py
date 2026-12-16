#!/usr/bin/env python3
"""froggy_presence: is there an object sitting on the drum's top face? The Presence detector of the Froggy Detector app.

A second, general detector next to the frog slip detector (froggy_slip.py). It knows nothing about frogs: put any
small object on the top face (a toy frog, an eraser, a coin, a ball of tape), it says PRESENT with a box round it;
spin the drum; when the object has left, it says GONE (and the app, in Active, stops the drum like a slip stop).

How it decides (the camera turns with the drum, so an object on the top face stays still in the picture):
  1. While the drum stands still it keeps a picture of the EMPTY top face (the reference): taken once the picture
     has been steady for a moment, and again after every spin (the room behind the clear top is somewhere else then).
  2. An object put down is a compact patch that differs from that reference and stays put once the hand has gone.
     When it has been steady for `steady_s` it is locked on by itself (or at once with Lock on): its pixels are the
     template, its outline the mask, its box what the page draws. Lock on also re-arms after GONE.
  3. Every frame the template is looked for near where it was (it may creep a little; it is followed). A pixel
     "matches" when it is within `match_tol` grey levels of the template, after the picture's overall brightness is
     divided out (auto exposure, lamp flicker). PRESENT = at least `present_frac` of the object's pixels match.
  4. GONE = the object has not been found for `confirm_s` (about 0.1 s, so one bad frame never stops the drum)
     while the drum is turning. With the drum stopped a missing object (a hand over it) never latches GONE; if it
     stays missing for `lost_s` the lock is dropped and the empty top is learnt again.
GONE stays latched until Lock on, the next trial, or (drum stopped, trial over) a new object put down.

Colour first (1.1.0, after the first real test with a 2 x 2 inch blue eraser): the camera looks up through the clear
top at ceiling lights, ducts and people, all of them nearly colourless, and their brightness changes all the time
(light streaks sweep, people walk by, the exposure moves). A coloured object is the one thing in the top window with
real colour, so when the picture's colour planes are given, a compact patch of saturated colour in the top window is
the object: it is locked on by its colour (hue and saturation, which brightness changes hardly move), found again
every frame by counting the pixels of that colour near its last place (the box follows them), and PRESENT means at
least `colour_present` of its locked pixel count is still there. No empty-top reference is needed, so an object
already on the top when the app starts is found too. A grey object (no colour) still works by brightness against the
empty top (steps 1 to 3); since brightness changes are what fooled the first version, such an object is only taken
by itself when `auto_lock_grey` is on, otherwise with Lock on.

Blue first (1.2.0, after the real camera at the bench): the demo object is a blue eraser, and Sawyer's rule is "it
should just look for that blue box". So when the colour planes are given, every frame is searched on its own for a
saturated BLUE blob of plausible size and shape (lit or backlit blue both count: the threshold follows the blob's own
blueness); nothing else is used for it: no picture of the room, no empty-top reference, no CAD top window (that window
does not match where the real ring sits). The box is the blob's own bounds (it hugs the eraser); an eraser cut by the
picture's edge gets a box round the visible part, with a note to move it into view. It is locked on at once, followed
every frame near its last place, and GONE latches when no such blob has been there for `confirm_s` while the drum
turns. Other colours and grey objects keep the older paths below but are only taken with Lock on.

Dependencies: numpy, and froggy_slip for the picture preparation and the drum mask. No OpenCV. Never touches the
network or the motor: the caller decides what GONE does (shadow: record, active: ask the machine to stop).
"""
from __future__ import annotations

import collections
import math
import time

import numpy as np

import froggy_slip as fs

VERSION = "1.3.0"
KIND = "presence"

# Pixel values are in "reference pixels" of a 320 x 240 working picture, as in froggy_slip.
DEFAULTS = {
    "scale": 2,               # 640 x 480 camera picture -> 320 x 240 working picture
    "rotate": 180,            # the drum camera hangs upside down; boxes are on the upright picture
    "region": "top",          # where objects are looked for: "top" = the top face's window (from the drum mask),
                              # "all" = the whole picture inside the lens circle
    "region_grow": 14.0,      # grow the top window by this many reference pixels (camera mounting tolerance: on
                              # the real camera the top's ring sits about 12 px lower than the CAD puts it)
    "diff_thr": 22.0,         # grey levels: a pixel differs from the empty reference (after brightness correction)
    "min_area_frac": 0.002,   # smallest object, fraction of the picture (about 150 reference pixels)
    "max_area_frac": 0.20,    # largest object
    "global_frac": 0.45,      # more than this fraction of the window changed: the view changed, not an object
    "steady_s": 0.8,          # picture steady this long before an object is accepted (the hand has gone)
    "steady_frac": 0.004,     # a frame is steady when less than this fraction of the window changed since the last
    "ref_s": 0.6,             # steady this long with the drum stopped before the empty top is (re)learnt
    "auto_lock": True,        # lock on a new object by itself once it is steady (Lock on does it at once)
    "match_tol": 16.0,        # grey levels: an object pixel matches its template ...
    "match_rel": 0.12,        # ... plus this fraction of the template's own brightness
    "present_frac": 0.6,      # fraction of matching object pixels: the object is there ...
    "ncc_min": 0.45,          # ... and its pattern still correlates this well with the template (textured objects)
    "tex_min": 5.0,           # an object whose template varies less than this (grey levels) is judged by match only
    "search_px": 6.0,         # how far the object may move between two frames and still be followed
    "confirm_s": 0.1,         # object missing this long while the drum turns -> GONE
    "lost_s": 3.0,            # object missing this long with the drum stopped -> the lock is dropped
    "gap_s": 0.25,            # no frame for this long = the video dropped out (missing time is not counted)
    "motion_min": 3.0,        # picture change (grey levels) meaning the drum turns, when the machine's speed is not known
    "box_margin": 0.12,       # the box drawn is the object's outline plus this margin on each side
    # colour (used when the app gives the picture's colour planes)
    "colour": True,           # look for coloured objects by their colour first
    "sat_min": 15.0,          # colour strength (chroma distance from grey, 0..128) of an object pixel; the real
                              # top window's background is under 13 for 99 % of pixels, the blue eraser about 30
    "hue_tol_deg": 30.0,      # a pixel is the object's colour when its hue is within this many degrees ...
    "sat_rel": 0.45,          # ... and its colour strength at least this fraction of the object's
    "colour_present": 0.35,   # PRESENT: at least this fraction of the locked object's colour pixels are found
    "auto_lock_grey": False,  # lock on a grey (colourless) object by itself; off: grey objects need Lock on
    "dark_only": True,        # a grey object must be DARKER than the empty top (seen from below against the lit
                              # ceiling); brighter changes (light streaks, reflections) never count
    "edge_px": 1.0,           # an object whose outline touches the picture's edge is partly out of view: not locked
    # blue (1.2.0): the demo eraser, found in every frame by its colour alone
    "blue": True,             # look for a blue object first (no room picture, no top window)
    "blue_floor": 8.0,        # blueness (chroma along blue, 0..128) a pixel needs at least; measured: lit eraser
                              # about 28, backlit about 15, the empty top and the room under 8 nearly everywhere
    "blue_rel": 0.45,         # ... and at least this fraction of the bluest pixels' blueness (lit or backlit)
    "blue_min": 11.0,         # a blob's mean blueness must reach this
    "blue_min_area": 0.009,   # smallest blob, fraction of the picture (the whole eraser is about 0.035)
    "blue_max_area": 0.25,    # largest blob
    "blue_fill": 0.4,         # blob area / its box area at least this (a compact patch, not a streak or a rim)
    "blue_aspect": 2.2,       # box sides no more uneven than this (the eraser is square, a laptop edge is not)
    "blue_present": 0.3,      # followed blob must keep at least this fraction of its locked area
    "blue_half": 0.016,       # a blob cut by the picture's edge and smaller than this (fraction of the picture,
                              # about half the eraser) is less than half in view: the note asks to move it
    "blue_margin": 0.0,       # the box drawn round a blue object: its bounds plus this margin on each side
    "blue_weak_rel": 1.0,     # hysteresis: other parts of the same object count down to this fraction of the
    "blue_weak_floor": 6.0,   # ... threshold (not below this), when joined to the strongly blue part, and
    "blue_dark_ratio": 0.22,  # ... dark parts whose blueness is at least this fraction of their brightness + 10
    "blue_reach": 0.3,        # ... within this fraction of its size
    "blue_full": 0.75,        # a followed blob this big (fraction of the object's full area) is a good view: the
                              # box is updated from it; smaller views (blur, a light streak, shadow) only prove
                              # presence and the box holds still
    "top_cx": 320.0,          # the top face as the real camera sees it (inside the dark ring), measured on real
    "top_cy": 70.0,           # frames: an ellipse in the upright 640 x 480 picture (centre, half axes). A blue blob
    "top_ax": 215.0,          # counts only when most of it is inside: the room below the ring (monitors, blue
    "top_ay": 172.0,          # things on desks) never does
    "blue_max_y": 140.0,      # mean brightness (0..255) of a blue blob at most this (glare with a blue cast is
                              # brighter; the real eraser measured 55 to 108, lit or backlit)
    "top_in": 0.7,            # fraction of the blob's pixels that must be inside the top face (else: the side)
    "side": True,             # also an object on the SIDE wall (seen outside the top face, through the wall)
    "side_fill": 0.35,        # side: seen at a slant through the curved wall, so any shape that is not a thin line
    "side_aspect": 3.5,
    "side_min": 30.0,         # side: mean blueness at least this to LOCK; measured: the eraser on the wall about
                              # 40 (clear tape; seen straight through the wall, close), blue things in the room 26
                              # or less. Once locked it is followed by its place staying blue (side_hold)
    "side_min_area": 0.015,   # side: blob at least this fraction of the picture (eraser on the wall about 0.04;
                              # the room's blue things 0.01 or less)
    "side_present": 0.5,      # side: a followed blob must keep this fraction of its locked area (blue tape left
                              # on the wall measured 0.28 of the eraser: never the frog)
    "side_hold": 0.55,        # side: still there while at least this fraction of its locked box is blue (the
                              # eraser keeps 0.82 to 0.88 while spinning; blue tape left behind 0.24 to 0.41) ...
    "side_hold_rel": 0.3,     # ... (at least this fraction of the blueness it was locked with)
    "side_lock_s": 0.3,       # side: taken only with the drum stopped and the blob in the same place this long;
                              # never newly taken while the drum turns
    "blue_turn_lock": 5,      # while the drum turns a NEW blue object is only taken after this many frames in a row
                              # in the same place (it rests on the top: it stays still in the picture; the room
                              # sweeps past)
    "blue_smooth": 0.25,      # box update weight per good frame while the drum turns (stopped: twice this)
    # dim-light tracking (2026-12-09 demo hall), all OFF in the lab defaults; the "demo-2026-12-09" preset turns them on
    "top_hold": 0.0,          # top, turning: still there while this fraction of its locked box is blue (0 = off) ...
    "top_hold_rel": 0.5,      # ... at least this fraction of its blueness at lock ...
    "top_hold_floor": 3.0,    # ... and at least this blueness
    "blue_track_cap": 0.0,    # while following: the pixel bar is at most this fraction of the blueness at lock (0 = off)
}

# Named settings sets. "lab" is the default: the values measured in the lab before demo day (the true original
# DEFAULTS above). "demo-2026-12-09" is what ran in the dim demo hall on 2026-12-09 (darker, people over the drum):
# lower blueness bars and the dim-light tracking. It is never the default; pick it with the app's presence_preset
# setting (settings.json) or FroggyDetector --presence-preset demo-2026-12-09.
DEFAULT_PRESET = "lab"
PRESETS = {
    "lab": {},
    "demo-2026-12-09": {"blue_floor": 6.0, "blue_min": 6.5, "side_min": 14.0, "top_hold": 0.5, "top_hold_rel": 0.5,
                        "top_hold_floor": 3.0, "blue_track_cap": 0.8},
}

PARAM_HELP = {
    "diff_thr": "grey levels a pixel must differ from the empty top to be part of an object",
    "steady_s": "seconds the picture must be steady before an object is locked on",
    "auto_lock": "lock on a new object by itself (Lock on always works)",
    "match_tol": "grey levels an object pixel may differ from its template and still match",
    "present_frac": "fraction of the object's pixels that must match for PRESENT (0..1)",
    "confirm_s": "seconds the object must be missing while the drum turns before GONE",
    "lost_s": "seconds missing with the drum stopped before the lock is dropped",
    "region": "top (the top face's window) or all",
    "sat_min": "colour strength (0..128) an object pixel needs to count as coloured",
    "colour_present": "fraction of a coloured object's pixels that must be found for PRESENT (0..1)",
    "auto_lock_grey": "lock on a grey object by itself (brightness only; off: press Lock on)",
    "dark_only": "a grey object must be darker than the empty top face (ignores light streaks)",
    "blue": "look for a blue object (the eraser) by its colour alone, in every frame",
    "blue_min": "mean blueness (0..128) a blue blob needs to count",
}


def prepare_uv(u, v, shape, rotate=180):
    """The camera's colour planes (U, V, uint8, camera orientation, any size) -> upright float32 (U - 128, V - 128)
    at the working picture's size (h, w). For the 640 x 480 camera and scale 2 the 4:2:0 planes already are 320 x 240.
    """
    h, w = int(shape[0]), int(shape[1])
    out = []
    for c in (u, v):
        c = np.asarray(c)
        if c.shape != (h, w):
            if c.shape[0] == 2 * h and c.shape[1] == 2 * w:
                c = c.reshape(h, 2, w, 2).mean(axis=(1, 3))
            else:
                yi = (np.arange(h) * c.shape[0] // h)
                xi = (np.arange(w) * c.shape[1] // w)
                c = c[yi][:, xi]
        c = c.astype(np.float32) - 128.0
        r = int(rotate) % 360
        if r == 180:
            c = c[::-1, ::-1]
        elif r == 90:
            c = np.rot90(c, -1)
        elif r == 270:
            c = np.rot90(c, 1)
        out.append(np.ascontiguousarray(c))
    return out[0], out[1]


def merge_params(over=None, preset=None):
    """DEFAULTS, then the named preset (PRESETS; None or "lab" = the lab defaults), then `over` key by key."""
    p = dict(DEFAULTS)
    name = preset or DEFAULT_PRESET
    if name not in PRESETS:
        raise KeyError("unknown presence preset %r (known: %s)" % (name, ", ".join(sorted(PRESETS))))
    p.update(PRESETS[name])
    for k, v in (over or {}).items():
        if k not in DEFAULTS:
            raise KeyError("unknown presence setting %r" % k)
        d = DEFAULTS[k]
        p[k] = (v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")) if isinstance(d, bool) \
            else type(d)(v)
    p["scale"] = int(p["scale"]) if int(p["scale"]) in (1, 2, 4) else 2
    if p["region"] not in ("top", "all"):
        p["region"] = "top"
    return p


def _grow(m, r):
    if r <= 0:
        return m
    h, w = m.shape
    pad = np.pad(m, r)
    g = m.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            g |= pad[r + dy:r + dy + h, r + dx:r + dx + w]
    return g


def top_window(p, shape):
    """Boolean (h, w) mask of where objects on the top face can be seen, at a working picture size: the part of the
    picture enclosed by the slotted top's ring (the drum mask's free region that holds the drum axis), grown a little;
    the whole lens circle when there is no drum mask or region is "all". Also returns the drum part mask or None."""
    h, w = int(shape[0]), int(shape[1])
    yy, xx = np.mgrid[0:h, 0:w]
    circle = np.hypot((xx + 0.5) * 640.0 / w - 320.0, (yy + 0.5) * 480.0 / h - 240.0) < 345.0
    dm = fs.drum_mask({"drum_mask": "auto", "drum_mask_grow": 0.0}, (h, w))
    if p["region"] == "all" or dm is None:
        return (circle & ~dm) if dm is not None else circle, dm
    free = ~dm
    ax, ay = int(fs.DEFAULTS["axis_x"] * (w - 1)), int(fs.DEFAULTS["axis_y"] * (h - 1))
    if not free[ay, ax]:
        return circle & free, dm
    # flood fill from the axis point through free pixels (numpy: repeated growth, bounded by the free region)
    win = np.zeros((h, w), bool)
    win[ay, ax] = True
    for _ in range(h + w):
        g = _grow(win, 1) & free
        if g.sum() == win.sum():
            break
        win = g
    r = int(round(p["region_grow"] * w / 320.0))
    return _grow(win, r) & circle, dm


class PresenceDetector:
    """Feed it upright working pictures (froggy_slip.prepare) with their times and whether the drum is turning.
    process() returns a dict; 'fire' is True on the one frame where GONE latches."""

    KIND = KIND

    def __init__(self, params=None):
        self.p = merge_params(params)
        self.size = None
        self.win = self.dm = None
        self.trace = []
        self.gaps = []
        self.proc_ms = collections.deque(maxlen=300)
        self.n_in = self.n_done = 0
        self.Y = self.fn = None
        self.reset()

    # ----- setup -----
    def reset(self):
        """Forget the reference and any lock (the next steady picture is learnt as the empty top)."""
        self.ref = None              # empty top (brightness corrected working picture)
        self.ref_gain = None
        self.ref_t = None
        self.spun = False            # the drum turned since the reference was taken
        self.prev = None
        self.steady_since = None
        self.last_t = None
        self.cand = None             # (mask, box px) of an object seen but not locked
        self.cand_since = None
        self.locked = False
        self.T = self.M = None       # template and mask (box sized)
        self.tex = 0.0
        self.box0 = None             # (x0, y0, w, h) working pixels at lock time
        self.off = (0, 0)            # where the object has moved since (followed)
        self.gain0 = None
        self.last_seen_t = self.last_seen_seq = None
        self.miss_since = None
        self.gone = False
        self.fired = None
        self.score = None
        self.turning = False
        self.state = "no object"
        self.note = "learning the empty top face: keep it clear and the drum still for a moment"
        self.lock_t = None
        self.want_lock = False
        self.cmode = False           # locked by colour (not by brightness)
        self.chue = None             # (U, V) unit vector of the object's colour, its strength, its pixel count
        self.csat = self.cn0 = None
        self.cue = None              # "colour" or "brightness": what the object was locked on by
        self.bcand, self.bcand_n = None, 0     # a blue blob seen while turning, and for how many frames
        self.scand, self.scand_t = None, None  # a blue blob on the side seen with the drum stopped, since when
        self.where = None                      # "top" or "side": where the locked blue object is
        self.bblue = None

    def new_trial(self):
        """A new trial starts: a latched GONE is cleared (the next object must be put down and locked on again);
        a locked object stays locked; the per-trial trace starts empty."""
        self.trace = []
        self.gaps = []
        self.n_in = self.n_done = 0
        self.proc_ms.clear()
        if self.gone:
            self._unlock("GONE cleared for the new trial: put the frog on the top face")
        self.fired = None

    def lock_now(self):
        """Lock on (the page's button): take the object now. Clears a latched GONE. The drum must be still; the
        lock happens on the next frame. Returns a short message."""
        if self.turning:
            raise RuntimeError("Lock on needs the drum stopped")
        self.want_lock = True
        return "locking on"

    # ----- helpers -----
    def k(self):
        return (self.size[1] / 320.0) if self.size else 1.0

    def _gain(self, frame):
        """Overall brightness of the frame: the median over the lens circle away from the top window (auto exposure
        and lamp flicker move it; a hand over the top face or the object does not). The drum mask is not used here:
        on the real camera it may not sit exactly where the CAD puts it. While the drum turns this is only a rough
        correction; the object match below fits its own brightness."""
        return max(4.0, float(frame[::4, ::4][self.gsel].mean()))

    def _px_box_norm(self, box):
        x0, y0, bw, bh = box
        H, W = self.size
        m = self.p["blue_margin"] if self.cue == "blue" else self.p["box_margin"]
        X0, Y0 = max(0.0, x0 - m * bw), max(0.0, y0 - m * bh)
        X1, Y1 = min(float(W), x0 + bw + m * bw), min(float(H), y0 + bh + m * bh)
        return [round(X0 / W, 4), round(Y0 / H, 4), round((X1 - X0) / W, 4), round((Y1 - Y0) / H, 4)]

    def box_norm(self):
        if self.size is None:
            return None
        if self.locked or self.gone:
            x0, y0, bw, bh = self.box0
            return self._px_box_norm((x0 + self.off[0], y0 + self.off[1], bw, bh))
        if self.cand is not None:
            return self._px_box_norm(self.cand[1])
        return None

    # ----- blue (the frame alone) -----
    def _blue_blobs(self, region=None, tracking=False, cap=None):
        """Compact saturated blue blobs in this frame (inside region (x0, y0, x1, y1) when given), biggest first:
        [dict(area, box (x0, y0, w, h) working px, blue)]. Uses only the frame's colour planes."""
        U, V = self.uv[0], self.uv[1]
        H, W = self.size
        X0, Y0, X1, Y1 = (0, 0, W, H) if region is None else region
        X0, Y0 = X0 // 2 * 2, Y0 // 2 * 2
        X1, Y1 = X0 + (X1 - X0) // 2 * 2, Y0 + (Y1 - Y0) // 2 * 2
        if X1 - X0 < 4 or Y1 - Y0 < 4:
            return []
        u, v = U[Y0:Y1, X0:X1], V[Y0:Y1, X0:X1]
        B = 0.85 * u - 0.53 * v - 0.5 * np.abs(0.53 * u + 0.85 * v)     # blueness: along blue, less any other hue
        lens = self.lens[Y0:Y1, X0:X1]
        p = self.p
        bl = B[lens]
        if bl.size == 0:
            return []
        peak = float(np.percentile(bl, 99.8 if region is None else 99.0))
        thr = max(p["blue_floor"], p["blue_rel"] * peak)
        if cap is not None:
            # following a locked frog: something much bluer passing near it (a person, a window) must not raise the
            # bar above the frog's own blueness at lock (demo preset only: blue_track_cap 0 = off)
            thr = max(p["blue_floor"], min(thr, cap))
        m = lens & (B >= thr)
        h, w = m.shape
        sm = m.reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3)) >= 0.5
        sm = fs._open(sm, 1)
        # hysteresis: the darker (shadowed, backlit) part of the same object is less blue; it is added when it joins
        # the strongly blue part, within a short reach of it
        wthr = max(p["blue_weak_floor"], p["blue_weak_rel"] * thr)
        wk = B >= wthr
        if self.Y is not None:
            # dark navy (the shadowed or backlit part) is weakly blue but strongly blue FOR ITS BRIGHTNESS; a bright
            # blurred edge or the grey ring shadow is not
            wk |= (B >= p["blue_weak_floor"]) & (B >= p["blue_dark_ratio"] * (self.Y[Y0:Y1, X0:X1] + 10.0))
        wm = (lens & wk).reshape(h // 2, 2, w // 2, 2).mean(axis=(1, 3)) >= 0.5
        N = float(H * W)
        out = []
        for _, ys, xs in fs._components(_grow(sm, 2)):
            keep = sm[ys, xs]
            ys, xs = ys[keep], xs[keep]
            area = 4 * int(keep.sum())
            if area < p["blue_min_area"] * N or area > p["blue_max_area"] * N:
                continue
            x0, x1, y0, y1 = 2 * int(xs.min()), 2 * int(xs.max()) + 2, 2 * int(ys.min()), 2 * int(ys.max()) + 2
            bw, bh = x1 - x0, y1 - y0
            where = "top" if self.topm[Y0 + 2 * ys, X0 + 2 * xs].mean() >= p["top_in"] else "side"
            if where == "side" and not p["side"]:
                continue                     # not on the top face: the room seen past it
            fill, asp = (p["blue_fill"], p["blue_aspect"]) if where == "top" else (p["side_fill"], p["side_aspect"])
            if where == "side" and not tracking and area < p["side_min_area"] * N:
                continue
            if area < fill * bw * bh or max(bw, bh) > asp * min(bw, bh):
                continue
            sub = m[y0:y1, x0:x1]
            blue = float(B[y0:y1, x0:x1][sub].mean()) if sub.any() else 0.0
            if blue < (p["blue_min"] if (where == "top" or tracking) else p["side_min"]):
                continue
            if self.Y is not None and float(self.Y[Y0:Y1, X0:X1][y0:y1, x0:x1][sub].mean()) > p["blue_max_y"]:
                continue                     # a bright glare with a blue cast (the eraser is mid-dark: under 110)
            reach = max(2, int(round(p["blue_reach"] * max(bw, bh) / 2.0)))
            cy0, cy1 = max(0, y0 // 2 - reach), min(h // 2, y1 // 2 + reach)
            cx0, cx1 = max(0, x0 // 2 - reach), min(w // 2, x1 // 2 + reach)
            cur = np.zeros((cy1 - cy0, cx1 - cx0), bool)
            cur[ys - cy0, xs - cx0] = True
            weak = wm[cy0:cy1, cx0:cx1] | cur
            for _ in range(reach):
                nxt = _grow(cur, 1) & weak
                if nxt.sum() == cur.sum():
                    break
                cur = nxt
            ey, ex = np.nonzero(cur)
            ex0, ex1 = 2 * (cx0 + int(ex.min())), 2 * (cx0 + int(ex.max())) + 2
            ey0, ey1 = 2 * (cy0 + int(ey.min())), 2 * (cy0 + int(ey.max())) + 2
            if max(ex1 - ex0, ey1 - ey0) <= asp * min(ex1 - ex0, ey1 - ey0):
                x0, x1, y0, y1 = ex0, ex1, ey0, ey1
            out.append({"area": area, "box": (X0 + x0, Y0 + y0, x1 - x0, y1 - y0), "blue": blue, "where": where})
        out.sort(key=lambda c: -c["area"])
        return out

    def _blue_note(self, c):
        H, W = self.size
        on = "on the side" if (self.where or c.get("where")) == "side" else "on the top"
        if self._cut_edge(c["box"]) and c["area"] < self.p["blue_half"] * H * W:
            return "blue frog %s, less than half in view: move it toward the middle" % on
        if self._cut_edge(c["box"]):
            return "blue frog locked on (%s, partly out of view): it is watched while the drum turns" % on
        return "blue frog locked on (%s): it is watched while the drum turns" % on

    def _lock_blue(self, c, t, seq, fn):
        self.box0 = c["box"]
        self.barea = c["area"]
        self.where = c.get("where", "top")
        self.bblue = c.get("blue", 0.0)
        x0, y0, bw, bh = c["box"]
        self.bref = [float(x0), float(y0), float(x0 + bw), float(y0 + bh)]
        x0, y0, bw, bh = c["box"]
        self.T = fn[y0:y0 + bh, x0:x0 + bw].copy()      # its brightness too: a blue that fades grey is followed
        self.M = np.ones_like(self.T, bool)
        self.tex = float(self.T.std())
        self.cmode, self.cue = True, "blue"
        self.chue = None
        self.off = (0, 0)
        self.locked, self.gone, self.fired = True, False, None
        self.cand = self.cand_since = None
        self.last_seen_t, self.last_seen_seq = t, seq
        self.miss_since = None
        self.lock_t = t
        self.state = "present"
        self.note = self._blue_note(c)

    def _blue_frac(self, rel=None, floor=None):
        """Fraction of the locked box that is still blue (at least side_hold_rel of the blueness it was locked with)."""
        U, V = self.uv[0], self.uv[1]
        x0, y0, x1, y1 = [int(round(v)) for v in self.bref]
        H, W = self.size
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(W, x1), min(H, y1)
        if x1 - x0 < 2 or y1 - y0 < 2:
            return 0.0
        u, v = U[y0:y1, x0:x1], V[y0:y1, x0:x1]
        B = 0.85 * u - 0.53 * v - 0.5 * np.abs(0.53 * u + 0.85 * v)
        thr = max(self.p["blue_floor"] if floor is None else floor,
                  (self.p["side_hold_rel"] if rel is None else rel) * (self.bblue or 0.0))
        return float((B >= thr).mean())

    def _track_blue(self):
        """The locked blue object near its last place: (found, score). The camera turns with the drum, so the object
        stays still in the picture: every frame only its presence is proven again (a blue blob overlapping its box);
        the box itself is updated, smoothly, only from good views and otherwise holds still. It never jumps to another
        blue thing while the drum turns; with the drum stopped it may follow the object when it is moved."""
        H, W = self.size
        p = self.p
        bx0, by0, bx1, by1 = self.bref
        bw, bh = bx1 - bx0, by1 - by0
        g = max(int(round(p["search_px"] * self.k())), int(0.5 * max(bw, bh)))
        cs = self._blue_blobs((max(0, int(bx0) - g), max(0, int(by0) - g), min(W, int(bx1) + g),
                               min(H, int(by1) + g)), tracking=self.where == "side",
                              cap=p["blue_track_cap"] * self.bblue if (p["blue_track_cap"] > 0 and self.bblue) else None)

        def ov(c):
            a0, b0, a1, b1 = c["box"][0], c["box"][1], c["box"][0] + c["box"][2], c["box"][1] + c["box"][3]
            return max(0.0, min(a1, bx1) - max(a0, bx0)) * max(0.0, min(b1, by1) - max(b0, by0))
        cs = [c2 for c2 in cs if c2["where"] == self.where or self.where == "top"]
        c = max(cs, key=ov) if cs else None
        if c is not None and self.where == "side" and self.turning:
            # on the side the object must stay put while the drum turns: anything that moves is the room sweeping
            ix = ov(c)
            if ix < 0.3 * (c["box"][2] * c["box"][3] + bw * bh - ix):
                c = None
        if self.where == "side" and (c is None or ov(c) <= 0 or
                                     c["area"] / float(max(1, self.barea)) < p["side_present"]):
            # on the side, seen through the clear wall with the room sweeping behind it: the blue may dim, blur or
            # be cut by a post; it is still there while enough of its locked place stays blue. Only when the blue
            # has really gone from there is it missing (then GONE after confirm_s)
            frac = self._blue_frac()
            if frac >= p["side_hold"]:
                self.box0 = (int(round(bx0)), int(round(by0)), int(round(bw)), int(round(bh)))
                return True, round(frac, 3)
            if self.turning:
                return False, round(frac, 3)
        if c is None or ov(c) <= 0:
            if not self.turning:
                # drum stopped: it may have been moved; take it where it is now if a full-size blob is there
                cs = [c2 for c2 in self._blue_blobs() if c2["area"] >= p["blue_full"] * self.barea and
                      c2["where"] == self.where]
                if cs:
                    c = cs[0]
                    x0, y0, w0, h0 = c["box"]
                    self.bref = [float(x0), float(y0), float(x0 + w0), float(y0 + h0)]
                    self.box0 = c["box"]
                    self.note = self._blue_note(c)
                    return True, min(1.0, round(c["area"] / float(max(1, self.barea)), 3))
            return False, 0.0
        score = min(1.0, c["area"] / float(max(1, self.barea)))
        if score < (p["blue_present"] if self.where != "side" else p["side_present"]) or \
                (self.where == "side" and c["area"] < 0.75 * p["side_min_area"] * H * W):
            # on the side: leftover tape or a corner peeking past a post is not the frog
            return False, round(score, 3)
        x0, y0, w0, h0 = c["box"]
        nb = [float(x0), float(y0), float(x0 + w0), float(y0 + h0)]
        ratio = (nb[2] - nb[0]) * (nb[3] - nb[1]) / max(1.0, bw * bh)
        out = max(bx0 - nb[0], nb[2] - bx1, by0 - nb[1], nb[3] - by1)
        if self.turning and ratio <= 1.25 and out > 0.08 * max(bw, bh):
            # part of it is now outside the box: it slid (on its way off the top); follow it at once. A view made
            # smaller by a light streak or blur stays inside the box and never moves it
            self.bref = [0.25 * o + 0.75 * n for o, n in zip(self.bref, nb)]
        elif c["area"] >= p["blue_full"] * self.barea:
            ix = max(0.0, min(nb[2], bx1) - max(nb[0], bx0)) * max(0.0, min(nb[3], by1) - max(nb[1], by0))
            jou = ix / max(1.0, (nb[2] - nb[0]) * (nb[3] - nb[1]) + bw * bh - ix)
            # drum stopped: the box is where the object is; turning: smoothed, but a real slide (the object
            # creeping off the top, a whole good view clearly elsewhere yet still overlapping) is followed at once
            ratio = (nb[2] - nb[0]) * (nb[3] - nb[1]) / max(1.0, bw * bh)
            if not self.turning:
                a = 1.0
            elif ratio > 1.25:
                a = 0.0                      # bigger than the object: a light's bloom joined it; the box holds
            elif jou < 0.7 and ratio >= 0.8:
                a = 0.75                     # the same size somewhere else: it slid; follow it
            else:
                a = p["blue_smooth"]
            self.bref = [(1.0 - a) * o + a * n for o, n in zip(self.bref, nb)]
            if not self._cut_edge(c["box"]):
                self.barea = max(0.9 * self.barea + 0.1 * c["area"], min(c["area"], 1.5 * self.barea)) \
                    if c["area"] > self.barea else 0.95 * self.barea + 0.05 * c["area"]
        self.box0 = (int(round(self.bref[0])), int(round(self.bref[1])), int(round(self.bref[2] - self.bref[0])),
                     int(round(self.bref[3] - self.bref[1])))
        if not self.turning and c["area"] >= p["blue_full"] * self.barea and self.fn is not None:
            x0, y0, w0, h0 = self.box0
            self.T = self.fn[y0:y0 + h0, x0:x0 + w0].copy()
            self.M = np.ones_like(self.T, bool)
            self.tex = float(self.T.std()) if self.T.size else 0.0
        self.note = self._blue_note(dict(c, box=self.box0, area=max(c["area"], int(self.barea))))
        return True, round(score, 3)

    def _candidates(self, fn):
        """Compact patches inside the window that differ from the empty reference: [(area, ys, xs)], biggest first,
        or None when most of the window changed (the view changed, not an object)."""
        if self.p["dark_only"]:
            # an object on the clear top is seen from below against the lit ceiling: darker than the empty top.
            # Light streaks and reflections that move or flare only ever make it brighter: not an object.
            d = (self.ref - fn) > self.p["diff_thr"]
        else:
            d = np.abs(fn - self.ref) > self.p["diff_thr"]
        d &= self.win
        nwin = max(1, int(self.win.sum()))
        if d.sum() > self.p["global_frac"] * nwin:
            return None
        h, w = d.shape
        f = 2 if w >= 200 else 1
        small = d[:h // f * f, :w // f * f].reshape(h // f, f, w // f, f).mean(axis=(1, 3)) >= 0.5
        small = fs._open(small, 1)
        out = []
        n = float(h * w) / (f * f)
        # parts of one object a few pixels apart (a dark band across a light eraser matches the background) are one
        # object: components of the mask grown by 2, keeping only the changed pixels of each
        for _, ys, xs in fs._components(_grow(small, 2)):
            keep = small[ys, xs]
            ys, xs = ys[keep], xs[keep]
            area = int(keep.sum())
            if not area:
                continue
            if area < self.p["min_area_frac"] * n or area > self.p["max_area_frac"] * n:
                continue
            bw, bh = xs.max() - xs.min() + 1, ys.max() - ys.min() + 1
            if area / float(bw * bh) < 0.25 or max(bw, bh) > 5 * min(bw, bh):
                continue                     # thin or ring shaped: an edge of the view, not an object
            out.append((area, ys, xs, f))
        out.sort(key=lambda c: -c[0])
        return out

    def _colour_candidates(self):
        """Compact patches of real colour inside the top window: [dict(area, box, u, v, sat)], biggest first."""
        U, V, S = self.uv
        p = self.p
        m = self.cwin & (S >= p["sat_min"])
        if not m.any():
            return []
        m = fs._open(m, 1)
        n = float(m.size)
        out = []
        for _, ys, xs in fs._components(_grow(m, 2)):
            keep = m[ys, xs]
            ys, xs = ys[keep], xs[keep]
            area = int(keep.sum())
            if area < p["min_area_frac"] * n or area > p["max_area_frac"] * n:
                continue
            u, v = float(U[ys, xs].mean()), float(V[ys, xs].mean())
            out.append({"area": area, "box": (int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1),
                                              int(ys.max() - ys.min() + 1)),
                        "u": u, "v": v, "sat": float(S[ys, xs].mean())})
        out.sort(key=lambda c: -c["area"])
        return out

    def _colour_mask(self, region=None):
        """Pixels of the locked object's colour (inside region (x0, y0, x1, y1) when given)."""
        U, V, S = self.uv
        p = self.p
        if region is not None:
            x0, y0, x1, y1 = region
            U, V, S = U[y0:y1, x0:x1], V[y0:y1, x0:x1], S[y0:y1, x0:x1]
        hu, hv = self.chue
        cos_ok = (U * hu + V * hv) >= math.cos(math.radians(p["hue_tol_deg"])) * S
        return cos_ok & (S >= max(0.6 * p["sat_min"], p["sat_rel"] * self.csat))

    def _cut_edge(self, box):
        """True when a box (x0, y0, w, h) touches the picture's edge: part of the object is out of view."""
        H, W = self.size
        e = self.p["edge_px"] * self.k()
        x0, y0, bw, bh = box
        return x0 <= e or y0 <= e or x0 + bw >= W - e or y0 + bh >= H - e

    def _lock_colour(self, c, t, seq, fn=None):
        n = math.hypot(c["u"], c["v"]) or 1.0
        self.chue = (c["u"] / n, c["v"] / n)
        self.csat = c["sat"]
        x0, y0, bw, bh = c["box"]
        self.cn0 = max(1, int(self._colour_mask((x0, y0, x0 + bw, y0 + bh)).sum()))
        self.box0 = c["box"]
        self.csize = (c["box"][2], c["box"][3])
        self.T = self.M = None
        self.tex = 0.0
        if fn is not None:
            # its brightness pattern too: when the light turns its colour grey (backlit by a ceiling lamp while the
            # drum turns) it is still found by brightness, so a colour that fades is never a false GONE
            m = self._colour_mask((x0, y0, x0 + bw, y0 + bh))
            if m.sum() >= 20:
                self.M = m
                self.T = fn[y0:y0 + bh, x0:x0 + bw].copy()
                self.tex = float(self.T[m].std())
        self.cmode, self.cue = True, "colour"
        self.off = (0, 0)
        self.locked, self.gone, self.fired = True, False, None
        self.cand = self.cand_since = None
        self.last_seen_t, self.last_seen_seq = t, seq
        self.miss_since = None
        self.lock_t = t
        self.state = "present"
        self.note = "frog locked on by its colour: it is watched while the drum turns"

    def _match_colour(self):
        """(found fraction of the locked colour pixels near the last place). Moves the box onto them."""
        H, W = self.size
        x0, y0, bw, bh = self.box0
        g = max(int(round(self.p["search_px"] * self.k())), int(0.5 * max(bw, bh)))
        X0, Y0, X1, Y1 = max(0, x0 - g), max(0, y0 - g), min(W, x0 + bw + g), min(H, y0 + bh + g)
        m = self._colour_mask((X0, Y0, X1, Y1))
        cnt = int(m.sum())
        frac = cnt / float(self.cn0)
        if frac >= self.p["colour_present"]:
            ys, xs = np.nonzero(m)
            # follow the object: the box keeps its locked size and moves to the middle of the object's colour
            # pixels (medians: a few stray pixels of a similar colour nearby never stretch it)
            cw, chh = self.csize
            cx, cy = X0 + float(np.median(xs)), Y0 + float(np.median(ys))
            self.box0 = (int(round(cx - cw / 2.0)), int(round(cy - chh / 2.0)), cw, chh)
        return min(1.0, frac)

    def _lock(self, fn, cand, t, seq):
        area, ys, xs, f = cand
        self.cmode, self.cue = False, "brightness"
        H, W = self.size
        m = np.zeros((H // f, W // f), bool)
        m[ys, xs] = True
        if f > 1:
            m = np.repeat(np.repeat(m, f, 0), f, 1)
            m = np.pad(m, ((0, H - m.shape[0]), (0, W - m.shape[1])))
        # the object's own pixels: the changed ones inside the patch (holes in a textured object are kept)
        diff = np.abs(fn - self.ref) > 0.5 * self.p["diff_thr"]
        m = _grow(m, 1) & (diff | m)
        ys2, xs2 = np.nonzero(m)
        y0, y1, x0, x1 = ys2.min(), ys2.max() + 1, xs2.min(), xs2.max() + 1
        self.box0 = (int(x0), int(y0), int(x1 - x0), int(y1 - y0))
        self.M = m[y0:y1, x0:x1].copy()
        self.T = fn[y0:y1, x0:x1].copy()
        self.tex = float(self.T[self.M].std())
        self.off = (0, 0)
        self.locked, self.gone, self.fired = True, False, None
        self.cand = self.cand_since = None
        self.last_seen_t, self.last_seen_seq = t, seq
        self.miss_since = None
        self.lock_t = t
        self.state = "present"
        self.note = "frog locked on: it is watched while the drum turns"

    def _unlock(self, note):
        self.locked = self.gone = False
        self.T = self.M = self.box0 = None
        self.cmode, self.cue = False, None
        self.off = (0, 0)
        self.miss_since = None
        self.cand = self.cand_since = None
        self.state = "no object"
        self.note = note
        if self.spun:
            self.ref = None

    def _match(self, fn):
        """(fraction of object pixels matching the template, best offset) near the last place."""
        x0, y0, bw, bh = self.box0
        H, W = self.size
        S = max(1, int(round(self.p["search_px"] * self.k())))
        T, M = self.T, self.M
        tol = self.p["match_tol"] + self.p["match_rel"] * T
        nm = max(1, int(M.sum()))

        tm = max(1.0, float(np.median(T[M])))

        def score(ox, oy):
            xa, ya = x0 + ox, y0 + oy
            if xa < 0 or ya < 0 or xa + bw > W or ya + bh > H:
                return -1.0
            P = fn[ya:ya + bh, xa:xa + bw]
            # the object's own brightness may drift (exposure, room light on it): fit it, within limits
            g = min(1.33, max(0.75, float(np.median(P[M])) / tm))
            return float((np.abs(P / g - T) <= tol)[M].sum()) / nm

        bx, by = self.off
        best = (score(bx, by), bx, by)
        if best[0] >= 0.85:
            return best + (self._ncc(fn, bx, by),)
        step = 2 if S > 3 else 1
        for dy in range(-S, S + 1, step):
            for dx in range(-S, S + 1, step):
                if dx or dy:
                    s = score(bx + dx, by + dy)
                    if s > best[0]:
                        best = (s, bx + dx, by + dy)
        if step > 1:
            cx, cy = best[1], best[2]
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    if dx or dy:
                        s = score(cx + dx, cy + dy)
                        if s > best[0]:
                            best = (s, cx + dx, cy + dy)
        c = self._ncc(fn, best[1], best[2])
        if (best[1], best[2]) != (bx, by):
            c0 = self._ncc(fn, bx, by)
            if c0 > c and score(bx, by) >= self.p["present_frac"]:
                return (score(bx, by), bx, by, c0)
        return best + (c,)

    def _ncc(self, fn, ox, oy):
        """Normalised correlation of the object's pixels with the template at an offset (1 = the same pattern)."""
        x0, y0, bw, bh = self.box0
        H, W = self.size
        xa, ya = x0 + ox, y0 + oy
        if xa < 0 or ya < 0 or xa + bw > W or ya + bh > H:
            return -1.0
        return fs._ncc(fn[ya:ya + bh, xa:xa + bw][self.M], self.T[self.M])

    # ----- per frame -----
    def process(self, frame, t, seq=None, turning=None, uv=None):
        """frame: upright float32 working picture. t: seconds (one clock). turning: True / False from the machine's
        commanded speed, or None to judge it from the picture. uv: the colour planes from prepare_uv (or None: grey
        only). Returns {'state', 'fire', 'score', ...}. Never raises: a fault in one frame is counted and that frame
        is skipped (the video keeps going)."""
        try:
            return self._process(frame, t, seq, turning, uv)
        except Exception as e:          # never take the video down
            self.errors = getattr(self, "errors", 0) + 1
            self.last_error = "%s: %s" % (type(e).__name__, e)
            return {"state": self.state, "fire": False, "score": self.score, "turning": self.turning,
                    "error": self.last_error}

    def _process(self, frame, t, seq=None, turning=None, uv=None):
        t0 = time.perf_counter()
        self.n_in += 1
        if self.size is None or self.size != frame.shape:
            self.size = frame.shape
            self.win, self.dm = top_window(self.p, frame.shape)
            # the room seen through the tube wall, away from the top window: it sweeps past when the drum turns,
            # and a hand over the top face does not reach it (the picture's own judge of "turning")
            outside = top_window(dict(self.p, region="all"), frame.shape)[0] & ~_grow(self.win, 4)
            self.outside = outside if outside.sum() > 0.05 * outside.size else ~self.win
            self.motion = collections.deque(maxlen=5)
            self.gsel = self.outside[::4, ::4]
            self.g0 = None
            self.cwin = self.win
            hh, ww = frame.shape
            yy, xx = np.mgrid[0:hh, 0:ww]
            self.lens = np.hypot((xx + 0.5) * 640.0 / ww - 320.0, (yy + 0.5) * 480.0 / hh - 240.0) < 330.0
            pp = self.p
            self.topm = (((xx + 0.5) * 640.0 / ww - pp["top_cx"]) / pp["top_ax"]) ** 2 + \
                (((yy + 0.5) * 480.0 / hh - pp["top_cy"]) / pp["top_ay"]) ** 2 < 1.0
            self.reset()
        self.Y = frame
        self.fn = None
        if uv is not None and self.p["colour"] and uv[0].shape == frame.shape:
            self.uv = (uv[0], uv[1], np.hypot(uv[0], uv[1]))
        else:
            self.uv = None
        p = self.p
        gap = self.last_t is not None and t - self.last_t > p["gap_s"]
        if gap:
            self.gaps.append((round(self.last_t, 3), round(t, 3)))
            self.prev = None
            self.steady_since = None
            if self.miss_since is not None:
                self.miss_since = t          # the missing time is counted from frames, not across a dropout
        self.last_t = t
        g = self._gain(frame)
        if self.g0 is None:
            self.g0 = g
        fn = frame * (self.g0 / g)          # grey levels as at the first frame, brightness drift divided out
        self.fn = fn
        # steadiness (frame to frame) inside the window; the drum's turning from the room outside it
        ch = None
        if self.prev is not None:
            dd = np.abs(fn - self.prev)
            ch = float((dd[self.win] > p["diff_thr"]).mean())
            self.motion.append(float(dd[self.outside].mean()))
        self.prev = fn
        if turning is None:
            turning = len(self.motion) >= 3 and float(np.median(self.motion)) >= p["motion_min"]
        self.turning = bool(turning)
        if self.turning:
            self.spun = True
            self.steady_since = None
        elif ch is not None and ch <= p["steady_frac"]:
            self.steady_since = self.steady_since if self.steady_since is not None else t
        else:
            self.steady_since = None
        steady_for = 0.0 if self.steady_since is None else t - self.steady_since
        fire = False
        score = None
        if self.locked:
            if self.cue == "blue":
                ok, frac = self._track_blue() if self.uv is not None else (False, 0.0)
                if not ok and p["top_hold"] > 0 and self.turning and self.where == "top" and self.uv is not None \
                        and self.bblue:
                    # dim light (demo preset only): the blob test can break the eraser up (half lit, blur) for a few
                    # frames; it is still there while most of its locked box keeps half its locked blueness (measured
                    # 2026-12-09: on 0.55 to 0.81, flown off 0.24 at once then 0.0)
                    hf = self._blue_frac(rel=p["top_hold_rel"], floor=p["top_hold_floor"])
                    if hf >= p["top_hold"]:
                        ok, frac = True, max(frac, round(hf, 3))
                if not ok and self.T is not None and not self.turning and \
                        self.T.shape == (self.box0[3], self.box0[2]):
                    # drum stopped: a blue gone grey in the light (backlit) is still the eraser if its brightness
                    # pattern is still there. While turning only the blue counts (the room sweeps behind it).
                    lf, ox, oy, ncc = self._match(fn)
                    if lf >= p["present_frac"] and ncc >= p["ncc_min"]:
                        ok = True
                        frac = max(frac, min(lf, ncc))
                score = round(frac, 3)
            elif self.cmode:
                frac = self._match_colour() if self.uv is not None else 0.0
                ok = frac >= p["colour_present"]
                if not ok and self.T is not None:
                    lf, ox, oy, ncc = self._match(fn)
                    textured = self.tex >= p["tex_min"]
                    if lf >= p["present_frac"] and (not textured or ncc >= p["ncc_min"]):
                        ok = True
                        x0, y0, bw, bh = self.box0
                        self.box0 = (x0 + ox, y0 + oy, bw, bh)
                    frac = max(frac, min(lf, ncc) if textured else lf)
                score = round(frac, 3)
            else:
                frac, ox, oy, ncc = self._match(fn)
                textured = self.tex >= p["tex_min"]
                score = round(min(frac, ncc) if textured else frac, 3)
                ok = frac >= p["present_frac"] and (not textured or ncc >= p["ncc_min"])
            self.score = score
            if ok:
                if not self.cmode:
                    self.off = (ox, oy)
                self.last_seen_t, self.last_seen_seq = t, seq
                self.miss_since = None
                self.state = "present"
                if self.cue != "blue":
                    self.note = "frog locked on%s: it is watched while the drum turns" % (
                        " by its colour" if self.cmode else "")
            else:
                self.miss_since = self.miss_since if self.miss_since is not None else t
                missing = t - self.miss_since
                if self.turning and missing >= p["confirm_s"] - 0.25 / 30.0:
                    self._fire(t, seq, score)
                    fire = True
                elif not self.turning:
                    if missing >= p["lost_s"]:
                        self._unlock("the frog was taken away: put it back on the top face")
                    else:
                        self.state = "no object"
                        self.note = "frog not seen where it was locked (drum stopped: never a stop)"
                elif self.cue == "blue":
                    # not seen in this frame while turning: not GONE yet (one bad frame never stops the drum), but
                    # not claimed as present either
                    self.state = "no object"
                    self.note = "blue frog not seen in this frame (GONE if it stays away for %.2f s)" % p["confirm_s"]
                else:
                    self.state = "present"           # a frame or two not found while turning: not yet GONE
        elif not self.locked:
            self._watch(fn, t, seq, steady_for)
        self.trace.append([round(t, 3), seq, None if score is None else round(score, 3),
                           {"present": 1, "gone": 2}.get(self.state, 0), 1 if self.turning else 0])
        self.n_done += 1
        self.proc_ms.append((time.perf_counter() - t0) * 1000.0)
        return {"state": self.state, "fire": fire, "score": score, "turning": self.turning}

    def _watch(self, fn, t, seq, steady_for):
        """Not locked (nothing yet, or GONE latched): keep the empty top, look for a new object."""
        p = self.p
        if self.uv is not None and p["blue"] and (not self.gone or not self.turning):
            # the blue object: this frame alone decides (taken at once, also while the drum turns; after GONE
            # only with the drum stopped, i.e. it was put back)
            bb = self._blue_blobs()
            sides = [c for c in bb if c["where"] == "side"]
            bb = [c for c in bb if c["where"] == "top"]
            if not bb and sides and not self.turning:
                c = sides[0]
                x0, y0, w0, h0 = c["box"]
                pc = self.scand
                same = False
                if pc is not None:
                    ix = max(0, min(x0 + w0, pc[0] + pc[2]) - max(x0, pc[0])) * \
                        max(0, min(y0 + h0, pc[1] + pc[3]) - max(y0, pc[1]))
                    same = ix >= 0.6 * (w0 * h0 + pc[2] * pc[3] - ix)
                if not same:
                    self.scand_t = t
                self.scand = c["box"]
                if t - self.scand_t >= p["side_lock_s"]:
                    self.want_lock = False
                    self.scand = None
                    self._lock_blue(c, t, seq, fn)
                    return
            elif not sides:
                self.scand = None
            if bb and self.turning:
                # turning: take it only when it stays put for a few frames (an object resting on the top does;
                # anything in the room sweeps past)
                x0, y0, w0, h0 = bb[0]["box"]
                pc = self.bcand
                same = False
                if pc is not None:
                    ix = max(0, min(x0 + w0, pc[0] + pc[2]) - max(x0, pc[0])) * \
                        max(0, min(y0 + h0, pc[1] + pc[3]) - max(y0, pc[1]))
                    same = ix >= 0.6 * (w0 * h0 + pc[2] * pc[3] - ix)
                self.bcand_n = self.bcand_n + 1 if same else 1
                self.bcand = bb[0]["box"]
                if self.bcand_n < p["blue_turn_lock"]:
                    bb = []
            else:
                self.bcand, self.bcand_n = None, 0
            if bb:
                self.want_lock = False
                self.bcand, self.bcand_n = None, 0
                self._lock_blue(bb[0], t, seq, fn)
                return
        if self.turning:
            if not self.gone:
                self.state, self.note = "no object", "no frog locked on (drum turning)"
            self.want_lock = False
            return
        if self.uv is not None and self.want_lock:
            cc = self._colour_candidates()
            if cc:
                self._ref_keep(fn, t, steady_for)
                c = cc[0]
                box = c["box"]
                if self.cand is None or abs(self.cand[1][0] - box[0]) + abs(self.cand[1][1] - box[1]) > 6 * self.k():
                    self.cand_since = t
                self.cand = (c, box)
                ready = steady_for >= p["steady_s"] and t - self.cand_since >= p["steady_s"]
                if self._cut_edge(box):
                    self.want_lock = False
                    if not self.gone:
                        self.state = "no object"
                        self.note = "frog partly out of view: move it toward the middle of the top face"
                    return
                if self.want_lock or (p["auto_lock"] and ready):
                    self.want_lock = False
                    self._lock_colour(c, t, None, fn)
                    return
                if not self.gone:
                    self.state = "no object"
                    self.note = "coloured frog seen: hold still" + (", it locks on by itself" if p["auto_lock"]
                                                                      else ", then press Lock on")
                return
        if self.ref is None or self.spun:
            if steady_for >= p["ref_s"]:
                self.ref, self.ref_t, self.spun = fn.copy(), t, False
                if not self.gone:
                    self.state, self.note = "no object", "put the frog on the drum (drum stopped)"
            elif not self.gone:
                self.state = "no object"
                self.note = "learning the empty top face: keep it clear and the drum still for a moment"
            if self.want_lock and self.ref is None:
                self.want_lock = False
                self.note = "Lock on: the empty top face is not known yet; take the frog off for 2 s, put it back"
            return
        cands = self._candidates(fn)
        if cands is None:
            # most of the window changed (the light, or the drum was moved by hand): learn the view again
            self.cand = self.cand_since = None
            if steady_for >= p["ref_s"]:
                self.ref, self.ref_t = fn.copy(), t
            if not self.gone:
                self.state, self.note = "no object", "the view changed: learning the empty top face again"
            return
        if not cands:
            self.cand = self.cand_since = None
            if steady_for >= p["ref_s"]:
                self.ref = 0.9 * self.ref + 0.1 * fn          # follow slow light changes of the empty top
            if self.want_lock:
                self.want_lock = False
                self.note = "Lock on: nothing new on the top face; if the frog was already there, take it off " \
                            "for 2 s and put it back"
            elif not self.gone:
                self.state, self.note = "no object", "put the frog on the drum (drum stopped)"
            return
        c = cands[0]
        ys0, xs0 = c[1].min(), c[2].min()
        bw, bh = c[2].max() - xs0 + 1, c[1].max() - ys0 + 1
        f = c[3]
        box = (int(xs0 * f), int(ys0 * f), int(bw * f), int(bh * f))
        if self.cand is None or abs(self.cand[1][0] - box[0]) + abs(self.cand[1][1] - box[1]) > 6 * self.k():
            self.cand_since = t
        self.cand = (c, box)
        ready = steady_for >= p["steady_s"] and t - self.cand_since >= p["steady_s"]
        auto = p["auto_lock"] and (p["auto_lock_grey"] or self.uv is None and not p["colour"])
        if self._cut_edge(box):
            self.want_lock = False
            if not self.gone:
                self.state = "no object"
                self.note = "frog partly out of view: move it toward the middle of the top face"
            return
        if self.want_lock or (auto and ready):
            self.want_lock = False
            self._lock(fn, c, t, None)
            return
        if not self.gone:
            self.state = "no object"
            self.note = "frog seen: hold still" + (", it locks on by itself" if auto else
                                                     " (no colour: press Lock on to take it)")

    def _ref_keep(self, fn, t, steady_for):
        """Keep the empty-top reference going while a coloured object is handled (for grey objects later)."""
        if (self.ref is None or self.spun) and steady_for >= self.p["ref_s"]:
            self.ref, self.ref_t, self.spun = fn.copy(), t, False

    def _fire(self, t, seq, score):
        self.gone, self.locked = True, False
        self.state = "gone"
        self.note = "GONE: the frog left the drum. Put it back (drum stopped) to re-arm, or press Lock on"
        self.fired = {"fire_t": t, "fire_seq": seq, "onset_t": self.last_seen_t if self.last_seen_t is not None else t,
                      "onset_seq": self.last_seen_seq, "reason": "object gone", "score": None if score is None
                      else round(score, 3), "disp_px": None, "thr_px": None, "missing_s": round(t - self.miss_since, 3)}
        self.miss_since = None

    # ----- reporting -----
    def health(self):
        pm = list(self.proc_ms)
        return {"state": self.state, "note": self.note, "frames": self.n_in, "analysed": self.n_done,
                "proc_ms_mean": round(sum(pm) / len(pm), 2) if pm else None,
                "proc_ms_max": round(max(pm), 2) if pm else None, "box": self.box_norm(),
                "box_source": "presence", "score": None if self.score is None else round(self.score, 3),
                "cue": self.cue, "colour": self.uv is not None, "where": self.where if self.locked or self.gone else None,
                "gaps": len(self.gaps), "thr_px": None, "errors": getattr(self, "errors", 0)}

    def summary(self, t_offset=0.0):
        """Everything worth keeping with the trial: settings, the box, GONE, and the per-frame trace."""
        pm = list(self.proc_ms)
        fired = dict(self.fired) if self.fired else None
        if fired:
            for key in ("fire_t", "onset_t"):
                fired[key] = round(fired[key] - t_offset, 3)
        rows = [[round(r[0] - t_offset, 3)] + r[1:] for r in self.trace]
        return {"detector": KIND, "version": VERSION, "params": dict(self.p), "box": self.box_norm(),
                "box_source": "presence", "work_size": None if self.size is None else [self.size[1], self.size[0]],
                "fired": fired, "frames": self.n_in, "analysed": self.n_done,
                "proc_ms_mean": round(sum(pm) / len(pm), 2) if pm else None,
                "proc_ms_p95": round(sorted(pm)[int(0.95 * (len(pm) - 1))], 2) if pm else None,
                "video_gaps": [[round(a - t_offset, 3), round(b - t_offset, 3)] for a, b in self.gaps],
                "trace": {"columns": ["t_s", "frame", "match", "state (0 none, 1 present, 2 gone)", "turning"],
                          "rows": rows}}


def run_file(path, params=None, fps=30.0, timing=None, turning=None, on_frame=None, colour=True):
    """Replay a recorded video through the live code path (pictures -> H264Decoder -> prepare -> PresenceDetector).
    turning: None (judged from the picture) or a function t -> bool (the machine's commanded speed)."""
    p = merge_params(params)
    det = PresenceDetector(p)
    dec = fs.H264Decoder(p["gap_s"], chroma=colour)
    for payload, t, seq, key in fs.file_pictures(path, fps, timing):
        pics = dec.decode(payload, t, seq, key)
        for i, (grey, ft, fseq) in enumerate(pics):
            fr = fs.prepare(grey, p["scale"], p["rotate"])
            uv = None
            if colour and i < len(dec.chroma_out) and dec.chroma_out[i] is not None:
                uv = prepare_uv(dec.chroma_out[i][0], dec.chroma_out[i][1], fr.shape, p["rotate"])
            r = det.process(fr, ft, fseq, None if turning is None else bool(turning(ft)), uv)
            if on_frame:
                on_frame(r, ft, fseq, det)
    return det
