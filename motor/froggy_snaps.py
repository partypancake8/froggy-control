"""Frog gone pictures: the last camera picture where the frog (or Demo eraser) was still on the top face, and the
picture where the detector reported it gone, kept with the trial and shown in the Results view.

Two halves in one file:
  * GoneSnaps (laptop detector app): remembers both pictures during a Presence trial and makes two small upright
    JPEGs with the detector's box drawn on (PyAV, which the app already bundles; numpy and av are imported only here).
  * store / info / image (motor Pi, froggy_motor.py): standard library only. POST /api/detector/frames hands the
    JPEGs to store(); GET /api/frames/<id>.json and /api/frames/<id>.<present|gone>.jpg read them back.
Files: <trials>/frames/<trial id>.json, <id>.present.jpg, <id>.gone.jpg. Frames whose trial file is gone are
deleted when new ones are stored (exact paths built from valid trial ids only).
"""
import base64
import json
import os
import re

TRIAL_ID_RE = re.compile(r"^\d{8}T\d{6}\.\d{3}Z-[0-9a-f]{6}$")
WHICH = ("present", "gone")
MAX_JPEG_BYTES = 300_000          # each picture; a 640 x 480 JPEG at quality about 80 is 30 to 80 KB
MAX_BODY_BYTES = 2 * 4 * MAX_JPEG_BYTES // 3 + 64_000     # two base64 pictures plus the JSON around them


# ---------------------------------------------------------------------------------------------------------------
# motor Pi side (standard library only)
# ---------------------------------------------------------------------------------------------------------------
def frames_dir(trials_dir):
    return os.path.join(trials_dir, "frames")


def _valid(tid):
    return isinstance(tid, str) and bool(TRIAL_ID_RE.match(tid))


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e9 else None


def store(trials_dir, body, running_id=None):
    """Validate and save one trial's pictures. ValueError (bad request) or LookupError (no such trial)."""
    tid = body.get("trial_id")
    if not _valid(tid):
        raise ValueError("send a valid trial_id")
    if tid != running_id and not os.path.isfile(os.path.join(trials_dir, tid + ".json.gz")):
        raise LookupError("no trial %s" % tid)
    frames = body.get("frames")
    if not isinstance(frames, dict) or not any(isinstance(frames.get(w), dict) for w in WHICH):
        raise ValueError("send frames.present and/or frames.gone")
    pics, meta = {}, {"trial_id": tid, "detector": str(body.get("detector") or "presence")[:20],
                      "app": str(body.get("app") or "")[:60]}
    for w in WHICH:
        f = frames.get(w)
        if not isinstance(f, dict):
            continue
        try:
            jpg = base64.b64decode(f.get("jpeg") or "", validate=True)
        except (ValueError, TypeError):
            raise ValueError("frames.%s.jpeg is not base64" % w)
        if len(jpg) > MAX_JPEG_BYTES:
            raise ValueError("frames.%s is %d bytes, over the %d byte limit" % (w, len(jpg), MAX_JPEG_BYTES))
        if len(jpg) < 100 or jpg[:2] != b"\xff\xd8":
            raise ValueError("frames.%s is not a JPEG" % w)
        box = f.get("box")
        box = [round(_num(v), 4) for v in box] if isinstance(box, list) and len(box) == 4 and \
            all(_num(v) is not None for v in box) else None
        pics[w] = jpg
        meta[w] = {"t_s": _num(f.get("t_s")), "frame": f.get("frame") if isinstance(f.get("frame"), int) else None,
                   "box": box, "bytes": len(jpg)}
    d = frames_dir(trials_dir)
    os.makedirs(d, exist_ok=True)
    for w, jpg in pics.items():
        _write(os.path.join(d, "%s.%s.jpg" % (tid, w)), jpg)
    _write(os.path.join(d, tid + ".json"), json.dumps(meta).encode())
    prune(trials_dir)
    return meta


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def info(trials_dir, tid):
    """The stored frames record of one trial, or None."""
    if not _valid(tid):
        return None
    try:
        with open(os.path.join(frames_dir(trials_dir), tid + ".json"), "rb") as f:
            m = json.loads(f.read())
    except (OSError, ValueError):
        return None
    for w in WHICH:
        if isinstance(m.get(w), dict) and os.path.isfile(os.path.join(frames_dir(trials_dir), "%s.%s.jpg" % (tid, w))):
            m[w]["url"] = "/api/frames/%s.%s.jpg" % (tid, w)
        else:
            m.pop(w, None)
    return m if any(w in m for w in WHICH) else None


def image(trials_dir, tid, which):
    """JPEG bytes of one stored picture, or None."""
    if not _valid(tid) or which not in WHICH:
        return None
    try:
        with open(os.path.join(frames_dir(trials_dir), "%s.%s.jpg" % (tid, which)), "rb") as f:
            return f.read()
    except OSError:
        return None


def prune(trials_dir):
    """Delete the pictures of trials that no longer exist (the trial store deletes old trials first)."""
    d = frames_dir(trials_dir)
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        tid = n.split(".", 2)[0] + "." + n.split(".", 2)[1] if n.count(".") >= 2 else ""
        if not _valid(tid) or os.path.isfile(os.path.join(trials_dir, tid + ".json.gz")):
            continue
        if n in (tid + ".json", tid + ".present.jpg", tid + ".gone.jpg"):
            try:
                os.remove(os.path.join(d, n))
            except OSError:
                pass


def route(path):
    """GET /api/frames/<id>.json or /api/frames/<id>.<present|gone>.jpg -> (tid, which or None) or None."""
    if not path.startswith("/api/frames/"):
        return None
    name = path[len("/api/frames/"):]
    if name.endswith(".json") and _valid(name[:-5]):
        return name[:-5], None
    for w in WHICH:
        suf = "." + w + ".jpg"
        if name.endswith(suf) and _valid(name[:-len(suf)]):
            return name[:-len(suf)], w
    return None


# ---------------------------------------------------------------------------------------------------------------
# laptop detector app side (numpy and PyAV, both already in the app)
# ---------------------------------------------------------------------------------------------------------------
GREEN = (170, 44, 21)     # Y, U, V of a bright green: the frog is there
RED = (81, 90, 240)       # Y, U, V of red: where it was when it went


class GoneSnaps:
    """One trial's two pictures. note() is called with every analysed Presence frame; it copies the picture when
    the detector saw the frog in it, and keeps the frame where GONE latched. Never raises into the video loop."""

    def __init__(self, rotate=180):
        self.rotate = rotate
        self.present = None      # (grey, uv, t, seq, box)
        self.gone = None
        self.error = None

    def note(self, grey, uv, t, seq, det, r):
        try:
            if self.gone is not None:
                return
            if r.get("fire"):
                self.gone = (grey.copy(), _copy_uv(uv), t, seq, det.box_norm())
            elif getattr(det, "last_seen_seq", None) == seq and getattr(det, "locked", False):
                self.present = (grey.copy(), _copy_uv(uv), t, seq, det.box_norm())
        except Exception as e:          # pictures are a nice-to-have: never stop the detector
            self.error = "%s: %s" % (e.__class__.__name__, e)

    def payload(self, t_offset=0.0):
        """{'present': {...}, 'gone': {...}} with base64 JPEGs, or None when GONE never latched."""
        if self.gone is None:
            return None
        out = {}
        for w, snap, col in (("present", self.present, GREEN), ("gone", self.gone, RED)):
            if snap is None:
                continue
            grey, uv, t, seq, box = snap
            jpg = encode_jpeg(grey, uv, self.rotate, box, col)
            if jpg and len(jpg) <= MAX_JPEG_BYTES:
                out[w] = {"jpeg": base64.b64encode(jpg).decode("ascii"), "t_s": round(t - (t_offset or 0.0), 3),
                          "frame": seq, "box": box}
        return out or None


def _copy_uv(uv):
    return None if uv is None else (uv[0].copy(), uv[1].copy())


def _rect(plane, box, val, th):
    h, w = plane.shape
    x0, y0 = int(round(box[0] * w)), int(round(box[1] * h))
    x1, y1 = int(round((box[0] + box[2]) * w)), int(round((box[1] + box[3]) * h))
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        return
    t = max(1, min(th, (x1 - x0) // 2, (y1 - y0) // 2))
    plane[y0:y0 + t, x0:x1] = val
    plane[y1 - t:y1, x0:x1] = val
    plane[y0:y1, x0:x0 + t] = val
    plane[y0:y1, x1 - t:x1] = val


def encode_jpeg(grey, uv, rotate=180, box=None, colour=GREEN, width=640):
    """Upright JPEG (about quality 80), at most `width` px wide, with the box drawn on in `colour`."""
    import fractions

    import av
    import numpy as np
    g = grey[::-1, ::-1] if rotate == 180 else grey
    u = v = None
    if uv is not None and uv[0].shape == (g.shape[0] // 2, g.shape[1] // 2):
        u, v = (c[::-1, ::-1] if rotate == 180 else c for c in uv)
    while g.shape[1] > width:                                   # halve until it fits (camera pictures are 640 wide)
        g = g[::2, ::2]
        u, v = (None, None) if u is None else (u[::2, ::2], v[::2, ::2])
    h, w = g.shape[0] // 2 * 2, g.shape[1] // 2 * 2
    g = np.ascontiguousarray(g[:h, :w]).copy()
    if u is None:
        u = np.full((h // 2, w // 2), 128, np.uint8)
        v = np.full((h // 2, w // 2), 128, np.uint8)
    u = np.ascontiguousarray(u[:h // 2, :w // 2]).copy()
    v = np.ascontiguousarray(v[:h // 2, :w // 2]).copy()
    if box is not None:
        _rect(g, box, colour[0], 4)
        _rect(u, box, colour[1], 2)
        _rect(v, box, colour[2], 2)
    f = av.VideoFrame.from_ndarray(np.concatenate([g.ravel(), u.ravel(), v.ravel()]).reshape(h * 3 // 2, w),
                                   format="yuv420p")
    f = f.reformat(format="yuvj420p")
    enc = av.CodecContext.create("mjpeg", "w")
    enc.width, enc.height, enc.pix_fmt = w, h, "yuvj420p"
    enc.time_base = fractions.Fraction(1, 30)
    enc.options = {"qmin": "4", "qmax": "4"}        # qscale 4: about JPEG quality 80
    f.pts = 0
    pk = list(enc.encode(f)) + list(enc.encode(None))
    return bytes(pk[0]) if pk else None
