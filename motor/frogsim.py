#!/usr/bin/env python3
"""frogsim: a physics-driven, rigged and photo-textured tree frog on the Froggy drum, seen by the co-rotating camera.

Replaces the scripted blob of tools/make_slip_clips.py as the yardstick for the slip detector (froggy_slip.py).
Three layers, usable on their own:

1. Physics (FrogSim, numpy only). The frog sits at radius R on the drum's top face (shear test: the centrifugal load
   lies in the plate) or on the outside of the tube wall (normal test: the centrifugal load pulls it off the wall,
   gravity and the ramp shear it along the wall). The camera on the drum axis sees both (CAD: froggy-cad V12.8,
   lens on the axis tilted 55 degrees towards the wall, a wall frog and a disc frog in out/froggy_v12_8/frogs_closeup).
   Load: F = m w^2 r radial plus m r alpha tangential during ramps (Euler), Coriolis once anything moves, gravity.
   Capacity: four toe-pad groups and the belly, each with a contact area and a shear and an adhesion stress drawn
   from the literature ranges in Frog/research/02-tree-frog-adhesion (below, LIT), with trial-to-trial randomness;
   wet surfaces scale them down (Endlein et al. 2013: about one tenth when flooded). Load is shared by pad stiffness,
   so the weakest pad lets go first (partial slip: the body pivots about the remaining pads, the foot re-grips).
   Before failure the frog breathes, makes small posture shifts, hunkers and leans as the load rises, repositions
   single limbs (a foot lifts and replants, and that pad carries nothing meanwhile), and sometimes walks a step or
   turns (the hard false-positive cases). Failure modes: partial slip, slow creep (rate-dependent boundary friction),
   stick-slip, clean slide, sudden fly-off. Once sliding, the body moves in the rotating frame under centrifugal,
   Euler and Coriolis terms with kinetic friction, so the path curves against the turning direction.
   Every frame: body pose, the four feet (position, lift, contact state), load use, and the ground truth events
   (first pad release, whole-body slip onset, moved 5 % and 12 % of the body length, fly-off, out of the picture).

2. The frog's picture (FrogRenderer): a rigged 3D frog (Quaternius "Frog", CC0, 28 bones, IK feet) rendered headless
   by Blender from below, the bones driven by the physics (feet at the pad positions, lift and replant, hunker,
   breathing, body lean), skinned with crops of a real photograph of a tree frog's underside (CC BY-SA 3.0, see
   testdata/frog-assets/SOURCES.txt). One Blender process serves many frames (Cycles on the CPU, about 10 ms each,
   no GPU context, so no window and no Dock icon); poses repeat while the frog sits still, so they are cached.

3. The scene (Scene): what the drum camera really sees, through its true pose and lens (froggy-cad V12.8: lens on
   the drum axis 121 mm up, tilted 55 degrees towards the wall, picture level; Arducam UC-261 equidistant fisheye,
   194 degrees across the width). The lab (the real room from a frame of the camera Pi, the CAD cage and its canvas
   mesh, the deck) is a panorama fixed in the lab; every pixel looks along its own ray turned about the DRUM AXIS by
   the drum angle, so the room sweeps along arcs about the point where the axis lands in the picture (320, 59),
   not about the picture centre (CW: leftwards across the lower picture). Motion blur over the exposure, rolling
   shutter per sensor row. The drum's own parts (base, posts, slotted top, LED faceplate) are a CAD render through
   the same lens, in front of everything and still in the picture. The frog is placed by casting each pixel's ray
   onto the top disc's upper face or the tube's outer face, so its position, size and foreshortening follow the real
   camera. Lighting on the frog that changes with the drum angle; on wet trials only (--surface wet) a few small
   water drops, a smear and glints on the acrylic (a dry trial, the default picture, has none of them); exposure noise and auto-exposure drift; then H.264 like the camera (640 x 480, 30 fps, baseline, keyframe every
   15, mounted upside down) with dropped and late frames. Assets: testdata/frog-assets/camera/ (SOURCES.txt there).

    python3 frogsim.py --demo out.h264             # one random trial, its truth next to it (out.json)
    python3 frogsim.py --demo out.h264 --mode creep --face wall --surface wet --seed 4

Dependencies: numpy, PyAV, Pillow, Blender (the frog picture; the camera assets once). froggy_slip.py does not import
this.
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ASSETS = os.path.join(HERE, "testdata", "frog-assets")
MODEL = os.path.join(ASSETS, "candidates", "quaternius-frog-a", "frog.glb")
SKIN_BELLY = os.path.join(ASSETS, "skin_belly.png")
SKIN_LIMB = os.path.join(ASSETS, "skin_limb.png")
SKIN_PHOTO = os.path.join(ASSETS, "photos", "Tree_frog_underside.jpg")
BLENDER_SCRIPT = os.path.join(HERE, "tools", "frogsim_blender.py")
ROOM_SAMPLE = os.path.join(HERE, "testdata", "zero-sample.h264")

G = 9.81
W, H, FPS = 640, 480, 30
CX, CY = 320.0, 240.0
PLATE_R = 0.0762            # top plate / tube outer radius, m (froggy-cad parts/datums.py: DRUM_OD 152.4 mm)
TUBE_R = 0.0762

# Rest pose of the rigged model (model units: x = the frog's left, y = towards its tail), measured by
# tools/frogsim_blender.py at start-up ({"cmd": "info"}); the physics needs it without Blender.
MODEL_SVL = 3.0952
MODEL_REST_FEET = {"FL": (1.0701, -0.8481), "FR": (-1.0572, -0.8481), "HL": (1.3260, 0.4216), "HR": (-1.3131, 0.4216)}
MODEL_CENTRE_Y = -0.17          # body centre (between snout -1.72 and vent 1.37) in model y
FEET = ("FL", "FR", "HL", "HR")

# ------------------------------------------------------------------------------------------------------------------
# Literature ranges (Frog/research/02-tree-frog-adhesion/report.md and the sponsor back-calculations)
# ------------------------------------------------------------------------------------------------------------------
LIT = {
    # Hanna & Barnes 1991: 8.6 g frog, total toe-pad contact area 63 mm^2; area scales about as mass^(2/3)
    "pad_area_ref_mm2": 63.0, "pad_area_ref_g": 8.6,
    # toe-pad shear (friction) stress, mN/mm^2: Federle et al. 2006 median 1.08 kPa single toe; Hanna & Barnes
    # 1.2 mN/mm^2; Langowski et al. 2018 compile up to 6.21 (Rhacophorus dennysi). Lognormal, median 1.6.
    "pad_shear_median": 1.6, "pad_shear_sigma": 0.45, "pad_shear_lo": 0.6, "pad_shear_hi": 6.2,
    # normal adhesion is about half the shear at detachment (Federle & Labonte 2019, slope 0.5)
    "adh_over_shear": 0.5,
    # belly / thigh skin: an auxiliary, weaker attachment (Endlein et al. 2013; Langowski 2018 "belly skin aids")
    "belly_area_frac": 0.18, "belly_contact": (0.25, 0.7), "belly_shear": (0.05, 0.3),
    # wet / flooded: forces drop to about one tenth (Endlein et al. 2013); a wet film is milder
    "wet_shear": (0.15, 0.5), "wet_adh": (0.1, 0.4),
    # plain skin friction against acrylic under the frog's own weight (top face only)
    "mu_weight": 0.3,
}

MODES = ("partial", "creep", "stickslip", "clean", "flyoff")
NOSLIP_KINDS = ("still", "reposition", "walk", "turn")


def _lognorm(rng, median, sigma):
    return float(median * math.exp(sigma * rng.standard_normal()))


def sample_frog(rng, face=None, surface=None, mass_g=None, length_cm=None, mode=None):
    """A random frog: body, station, pads and the failure character. Every number is in the returned dict."""
    face = face or ("top" if rng.random() < 0.65 else "wall")
    surface = surface or ("dry" if rng.random() < 0.7 else "wet")
    if length_cm is None:
        length_cm = float(np.clip(math.exp(rng.normal(math.log(5.0), 0.25)), 2.0, 10.0))
    if mass_g is None:
        mass_g = float(5.0 * (length_cm / 5.0) ** 3 * math.exp(rng.normal(0, 0.12)))
    mode = mode or str(rng.choice(MODES))
    m = mass_g / 1000.0
    L = length_cm / 100.0
    a_tot = LIT["pad_area_ref_mm2"] * (mass_g / LIT["pad_area_ref_g"]) ** (2.0 / 3.0)
    wet = surface == "wet"
    ws = rng.uniform(*LIT["wet_shear"]) if wet else 1.0
    wa = rng.uniform(*LIT["wet_adh"]) if wet else 1.0
    tau0 = float(np.clip(_lognorm(rng, LIT["pad_shear_median"], LIT["pad_shear_sigma"]),
                         LIT["pad_shear_lo"], LIT["pad_shear_hi"]))
    pads = {}
    het = 0.12 if mode in ("clean", "flyoff") else 0.25
    for k in FEET:
        share = 0.2 if k[0] == "F" else 0.3
        area = a_tot * share * math.exp(rng.normal(0, 0.12))
        tau = tau0 * math.exp(rng.normal(0, het)) * ws
        sig = LIT["adh_over_shear"] * tau / ws * wa * math.exp(rng.normal(0, 0.2))
        pads[k] = {"area_mm2": area, "shear_mN": area * tau, "adh_mN": area * sig,
                   "stiff": area * tau * math.exp(rng.normal(0, 0.12))}   # stiffer where it holds more
    belly_area = LIT["belly_area_frac"] * (L * 1000) ** 2 * rng.uniform(*LIT["belly_contact"])
    tb = rng.uniform(*LIT["belly_shear"]) * ws
    belly = {"area_mm2": belly_area, "shear_mN": belly_area * tb,
             "adh_mN": belly_area * tb * LIT["adh_over_shear"] / ws * wa}
    if face == "wall":                 # a frog that cannot hang on the tube at rest is not put there
        s_now = sum(p["shear_mN"] for p in pads.values()) / 1000.0
        need = rng.uniform(1.6, 3.0) * m * G
        if s_now < need:
            for p in pads.values():
                p["shear_mN"] *= need / s_now
    f = {"face": face, "surface": surface, "mass_g": round(mass_g, 3), "length_cm": round(length_cm, 3),
         "m": m, "L": L, "mode": mode, "pads": pads, "belly": belly,
         "radius_m": (rng.uniform(0.042, 0.062) if face == "top" else TUBE_R + 0.004),
         "heading": 0.0, "lean_gain": rng.uniform(0.008, 0.02), "breath_hz": rng.uniform(1.2, 2.8),
         "breath_amp": rng.uniform(0.5, 1.0), "rk": 0.5, "cv": 0.0, "v0": 0.002, "heal": 0.9, "u_creep": None,
         "creep_v": 0.0, "weak_pad": None, "spin": 0.0, "fly_rk": None}
    # the frog faces against the load (head towards the drum axis / up the wall) give or take
    f["heading"] = math.pi + rng.normal(0, 0.6) if face == "top" else math.pi / 2 + rng.normal(0, 0.6)
    if mode == "clean":
        f["rk"] = rng.uniform(0.35, 0.7)
    elif mode == "partial":
        f["weak_pad"] = str(rng.choice(FEET))
        f["weak_at"] = rng.uniform(0.5, 0.68)        # this pad lets go when the whole frog uses this much
        f["rk"] = rng.uniform(0.4, 0.7)
    elif mode == "creep":
        f["u_creep"] = rng.uniform(0.82, 0.93)
        f["creep_v"] = rng.uniform(0.01, 0.03) * L / 0.05         # m/s at full load, scaled with size
        f["rk"] = rng.uniform(0.45, 0.7)
    elif mode == "stickslip":
        f["rk"] = rng.uniform(0.6, 0.85)
        f["heal"] = rng.uniform(1.0, 1.08)          # contact ageing: static friction grows while stuck
        f["jerk"] = rng.uniform(0.02, 0.07)         # slip distance before the pads catch again, body lengths
    elif mode == "flyoff":
        f["rk"] = rng.uniform(0.02, 0.08)
        f["spin"] = rng.uniform(-6, 6)
        if face == "wall":       # pull-off fails first: weak adhesion against good shear
            for p in pads.values():
                p["adh_mN"] *= 0.5
            belly["adh_mN"] *= 0.5
    return f


def capacities(f, lifted=()):
    """(shear capacity N, adhesion capacity N) of the pads still down plus the belly."""
    s = sum(p["shear_mN"] for k, p in f["pads"].items() if k not in lifted) + f["belly"]["shear_mN"]
    a = sum(p["adh_mN"] for k, p in f["pads"].items() if k not in lifted) + f["belly"]["adh_mN"]
    s = s / 1000.0 + (LIT["mu_weight"] * f["m"] * G if f["face"] == "top" else 0.0)
    return s, a / 1000.0


def predicted_slip_rpm(f):
    """Speed at which the steady load (no ramp, no lifted feet) uses up the capacity: the m w^2 r check."""
    s, a = capacities(f)
    m, r = f["m"], f["radius_m"]
    if f["face"] == "top":
        w2 = s / (m * r)
    else:
        gs = (m * G / s) ** 2
        if gs >= 1:
            return 0.0
        w2 = a * math.sqrt(1 - gs) / (m * r)
    return math.sqrt(max(w2, 0.0)) * 60 / (2 * math.pi)


# ------------------------------------------------------------------------------------------------------------------
# Physics
# ------------------------------------------------------------------------------------------------------------------
def _rot(a):
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, -s], [s, c]])


def _box(a, r):
    """Separable box blur of radius r with edge padding (keeps the shape for any size)."""
    k = 2 * r + 1
    p = np.pad(a, r, mode="edge")
    c = np.cumsum(np.pad(p, ((0, 0), (1, 0))), axis=1)
    p = (c[:, k:] - c[:, :-k]) / k
    c = np.cumsum(np.pad(p, ((1, 0), (0, 0))), axis=0)
    return ((c[k:, :] - c[:-k, :]) / k).astype(np.float32)


def _ease(x):
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


class FrogSim:
    """Plane coordinates in metres at the frog's station. Top face: x radial outward, y along the turning direction.
    Wall: x along the turning direction, y up the tube. yaw: body heading (nose) from +x towards +y.
    step(dt, omega, alpha) advances; frame() gives the state for the renderer and the truth."""

    SUB = 8                      # physics sub-steps per video frame

    def __init__(self, f, rng, behaviours=None):
        self.f, self.rng = f, rng
        self.t = 0.0
        L = f["L"]
        self.k = L / MODEL_SVL                                     # metres per model unit
        self.p = np.zeros(2)                                       # body centre
        self.v = np.zeros(2)
        self.yaw = f["heading"]
        self.yaw_rate = 0.0
        self.n = 0.0                                               # wall: distance off the wall
        self.vn = 0.0
        self.anchor = np.zeros(2)                                  # rest body position (moves with walking)
        self.anchor_yaw = self.yaw
        sprawl = rng.uniform(0.95, 1.15)
        self.feet = {}
        for k in FEET:
            mx, my = MODEL_REST_FEET[k]
            self.feet[k] = {"pos": self._body_to_plane(np.array([mx, my - MODEL_CENTRE_Y]) * self.k * sprawl),
                            "lift": 0.0, "state": "stuck", "cap": 1.0, "regrip_t": None, "drag": np.zeros(2)}
        self.phase = "stuck"         # stuck, creep, slide, air, gone
        self.u = 0.0
        self.events = {"t_pad_release": None, "t_slip_onset": None, "t_move5": None, "t_move12": None,
                       "t_flyoff": None, "t_creep": None, "t_restick": [], "pad_releases": []}
        self.p_onset = None
        self.breath_ph = rng.uniform(0, 2 * math.pi)
        self.posture = np.zeros(3)                                  # dx, dy, dyaw (small shifts)
        self.posture_to = np.zeros(3)
        self.next_posture = rng.uniform(0.8, 3.0)
        self.voluntary = []                                         # [kind, t0, t1, data]
        self.vol_log = []
        self.behaviours = list(behaviours or [])                    # [(t, kind, data)] scheduled
        self.pivot = None                                           # partial slip: (t0, t1, dyaw, shift)
        if f.get("weak_pad") and not f.get("_weak_done"):
            # size the weak pad so it lets go when the whole frog is at weak_at of its capacity
            k = f["weak_pad"]
            w = 2 * math.pi / 60 * max(30.0, 0.7 * predicted_slip_rpm(f))
            u = self.utilisation(w, 0.0)[0]
            c = self.pad_util(w, 0.0)[k] / max(u, 1e-9) * f["weak_at"]
            f["pads"][k]["shear_mN"] *= c
            f["pads"][k]["adh_mN"] *= c
            f["_weak_done"] = True
        self.jerk_from = None
        self.hunker = 0.0
        self.omega = 0.0
        self.theta = 0.0                                            # drum angle (rad)

    # --- geometry helpers ---
    def _body_to_plane(self, b_model_m):
        """Model-frame offset (x = frog's left, y = tailwards) in metres -> plane offset, with the current yaw."""
        fwd = np.array([math.cos(self.yaw), math.sin(self.yaw)])
        left = np.array([-fwd[1], fwd[0]])
        return self.p + left * b_model_m[0] - fwd * b_model_m[1]

    def _plane_to_body(self, q):
        fwd = np.array([math.cos(self.yaw), math.sin(self.yaw)])
        left = np.array([-fwd[1], fwd[0]])
        d = q - self.p
        return np.array([d @ left, -(d @ fwd)])

    def lifted(self):
        return tuple(k for k, ft in self.feet.items() if ft["state"] != "stuck")

    # --- loads ---
    def applied(self, omega, alpha):
        """(in-plane load per unit mass (2,), normal pull-off per unit mass) on a frog at rest in the drum frame."""
        f = self.f
        if f["face"] == "top":
            r = np.array([f["radius_m"] + self.p[0], self.p[1]])
            a = omega * omega * r + alpha * np.array([r[1], -r[0]])
            return a, 0.0
        r = f["radius_m"] + self.n
        a = np.array([-alpha * r, -G])
        return a, omega * omega * r

    def capacity(self):
        f = self.f
        if getattr(self, "restick_cap", None) is not None:
            s0, a0 = self._capacity()
            k = self.restick_cap / max(self.S_ref, 1e-9)
            return s0 * k, a0 * k
        return self._capacity()

    def full_capacity(self):
        """Every pad down at its current grip (what the contacts can give while sliding, before kinetic ratio)."""
        f = self.f
        s = sum(p["shear_mN"] * self.feet[k]["cap"] for k, p in f["pads"].items()) + f["belly"]["shear_mN"]
        a = sum(p["adh_mN"] * self.feet[k]["cap"] for k, p in f["pads"].items()) + f["belly"]["adh_mN"]
        return s / 1000.0 + (LIT["mu_weight"] * f["m"] * G if f["face"] == "top" else 0.0), a / 1000.0

    def _capacity(self):
        f = self.f
        s = sum(p["shear_mN"] * self.feet[k]["cap"] for k, p in f["pads"].items() if self.feet[k]["state"] == "stuck")
        a = sum(p["adh_mN"] * self.feet[k]["cap"] for k, p in f["pads"].items() if self.feet[k]["state"] == "stuck")
        s += f["belly"]["shear_mN"]
        a += f["belly"]["adh_mN"]
        s = s / 1000.0 + (LIT["mu_weight"] * f["m"] * G if f["face"] == "top" else 0.0)
        return s, a / 1000.0

    def utilisation(self, omega, alpha):
        a, an = self.applied(omega, alpha)
        S, A = self.capacity()
        m = self.f["m"]
        us = m * float(np.hypot(*a)) / max(S, 1e-9)
        un = m * an / max(A, 1e-9) if self.f["face"] == "wall" else 0.0
        return math.hypot(us, un), us, un, a

    def pad_util(self, omega, alpha):
        """Per stuck pad: share of the load by stiffness over its own capacity."""
        a, an = self.applied(omega, alpha)
        m = self.f["m"]
        stuck = [k for k in FEET if self.feet[k]["state"] == "stuck"]
        # the belly carries its capacity's share first (soft, large); the pads share the rest by stiffness
        S, A = self.capacity()
        Fs = m * float(np.hypot(*a))
        Fn = m * an
        bel = self.f["belly"]
        wf = LIT["mu_weight"] * m * G if self.f["face"] == "top" else 0.0
        frac_s = (bel["shear_mN"] / 1000.0 + wf) / max(S, 1e-9)
        frac_n = (bel["adh_mN"] / 1000.0) / max(A, 1e-9)
        ks = sum(self.f["pads"][k]["stiff"] for k in stuck) or 1.0
        out = {}
        for k in stuck:
            p = self.f["pads"][k]
            sh = (1 - frac_s) * Fs * p["stiff"] / ks
            nn = (1 - frac_n) * Fn * p["stiff"] / ks
            cs = p["shear_mN"] * self.feet[k]["cap"] / 1000.0
            cn = p["adh_mN"] * self.feet[k]["cap"] / 1000.0
            out[k] = math.hypot(sh / max(cs, 1e-9), nn / max(cn, 1e-9) if self.f["face"] == "wall" else 0.0)
        return out

    # --- behaviour ---
    def schedule(self, t, kind, data=None):
        self.behaviours.append((t, kind, data or {}))
        self.behaviours.sort(key=lambda b: b[0])

    def _start_voluntary(self, kind, data):
        rng, L = self.rng, self.f["L"]
        t0 = self.t
        if kind == "reposition":
            k = data.get("foot") or str(rng.choice(FEET))
            if self.feet[k]["state"] != "stuck":
                return
            T = rng.uniform(0.25, 0.5)
            d = rng.normal(0, 0.06, 2) * L
            self.voluntary.append({"kind": kind, "t0": t0, "t1": t0 + T, "foot": k,
                                   "from": self.feet[k]["pos"].copy(), "to": self.feet[k]["pos"] + d})
            self.feet[k]["state"] = "lifted"
        elif kind == "walk":
            T = rng.uniform(0.5, 0.9)
            ang = self.yaw + rng.normal(0, 0.5) + (math.pi if rng.random() < 0.15 else 0.0)
            d = np.array([math.cos(ang), math.sin(ang)]) * rng.uniform(0.08, 0.25) * L
            self.voluntary.append({"kind": kind, "t0": t0, "t1": t0 + T, "d": d, "p0": self.anchor.copy(),
                                   "feet0": {k: self.feet[k]["pos"].copy() for k in FEET}, "dyaw": 0.0,
                                   "yaw0": self.anchor_yaw})
        elif kind == "turn":
            T = rng.uniform(0.6, 1.0)
            dyaw = rng.choice([-1, 1]) * rng.uniform(0.25, 0.7)
            self.voluntary.append({"kind": kind, "t0": t0, "t1": t0 + T, "d": np.zeros(2), "p0": self.anchor.copy(),
                                   "feet0": {k: self.feet[k]["pos"].copy() for k in FEET}, "dyaw": dyaw,
                                   "yaw0": self.anchor_yaw})
        self.vol_log.append([round(t0, 3), round(self.voluntary[-1]["t1"], 3), kind] if self.voluntary else None)

    def _run_voluntary(self):
        done = []
        for vo in self.voluntary:
            x = (self.t - vo["t0"]) / (vo["t1"] - vo["t0"])
            if vo["kind"] == "reposition":
                ft = self.feet[vo["foot"]]
                if ft["state"] == "lifted":
                    e = _ease(x)
                    ft["pos"] = vo["from"] * (1 - e) + vo["to"] * e
                    ft["lift"] = 0.25 * self.f["L"] * math.sin(math.pi * min(max(x, 0), 1))
                if x >= 1:
                    ft["lift"], ft["state"] = 0.0, "stuck"
                    done.append(vo)
            else:
                # body moves over the whole step; feet step in two diagonal pairs (FL+HR first, then FR+HL)
                e = _ease(x)
                self.anchor = vo["p0"] + vo["d"] * e
                self.anchor_yaw = vo["yaw0"] + vo["dyaw"] * e
                R = _rot(vo["dyaw"])
                for k in FEET:
                    first = k in ("FL", "HR")
                    a, b = (0.0, 0.47) if first else (0.53, 1.0)
                    y = (x - a) / (b - a)
                    target = vo["p0"] + vo["d"] + R @ (vo["feet0"][k] - vo["p0"])
                    ft = self.feet[k]
                    if 0 < y < 1:
                        ft["state"] = "lifted"
                        ft["pos"] = vo["feet0"][k] * (1 - _ease(y)) + target * _ease(y)
                        ft["lift"] = 0.2 * self.f["L"] * math.sin(math.pi * y)
                    elif y >= 1 and ft["state"] == "lifted":
                        ft["pos"], ft["lift"], ft["state"] = target, 0.0, "stuck"
                if x >= 1:
                    for k in FEET:
                        if self.feet[k]["state"] == "lifted":
                            self.feet[k]["state"], self.feet[k]["lift"] = "stuck", 0.0
                    done.append(vo)
        for vo in done:
            self.voluntary.remove(vo)

    # --- the step ---
    def step(self, dt, omega, alpha):
        f, rng, L, m = self.f, self.rng, self.f["L"], self.f["m"]
        self.t += dt
        self.omega = omega
        self.theta += omega * dt
        self.breath_ph += 2 * math.pi * f["breath_hz"] * dt
        if self.phase in ("stuck", "creep"):
            while self.behaviours and self.behaviours[0][0] <= self.t:
                _, kind, data = self.behaviours.pop(0)
                if self.phase == "stuck" and not self.voluntary:
                    self._start_voluntary(kind, data)
            self._run_voluntary()
            # re-grip of a pad that let go
            for k, ft in self.feet.items():
                if ft["state"] == "released" and ft["regrip_t"] is not None and self.t >= ft["regrip_t"]:
                    ft["state"], ft["lift"], ft["regrip_t"] = "stuck", 0.0, None
                    ft["cap"] = rng.uniform(0.7, 1.0)
                elif ft["state"] == "released":
                    ft["lift"] = max(0.0, ft["lift"] - 0.5 * L * dt) if ft["regrip_t"] is None else \
                        0.15 * L * math.sin(math.pi * min(1.0, (ft["regrip_t"] - self.t) / 0.4))
            # pads that are overloaded let go (stiffness-weighted share over own capacity)
            for k, uk in self.pad_util(omega, alpha).items():
                if uk > 1.0:
                    ft = self.feet[k]
                    ft["state"] = "released"
                    a, _ = self.applied(omega, alpha)
                    ad = a / (np.hypot(*a) + 1e-12)
                    ft["pos"] = ft["pos"] + ad * rng.uniform(0.04, 0.12) * L
                    ft["lift"] = 0.08 * L
                    ft["regrip_t"] = self.t + rng.uniform(0.2, 0.6)
                    if self.events["t_pad_release"] is None:
                        self.events["t_pad_release"] = round(self.t, 4)
                    self.events["pad_releases"].append([round(self.t, 4), k])
                    if self.pivot is None:
                        # the body pivots about the pads still down
                        side = 1.0 if k in ("FL", "HL") else -1.0
                        self.pivot = (self.t, self.t + rng.uniform(0.1, 0.2), side * rng.uniform(0.06, 0.2),
                                      ad * rng.uniform(0.015, 0.035) * L)
            u, us, un, a = self.utilisation(omega, alpha)
            self.u = u
            if u > 1.0 or (f["face"] == "wall" and un > 1.0):
                self._onset(un > us and f["face"] == "wall" or (f["mode"] == "flyoff" and f["face"] == "wall"))
            elif f["u_creep"] is not None and u > f["u_creep"]:
                if self.phase != "creep":
                    self.phase = "creep"
                    self.events["t_creep"] = round(self.t, 4)
                    if self.events["t_slip_onset"] is None:
                        self.events["t_slip_onset"] = round(self.t, 4)
                        self.p_onset = self.p.copy()
                vdir = a / (np.hypot(*a) + 1e-12)
                vc = f["creep_v"] * ((u - f["u_creep"]) / (1.0 - f["u_creep"])) ** 2
                step = vdir * vc * dt
                self.anchor = self.anchor + step
                for ft in self.feet.values():
                    ft["pos"] = ft["pos"] + step
            elif self.phase == "creep":
                self.phase = "stuck"
            # body: lean with the load, hunker, posture shifts, pivot of a partial slip
            self.hunker = _ease((u - 0.35) / 0.5)
            if self.t >= self.next_posture:
                self.posture_to = np.array([rng.normal(0, 0.01) * L, rng.normal(0, 0.01) * L, rng.normal(0, 0.025)])
                self.next_posture = self.t + rng.uniform(1.0, 3.5)
            self.posture += (self.posture_to - self.posture) * min(1.0, dt / 0.25)
            lean = f["lean_gain"] * u * L * (a / (np.hypot(*a) + 1e-12))
            piv = np.zeros(2)
            dyaw = 0.0
            if self.pivot is not None:
                e = _ease((self.t - self.pivot[0]) / (self.pivot[1] - self.pivot[0]))
                piv, dyaw = self.pivot[3] * e, self.pivot[2] * e
                if e >= 1.0:                       # done: the new posture becomes the rest pose
                    self.anchor = self.anchor + piv
                    self.anchor_yaw += dyaw
                    piv, dyaw = np.zeros(2), 0.0
                    self.pivot = None
            self.p = self.anchor + lean + self.posture[:2] + piv
            self.yaw = self.anchor_yaw + self.posture[2] + dyaw
            self.v[:] = 0.0
        elif self.phase == "slide":
            self._slide(dt, omega, alpha)
        elif self.phase == "air":
            self._air(dt, omega, alpha)
        self._truth()

    def _onset(self, peel):
        f = self.f
        if self.events["t_slip_onset"] is None:
            self.events["t_slip_onset"] = round(self.t, 4)
            self.p_onset = self.p.copy()
        if self.events["t_pad_release"] is None:
            self.events["t_pad_release"] = round(self.t, 4)
        self.S_dyn, self.A_dyn = self.full_capacity()
        if getattr(self, "restick_cap", None) is not None:
            k = self.restick_cap / max(self.S_ref, 1e-9)
            self.S_dyn, self.A_dyn = self.S_dyn * k, self.A_dyn * k
        self.S_ref = self.full_capacity()[0]
        # bake the pivot and lean into the anchor so nothing jumps
        self.anchor, self.anchor_yaw = self.p.copy(), self.yaw
        self.pivot = None
        self.voluntary = []
        if f["face"] == "wall" and peel:
            self.phase = "air"
            self.events["t_flyoff"] = round(self.t, 4)
            for ft in self.feet.values():
                ft["state"] = "free"
            self.yaw_rate = self.rng.uniform(-2, 2) + f["spin"]
        else:
            self.phase = "slide"
            for ft in self.feet.values():
                ft["state"] = "sliding"
                ft["lift"] = 0.0
            self.yaw_rate = self.rng.normal(0, 0.4) + f["spin"]

    def _slide(self, dt, omega, alpha):
        f, m, L = self.f, self.f["m"], self.f["L"]
        a, an = self.applied(omega, alpha)
        if f["face"] == "top":
            cor = 2 * omega * np.array([self.v[1], -self.v[0]])
        else:
            cor = np.zeros(2)
            an += 2 * omega * self.v[0]
        sp = float(np.hypot(*self.v))
        boost = min(1.0 + f["cv"] * math.log1p(sp / f["v0"]), 1.3) if f["cv"] else 1.0
        fk = f["rk"] * self.S_dyn * boost / m
        if f["face"] == "wall" and an * m > self.A_dyn:
            self._onset(True)
            return
        tot = a + cor
        if sp > 1e-6:
            acc = tot - fk * self.v / sp
            nv = self.v + acc * dt
            if nv @ self.v <= 0:                  # friction stopped it within this step
                nv = np.zeros(2)
        else:
            mag = float(np.hypot(*tot))
            nv = (tot * (1 - fk / mag) * dt) if mag > fk else np.zeros(2)
        self.v = nv
        dp = self.v * dt
        self.p = self.p + dp
        self.anchor = self.p.copy()
        self.yaw += self.yaw_rate * dt
        self.anchor_yaw = self.yaw
        sp = float(np.hypot(*self.v))
        # feet slide with the body and trail behind it
        trail = -self.v / (sp + 1e-9) * min(0.08 * L, 2.0 * sp * 0.05) if sp > 0 else np.zeros(2)
        for k, ft in self.feet.items():
            ft["pos"] = ft["pos"] + dp + (trail - ft["drag"]) * min(1.0, dt / 0.05)
            ft["drag"] = ft["drag"] + (trail - ft["drag"]) * min(1.0, dt / 0.05)
        # stick-slip: the pads catch again after a short jerk; ageing contacts hold until the load grows again
        if f["mode"] == "stickslip" and not getattr(self, "broke", False):
            if self.jerk_from is None:
                self.jerk_from = self.p.copy()
            if float(np.hypot(*(self.p - self.jerk_from))) > f["jerk"] * L:
                cap = f["heal"] * self.S_dyn
                if m * float(np.hypot(*a)) < cap and len(self.events["t_restick"]) < 6:
                    self.phase = "stuck"
                    self.anchor = self.p.copy()
                    for ft in self.feet.values():
                        ft["state"], ft["cap"], ft["drag"] = "stuck", 1.0, np.zeros(2)
                    self.v[:] = 0
                    self.yaw_rate = 0.0
                    self.events["t_restick"].append(round(self.t, 4))
                    self.S_ref = self.full_capacity()[0]
                    self.restick_cap = cap
                    f["heal"] *= 0.97
                    self.jerk_from = None
                    return
                self.broke = True
        if f["face"] == "top" and math.hypot(f["radius_m"] + self.p[0], self.p[1]) > PLATE_R + 0.01:
            if self.events["t_flyoff"] is None:
                self.events["t_flyoff"] = round(self.t, 4)
            self.phase = "gone"

    def _air(self, dt, omega, alpha):
        f = self.f
        a, an = self.applied(omega, alpha)
        a = a + np.array([-2 * omega * self.vn, 0.0])
        self.v = self.v + a * dt
        self.vn += (an + 2 * omega * self.v[0]) * dt
        self.p = self.p + self.v * dt
        self.n += self.vn * dt
        self.yaw += self.yaw_rate * dt
        for ft in self.feet.values():
            ft["pos"] = ft["pos"] + self.v * dt
            ft["lift"] = ft["lift"] + 0.1 * f["L"] * dt
        if self.n > 0.12:
            self.phase = "gone"

    def _truth(self):
        ev = self.events
        if self.p_onset is not None:
            d = float(np.hypot(*(self.p - self.p_onset))) + (self.n if self.f["face"] == "wall" else 0.0)
            if ev["t_move5"] is None and d >= 0.05 * self.f["L"]:
                ev["t_move5"] = round(self.t, 4)
            if ev["t_move12"] is None and d >= 0.12 * self.f["L"]:
                ev["t_move12"] = round(self.t, 4)

    def frame(self):
        """Pose for the renderer (body frame, model units) and the plane state, for one video frame."""
        k = self.k
        feet = {}
        for kk, ft in self.feet.items():
            b = self._plane_to_body(ft["pos"]) / k
            feet[kk] = [round(float(b[0]), 4), round(float(b[1] + MODEL_CENTRE_Y), 4),
                        round(float(ft["lift"] / k), 4), 0.0]
        return {"t": round(self.t, 4), "p": [float(self.p[0]), float(self.p[1])], "yaw": float(self.yaw),
                "n": float(self.n), "v": [float(self.v[0]), float(self.v[1])], "phase": self.phase,
                "u": round(float(self.u), 4), "feet": feet,
                "states": {kk: ft["state"] for kk, ft in self.feet.items()},
                "hunker": round(float(self.hunker), 3),
                "breath": round(float(self.f["breath_amp"] * math.sin(self.breath_ph)), 3),
                "theta": float(self.theta), "omega": float(self.omega)}


def simulate(f, rng, rpm_fn, duration, fps=FPS, behaviours=None, stop_after_gone=0.4):
    """Run the physics against a speed profile rpm_fn(t); one state per video frame (frame 0 at t = 0)."""
    sim = FrogSim(f, rng, behaviours)
    sim.omega = rpm_fn(0.0) * 2 * math.pi / 60
    frames = [sim.frame()]
    n = int(round(duration * fps))
    dt = 1.0 / (fps * sim.SUB)
    gone_t = None
    for i in range(1, n):
        for s in range(sim.SUB):
            t = sim.t + dt
            w = rpm_fn(t) * 2 * math.pi / 60
            al = (rpm_fn(t + 1e-3) - rpm_fn(t - 1e-3)) / 2e-3 * 2 * math.pi / 60
            sim.step(dt, w, al)
        frames.append(sim.frame())
        if sim.phase == "gone" and gone_t is None:
            gone_t = sim.t
        if gone_t is not None and sim.t - gone_t >= stop_after_gone:
            break
    return sim, frames


# ------------------------------------------------------------------------------------------------------------------
# Trials: a random speed profile, frog and behaviour, as the score tool and the demo use them
# ------------------------------------------------------------------------------------------------------------------
def acrylic(surface, glints=0, smear=0.0):
    """What is on the acrylic in front of the frog. Dry (the default, and what the real camera sample shows): nothing,
    a clean picture. Wet (only when asked for, --surface wet or the scorer's wet trials): a few small water drops
    spread over the surface, with the smear and glints drawn for that trial. Nothing here is drawn on a dry trial."""
    if surface != "wet":
        return {"glints": 0, "smear": 0.0, "drops": 0}
    return {"glints": int(glints), "smear": float(smear), "drops": 1}


def make_trial(seed, kind=None, mode=None, face=None, surface=None):
    """kind: 'slip' (a failure mode) or 'noslip' (walking, repositioning, turning while held). Returns a dict with
    everything needed to rebuild the trial (it is deterministic in the seed)."""
    rng = np.random.default_rng(seed)
    kind = kind or ("slip" if rng.random() < 0.7 else "noslip")
    f = sample_frog(rng, face=face, surface=surface, mode=mode if kind == "slip" else "clean")
    rpm_fail = predicted_slip_rpm(f)
    if rpm_fail < 90:
        # a frog that lets go below about 90 rpm would fall off before the detector has seen the drum turn: in
        # the lab it would simply be retried; here its attachment is scaled up into a usable range
        target = float(rng.uniform(95, 160))
        for _ in range(3):
            sc = (target / max(rpm_fail, 1.0)) ** 2
            for p in f["pads"].values():
                p["shear_mN"] *= sc
                p["adh_mN"] *= sc
            f["belly"]["shear_mN"] *= sc
            f["belly"]["adh_mN"] *= sc
            rpm_fail = predicted_slip_rpm(f)
    if kind == "slip" and rpm_fail > 540:
        # slip trials use frogs that let go below the motor's 600 rpm: scale this frog's attachment down
        target = float(rng.uniform(300, 540))
        sc = (target / rpm_fail) ** 2
        for p in f["pads"].values():
            p["shear_mN"] *= sc
            p["adh_mN"] *= sc
        f["belly"]["shear_mN"] *= sc
        f["belly"]["adh_mN"] *= sc
        rpm_fail = predicted_slip_rpm(f)
    rpm0 = float(rng.uniform(40, 70))
    t_lock = 1.2
    beh = []
    if kind == "slip":
        t_fail = float(rng.uniform(2.4, 4.6))
        rate = max(15.0, (rpm_fail - rpm0) / max(0.5, t_fail - t_lock))
        if f["mode"] in ("creep", "stickslip"):     # these show on slow ramps: start nearer the failure speed
            rpm0 = max(rpm0, 0.7 * rpm_fail)
            rate = float(rng.uniform(10, 40))
            t_fail = t_lock + (rpm_fail - rpm0) / rate
        if rpm_fail <= rpm0 + 20:              # too weak a frog for this start: lower the start speed
            rpm0 = max(25.0, 0.5 * rpm_fail)
            rate = max(15.0, (rpm_fail - rpm0) / max(0.5, t_fail - t_lock))
        rate = min(rate, 200.0)
        top = 600.0
        duration = min(t_lock + (min(rpm_fail * 1.25, top) - rpm0) / rate + 1.2, 9.0)
        noslip = None
        for _ in range(int(rng.integers(0, 3)) if t_fail > 2.0 else 0):
            beh.append((float(rng.uniform(1.4, t_fail - 0.4)), "reposition", {}))
    else:
        noslip = str(rng.choice(NOSLIP_KINDS, p=[0.15, 0.35, 0.3, 0.2]))
        hold = min(rpm_fail * (rng.uniform(0.4, 0.75) if noslip in ("still", "reposition") else rng.uniform(0.35, 0.62)), 600.0)
        if hold < rpm0 + 10:
            rpm0 = max(25.0, hold * 0.6)
        rate = float(rng.uniform(40, 150))
        duration = float(rng.uniform(5.5, 7.0))
        if noslip == "reposition":
            for _ in range(int(rng.integers(2, 5))):
                beh.append((float(rng.uniform(1.6, duration - 0.6)), "reposition", {}))
        elif noslip == "walk":
            for _ in range(int(rng.integers(1, 3))):
                beh.append((float(rng.uniform(1.8, duration - 1.0)), "walk", {}))
            beh.append((float(rng.uniform(1.6, duration - 0.6)), "reposition", {}))
        elif noslip == "turn":
            beh.append((float(rng.uniform(1.8, duration - 1.2)), "turn", {}))
            beh.append((float(rng.uniform(1.6, duration - 0.6)), "reposition", {}))
        top = hold
    beh.sort(key=lambda b: b[0])
    scene = {"seed": int(rng.integers(0, 2 ** 31)), "mm_per_px": float(rng.uniform(0.36, 0.55)),
             "station_angle": float(rng.uniform(-0.6, 1.2)), "kbps": int(rng.choice([600, 1000, 1400, 1800, 1800])),
             "glints": int(rng.integers(0, 3)), "smear": float(rng.uniform(0.0, 0.25)),
             "drops": 0, "noise": float(rng.uniform(1.2, 3.0)),
             "flicker": float(rng.uniform(0.0, 0.08)), "light": float(rng.uniform(0.03, 0.12)),
             "t_readout": float(rng.uniform(0.015, 0.028)), "t_exp": float(rng.uniform(0.006, 0.02)),
             "drop_frames": [], "late_frames": []}
    nfr = int(duration * FPS)
    for _ in range(int(rng.integers(0, 3))):
        a = int(rng.integers(40, max(41, nfr - 10)))
        scene["drop_frames"] += list(range(a, a + int(rng.integers(1, 5))))
    for _ in range(int(rng.integers(0, 3))):
        scene["late_frames"].append(int(rng.integers(40, max(41, nfr - 5))))
    scene.update(acrylic(f["surface"], scene["glints"], scene["smear"]))
    return {"seed": int(seed), "kind": kind, "noslip": noslip, "frog": f, "rpm0": rpm0, "rate": float(rate),
            "top_rpm": float(top), "t_lock": t_lock, "duration": float(duration), "behaviours": beh,
            "rpm_fail_pred": rpm_fail, "scene": scene}


def trial_rpm_fn(tr):
    rpm0, rate, top, tl = tr["rpm0"], tr["rate"], tr["top_rpm"], tr["t_lock"]

    def fn(t):
        return rpm0 if t < tl else min(top, rpm0 + rate * (t - tl))
    return fn


def run_physics(tr):
    rng = np.random.default_rng(tr["seed"] + 1)
    f = json.loads(json.dumps(tr["frog"]))
    sim, frames = simulate(f, rng, trial_rpm_fn(tr), tr["duration"], behaviours=list(tr["behaviours"]))
    return sim, frames


# ------------------------------------------------------------------------------------------------------------------
# The frog's picture: Blender, headless, one process serving many poses
# ------------------------------------------------------------------------------------------------------------------
def blender_path():
    for p in (os.environ.get("FROGSIM_BLENDER"), "/Applications/Blender.app/Contents/MacOS/Blender",
              shutil.which("blender"), shutil.which("Blender")):
        if p and os.path.exists(p):
            return p
    return None


def build_assets(force=False):
    """Skin crops from the real underside photograph (belly and thigh), once."""
    if not force and os.path.exists(SKIN_BELLY) and os.path.exists(SKIN_LIMB):
        return
    from PIL import Image
    im = Image.open(SKIN_PHOTO).convert("RGB")
    im.crop((620, 960, 1080, 1340)).save(SKIN_BELLY)
    im.crop((1340, 1150, 1520, 1450)).save(SKIN_LIMB)


def read_tga(path):
    """Uncompressed 32-bit TGA (Blender's TARGA_RAW) -> (H, W, 4) uint8 RGBA, top row first."""
    with open(path, "rb") as fh:
        b = fh.read()
    idlen, w, h, desc = b[0], b[12] | b[13] << 8, b[14] | b[15] << 8, b[17]
    a = np.frombuffer(b, np.uint8, w * h * 4, 18 + idlen).reshape(h, w, 4)[:, :, [2, 1, 0, 3]]
    if not desc & 0x20:
        a = a[::-1]
    return a


class FrogRenderer:
    """Keeps one headless Blender alive; render(pose, px_per_unit) -> (luma float32, alpha float32) sprite whose
    centre is the model origin. Poses are rounded and cached (a sitting frog repeats itself)."""

    HALF = 2.7                    # model units from the centre to the sprite edge

    def __init__(self, workdir=None, cache=600, live=False):
        """live: never wait for Blender on a frame. A pose not in the cache is rendered on a helper thread while the
        frame uses the nearest sprite already made (the frog's breathing and slow foot shifts lag a frame or a few,
        invisible at 30 fps); clips for scoring keep live=False and render every pose exactly."""
        self.live = live
        self.pending = None
        self.last = None
        exe = blender_path()
        if exe is None:
            raise RuntimeError("Blender not found (set FROGSIM_BLENDER)")
        build_assets()
        self.dir = workdir or tempfile.mkdtemp(prefix="frogsim-")
        self.own_dir = workdir is None
        self.proc = subprocess.Popen([exe, "-b", "--factory-startup", "--python", BLENDER_SCRIPT, "--", MODEL,
                                      SKIN_BELLY, SKIN_LIMB], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.lock = threading.Lock()          # the cache
        self.pipe = threading.Lock()          # the Blender process
        self.cache = collections.OrderedDict()
        self.cache_max = cache
        self.n = 0
        self.rest = self._reply()["rest"]

    def _reply(self):
        for line in self.proc.stdout:
            if line.startswith("FROGSIM "):
                return json.loads(line[8:])
        raise RuntimeError("Blender stopped")

    @staticmethod
    def key(pose, px):
        q = lambda v, s: round(v / s) * s
        feet = tuple((q(a, 0.02), q(b, 0.02), q(c, 0.02)) for a, b, c, _ in (pose["feet"][k] for k in FEET))
        return (round(px, 1), feet, q(pose.get("hunker", 0), 0.05), q(pose.get("breath", 0), 0.15),
                tuple(q(v, 0.01) for v in pose.get("body", (0, 0, 0))))

    def render(self, pose, px_per_unit):
        k = self.key(pose, px_per_unit)
        with self.lock:
            hit = self.cache.get(k)
            if hit is not None:
                self.cache.move_to_end(k)
                self.last = (k, hit)
                return hit
            if self.live and self.last is not None and self.last[0][0] == k[0]:
                if self.pending is None:
                    self.pending = k
                    threading.Thread(target=self._bg, args=(pose, k), daemon=True).start()
                return self.last[1]
        sp = self._make(pose, k)
        with self.lock:
            self.last = (k, sp)
        return sp

    def _bg(self, pose, k):
        try:
            self._make(pose, k)
        except Exception:
            pass
        finally:
            with self.lock:
                self.pending = None

    def _make(self, pose, k):
        with self.pipe:
            with self.lock:
                hit = self.cache.get(k)
                if hit is not None:
                    return hit
            self.n += 1
            out = os.path.join(self.dir, "frog%d.tga" % (self.n % 2))
            req = {"cmd": "render", "out": out, "px_per_unit": float(k[0]), "half": self.HALF,
                   "feet": {kk: list(pose["feet"][kk]) for kk in FEET}, "hunker": k[2], "breath": k[3],
                   "body": list(k[4])}
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
            r = self._reply()
            if not r.get("ok"):
                raise RuntimeError("Blender: %s" % r.get("error"))
            rgba = read_tga(out).astype(np.float32)
            y = (0.299 * rgba[:, :, 0] + 0.587 * rgba[:, :, 1] + 0.114 * rgba[:, :, 2])
            a = rgba[:, :, 3] / 255.0
            sp = (y.astype(np.float32), a.astype(np.float32))
            with self.lock:
                self.cache[k] = sp
                if len(self.cache) > self.cache_max:
                    self.cache.popitem(last=False)
            return sp

    def close(self):
        self.pipe.acquire(timeout=5)
        try:
            self.proc.stdin.write('{"cmd": "quit"}\n')
            self.proc.stdin.flush()
            self.proc.wait(10)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        if self.own_dir:
            for i in range(2):
                p = os.path.join(self.dir, "frog%d.tga" % i)
                if os.path.exists(p):
                    os.remove(p)
            try:
                os.rmdir(self.dir)
            except OSError:
                pass


# ------------------------------------------------------------------------------------------------------------------
# The camera
# ------------------------------------------------------------------------------------------------------------------
# The camera's true pose and lens (froggy-cad V12.8, read only). lib/camsim.lens_from_assembly() on the camera board
# v_camera_uc261 in out/froggy_v12_8/froggy_v12_8.glb gives the lens front at (0, 0, 121) mm (ON the drum axis, CAD z
# up = drum axis), the optical axis (0.7094, -0.4096, 0.5736), 55.0 degrees from the axis towards the tube wall, and
# the sensor's long side horizontal (0.5, 0.866, 0): the picture is level. The camera board is mounted upside down,
# so the stream is the upright picture turned 180 degrees; frogsim draws the UPRIGHT picture (top = towards the drum
# top) and the Encoder turns it like the camera.
# Lens: Arducam UC-261 = OV5647 + LS-40180 fisheye (froggy-cad vendor/electronics/arducam-uc261/source.json):
# equidistant (r = f theta), 194 degrees across the picture width (Arducam's published HFOV for this board), so at the
# 640 x 480 stream (full sensor field, binned) f = 320 px / 97 deg = 189.0 px/rad. Image circle 206 degrees; the real
# 640 x 480 frame (testdata/zero-sample.h264) falls off between 345 and 365 px from the centre, where source.json's
# measurement at 1296 x 972 (690 to 720 px) puts it, so the corners are dark.
CAD_OUT = os.path.expanduser("~/cad/froggy-cad/out/froggy_v12_8")
CAD_GLB = os.path.join(CAD_OUT, "froggy_v12_8.glb")
CAD_SHEET = os.path.join(CAD_OUT, "sheet.json")
CADVIEW_SCRIPT = os.path.join(HERE, "tools", "frogsim_cadview.py")
CAM_ASSETS = os.path.join(ASSETS, "camera")
STATIC_PNG = os.path.join(CAM_ASSETS, "drum_static.png")       # rotor parts through the lens, RGBA, 640 x 480
STATOR_PNG = os.path.join(CAM_ASSETS, "lab_stator_pano.png")   # lab-fixed parts from the lens, equirect RGBA
ROOM_PNG = os.path.join(CAM_ASSETS, "room_pano.png")           # the room from the real camera frame, equirect grey
DRUM_MASK_NPY = os.path.join(CAM_ASSETS, "drum_mask.npy")      # drum_static.png's alpha as a mask (the detector's)
PANO_W, PANO_H = 2048, 1024

LENS_M = np.array([0.0, 0.0, 0.121])
CAM_AXIS = np.array([0.7094064911, -0.4095760358, 0.5735764127])
CAM_LONG = np.array([0.5, 0.8660254, 0.0])
FOV_H_DEG = 194.0
F_PX = (W / 2.0) / math.radians(FOV_H_DEG / 2.0)
CIRCLE_PX = (345.0, 365.0)          # lens circle fall-off in the 640 x 480 picture (measured on the real frame)
CIRCLE_FLOOR = 0.12                 # what is left past it (flare; the real corners read 20 to 60 of 255)
TUBE_OUTER_M = 0.075                # s_drum_tube: r 72.5 to 75.0 mm, z 54.2 to 194.2 mm
DISC_TOP_M = 0.20238                # s_top_disc upper face (the disc frog sits on it), seen through 3.2 mm acrylic
WINDOW_R_M = 0.0564                 # fp_drum_top_slotted inner radius: the clear window over the camera

# Which way the drum turns. Physics angle theta (FrogSim.theta) grows with positive speed; tools/frogsim_camera.py
# gives positive speed to the page's "cw". The page's CW / CCW were set on 2026-12-02 (motor.defaults.toml dir_cw_level = 1)
# to match the real drum seen from above, so "cw" = clockwise seen from above = a negative right-handed turn about
# the CAD +z (up) axis: the drum's lab angle is psi = DRUM_SENSE * theta with DRUM_SENSE = -1. The camera is on that
# axis, so the room seen through it is the lab scene turned by -psi about the axis. In the upright picture that is:
# CW (camera pans to its right) -> the room below the projected drum axis moves LEFT, CCW -> RIGHT; everything turns
# about the point where the drum axis (straight up) lands, (320, 59), not about the picture centre.
DRUM_SENSE = -1.0
CANVAS_OPEN = (2.7 / 4.2) ** 2     # open area of the cage's plastic canvas (4.2 mm grid, 1.5 mm bars)


def _cam_basis():
    f = CAM_AXIS / np.linalg.norm(CAM_AXIS)
    z = np.array([0.0, 0.0, 1.0])
    up = z - (z @ f) * f                      # upright picture: up = towards the drum top (level: long side horizontal)
    up /= np.linalg.norm(up)
    right = np.cross(f, up)                   # = -CAM_LONG: the stream's 180 degree turn undone
    return np.stack([right, up, f])


CAM_R = _cam_basis()                          # rows: picture right, picture up, optical axis (drum frame)


def project_dir(D):
    """Drum-frame directions (..., 3) -> (u, v, theta): upright picture position in pixels (pixel i spans [i, i+1))
    and the angle from the optical axis (rad), through the equidistant fisheye."""
    d = np.asarray(D, float) @ CAM_R.T
    n = np.maximum(np.linalg.norm(d, axis=-1), 1e-12)
    th = np.arccos(np.clip(d[..., 2] / n, -1.0, 1.0))
    ph = np.arctan2(d[..., 1], d[..., 0])
    return W / 2.0 + F_PX * th * np.cos(ph), H / 2.0 - F_PX * th * np.sin(ph), th


def project(P):
    """Drum-frame points (..., 3), metres -> (u, v, theta)."""
    return project_dir(np.asarray(P, float) - LENS_M)


def rot_z(D, a):
    c, s = math.cos(a), math.sin(a)
    D = np.asarray(D, float)
    return np.stack([c * D[..., 0] - s * D[..., 1], s * D[..., 0] + c * D[..., 1], D[..., 2]], -1)


def project_lab(D_lab, theta):
    """Where a lab-fixed direction lands in the picture at physics drum angle theta."""
    return project_dir(rot_z(D_lab, -DRUM_SENSE * theta))


_RAYS = None


def pixel_rays():
    """(H, W, 3) drum-frame unit ray of every pixel centre."""
    global _RAYS
    if _RAYS is None:
        j, i = np.mgrid[0:H, 0:W].astype(np.float64)
        x, y = i + 0.5 - W / 2.0, H / 2.0 - (j + 0.5)
        th = np.hypot(x, y) / F_PX
        ph = np.arctan2(y, x)
        dc = np.stack([np.sin(th) * np.cos(ph), np.sin(th) * np.sin(ph), np.cos(th)], -1)
        _RAYS = dc @ CAM_R
    return _RAYS


def pano_colrow(D):
    """Lab directions -> equirectangular panorama (column, row), the convention of tools/frogsim_cadview.py."""
    D = np.asarray(D, float)
    az = np.arctan2(D[..., 1], D[..., 0])
    pol = np.arccos(np.clip(D[..., 2] / np.maximum(np.linalg.norm(D, axis=-1), 1e-12), -1, 1))
    return PANO_W / 2.0 - az * PANO_W / (2 * np.pi), pol * PANO_H / np.pi


def pano_dirs():
    j, i = np.mgrid[0:PANO_H, 0:PANO_W].astype(np.float64)
    az = (PANO_W / 2.0 - (i + 0.5)) * 2 * np.pi / PANO_W
    pol = (j + 0.5) * np.pi / PANO_H
    return np.stack([np.sin(pol) * np.cos(az), np.sin(pol) * np.sin(az), np.cos(pol)], -1)


def lens_circle():
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    r = np.hypot(xx + 0.5 - W / 2.0, yy + 0.5 - H / 2.0)
    x = np.clip((r - CIRCLE_PX[0]) / (CIRCLE_PX[1] - CIRCLE_PX[0]), 0, 1)
    return (1.0 - (1.0 - CIRCLE_FLOOR) * x * x * (3 - 2 * x)).astype(np.float32)


# ------------------------------------------------------------------------------------------------------------------
# Derived camera assets (testdata/frog-assets/camera/, made once; see SOURCES.txt there)
# ------------------------------------------------------------------------------------------------------------------
def room_sample_frame():
    """A real upright frame of the camera Pi (testdata/zero-sample.h264, frame 30)."""
    sys.path.insert(0, HERE)
    import froggy_slip as fs
    img = None
    dec = fs.H264Decoder(gap_s=10.0)
    for i, (payload, t, seq, key) in enumerate(fs.file_pictures(ROOM_SAMPLE)):
        for g, _, _ in dec.decode(payload, t, seq, key):
            img = g[::-1, ::-1].astype(np.float32)
        if i >= 30 and img is not None:
            break
    return img


def _bilinear(img, u, v):
    h, w = img.shape
    u = np.clip(u, 0, w - 1.001)
    v = np.clip(v, 0, h - 1.001)
    x0, y0 = u.astype(np.int32), v.astype(np.int32)
    fx, fy = u - x0, v - y0
    return (img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy) +
            img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy)


def build_room_pano():
    """The room around the machine as a lab-fixed equirectangular panorama, from the real camera frame back-projected
    through the same lens. Assumptions (the frame's own pose is not recorded): it was taken from the lens point with the
    CAD pose at drum angle 0; only its inner 85 degrees are used (beyond that the old camera holder's ring shows); the
    half of the room behind the camera is the front half mirrored about the camera's sideways plane, and directions
    past 85 degrees from the axis are mirrored back inside, so the panorama is seamless all the way round."""
    from PIL import Image
    img = room_sample_frame()
    D = pano_dirs()
    az_c = math.atan2(CAM_AXIS[1], CAM_AXIS[0])
    az = np.arctan2(D[..., 1], D[..., 0])
    rel = (az - az_c + np.pi) % (2 * np.pi) - np.pi
    rel = np.where(np.abs(rel) > np.pi / 2, np.sign(rel) * (np.pi - np.abs(rel)), rel)
    pol = np.arccos(np.clip(D[..., 2], -1, 1))
    a2 = az_c + rel
    D2 = np.stack([np.sin(pol) * np.cos(a2), np.sin(pol) * np.sin(a2), np.cos(pol)], -1)
    d = D2 @ CAM_R.T
    th = np.arccos(np.clip(d[..., 2], -1, 1))
    ph = np.arctan2(d[..., 1], d[..., 0])
    lim = math.radians(85.0)
    th = np.where(th > lim, np.maximum(2 * lim - th, 0.0), th)
    u = W / 2.0 + F_PX * th * np.cos(ph) - 0.5
    v = H / 2.0 - F_PX * th * np.sin(ph) - 0.5
    u = np.where(u < 0, -u, np.where(u > W - 1, 2 * (W - 1) - u, u))      # mirror back into the frame
    v = np.where(v < 0, -v, np.where(v > H - 1, 2 * (H - 1) - v, v))
    pano = _bilinear(img, u, v)
    os.makedirs(CAM_ASSETS, exist_ok=True)
    Image.fromarray(np.clip(pano, 0, 255).astype(np.uint8), mode="L").save(ROOM_PNG)


def render_cad_layer(mode, out_png, samples=64):
    """One headless Blender run of tools/frogsim_cadview.py: 'static' (rotor parts through the lens, cropped to the
    640 x 480 picture) or 'stator' (lab-fixed parts, panorama)."""
    from PIL import Image
    exe = blender_path()
    if exe is None:
        raise RuntimeError("Blender not found (set FROGSIM_BLENDER)")
    tmp = tempfile.mkdtemp(prefix="frogsim-cad-")
    job = os.path.join(tmp, "job.json")
    raw = os.path.join(tmp, "render.png")
    S = 720                                   # square: Cycles squashes a non-square fisheye; the 640 x 480 is cut out
    with open(job, "w") as fh:
        json.dump({"mode": mode, "glb": CAD_GLB, "sheet": CAD_SHEET, "out": raw, "samples": samples,
                   "lens_mm": [float(v) * 1000 for v in LENS_M], "forward": CAM_R[2].tolist(),
                   "up": CAM_R[1].tolist(), "right": CAM_R[0].tolist(),
                   "fisheye_fov_deg": FOV_H_DEG * S / W, "size": [S, S], "pano_size": [PANO_W, PANO_H]}, fh)
    p = subprocess.run([exe, "-b", "--factory-startup", "--python", CADVIEW_SCRIPT, "--", job],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    rep = [ln for ln in p.stdout.splitlines() if ln.startswith("FROGCAD ")]
    if p.returncode != 0 or not rep or not os.path.exists(raw):
        raise RuntimeError("Blender CAD render failed:\n" + p.stdout[-3000:])
    im = Image.open(raw).convert("RGBA")
    if mode == "static":
        x0, y0 = (S - W) // 2, (S - H) // 2
        im = im.crop((x0, y0, x0 + W, y0 + H))
    os.makedirs(CAM_ASSETS, exist_ok=True)
    im.save(out_png)
    for f in (raw, job):
        os.remove(f)
    os.rmdir(tmp)
    return json.loads(rep[-1][8:])


def build_camera_assets(force=False, samples=64):
    if force or not os.path.exists(ROOM_PNG):
        build_room_pano()
    if force or not os.path.exists(STATIC_PNG):
        render_cad_layer("static", STATIC_PNG, samples)
    if force or not os.path.exists(STATOR_PNG):
        render_cad_layer("stator", STATOR_PNG, samples)
    if force or not os.path.exists(DRUM_MASK_NPY):
        # the same drum parts as a plain mask for the detector (froggy_slip "drum_mask": "auto"): numpy only
        from PIL import Image
        np.save(DRUM_MASK_NPY, np.asarray(Image.open(STATIC_PNG).convert("RGBA"))[..., 3] > 127)


# ------------------------------------------------------------------------------------------------------------------
# The scene
# ------------------------------------------------------------------------------------------------------------------
_BG = None


def background():
    """Everything the scene needs that does not depend on the trial, built once per process: the lab panorama (the
    CAD cage, canvas mesh and deck over the room) as running sums along the azimuth for exact rotational motion blur,
    each picture pixel's place in it, the drum's own parts and the lens circle."""
    global _BG
    if _BG is not None:
        return _BG
    from PIL import Image
    build_camera_assets()
    room = np.asarray(Image.open(ROOM_PNG).convert("L"), np.float64)
    st = np.asarray(Image.open(STATOR_PNG).convert("RGBA"), np.float64)
    sa = st[..., 3] / 255.0
    pano = room * (1 - sa) + (0.299 * st[..., 0] + 0.587 * st[..., 1] + 0.114 * st[..., 2]) * sa
    s = np.asarray(Image.open(STATIC_PNG).convert("RGBA"), np.float32)
    _BG = bg_tables(pano, 0.299 * s[..., 0] + 0.587 * s[..., 1] + 0.114 * s[..., 2], s[..., 3] / 255.0)
    return _BG


def bg_tables(pano, sval, salpha):
    """Per-process tables for background_frame from a lab panorama (PANO_H x PANO_W) and the drum's own layer."""
    cs = np.concatenate([np.zeros((PANO_H, 1)), np.cumsum(np.asarray(pano, np.float64), axis=1)], axis=1)
    col0, row = pano_colrow(pixel_rays())
    idx = np.nonzero((salpha < 0.999).ravel())[0]
    ri = np.clip(row.ravel()[idx].astype(np.int64), 0, PANO_H - 1)
    jj = idx // W
    return {"cs": cs.ravel(), "tot": cs[:, -1][ri], "base": ri * (PANO_W + 1), "col0": col0.ravel()[idx],
            "idx": idx, "rs": ((H - 1 - jj) / float(H) - 0.5),            # sensor read order: upright bottom first
            "sval": np.asarray(sval, np.float32), "salpha": np.asarray(salpha, np.float32), "circle": lens_circle(),
            "pano": pano}


def _cs_at(B, x):
    k = np.floor(x / PANO_W)
    xm = x - k * PANO_W
    i = np.minimum(xm.astype(np.int64), PANO_W - 1)
    fr = xm - i
    c0 = B["cs"][B["base"] + i]
    c1 = B["cs"][B["base"] + i + 1]
    return k * B["tot"] + c0 + fr * (c1 - c0)


def background_frame(theta, omega, t_exp=0.0, t_readout=0.0, B=None):
    """The lab (room, cage, mesh, deck) seen at physics drum angle theta (rad) and speed omega (rad/s): every pixel
    looks along its own ray turned about the drum axis, blurred over the exposure, each sensor row at its own read
    time. Pixels fully covered by the drum's own parts are left 0."""
    B = B or background()
    k = PANO_W / (2 * np.pi)
    psi, psid = DRUM_SENSE * theta, DRUM_SENSE * omega
    centre = B["col0"] - k * (psi + psid * t_readout * B["rs"])
    Lb = max(1.0, abs(psid) * t_exp * k)
    a0 = centre - Lb / 2.0
    v = (_cs_at(B, a0 + Lb) - _cs_at(B, a0)) / Lb
    img = np.zeros(H * W, np.float32)
    img[B["idx"]] = v
    return img.reshape(H, W)


class Scene:
    """Draws camera frames for one trial: the lab turning about the drum axis seen through the tilted fisheye, the
    frog placed through the same lens, the acrylic effects, the drum's own parts (from the CAD) in front."""

    def __init__(self, frog, sc, renderer, rng=None):
        self.f, self.sc, self.R = frog, sc, renderer
        self.rng = rng or np.random.default_rng(sc.get("seed", 0))
        self.B = background()
        rng = self.rng
        # the frog's station on the drum (drum frame): station_angle turns it about the axis from where the camera
        # looks, within the part of the top disc window / tube wall the camera sees best
        self.az_cam = math.atan2(CAM_AXIS[1], CAM_AXIS[0])
        self.beta = self.az_cam + 0.8 * (sc["station_angle"] - 0.3)
        self.e_r = np.array([math.cos(self.beta), math.sin(self.beta), 0.0])
        self.e_t = np.array([math.sin(self.beta), -math.cos(self.beta), 0.0])     # the clockwise (positive) direction
        if frog["face"] == "wall":
            u = rng.uniform(175, 215)
            self.z0 = 0.110 + (u - 175) / 40.0 * 0.045                                 # frog centre 110 to 155 mm up
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        self.yy, self.xx = yy, xx
        p0 = self.to_img(np.zeros(2), 0.0)
        self.px_per_m = self.local_scale(np.zeros(2), 0.0)
        # the sprite is only the frog's texture (the geometry comes from the rays), so one resolution per trial,
        # about the picture's own at the frog, lets the renderer's cache work; capped at a 360 px render so a big frog
        # close to the lens still renders in a frame's time (Blender's cost grows with the sprite's area)
        self.sprite_ppu = round(min((frog["L"] / MODEL_SVL) * self.px_per_m, 360.0 / (2 * FrogRenderer.HALF)), 1)
        # acrylic: a static smear field, glints that stay with the room, drops; all three only on a wet trial
        # (see acrylic(): a dry scene has smear 0, no glints and no drops)
        from PIL import Image
        sm = rng.standard_normal((H // 24 + 2, W // 24 + 2)).astype(np.float32)
        sm = np.asarray(Image.fromarray(sm, mode="F").resize((W + 48, H + 48), Image.BICUBIC))[24:24 + H, 24:24 + W]
        self.smear = np.clip(sm - 0.3, 0, None) * sc.get("smear", 0.0) * (1.0 - self.B["salpha"])
        self.glints = []
        for _ in range(sc.get("glints", 0)):
            a = rng.uniform(0, 2 * np.pi)
            el = rng.uniform(0.3, 1.3)
            self.glints.append((np.array([math.cos(a) * math.sin(el), math.sin(a) * math.sin(el), math.cos(el)]),
                                rng.uniform(0, 2 * np.pi), rng.uniform(5, 16), rng.uniform(60, 170), rng.uniform(4, 12)))
        self.drops = None
        self.drop_list = []
        if sc.get("drops"):
            self.drops = self._make_drops(rng)
        self.ae = 1.0
        self.light_ph = rng.uniform(0, 2 * np.pi)

    def _make_drops(self, rng):
        """Wet trials only: a few small water drops (0.5 to 1.5 mm in radius) lying on the acrylic face the frog
        sits on, spread over the part of it in view (not gathered on the frog). Each is a little circle on that face
        drawn through the true camera projection (so it is foreshortened like the frog), refracting a small inverted
        patch behind it, with a faint rim and a faint highlight. They turn with the drum, so they stay put in the
        picture. Only on the real acrylic: inside the top plate's radius, or within the tube's height. Returns (row index, column index, rim, highlight) maps, or None if no drop landed in view."""
        yy, xx = self.yy, self.xx
        idx_y, idx_x = yy.copy(), xx.copy()
        rim = np.zeros((H, W), np.float32)
        hl = np.zeros((H, W), np.float32)
        want = int(rng.integers(4, 11))
        span = 0.08                                   # drops anywhere within 80 mm of the frog's station
        for _ in range(60):
            if len(self.drop_list) >= want:
                break
            c = np.array([rng.uniform(-span, span), rng.uniform(-span, span)])
            r = float(rng.uniform(0.0005, 0.0015))
            P = self.plane_to_drum(c, 0.0)
            on_part = math.hypot(P[0], P[1]) < PLATE_R - 0.002 if self.f["face"] == "top" else 0.0562 < P[2] < 0.1922
            if not on_part or not self.visible(c, 0.0):
                continue
            u0 = self.to_img(c, 0.0)
            h = 1e-4
            J = np.stack([(self.to_img(c + [h, 0.0], 0.0) - u0) / h, (self.to_img(c + [0.0, h], 0.0) - u0) / h], 1)
            try:
                Ji = np.linalg.inv(J)
            except np.linalg.LinAlgError:
                continue
            ext = float(np.abs(J).sum(1).max()) * r + 2
            x0, x1 = int(max(0, u0[0] - ext)), int(min(W, u0[0] + ext + 1))
            y0, y1 = int(max(0, u0[1] - ext)), int(min(H, u0[1] + ext + 1))
            if x1 <= x0 or y1 <= y0:
                continue
            dx, dy = xx[y0:y1, x0:x1] - u0[0], yy[y0:y1, x0:x1] - u0[1]
            qx, qy = (Ji[0, 0] * dx + Ji[0, 1] * dy) / r, (Ji[1, 0] * dx + Ji[1, 1] * dy) / r
            d = np.hypot(qx, qy)
            inside = d < 1.0
            if not inside.any():
                continue
            sub_x, sub_y = idx_x[y0:y1, x0:x1], idx_y[y0:y1, x0:x1]
            sub_x[inside] = u0[0] - 0.5 * dx[inside]         # a water drop is a small lens: the patch behind, inverted
            sub_y[inside] = u0[1] - 0.5 * dy[inside]
            rim[y0:y1, x0:x1] += np.where(inside, np.clip((d - 0.55) / 0.45, 0, 1) * 0.4, 0).astype(np.float32)
            hl[y0:y1, x0:x1] = np.maximum(hl[y0:y1, x0:x1], (np.exp(-((qx + 0.35) ** 2 + (qy + 0.35) ** 2) / 0.05)
                                                              * inside * 0.35).astype(np.float32))
            self.drop_list.append({"plane_m": [float(c[0]), float(c[1])], "radius_m": r,
                                   "px": [float(u0[0]), float(u0[1])], "r_px": float(np.abs(J).sum(1).max() * r)})
        if not self.drop_list:
            return None
        return (np.clip(np.round(idx_y), 0, H - 1).astype(np.int32), np.clip(np.round(idx_x), 0, W - 1).astype(np.int32),
                np.clip(rim, 0, 0.5), hl)

    # --- the frog's plane <-> the drum <-> the picture ---
    def plane_to_drum(self, p, n=0.0):
        """Physics plane coordinates (metres) and distance off the surface -> drum-frame points (..., 3), metres.
        Top face: x radial from the station, y the clockwise tangent; the plane is the disc's upper face. Wall: the
        tube's outer face unrolled, x along the clockwise direction (arc length), y up the tube; n off the wall."""
        p = np.asarray(p, float)
        if self.f["face"] == "top":
            r = self.f["radius_m"] + p[..., 0]
            P = r[..., None] * self.e_r + p[..., 1][..., None] * self.e_t
            return P + np.array([0.0, 0.0, DISC_TOP_M])
        rr = TUBE_OUTER_M + n
        a = self.beta - p[..., 0] / TUBE_OUTER_M
        return np.stack([rr * np.cos(a), rr * np.sin(a), self.z0 + p[..., 1]], -1)

    def rays_to_plane(self, D, n=0.0):
        """Pixel rays (..., 3) -> (plane coordinates (..., 2), ok mask): where each ray meets the frog's surface."""
        if self.f["face"] == "top":
            dz = D[..., 2]
            ok = dz > 1e-3
            t = (DISC_TOP_M - LENS_M[2]) / np.where(ok, dz, 1.0)
            Px, Py = t * D[..., 0], t * D[..., 1]
            return np.stack([Px * self.e_r[0] + Py * self.e_r[1] - self.f["radius_m"],
                             Px * self.e_t[0] + Py * self.e_t[1]], -1), ok
        rxy = np.hypot(D[..., 0], D[..., 1])
        ok = rxy > 1e-3
        t = (TUBE_OUTER_M + n) / np.where(ok, rxy, 1.0)
        a = np.arctan2(D[..., 1], D[..., 0])
        da = (a - self.beta + np.pi) % (2 * np.pi) - np.pi
        return np.stack([-da * TUBE_OUTER_M, LENS_M[2] + t * D[..., 2] - self.z0], -1), ok

    def to_img(self, p, n):
        u, v, _ = project(self.plane_to_drum(np.asarray(p, float), n))
        return np.array([float(u), float(v)])

    def local_scale(self, p, n):
        """Picture pixels per metre on the frog's surface at p (geometric mean of the two plane directions)."""
        h = 1e-3
        c = self.to_img(p, n)
        a = np.hypot(*(self.to_img(np.asarray(p) + [h, 0], n) - c)) / h
        b = np.hypot(*(self.to_img(np.asarray(p) + [0, h], n) - c)) / h
        return math.sqrt(a * b)

    def yaw_img(self, yaw, p=(0.0, 0.0), n=0.0):
        """Body heading in the picture (radians, picture x right, y down) at plane position p."""
        p = np.asarray(p, float)
        d = 0.004 * np.array([math.cos(yaw), math.sin(yaw)])
        v = self.to_img(p + d, n) - self.to_img(p - d, n)
        return math.atan2(v[1], v[0])

    def visible(self, p, n):
        """The frog's centre is in the picture, inside the lens circle and not behind the drum's own parts."""
        P = self.plane_to_drum(np.asarray(p, float), n)
        u, v, th = project(P)
        if not (0 <= u < W and 0 <= v < H) or th > math.radians(100):
            return False
        if math.hypot(u - W / 2.0, v - H / 2.0) > CIRCLE_PX[0]:
            return False
        return self.B["salpha"][int(v), int(u)] < 0.5

    def room_frame(self, theta, omega):
        return background_frame(theta, omega, self.sc["t_exp"], self.sc["t_readout"])

    def frog_layer(self, img, st, n_frame):
        f = self.f
        p = np.array(st["p"])
        n = st["n"] if f["face"] == "wall" else 0.0
        L = f["L"]
        # where the frog can be in the picture: its square of +-0.95 body lengths through the lens
        g = np.array([[a, b] for a in (-0.95, 0.0, 0.95) for b in (-0.95, 0.0, 0.95)]) * L + p
        u, v, th = project(self.plane_to_drum(g, n))
        if np.all(th > math.radians(100)):
            return img
        X0, X1 = max(0, int(u.min()) - 3), min(W, int(u.max()) + 4)
        Y0, Y1 = max(0, int(v.min()) - 3), min(H, int(v.max()) + 4)
        if X1 <= X0 or Y1 <= Y0:
            return img
        pxm = self.local_scale(p, n)
        if (L / MODEL_SVL) * pxm * MODEL_SVL < 4:
            return img
        px_per_unit = self.sprite_ppu
        pose = {"feet": st["feet"], "hunker": st["hunker"], "breath": st["breath"], "body": (0, 0, 0)}
        ys, a = self.R.render(pose, px_per_unit)
        ns = ys.shape[0]
        sc = (ns - 1) / 2.0
        q, ok = self.rays_to_plane(pixel_rays()[Y0:Y1, X0:X1], n)
        qy = np.arange(Y0, Y1, dtype=np.float64)[:, None] + 0.0 * q[..., 0]
        rs = (H - 1 - qy) / H - 0.5                              # sensor read order (mounted upside down)
        vel = np.array(st["v"])
        fwd = np.array([math.cos(st["yaw"]), math.sin(st["yaw"])])
        left = np.array([-fwd[1], fwd[0]])
        kk = L / MODEL_SVL                                       # metres per model unit
        lighting = self._frog_light(st["theta"])
        acc_y = np.zeros(q.shape[:2], np.float32)
        acc_a = np.zeros(q.shape[:2], np.float32)
        sub = 3 if float(np.hypot(*vel)) * pxm * self.sc["t_exp"] > 0.7 else 1
        for s in range(sub):
            tt = (s / max(1, sub - 1) - 0.5) * self.sc["t_exp"] if sub > 1 else 0.0
            tau = tt + self.sc["t_readout"] * rs
            dx = q[..., 0] - p[0] - vel[0] * tau
            dy = q[..., 1] - p[1] - vel[1] * tau
            mxu = (dx * left[0] + dy * left[1]) / kk              # model x (the frog's left), units
            myu = -(dx * fwd[0] + dy * fwd[1]) / kk + MODEL_CENTRE_Y
            uu = sc + mxu * px_per_unit
            vv = sc + myu * px_per_unit
            good = ok & (uu >= 0) & (vv >= 0) & (uu < ns - 1) & (vv < ns - 1)
            ui = np.clip(uu.astype(np.int32), 0, ns - 2)
            vi = np.clip(vv.astype(np.int32), 0, ns - 2)
            fu, fv = uu - ui, vv - vi
            for arr, acc in ((a, acc_a), (ys * a, acc_y)):
                val = (arr[vi, ui] * (1 - fu) * (1 - fv) + arr[vi, ui + 1] * fu * (1 - fv) +
                       arr[vi + 1, ui] * (1 - fu) * fv + arr[vi + 1, ui + 1] * fu * fv)
                acc += np.where(good, val, 0.0).astype(np.float32)
        acc_a /= sub
        acc_y /= sub
        if f["face"] == "wall" and n > 0.003:            # leaving the wall: out of focus
            b = min(4, int(n / 0.01) + 1)
            acc_a, acc_y = _box(acc_a, b), _box(acc_y, b)
        c = self.to_img(p, n)
        gq = lighting[0] + lighting[1] * ((self.xx[Y0:Y1, X0:X1] - c[0]) * math.cos(lighting[2]) +
                                          (self.yy[Y0:Y1, X0:X1] - c[1]) * math.sin(lighting[2])) \
            / max(8.0, ns / 2.0)
        sub_img = img[Y0:Y1, X0:X1]
        img[Y0:Y1, X0:X1] = sub_img * (1 - acc_a) + acc_y * gq * 0.85
        return img

    def _frog_light(self, theta):
        # room light on the frog changes with the drum angle; the black canvas cage passes only its open fraction of
        # it ((2.7 / 4.2)^2 = 0.41, the canvas grid), the LED ring turning with the camera lights the frog evenly
        L = self.sc.get("light", 0.15) * CANVAS_OPEN
        return (1.0 + L * math.cos(theta + self.light_ph), 0.5 * L, DRUM_SENSE * theta + self.light_ph)

    def render(self, st, n_frame):
        th, om = st["theta"], st["omega"]
        img = self.room_frame(th, om)
        # auto exposure drifts with what the camera sees
        self.ae += (1.0 + 0.06 * math.sin(th * 1.0 + 1.3) - self.ae) * 0.15
        img = img * self.ae
        if st["phase"] != "gone" or (self.f["face"] == "wall" and st["n"] < 0.12):
            img = self.frog_layer(img, st, n_frame)
        # acrylic (the tube and the top disc, in front of the frog), wet trials only: smears (haze), glints of the
        # lab lights that stay with the room, small water drops
        if self.sc.get("smear"):
            img = img * (1 - 0.5 * self.smear) + 120.0 * self.smear
        for (dl, ph, sz, amp, sharp) in self.glints:
            gu, gv, gth = project_lab(dl, th)
            inten = amp * max(0.0, math.cos(th * 0.5 + ph)) ** sharp
            if inten > 1.0 and gth < math.radians(100):
                x0, x1 = int(max(0, gu - 3 * sz)), int(min(W, gu + 3 * sz))
                y0, y1 = int(max(0, gv - 3 * sz)), int(min(H, gv + 3 * sz))
                if x1 > x0 and y1 > y0:
                    yy, xx = self.yy[y0:y1, x0:x1], self.xx[y0:y1, x0:x1]
                    img[y0:y1, x0:x1] += inten * np.exp(-((xx - gu) ** 2 + (yy - gv) ** 2) / (2 * sz * sz))
        if self.drops is not None:
            iy, ix, rim, hl = self.drops
            img = img[iy, ix] * (1 - rim) + 255.0 * hl
        # the drum's own parts (CAD, through the same lens), lit by the LED ring: they turn with the camera
        sa = self.B["salpha"]
        img = img * (1 - sa) + self.B["sval"] * sa
        img = img * self.B["circle"]
        fl = self.sc.get("flicker", 0.0)
        if fl:
            img = img * (1.0 + fl * math.sin(2 * math.pi * 7.3 * st["t"]) + 0.3 * fl * self.rng.uniform(-1, 1))
        img = img + self.sc.get("noise", 2.0) * self.rng.standard_normal(img.shape).astype(np.float32) \
            + self.sc.get("shot", 0.25) * np.sqrt(np.clip(img, 0, 255)) * \
            self.rng.standard_normal(img.shape).astype(np.float32)
        return np.clip(img, 0, 255).astype(np.uint8)


# ------------------------------------------------------------------------------------------------------------------
# A generic object on the top face (for the Presence detector, froggy_presence.py): no adhesion physics
# ------------------------------------------------------------------------------------------------------------------
# Plain objects drawn from their shape (seen from below through the clear top, lit by the LED ring) and the frog
# sprite as a toy frog. Sizes in metres (the object's footprint on the top face), grey levels 0..255.
OBJECTS = {
    # Sawyer's demo object: a 2 x 2 inch blue eraser, a flat solid block (blue is about 90 in the luma picture)
    # (colour planes measured on the real camera with that eraser: U - 128 about +28, V - 128 about -16)
    "blue51": {"shape": "rect", "size_m": (0.051, 0.051), "grey": 90.0, "band": 90.0, "uv": (28.0, -16.0)},
    "eraser": {"shape": "rect", "size_m": (0.034, 0.020), "grey": 205.0, "band": 75.0},   # white eraser, dark sleeve
    "coin": {"shape": "disc", "size_m": (0.0243, 0.0243), "grey": 150.0},                # a quarter
    "tape": {"shape": "blob", "size_m": (0.030, 0.026), "grey": 115.0},                  # a crumpled ball of tape
    "frog": {"shape": "frog", "size_m": (0.045, 0.045), "grey": 0.0},                    # the frog sprite, a toy frog
}
OBJECT_KINDS = tuple(OBJECTS)


class TopObject:
    """Anything resting on the drum's top face: a coin, an eraser, a ball of tape, or the frog sprite as a toy frog.
    Not the frog physics: it sits still until it is released (at a drum speed, or when told), then slides radially
    off the face at the chosen speed (reached within 50 ms), lagging the rotation a little. Plane coordinates as
    Scene: x radial from its station, y along the clockwise tangent, metres."""

    def __init__(self, kind="eraser", radius_m=0.030, leave_speed=0.6, leave_rpm=None, yaw=0.0):
        if kind not in OBJECTS:
            raise ValueError("object must be one of %s" % ", ".join(OBJECT_KINDS))
        self.kind, self.spec = kind, OBJECTS[kind]
        self.radius_m, self.leave_speed, self.leave_rpm, self.yaw = float(radius_m), float(leave_speed), leave_rpm, yaw
        self.size = max(self.spec["size_m"])
        self.p = np.zeros(2)
        self.v = np.zeros(2)
        self.t = 0.0
        self.t_release = None
        self.theta = 0.0
        self.omega = 0.0

    def release(self):
        if self.t_release is None:
            self.t_release = self.t

    def step(self, dt, omega):
        self.t += dt
        self.omega = omega
        self.theta += omega * dt
        if self.t_release is None and self.leave_rpm is not None and abs(omega) * 60 / (2 * np.pi) >= self.leave_rpm:
            self.release()
        if self.t_release is not None:
            s = self.leave_speed * min(1.0, (self.t - self.t_release) / 0.05)
            self.v = np.array([s, -0.25 * s * (1.0 if omega >= 0 else -1.0)])
            self.p = self.p + self.v * dt

    def gone(self):
        """Off the top face (well past the plate's edge)."""
        return self.radius_m + float(self.p[0]) > PLATE_R + self.size

    def state(self):
        return {"t": round(self.t, 4), "p": [float(self.p[0]), float(self.p[1])], "v": [float(self.v[0]), float(self.v[1])],
                "yaw": float(self.yaw), "n": 0.0, "theta": float(self.theta), "omega": float(self.omega),
                "phase": "gone" if self.gone() else ("sliding" if self.t_release is not None else "resting")}


def object_scene_settings(rng, station_angle=None):
    """Scene settings for an object trial (dry, like the default live picture)."""
    return {"seed": int(rng.integers(0, 2 ** 31)), "station_angle": float(rng.uniform(-0.2, 0.8) if station_angle is None
                                                                            else station_angle),
            "glints": 0, "smear": 0.0, "drops": 0, "noise": 2.0, "flicker": 0.0, "light": 0.15,
            "t_readout": 0.022, "t_exp": 0.012}


class ObjectScene(Scene):
    """Scene with a TopObject instead of the simulated frog. The object is drawn through the same rays as the frog
    (cast onto the top disc's upper face), lit the same way, motion blurred while it slides. visible_fraction()
    is the ground truth of how much of it the camera can still see (not behind a drum part, inside the picture)."""

    def __init__(self, obj, sc, renderer=None, rng=None):
        f = {"face": "top", "radius_m": obj.radius_m, "L": obj.size, "surface": "dry"}
        super().__init__(f, sc, renderer, rng)
        self.obj = obj
        self.hands = []                       # (t0, t1) times a hand reaches over the top face
        r = np.random.default_rng(int(sc.get("seed", 0)) + 7)
        tex = r.standard_normal((12, 12)).astype(np.float32)
        from PIL import Image
        self.tex = np.asarray(Image.fromarray(tex, mode="F").resize((48, 48), Image.BICUBIC), np.float32)
        self.frog_pose = None
        self.cover = []                      # this picture's coloured layers: (Y0, Y1, X0, X1, alpha, (U, V))
        if obj.kind == "frog":
            if renderer is None:
                raise RuntimeError("the frog object needs a FrogRenderer (Blender)")
            fr = sample_frog(np.random.default_rng(int(sc.get("seed", 0))), face="top", surface="dry", mode="clean",
                             length_cm=4.5)
            fr["radius_m"] = obj.radius_m
            self.f = dict(fr)
            self.frog_pose = FrogSim(fr, np.random.default_rng(1)).frame()
        hw, hh = obj.spec["size_m"][0] / 2.0, obj.spec["size_m"][1] / 2.0
        gx, gy = np.meshgrid(np.linspace(-hw, hw, 9), np.linspace(-hh, hh, 9))
        keep = np.ones(gx.shape, bool) if obj.spec["shape"] == "rect" else (gx / hw) ** 2 + (gy / hh) ** 2 <= 1.0
        self.footprint = np.stack([gx[keep], gy[keep]], -1)

    def visible_fraction(self, st=None):
        """Fraction of the object's footprint the camera sees (inside the lens circle, not behind a drum part)."""
        p = np.array((st or self.obj.state())["p"])
        c, s = math.cos(self.obj.yaw), math.sin(self.obj.yaw)
        pts = p + np.stack([c * self.footprint[:, 0] - s * self.footprint[:, 1],
                            s * self.footprint[:, 0] + c * self.footprint[:, 1]], -1)
        u, v, th = project(self.plane_to_drum(pts, 0.0))
        ok = (th < math.radians(100)) & (u >= 0) & (u < W) & (v >= 0) & (v < H)
        ok &= np.hypot(u - W / 2.0, v - H / 2.0) < CIRCLE_PX[0]
        ui, vi = np.clip(u.astype(int), 0, W - 1), np.clip(v.astype(int), 0, H - 1)
        ok &= self.B["salpha"][vi, ui] < 0.5
        return float(ok.mean())

    def box_px(self, st=None):
        """The object's box in the upright picture (x, y, w, h pixels) at its state."""
        p = np.array((st or self.obj.state())["p"])
        u, v, _ = project(self.plane_to_drum(p + self.footprint * 1.05, 0.0))
        return [float(u.min()), float(v.min()), float(u.max() - u.min()), float(v.max() - v.min())]

    def frog_layer(self, img, st, n_frame):
        for hd in self.hands:
            if hd[0] <= st["t"] < hd[1]:
                img = self._hand_layer(img, st, hd)
        if not st.get("show", True):
            return img
        if self.obj.kind == "frog":
            fst = dict(self.frog_pose, p=st["p"], v=st["v"], yaw=self.frog_pose["yaw"], theta=st["theta"])
            return Scene.frog_layer(self, img, fst, n_frame)
        spec = self.obj.spec
        p, vel = np.array(st["p"]), np.array(st["v"])
        hw, hh = spec["size_m"][0] / 2.0, spec["size_m"][1] / 2.0
        ext = max(hw, hh) * 1.3 + float(np.hypot(*vel)) * self.sc["t_exp"]
        g = np.array([[a, b] for a in (-ext, 0.0, ext) for b in (-ext, 0.0, ext)]) + p
        u, v, th = project(self.plane_to_drum(g, 0.0))
        if np.all(th > math.radians(100)):
            return img
        X0, X1 = max(0, int(u.min()) - 3), min(W, int(u.max()) + 4)
        Y0, Y1 = max(0, int(v.min()) - 3), min(H, int(v.max()) + 4)
        if X1 <= X0 or Y1 <= Y0:
            return img
        pxm = self.local_scale(p, 0.0)
        q, ok = self.rays_to_plane(pixel_rays()[Y0:Y1, X0:X1], 0.0)
        qy = np.arange(Y0, Y1, dtype=np.float64)[:, None] + 0.0 * q[..., 0]
        rs = (H - 1 - qy) / H - 0.5
        c, s = math.cos(self.obj.yaw), math.sin(self.obj.yaw)
        acc_a = np.zeros(q.shape[:2], np.float32)
        acc_y = np.zeros(q.shape[:2], np.float32)
        sub = 3 if float(np.hypot(*vel)) * pxm * self.sc["t_exp"] > 0.7 else 1
        for k in range(sub):
            tt = (k / max(1, sub - 1) - 0.5) * self.sc["t_exp"] if sub > 1 else 0.0
            tau = tt + self.sc["t_readout"] * rs
            dx = q[..., 0] - p[0] - vel[0] * tau
            dy = q[..., 1] - p[1] - vel[1] * tau
            lx, ly = c * dx + s * dy, -s * dx + c * dy
            if spec["shape"] == "rect":
                r = 0.25 * min(hw, hh)
                ax, ay = np.maximum(np.abs(lx) - (hw - r), 0), np.maximum(np.abs(ly) - (hh - r), 0)
                inner = np.minimum(np.maximum(np.abs(lx) - (hw - r), np.abs(ly) - (hh - r)), 0)
                sd = np.hypot(ax, ay) + inner - r
                shade = np.where(np.abs(lx) < 0.32 * hw, spec["band"], spec["grey"])
            else:
                rr = np.hypot(lx / hw, ly / hh)
                ang = np.arctan2(ly, lx)
                if spec["shape"] == "blob":
                    rr = rr * (1.0 + 0.07 * np.sin(5 * ang + 1.0) + 0.04 * np.sin(9 * ang))
                sd = (rr - 1.0) * min(hw, hh)
                shade = np.full(rr.shape, spec["grey"])
                if spec["shape"] == "disc":
                    shade = shade + np.where(rr > 0.86, 45.0, 0.0) + 18.0 * np.cos(rr * 22.0)
            ti = np.clip(((lx / (2 * hw) + 0.5) * 47).astype(np.int32), 0, 47)
            tj = np.clip(((ly / (2 * hh) + 0.5) * 47).astype(np.int32), 0, 47)
            tex = self.tex[tj, ti]
            shade = shade * (1.0 + (0.18 if spec["shape"] == "blob" else 0.05) * tex)
            shade = shade * (1.0 - 0.35 * np.exp(np.minimum(sd, 0) / max(0.0015, 0.12 * min(hw, hh))))  # rounded edge
            a = np.clip(0.5 - sd * pxm, 0.0, 1.0) * ok
            acc_a += a.astype(np.float32)
            acc_y += (a * shade).astype(np.float32)
        acc_a /= sub
        acc_y /= sub
        lighting = self._frog_light(st["theta"])
        cimg = self.to_img(p, 0.0)
        gq = lighting[0] + lighting[1] * ((self.xx[Y0:Y1, X0:X1] - cimg[0]) * math.cos(lighting[2]) +
                                          (self.yy[Y0:Y1, X0:X1] - cimg[1]) * math.sin(lighting[2])) / max(8.0, X1 - X0)
        img[Y0:Y1, X0:X1] = img[Y0:Y1, X0:X1] * (1 - acc_a) + acc_y * gq
        if spec.get("uv"):
            self.cover.append((Y0, Y1, X0, X1, acc_a.copy(), spec["uv"]))
        return img

    def _hand_layer(self, img, st, hd):
        """A hand reaching over the top face (above the acrylic, out of focus): a soft skin-grey blob that comes in
        over the object's station and goes again."""
        t0, t1 = hd
        f = (st["t"] - t0) / max(1e-3, t1 - t0)
        c = self.to_img(np.zeros(2), 0.0)
        reach = math.sin(math.pi * min(max(f, 0.0), 1.0))
        cx, cy = c[0] + (1 - reach) * 260.0, c[1] - 20.0
        d = np.hypot((self.xx - cx) / 95.0, (self.yy - cy) / 70.0)
        a = np.clip((1.15 - d) / 0.3, 0, 1) * (1 - self.B["salpha"])
        self.cover.append((0, H, 0, W, (0.9 * a).astype(np.float32), (-9.0, 14.0)))   # skin: a little red
        return img * (1 - 0.9 * a) + 150.0 * a * (1.0 + 0.1 * np.sin(self.xx / 9.0))

    def chroma(self):
        """The colour planes of the last rendered picture (upright, full size, U - 128 and V - 128) or None when
        nothing coloured is in it (the rest of the simulated picture is grey)."""
        if not self.cover:
            return None
        U = np.zeros((H, W), np.float32)
        V = np.zeros((H, W), np.float32)
        for Y0, Y1, X0, X1, a, (u, v) in self.cover:
            U[Y0:Y1, X0:X1] = U[Y0:Y1, X0:X1] * (1 - a) + u * a
            V[Y0:Y1, X0:X1] = V[Y0:Y1, X0:X1] * (1 - a) + v * a
        return U, V

    def render(self, st, n_frame):
        self.cover = []
        st = dict(st)
        if st.get("phase") == "gone":
            st["phase"] = "resting"
            st["show"] = False
        return Scene.render(self, st, n_frame)


def make_object_trial(seed, kind=None, leave=True, hand=False, rpm0=30.0, rate=None, leave_rpm=None,
                      leave_speed=None, t_place=2.0, t_spin=4.5, duration=None, radius_m=None, hand_over=None):
    """One object trial for the Presence detector: the top face is empty until t_place (a hand puts the object down
    when hand=True), the drum stands still until t_spin, then ramps from rpm0 at rate rpm/s; the object lets go at
    leave_rpm and slides off at leave_speed (m/s), or never (leave=False: the false-GONE runs). hand_over: (t0, t1)
    a hand reaches over the object while the drum is still (it must never count as GONE). Deterministic in the
    seed."""
    rng = np.random.default_rng(seed)
    kind = kind or str(rng.choice(["blue51", "eraser", "coin", "tape"]))
    rate = float(rng.uniform(40, 120)) if rate is None else float(rate)
    leave_rpm = float(rng.uniform(120, 260)) if leave_rpm is None else float(leave_rpm)
    leave_speed = float(rng.uniform(0.3, 1.5)) if leave_speed is None else float(leave_speed)
    t_leave = t_spin + max(0.0, leave_rpm - rpm0) / rate
    if duration is None:
        duration = (t_leave + 1.5) if leave else float(t_spin + rng.uniform(4.0, 6.0))
    return {"seed": int(seed), "kind": kind, "leave": bool(leave), "hand": bool(hand),
            "hand_over": None if hand_over is None else [float(hand_over[0]), float(hand_over[1])], "rpm0": float(rpm0),
            "rate": rate, "leave_rpm": leave_rpm if leave else None, "leave_speed": leave_speed,
            "t_place": float(t_place), "t_spin": float(t_spin), "duration": float(duration),
            "radius_m": float(rng.uniform(0.012, 0.030)) if radius_m is None else float(radius_m),
            "yaw": float(rng.uniform(-0.6, 0.6)), "scene": object_scene_settings(rng)}


def object_trial_rpm(tr, t):
    if t < tr["t_spin"]:
        return 0.0
    return min(600.0, tr["rpm0"] + tr["rate"] * (t - tr["t_spin"]))


def render_object_trial(tr, renderer=None, keep_pictures=False):
    """Object trial -> (sent pictures as (seq, t, payload, key), truth, upright grey pictures if keep_pictures).
    Truth: when the object was put down, released, half out of view (visible < 50 % of its resting view) and out of
    view (< 5 %), per frame its visible fraction and box, and the drum speed."""
    sys.path.insert(0, HERE)
    import froggy_slip as fs
    obj = TopObject(tr["kind"], tr["radius_m"], tr["leave_speed"], tr["leave_rpm"], tr["yaw"])
    scene = ObjectScene(obj, tr["scene"], renderer)
    if tr.get("hand"):
        scene.hands.append((tr["t_place"] - 0.7, tr["t_place"] + 0.35))
    if tr.get("hand_over"):
        scene.hands.append(tuple(tr["hand_over"]))
    enc = Encoder(1800)
    n = int(round(tr["duration"] * FPS))
    dt = 1.0 / FPS
    raw, pics, rows = [], [], []
    vis0 = None
    ev = {"t_place": tr["t_place"], "t_release": None, "t_half_gone": None, "t_out_of_view": None}
    for i in range(n):
        t = i * dt
        rpm = object_trial_rpm(tr, t)
        if i:
            obj.step(dt, rpm * 2 * math.pi / 60)
        st = obj.state()
        st["t"] = t
        shown = t >= tr["t_place"]
        st["show"] = shown
        vis = scene.visible_fraction(st) if shown and st["phase"] != "gone" else 0.0
        if shown and vis0 is None:
            vis0 = max(vis, 1e-6)
        if obj.t_release is not None and ev["t_release"] is None:
            ev["t_release"] = round(obj.t_release, 4)
        if vis0 is not None and ev["t_release"] is not None:
            if ev["t_half_gone"] is None and vis < 0.5 * vis0:
                ev["t_half_gone"] = round(t, 4)
            if ev["t_out_of_view"] is None and vis < 0.05 * vis0:
                ev["t_out_of_view"] = round(t, 4)
        g = scene.render(st, i)
        if keep_pictures:
            pics.append(g)
        raw.append(enc.encode(g, scene.chroma()))
        b = scene.box_px(st) if shown else None
        rows.append([round(t, 4), round(rpm, 1), round(vis, 3), st["phase"] if shown else "empty",
                     None if b is None else [round(x, 1) for x in b]])
    data = b"".join(raw) + enc.close()
    nals, _ = fs.split_nals(data + b"\x00\x00\x01")
    sent = [(i, i / FPS, payload, key) for i, (payload, key) in enumerate(fs.pictures(nals))]
    rb = scene.box_px(dict(obj.state(), p=[0.0, 0.0]))
    truth = {"name": "object-%d" % tr["seed"], "object": tr["kind"], "leave": tr["leave"], "hand": tr["hand"],
             "fps": FPS, "frames": n, "events": ev, "visible_at_rest": round(vis0 or 0.0, 3),
             "object_box": [round(rb[0] / W, 4), round(rb[1] / H, 4), round(rb[2] / W, 4), round(rb[3] / H, 4)],
             "trial": {k: v for k, v in tr.items() if k != "scene"}, "scene": tr["scene"],
             "timing": [[i, round(i / FPS, 4)] for i in range(len(sent))],
             "per_frame": {"columns": ["t_s", "rpm", "visible_fraction", "phase", "box_px"], "rows": rows},
             "orientation": "camera (upside down); detector rotate = 180"}
    return sent, truth, pics if keep_pictures else None


# ------------------------------------------------------------------------------------------------------------------
# H.264 like the camera
# ------------------------------------------------------------------------------------------------------------------
class Encoder:
    """Grey upright pictures in -> Annex-B H.264 bytes out, picture by picture (camera orientation: upside down).
    Baseline, keyframe with SPS/PPS every 15 pictures, no B-frames, no lookahead: like the camera's encoder."""

    def __init__(self, kbps=1800, fps=FPS):
        import av
        from fractions import Fraction
        self.av = av
        cc = av.CodecContext.create("libx264", "w")
        cc.width, cc.height, cc.pix_fmt = W, H, "yuv420p"
        cc.time_base = Fraction(1, fps)
        cc.framerate = Fraction(fps, 1)
        cc.bit_rate = kbps * 1000
        cc.options = {"profile": "baseline", "preset": "veryfast", "tune": "zerolatency",
                      "x264-params": "keyint=15:min-keyint=15:scenecut=0:repeat-headers=1:bframes=0:"
                                     "sliced-threads=0:rc-lookahead=0:vbv-maxrate=%d:vbv-bufsize=%d" % (kbps, kbps)}
        self.cc = cc
        self.n = 0

    def encode(self, grey_upright, chroma=None):
        """chroma: None (a grey picture) or the upright colour planes (U - 128, V - 128) at full size."""
        cam = np.ascontiguousarray(grey_upright[::-1, ::-1])
        if chroma is None:
            fr = self.av.VideoFrame.from_ndarray(cam, format="gray").reformat(format="yuv420p")
        else:
            y = np.clip(np.round(cam), 0, 255).astype(np.uint8)
            uv = []
            for c in chroma:
                c = c[::-1, ::-1]
                c = c[:H // 2 * 2, :W // 2 * 2].reshape(H // 2, 2, W // 2, 2).mean(axis=(1, 3))
                uv.append(np.clip(np.round(c + 128.0), 0, 255).astype(np.uint8))
            fr = self.av.VideoFrame.from_ndarray(np.concatenate([y, uv[0].reshape(H // 4, W), uv[1].reshape(H // 4, W)]),
                                                 format="yuv420p")
        fr.pts = self.n
        self.n += 1
        return b"".join(bytes(p) for p in self.cc.encode(fr))

    def close(self):
        return b"".join(bytes(p) for p in self.cc.encode(None))


def render_trial(tr, renderer, frames=None, sim=None, keep_pictures=False):
    """Physics -> pictures -> H.264. Returns (annex-b bytes per sent picture as (seq, t, payload, key) list, truth,
    upright grey pictures if keep_pictures)."""
    sys.path.insert(0, HERE)
    import froggy_slip as fs
    if frames is None:
        sim, frames = run_physics(tr)
    scene = Scene(tr["frog"], tr["scene"], renderer)
    enc = Encoder(tr["scene"]["kbps"])
    raw = []
    pics = [] if keep_pictures else None
    for i, st in enumerate(frames):
        g = scene.render(st, i)
        if keep_pictures:
            pics.append(g)
        raw.append(enc.encode(g))
    tail = enc.close()
    data = b"".join(raw) + tail
    nals, _ = fs.split_nals(data + b"\x00\x00\x01")
    pictures = list(fs.pictures(nals))
    drop = set(tr["scene"]["drop_frames"])
    late = set(tr["scene"]["late_frames"])
    sent, timing = [], []
    for i, (payload, key) in enumerate(pictures):
        if i in drop:
            continue
        t = i / FPS + (0.06 if i in late else 0.0)
        sent.append((i, t, payload, key))
        timing.append([i, round(t, 4)])
    truth = truth_of(tr, sim, frames, scene)
    truth["timing"] = timing
    truth["dropped_frames"] = sorted(d for d in drop if d < len(pictures))
    truth["late_frames"] = sorted(late)
    return sent, truth, pics


def truth_of(tr, sim, frames, scene):
    f = tr["frog"]
    ev = dict(sim.events)
    out_t = None
    rows = []
    wall = f["face"] == "wall"
    for st in frames:
        p = np.array(st["p"])
        n = st["n"] if wall else 0.0
        c = scene.to_img(p, n)
        if out_t is None and (st["phase"] == "gone" or not scene.visible(p, n)):
            out_t = st["t"]
        rows.append([st["t"], round(float(c[0]), 1), round(float(c[1]), 1),
                     round(math.degrees(scene.yaw_img(st["yaw"], p, n)), 1),
                     round(st["n"], 4), st["phase"], st["u"],
                     "".join({"stuck": "s", "lifted": "l", "released": "r", "sliding": "d", "free": "f"}[st["states"][k]]
                             for k in FEET)])
    slip = ev["t_slip_onset"] is not None
    p0 = np.array(frames[0]["p"])
    L_px = f["L"] * scene.local_scale(p0, 0.0)
    fr = lambda t: None if t is None else int(math.ceil(t * FPS - 1e-6))
    # the frog's square of +-0.75 body lengths at the start, through the lens, clipped to the picture
    sq = np.array([[a, b] for a in (-0.75, 0.0, 0.75) for b in (-0.75, 0.0, 0.75)]) * f["L"] + p0
    u, v, _ = project(scene.plane_to_drum(sq, 0.0))
    x0, x1 = float(np.clip(u.min(), 0, W - 2)), float(np.clip(u.max(), 1, W - 1))
    y0, y1 = float(np.clip(v.min(), 0, H - 2)), float(np.clip(v.max(), 1, H - 1))
    box = [x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0)]
    return {"name": "trial-%d" % tr["seed"], "kind": tr["kind"], "mode": f["mode"] if slip else None,
            "noslip": tr["noslip"], "slip": slip, "face": f["face"], "surface": f["surface"],
            "mass_g": f["mass_g"], "length_cm": f["length_cm"], "radius_m": round(f["radius_m"], 4),
            "rpm_fail_pred": round(tr["rpm_fail_pred"], 1), "fps": FPS, "frames": len(frames),
            "events": {k: v for k, v in ev.items()}, "t_out_of_picture": out_t,
            "slip_frame": fr(ev["t_slip_onset"]), "slip_t_s": ev["t_slip_onset"],
            "move5_frame": fr(ev["t_move5"]), "move12_frame": fr(ev["t_move12"]),
            "pad_release_frame": fr(ev["t_pad_release"]),
            "voluntary": [v for v in sim.vol_log if v], "body_length_px": round(L_px, 1),
            "frog_box": [round(box[0] / W, 4), round(box[1] / H, 4), round(box[2] / W, 4), round(box[3] / H, 4)],
            "rpm": [round(trial_rpm_fn(tr)(st["t"]), 1) for st in frames],
            "per_frame": {"columns": ["t_s", "x_px", "y_px", "yaw_deg", "off_wall_m", "phase", "load_use",
                                      "feet FL FR HL HR (s stuck, l lifted, r released, d sliding, f free)"],
                          "rows": rows},
            "orientation": "camera (upside down); detector rotate = 180"}


def write_clip(path, sent, truth):
    with open(path, "wb") as fh:
        fh.write(b"".join(p for _, _, p, _ in sent))
    with open(os.path.splitext(path)[0] + ".json", "w") as fh:
        json.dump(truth, fh, indent=1)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Simulated frog trial on the Froggy drum")
    ap.add_argument("--demo", required=True, help="output .h264 (truth .json next to it)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--kind", choices=["slip", "noslip"], default=None)
    ap.add_argument("--mode", choices=MODES, default=None)
    ap.add_argument("--face", choices=["top", "wall"], default=None)
    ap.add_argument("--surface", choices=["dry", "wet"], default=None)
    a = ap.parse_args(argv)
    tr = make_trial(a.seed, a.kind, a.mode, a.face, a.surface)
    r = FrogRenderer()
    try:
        sent, truth, _ = render_trial(tr, r)
    finally:
        r.close()
    write_clip(a.demo, sent, truth)
    print(json.dumps({k: truth[k] for k in ("kind", "mode", "noslip", "face", "surface", "mass_g", "length_cm",
                                             "rpm_fail_pred", "slip_frame", "move5_frame", "frames")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
