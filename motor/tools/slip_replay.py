#!/usr/bin/env python3
"""Replay recorded drum videos through the exact slip detector the Froggy Detector app runs live.

    python3 tools/slip_replay.py VIDEO.mp4                       # one trial video from the machine
    python3 tools/slip_replay.py VIDEO.mp4 --trial TRIAL.json    # also compare with the MARK SLIP press
    python3 tools/slip_replay.py --suite testdata/slip           # the synthetic test set, with its truth
    python3 tools/slip_replay.py VIDEO.mp4 --set disp_frac=0.08 --set confirm_frames=3
    python3 tools/slip_replay.py VIDEO.mp4 --box 0.55,0.52,0.22,0.2   # use this frog box (upright picture, 0..1)

Video: the .mp4 downloaded from the page (Video button) or a raw .h264. TRIAL: the trial's JSON export (Trial
JSON from the page, or `froggy_motor.py trials export ID --json`), gzip is fine too. The output is plain lines,
one per video, then the detector settings used. --trace FILE writes the per-frame trace as CSV.
Exit code: 0, or 1 with --suite when any clip misses its truth (a slip more than --late frames late, or any
trigger on a no-slip clip).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import froggy_slip as fs  # noqa: E402


def load_trial(path):
    op = gzip.open if path.endswith(".gz") else open
    with op(path, "rt") as f:
        return json.load(f)


def parse_sets(items):
    out = {}
    for s in items or []:
        if "=" not in s:
            raise SystemExit("--set needs NAME=VALUE, got %r" % s)
        k, v = s.split("=", 1)
        if k not in fs.DEFAULTS:
            raise SystemExit("unknown setting %r; known: %s" % (k, ", ".join(sorted(fs.DEFAULTS))))
        out[k] = v
    return out


def replay_one(path, params, box=None, fps=30.0, truth=None):
    timing = truth.get("timing") if truth else None
    det = fs.run_file(path, params, box, fps, timing)
    return det


def fmt_t(x):
    return "-" if x is None else "%.3f s" % x


def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay drum videos through the slip detector.")
    ap.add_argument("videos", nargs="*")
    ap.add_argument("--suite", default=None, help="folder of synthetic clips (.h264 with .json truth)")
    ap.add_argument("--trial", default=None, help="trial JSON (or .json.gz) with a MARK SLIP time to compare")
    ap.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="override a detector setting")
    ap.add_argument("--box", default=None, help="frog box x,y,w,h (0..1 on the upright picture); default automatic")
    ap.add_argument("--fps", type=float, default=None, help="frame rate for raw .h264 (default: trial video fps or 30)")
    ap.add_argument("--late", type=int, default=5, help="--suite: most frames a detection may be late (default 5)")
    ap.add_argument("--trace", default=None, help="write the per-frame trace of the (single) video as CSV here")
    a = ap.parse_args(argv)
    try:
        import numpy  # noqa: F401
        import av  # noqa: F401
    except ImportError as e:
        print("error: %s (pip install numpy av)" % e, file=sys.stderr)
        return 2
    params = fs.merge_params(parse_sets(a.set))
    box = [float(v) for v in a.box.split(",")] if a.box else None
    if box is not None and not fs.valid_box(box):
        print("error: --box must be four numbers x,y,w,h inside 0..1", file=sys.stderr)
        return 2
    if a.suite:
        return run_suite(a.suite, params, box, a.late)
    if not a.videos:
        ap.print_help()
        return 2
    rec = load_trial(a.trial) if a.trial else None
    for v in a.videos:
        vinfo = (rec or {}).get("video") or {}
        fps = a.fps or vinfo.get("fps") or 30.0
        det = replay_one(v, params, box, fps)
        s = det.summary()
        fired = s["fired"]
        print("video: %s" % v)
        print("  frames %d, analysed %d, mean %.2f ms per frame, box %s (%s), slip threshold %s px"
              % (s["frames"], s["analysed"], s["proc_ms_mean"] or 0, s["box"], s["box_source"] or "none",
                 s["thr_px"]))
        if s["video_gaps"]:
            print("  video gaps (s): %s" % s["video_gaps"])
        if fired:
            print("  AUTO SLIP: %s at video time %s (frame %s); movement began at %s (frame %s); "
                  "moved %.1f px, match %.2f" % (fired["reason"], fmt_t(fired["fire_t"]), fired["fire_seq"],
                                                 fmt_t(fired["onset_t"]), fired["onset_seq"], fired["disp_px"],
                                                 fired["score"]))
        else:
            print("  AUTO SLIP: none (%s)" % det.note)
        if rec is not None:
            lab = (rec.get("meta") or {}).get("lab") or {}
            off = vinfo.get("video_offset_s")
            man = lab.get("manual_slip_t_s", lab.get("slip_t_s") if lab.get("slip_source") != "auto" else None)
            if man is not None and off is not None:
                mv = man - off
                print("  MARK SLIP press: video time %.3f s" % mv)
                if fired:
                    print("  difference: auto onset %+.3f s, auto fire %+.3f s relative to the press "
                          "(negative = the detector saw it first)" % (fired["onset_t"] - mv, fired["fire_t"] - mv))
            else:
                print("  MARK SLIP press: none in this trial record (or the trial has no video offset)")
        if a.trace:
            with open(a.trace, "w", newline="") as f:
                w = csv.writer(f)
                w.writerow(s["trace"]["columns"])
                w.writerows(s["trace"]["rows"])
            print("  trace written to %s" % a.trace)
    print("settings: " + " ".join("%s=%s" % (k, params[k]) for k in sorted(params)))
    return 0


def run_suite(folder, params, box, late_max):
    names = sorted(n for n in os.listdir(folder) if n.endswith(".h264"))
    if not names:
        print("error: no .h264 clips in %s (make them: python3 tools/make_slip_clips.py)" % folder, file=sys.stderr)
        return 2
    print("%-16s %-9s %-9s %-9s %-6s %-6s %-8s %-6s %s" % ("clip", "expected", "detected", "onset", "late",
                                                           "false", "ms/frame", "box", "result"))
    bad = 0
    for n in names:
        path = os.path.join(folder, n)
        truth = fs.load_sidecar(path) or {}
        det = replay_one(path, params, box, truth.get("fps", 30.0), truth)
        s = det.summary()
        f = s["fired"]
        exp = truth.get("slip_frame")
        if exp is None:
            false = 1 if f else 0
            ok = not f
            late = "-"
        else:
            false = 1 if (f and f["fire_seq"] < exp) else 0
            late_n = None if not f else f["fire_seq"] - exp
            ok = f is not None and 0 <= late_n <= late_max
            late = "-" if late_n is None else "%+d" % late_n
        bad += 0 if ok else 1
        print("%-16s %-9s %-9s %-9s %-6s %-6d %-8s %-6s %s" % (
            n[:-5], "-" if exp is None else "f%d" % exp, "-" if not f else "f%d" % f["fire_seq"],
            "-" if not f else "f%d" % f["onset_seq"], late, false, s["proc_ms_mean"],
            s["box_source"] or "none", "PASS" if ok else "FAIL (%s)" % (det.note,)))
    print("settings: " + " ".join("%s=%s" % (k, params[k]) for k in sorted(params)))
    print("%d of %d clips pass" % (len(names) - bad, len(names)))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
