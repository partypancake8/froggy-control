"""Holding force maths for one saved Froggy trial (the Results view of the motor page).

The page (ui/results.js) does the same sums in the browser from GET /api/trials/<id>.json; this module is the
reference version the tests check against hand worked numbers. Pure functions, standard library only.

    F = m * w^2 * r      w = 2 * pi * rpm / 60 (rad/s), r = distance from the drum axis (m), m = mass (kg)
    a = w^2 * r          (m/s^2), and a / g0 is the force as a multiple of body weight
"""
import math

G0 = 9.80665                  # standard gravity, m/s^2
DEFAULT_RADIUS_MM = 76.2      # 6 inch drum, 3 in from the axis (same default as the Lab view)


def omega(rpm):
    """Drum speed in rad/s."""
    return 2.0 * math.pi * float(rpm) / 60.0


def accel(rpm, radius_mm):
    """Centripetal acceleration a = w^2 r in m/s^2."""
    w = omega(rpm)
    return w * w * float(radius_mm) / 1000.0


def accel_g(rpm, radius_mm):
    """The same acceleration in g (also the force as a multiple of body weight)."""
    return accel(rpm, radius_mm) / G0


def force_n(mass_g, rpm, radius_mm):
    """Holding force F = m w^2 r in newtons."""
    return float(mass_g) / 1000.0 * accel(rpm, radius_mm)


def force_mn(mass_g, rpm, radius_mm):
    return force_n(mass_g, rpm, radius_mm) * 1000.0


def usable_mass(m):
    """A recorded mass only counts when it is a positive number (the demo fills 0 g, which means unknown)."""
    try:
        f = float(m)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def usable_radius(r):
    try:
        f = float(r)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


def _col(rec, name):
    cols = (rec.get("meta") or {}).get("columns") or []
    return cols.index(name) if name in cols else None


def series(rec):
    """(t_s, rpm_cmd, rpm_encoder, rpm_used) lists from the 100 ms samples. rpm_used is the encoder when it was
    measured, else the commanded speed: the force graph and CSV follow it."""
    it, ic, ie = _col(rec, "t_s"), _col(rec, "rpm_cmd"), _col(rec, "rpm_encoder")
    t, c, e, u = [], [], [], []
    for row in rec.get("samples") or []:
        tv = row[it] if it is not None else None
        if tv is None:
            continue
        cv = row[ic] if ic is not None else None
        ev = row[ie] if ie is not None else None
        t.append(tv)
        c.append(cv)
        e.append(ev)
        u.append(ev if ev is not None else cv)
    return t, c, e, u


def peak(rec):
    """(rpm, t_s) of the highest measured speed (commanded when nothing was measured)."""
    t, c, e, _ = series(rec)
    best = (None, None)
    for src in (e, c):
        for tv, v in zip(t, src):
            if v is not None and (best[0] is None or v > best[0]):
                best = (v, tv)
        if best[0] is not None:
            return best
    return best


def release(rec):
    """The moment the frog (or the Demo eraser) let go, from what the trial records, best source first:
    the detector app's report (meta.auto_slip), the Lab view slip (MARK SLIP or encoder, meta.lab.slip_*), then a
    slip event in the event list. Returns a dict {t_s, rpm, source, label, stop_delay_s} or None."""
    m = rec.get("meta") or {}
    events = rec.get("events") or []
    a = m.get("auto_slip")
    if isinstance(a, dict) and a.get("t_s") is not None and a.get("rpm") is not None:
        presence = a.get("detector") == "presence"
        delay = None
        if a.get("arrived_t_s") is not None:
            delay = a["arrived_t_s"] - a["t_s"]
        elif a.get("fire_t_s") is not None:
            delay = a["fire_t_s"] - a["t_s"] + (a.get("delay_s") or 0.0)
        return {"t_s": a["t_s"], "rpm": a["rpm"], "source": "detector",
                "label": "frog gone (detector)" if presence else "detector saw the slip",
                "stop_delay_s": None if delay is None else round(delay, 3)}
    lab = m.get("lab") if isinstance(m.get("lab"), dict) else {}
    if lab.get("slip_t_s") is not None and lab.get("slip_rpm") is not None:
        return {"t_s": lab["slip_t_s"], "rpm": lab["slip_rpm"], "source": "lab",
                "label": "slip marked (%s)" % (lab.get("slip_source") or "button"), "stop_delay_s": None}
    for ev in events:
        if ev.get("kind") in ("slip", "auto_slip") and ev.get("rpm") is not None:
            t = ev.get("slip_t_s", ev.get("t_s"))
            return {"t_s": t, "rpm": ev["rpm"], "source": "event", "label": "slip event", "stop_delay_s": None}
    return None


def inputs(rec, typed_mass=None, typed_radius=None):
    """Mass and radius for the sums: the trial's own values first, then what was typed earlier, then (radius only)
    the default. Returns (mass_g or None, mass_from, radius_mm, radius_from)."""
    lab = (rec.get("meta") or {}).get("lab")
    lab = lab if isinstance(lab, dict) else {}
    m, mfrom = usable_mass(lab.get("mass_g")), "trial"
    if m is None:
        m, mfrom = usable_mass(typed_mass), "typed"
    if m is None:
        mfrom = "none"
    r, rfrom = usable_radius(lab.get("radius_mm")), "trial"
    if r is None:
        r, rfrom = usable_radius(typed_radius), "typed"
    if r is None:
        r, rfrom = DEFAULT_RADIUS_MM, "default"
    return m, mfrom, r, rfrom


def results(rec, mass_g=None, radius_mm=None):
    """Everything the Results view shows for one trial, for a given mass (None: unknown) and radius."""
    m = rec.get("meta") or {}
    radius_mm = DEFAULT_RADIUS_MM if radius_mm is None else float(radius_mm)
    mass_g = usable_mass(mass_g)
    rel = release(rec)
    if rel is not None:
        rpm, t_rel, released = rel["rpm"], rel["t_s"], True
    else:
        rpm, t_rel = peak(rec)
        released = False
    out = {"released": released, "release": rel, "rpm": rpm, "t_s": t_rel,
           "ramp_s": m.get("accel_s"), "target_rpm": m.get("rpm"),
           "stop_delay_s": rel["stop_delay_s"] if rel else None,
           "mass_g": mass_g, "radius_mm": radius_mm,
           "accel_m_s2": None, "accel_g": None, "force_mN": None, "force_N": None, "force_per_g_mN": None}
    if rpm is not None:
        a = accel(rpm, radius_mm)
        out.update(accel_m_s2=a, accel_g=a / G0, force_per_g_mN=a)    # 1 g of mass at a m/s^2 pulls a mN
        if mass_g is not None:
            out.update(force_N=mass_g / 1000.0 * a, force_mN=mass_g * a)
    return out


def csv_rows(rec, mass_g=None, radius_mm=None):
    """Rows for the Download CSV button: a header, then one row per 100 ms sample."""
    radius_mm = DEFAULT_RADIUS_MM if radius_mm is None else float(radius_mm)
    mass_g = usable_mass(mass_g)
    rows = [["t_s", "rpm_cmd", "rpm_encoder", "rpm_used", "accel_m_s2", "accel_g", "force_N"]]
    for t, c, e, u in zip(*series(rec)):
        if u is None:
            rows.append([t, c, e, None, None, None, None])
            continue
        a = accel(u, radius_mm)
        rows.append([t, c, e, u, round(a, 4), round(a / G0, 5), None if mass_g is None else round(mass_g / 1000.0 * a, 7)])
    return rows
