#!/usr/bin/env python3
"""Score the slip detector on randomized simulated frog trials (frogsim.py).

    python3 tools/frogsim_score.py --trials 200 --seed 1
    python3 tools/frogsim_score.py --trials 200 --seed 1 --detector ../old/motor-2026-12-06-pre-frogsim/froggy_slip.py
    python3 tools/frogsim_score.py --trials 200 --seed 1 --compare ../old/motor-2026-12-06-pre-frogsim/froggy_slip.py

Each trial is a random frog (size, mass, top face or tube wall, dry or wet, pads from the literature ranges), a
random speed ramp, a random failure mode (partial slip, creep, stick-slip, clean slide, fly-off) or a no-slip trial
held below the failure speed with breathing, limb repositioning, walking a step or turning. The physics decides what
actually happens; the truth comes from the physics, not from the label. Every trial runs through the exact live code
path (H.264 pictures -> H264Decoder -> prepare -> SlipDetector), the same as tools/slip_replay.py.

The table: detection rate, false alarms (any fire on a trial where the frog never slipped), early fires (fired before
the whole-body slip began, on a trial that later slipped), latency from the true whole-body slip onset to the fire
(median, 95th percentile, worst, in ms), and latency from the moment the body had moved 5 % of its length. Split by
failure mode and no-slip behaviour. Clips are rendered once and cached (by trial seed and simulator version), so a
second detector scores on byte-identical video.

Also writes representative clips with their truth into testdata/slip2/ and preview MP4s (detector box, the true
slip moment and the fire drawn on) into testdata/slip2/preview/ (--no-clips to skip). At most 4 worker processes
(each with one headless Blender). Exit code 0 when the run completed (the table is the result, not a pass/fail).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import multiprocessing as mp
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
B = os.path.dirname(HERE)
sys.path.insert(0, B)

SLIP2 = os.path.join(B, "testdata", "slip2")
ROWS_SLIP = ["partial", "creep", "stickslip", "clean", "flyoff", "slip while stepping"]
ROW_INVISIBLE = "slip, never moved 5%"
ROWS_NOSLIP = ["still", "reposition", "walk", "turn"]


def sim_version():
    h = hashlib.sha1()
    cam = os.path.join(B, "testdata", "frog-assets", "camera")
    for p in (os.path.join(B, "frogsim.py"), os.path.join(HERE, "frogsim_blender.py"),
              os.path.join(HERE, "frogsim_cadview.py"), os.path.join(cam, "drum_static.png"),
              os.path.join(cam, "lab_stator_pano.png"), os.path.join(cam, "room_pano.png")):
        if not os.path.exists(p):
            continue
        with open(p, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:10]


def load_detector(path):
    spec = importlib.util.spec_from_file_location("det_%s" % hashlib.sha1(path.encode()).hexdigest()[:8], path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------------------------------------------------------
# workers
# ------------------------------------------------------------------------------------------------------------------
_W = {}


def _init(cache, detectors):
    import frogsim
    _W["fs"] = frogsim
    _W["cache"] = cache
    _W["dets"] = [load_detector(p) for p in detectors]
    _W["renderer"] = None


def _renderer():
    if _W["renderer"] is None:
        _W["renderer"] = _W["fs"].FrogRenderer()
        import atexit
        atexit.register(_W["renderer"].close)
    return _W["renderer"]


def clip_for(seed):
    """(path, truth) of the cached clip for this trial seed, rendering it if needed."""
    F = _W["fs"]
    path = os.path.join(_W["cache"], "trial-%d.h264" % seed)
    js = os.path.splitext(path)[0] + ".json"
    if os.path.exists(path) and os.path.exists(js):
        with open(js) as f:
            return path, json.load(f)
    tr = F.make_trial(seed)
    sent, truth, _ = F.render_trial(tr, _renderer())
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(b"".join(p for _, _, p, _ in sent))
    with open(js, "w") as f:
        json.dump(truth, f)
    os.replace(tmp, path)
    return path, truth


def run_one(seed):
    path, truth = clip_for(seed)
    out = {"seed": seed, "truth": {k: truth[k] for k in ("kind", "mode", "noslip", "slip", "face", "surface",
                                                         "slip_t_s", "slip_frame", "move5_frame", "events",
                                                         "t_out_of_picture", "frames", "length_cm", "mass_g",
                                                         "body_length_px", "pad_release_frame")},
           "results": []}
    for mod in _W["dets"]:
        t0 = time.perf_counter()
        det = mod.run_file(path, timing=truth.get("timing"))
        s = det.summary()
        out["results"].append({"fired": s["fired"], "box": s["box"], "box_source": s["box_source"],
                               "gaps": s["video_gaps"],
                               "note": det.note, "proc_ms": s["proc_ms_mean"],
                               "wall_s": round(time.perf_counter() - t0, 2)})
    return out


# ------------------------------------------------------------------------------------------------------------------
# scoring
# ------------------------------------------------------------------------------------------------------------------
def category(tr):
    if tr["slip"] and tr["move5_frame"] is None:
        return "slip, never moved 5%"
    if tr["slip"]:
        return tr["mode"] if tr["kind"] == "slip" else "slip while stepping"
    return tr["noslip"] or "still"


def judge(tr, fired, gaps=(), fps=30.0):
    """One trial, one detector -> dict(outcome, latency_ms, lat5_ms, outage)."""
    if not tr["slip"]:
        return {"outcome": "false alarm" if fired else "quiet"}
    if not fired:
        return {"outcome": "missed"}
    ft = fired["fire_seq"] / fps                       # the fired frame's capture time
    lat = (ft - tr["slip_t_s"]) * 1000.0
    m5 = tr["move5_frame"]
    l5 = None if m5 is None else (ft - tr["events"]["t_move5"]) * 1000.0
    # the video dropped out (decoder waiting for a keyframe) between the slip and the fire
    outage = any(a < ft and b > tr["slip_t_s"] - 0.1 for a, b in (gaps or []))
    if lat < -1000.0 / fps:                            # fired more than a frame before the whole body let go
        pr = tr.get("pad_release_frame")
        if pr is not None and fired["fire_seq"] >= pr:
            return {"outcome": "early, on the partial slip", "latency_ms": lat, "lat5_ms": l5}
        return {"outcome": "early", "latency_ms": lat, "lat5_ms": l5}
    return {"outcome": "detected", "latency_ms": max(lat, 0.0), "lat5_ms": l5, "outage": outage}


def pct(v, q):
    v = sorted(v)
    if not v:
        return None
    k = (len(v) - 1) * q
    i = int(math.floor(k))
    j = min(i + 1, len(v) - 1)
    return v[i] + (v[j] - v[i]) * (k - i)


def fmt(x):
    return "-" if x is None else "%.0f" % x


def table(rows, di, label):
    """rows: list of run_one outputs; di: detector index."""
    lines = []
    head = "%-21s %4s %8s %6s %6s %6s %7s %7s %7s %7s" % ("case", "n", "detected", "missed", "early", "false",
                                                        "lat med", "lat p95", "lat max", "5%->det")
    lines += ["detector: " + label, head, "-" * len(head)]
    tot = {"slip": 0, "det": 0, "miss": 0, "early": 0, "partial_early": 0, "noslip": 0, "fa": 0, "lat": [],
           "l5": [], "lat_ok": [], "outage": 0}
    for cat in ROWS_SLIP + [ROW_INVISIBLE] + ROWS_NOSLIP:
        rs = [r for r in rows if category(r["truth"]) == cat]
        if not rs:
            continue
        js = [judge(r["truth"], r["results"][di]["fired"], r["results"][di].get("gaps")) for r in rs]
        n = len(rs)
        if cat == ROW_INVISIBLE:
            fired_n = sum(j["outcome"] != "missed" for j in js)
            lines.append("%-21s %4d %8d %6d %6s %6s   (the body slipped but moved under 5 %% of its length: not "
                         "counted)" % (cat, n, fired_n, n - fired_n, "-", "-"))
            continue
        det = sum(j["outcome"] == "detected" for j in js)
        miss = sum(j["outcome"] == "missed" for j in js)
        early = sum(j["outcome"].startswith("early") for j in js)
        tot["partial_early"] += sum(j["outcome"] == "early, on the partial slip" for j in js)
        tot["outage"] += sum(bool(j.get("outage")) for j in js)
        tot["lat_ok"] += [j["latency_ms"] for j in js if j["outcome"] == "detected" and not j.get("outage")]
        fa = sum(j["outcome"] == "false alarm" for j in js)
        lat = [j["latency_ms"] for j in js if j["outcome"] == "detected"]
        l5 = [j["lat5_ms"] for j in js if j["outcome"] == "detected" and j.get("lat5_ms") is not None]
        if cat in ROWS_SLIP:
            tot["slip"] += n
            tot["det"] += det
            tot["miss"] += miss
            tot["early"] += early
            tot["lat"] += lat
            tot["l5"] += l5
            lines.append("%-21s %4d %8d %6d %6d %6s %7s %7s %7s %7s" % (
                cat, n, det, miss, early, "-", fmt(pct(lat, 0.5)), fmt(pct(lat, 0.95)), fmt(max(lat) if lat else None),
                fmt(pct(l5, 0.5))))
        else:
            tot["noslip"] += n
            tot["fa"] += fa
            lines.append("%-21s %4d %8s %6s %6s %6d %7s %7s %7s %7s" % (cat, n, "-", "-", "-", fa, "", "", "", ""))
    lines.append("-" * len(head))
    lat = tot["lat"]
    lines.append("slip trials %d: detected %d (%.1f %%), missed %d, fired early %d (%d of them on the partial slip, "
                 "after a pad had let go)" % (tot["slip"], tot["det"], 100.0 * tot["det"] / max(1, tot["slip"]),
                                              tot["miss"], tot["early"], tot["partial_early"]))
    lines.append("no-slip trials %d: false alarms %d (%.1f %%)" % (tot["noslip"], tot["fa"],
                                                                    100.0 * tot["fa"] / max(1, tot["noslip"])))
    lines.append("latency from whole-body slip onset to fire, ms: median %s, 95th percentile %s, worst %s "
                 "(from 5 %% of body length moved: median %s, p95 %s)" % (
                     fmt(pct(lat, 0.5)), fmt(pct(lat, 0.95)), fmt(max(lat) if lat else None),
                     fmt(pct(tot["l5"], 0.5)), fmt(pct(tot["l5"], 0.95))))
    lo = tot["lat_ok"]
    lines.append("  without the %d trials where the video dropped out between the slip and the fire: median %s, p95 %s, "
                 "worst %s" % (tot["outage"], fmt(pct(lo, 0.5)), fmt(pct(lo, 0.95)), fmt(max(lo) if lo else None)))
    return "\n".join(lines), tot


def failures(rows, di):
    out = []
    for r in rows:
        tr = r["truth"]
        j = judge(tr, r["results"][di]["fired"], r["results"][di].get("gaps"))
        if category(tr) == ROW_INVISIBLE:
            continue
        if j["outcome"] in ("missed", "early", "early, on the partial slip", "false alarm") or \
                (j["outcome"] == "detected" and j["latency_ms"] > 200):
            f = r["results"][di]["fired"]
            out.append("  trial %d %-20s %-11s %s/%s %.1f cm %.1f g: %s%s%s%s" % (
                r["seed"], category(tr), j["outcome"] + (" %.0f ms" % j["latency_ms"] if "latency_ms" in j else ""),
                tr["face"], tr["surface"], tr["length_cm"], tr["mass_g"],
                "" if not f else "fired frame %s (%s), " % (f["fire_seq"], f["reason"]),
                "onset frame %s" % tr["slip_frame"] if tr["slip"] else "no slip",
                ", 5 %% moved frame %s" % tr["move5_frame"] if tr["slip"] else "",
                ", VIDEO DROPPED OUT in between" if j.get("outage") else ""))
    return out


# ------------------------------------------------------------------------------------------------------------------
# representative clips and previews
# ------------------------------------------------------------------------------------------------------------------
def write_examples(rows, cache, detector_path):
    import shutil
    os.makedirs(os.path.join(SLIP2, "preview"), exist_ok=True)
    picked = {}
    for r in rows:
        cat = category(r["truth"])
        face = r["truth"]["face"]
        if cat not in picked:
            picked[cat] = r
        elif cat in ("clean", "creep", "flyoff") and face != picked[cat]["truth"]["face"] and \
                "%s-%s" % (cat, face) not in picked:
            picked["%s-%s" % (cat, face)] = r
    mod = load_detector(detector_path)
    made = []
    for name, r in picked.items():
        cat = category(r["truth"])
        slug = {"slip while stepping": "while-stepping", ROW_INVISIBLE: "under-5pct"}.get(cat, cat)
        base = "%s_%s_%s_%s" % ("slip" if r["truth"]["slip"] else "noslip", slug, r["truth"]["face"],
                                r["truth"]["surface"])
        src = os.path.join(cache, "trial-%d.h264" % r["seed"])
        dst = os.path.join(SLIP2, base + ".h264")
        shutil.copyfile(src, dst)
        shutil.copyfile(os.path.splitext(src)[0] + ".json", os.path.splitext(dst)[0] + ".json")
        mp4 = os.path.join(SLIP2, "preview", base + ".mp4")
        preview(dst, mp4, mod)
        made.append((dst, mp4))
    return made


def preview(path, mp4, mod):
    """Upright MP4 of a clip with the detector's box, the true slip moment and the fire drawn on."""
    import av
    import numpy as np
    from PIL import Image, ImageDraw
    with open(os.path.splitext(path)[0] + ".json") as f:
        truth = json.load(f)
    frames = []

    def on_frame(r, t, seq, det):
        frames.append((seq, t, None if det.box is None else (det.pos, det.box), det.state, r.get("fire")))

    pics = {}
    p = mod.merge_params(None)
    det = mod.SlipDetector(p, None)
    dec = mod.H264Decoder(p["gap_s"])
    for payload, t, seq, key in mod.file_pictures(path, 30.0, truth.get("timing")):
        for grey, ft, fseq in dec.decode(payload, t, seq, key):
            work = mod.prepare(grey, p["scale"], p["rotate"])
            r = det.process(work, ft, fseq)
            pics[fseq] = grey[::-1, ::-1].copy()
            on_frame(r, ft, fseq, det)
    out = av.open(mp4, "w")
    st = out.add_stream("libx264", rate=30)
    st.width, st.height, st.pix_fmt = 640, 480, "yuv420p"
    st.options = {"crf": "20", "preset": "veryfast"}
    k = 640.0 / det.size[1] if det.size else 2.0
    fired_seq = det.fired["fire_seq"] if det.fired else None
    onset = truth.get("slip_frame")
    for seq, t, bx, state, fire in frames:
        im = Image.fromarray(pics[seq]).convert("RGB")
        d = ImageDraw.Draw(im)
        if bx is not None:
            (px, py), (x0, y0, bw, bh) = bx
            col = (255, 60, 60) if fired_seq is not None and seq >= fired_seq else (60, 220, 90)
            d.rectangle([px * k, py * k, (px + bw) * k, (py + bh) * k], outline=col, width=2)
            d.rectangle([x0 * k, y0 * k, (x0 + bw) * k, (y0 + bh) * k], outline=(120, 120, 255), width=1)
        lab = "%s  frame %d  t %.2f s  %s" % (truth.get("mode") or truth.get("noslip") or "", seq, t, state)
        d.rectangle([0, 0, 640, 18], fill=(0, 0, 0))
        d.text((4, 3), lab, fill=(255, 255, 255))
        if onset is not None and seq >= onset:
            d.rectangle([0, 462, 320, 480], fill=(200, 140, 0))
            d.text((4, 465), "TRUE SLIP ONSET frame %d" % onset, fill=(0, 0, 0))
        if fired_seq is not None and seq >= fired_seq:
            d.rectangle([320, 462, 640, 480], fill=(220, 30, 30))
            d.text((324, 465), "DETECTOR FIRED frame %d" % fired_seq, fill=(255, 255, 255))
        fr = av.VideoFrame.from_ndarray(np.asarray(im), format="rgb24")
        for pkt in st.encode(fr):
            out.mux(pkt)
    for pkt in st.encode():
        out.mux(pkt)
    out.close()


# ------------------------------------------------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Score the slip detector on randomized simulated frog trials")
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--detector", default=os.path.join(B, "froggy_slip.py"), help="froggy_slip.py to score")
    ap.add_argument("--compare", default=None, help="a second froggy_slip.py scored on the same clips")
    ap.add_argument("--workers", type=int, default=4, help="parallel workers (at most 4)")
    ap.add_argument("--cache", default=None, help="clip cache folder (default: system temp, per simulator version)")
    ap.add_argument("--no-clips", action="store_true", help="do not write testdata/slip2 examples and previews")
    ap.add_argument("--json", default=None, help="write every trial's truth and result here")
    a = ap.parse_args(argv)
    workers = max(1, min(4, a.workers))
    cache = a.cache or os.path.join(tempfile.gettempdir(), "frogsim-cache-" + sim_version())
    os.makedirs(cache, exist_ok=True)
    dets = [os.path.abspath(a.detector)] + ([os.path.abspath(a.compare)] if a.compare else [])
    seeds = [a.seed * 100000 + i for i in range(a.trials)]
    t0 = time.time()
    ctx = mp.get_context("spawn")
    rows = []
    with ctx.Pool(workers, initializer=_init, initargs=(cache, dets)) as pool:
        for i, r in enumerate(pool.imap(run_one, seeds, chunksize=1)):
            rows.append(r)
            if (i + 1) % 25 == 0:
                sys.stderr.write("frogsim_score: %d of %d trials (%.0f s)\n" % (i + 1, len(seeds), time.time() - t0))
    print("frogsim_score: %d trials, seed %d, simulator %s, clips in %s, %.0f s" % (
        len(rows), a.seed, sim_version(), cache, time.time() - t0))
    for di, p in enumerate(dets):
        txt, tot = table(rows, di, p)
        print()
        print(txt)
        bad = failures(rows, di)
        if bad:
            print("cases that miss a target (missed, early, false alarm, or later than 200 ms):")
            print("\n".join(bad))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rows, f)
    if not a.no_clips:
        made = write_examples(rows, cache, dets[0])
        print()
        print("example clips and previews:")
        for h, m in made:
            print("  %s\n  %s" % (h, m))
    return 0


if __name__ == "__main__":
    sys.exit(main())
