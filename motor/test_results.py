"""Unit tests for froggy_results.py (holding force maths of the Results view).

    cd motor && python3 -m pytest -q test_results.py
"""
import gzip
import json
import math
import os

import pytest

import froggy_results as fr

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "testdata", "results")
SIM_AUTO = "20261207T013550.273Z-74fbd7"     # simulated lab trial, detector app slip at 9.052 s, 89.12 rpm, 5 g
LAB_MARK = "20261113T153228.846Z-1cfe4c"     # dry-run lab trial, encoder slip at 4.294 s, 41.28 rpm, 22 g
MOTOR = "20261109T221845.316Z-760064"        # Motor view trial: no lab block, no slip


def load(tid):
    with gzip.open(os.path.join(FIX, tid + ".json.gz"), "rb") as f:
        return json.loads(f.read())


# Worked by hand for the simulated trial (89.12 rpm, r = 76.2 mm, m = 5 g):
#   w   = 89.12 rev/min * 2 pi rad/rev / 60 s/min = 9.3326 rad/s
#   w^2 = 87.098 rad^2/s^2
#   a   = w^2 r = 87.098 * 0.0762 m          = 6.6369 m/s^2
#   a/g = 6.6369 / 9.80665                    = 0.6768 g   (the trial itself recorded slip_g 0.6768)
#   F   = m a = 0.005 kg * 6.6369 m/s^2      = 0.033184 N = 33.18 mN
HAND = {"w": 9.3326, "a": 6.6369, "g": 0.6768, "N": 0.033184, "mN": 33.18}


def test_formula_matches_hand_numbers():
    assert fr.omega(89.12) == pytest.approx(HAND["w"], abs=1e-4)
    assert fr.accel(89.12, 76.2) == pytest.approx(HAND["a"], abs=1e-4)
    assert fr.accel_g(89.12, 76.2) == pytest.approx(HAND["g"], abs=1e-4)
    assert fr.force_n(5, 89.12, 76.2) == pytest.approx(HAND["N"], abs=1e-6)
    assert fr.force_mn(5, 89.12, 76.2) == pytest.approx(HAND["mN"], abs=0.01)


def test_simple_cases():
    assert fr.accel(0, 76.2) == 0
    # 60 rpm is 2 pi rad/s; at 1 m that is 4 pi^2 m/s^2, and 1 kg needs 4 pi^2 N
    assert fr.accel(60, 1000) == pytest.approx(4 * math.pi ** 2)
    assert fr.force_n(1000, 60, 1000) == pytest.approx(4 * math.pi ** 2)
    # doubling the speed quadruples the force; doubling the radius doubles it
    assert fr.force_n(5, 200, 76.2) == pytest.approx(4 * fr.force_n(5, 100, 76.2))
    assert fr.force_n(5, 100, 152.4) == pytest.approx(2 * fr.force_n(5, 100, 76.2))


def test_detector_release_simulated_trial():
    rec = load(SIM_AUTO)
    rel = fr.release(rec)
    assert rel["source"] == "detector" and rel["t_s"] == 9.052 and rel["rpm"] == 89.12
    assert rel["stop_delay_s"] == pytest.approx(9.465 - 9.052, abs=1e-6)     # slip frame to stop arriving
    m, mfrom, r, rfrom = fr.inputs(rec)
    assert (m, mfrom, r, rfrom) == (5.0, "trial", 76.2, "trial")
    res = fr.results(rec, m, r)
    assert res["released"] is True and res["ramp_s"] == 30.0
    assert res["force_mN"] == pytest.approx(HAND["mN"], abs=0.01)
    assert res["force_N"] == pytest.approx(HAND["N"], abs=1e-6)
    assert res["accel_m_s2"] == pytest.approx(HAND["a"], abs=1e-4)
    assert res["accel_g"] == pytest.approx(rec["meta"]["lab"]["slip_g"], abs=1e-4)


def test_lab_slip_release():
    rec = load(LAB_MARK)
    rel = fr.release(rec)
    assert rel["source"] == "lab" and rel["t_s"] == 4.294 and rel["rpm"] == 41.28 and rel["stop_delay_s"] is None
    res = fr.results(rec, 22, 76.2)
    # 41.28 rpm: w = 4.3228 rad/s, a = 18.687 * 0.0762 = 1.4239 m/s^2, F = 0.022 * 1.4239 = 31.33 mN
    assert res["force_mN"] == pytest.approx(31.33, abs=0.01)
    assert res["accel_g"] == pytest.approx(rec["meta"]["lab"]["slip_g"], abs=1e-4)


def test_no_release_uses_peak_and_no_mass_gives_per_gram():
    rec = load(MOTOR)
    assert fr.release(rec) is None
    m, mfrom, r, rfrom = fr.inputs(rec)
    assert m is None and mfrom == "none" and r == fr.DEFAULT_RADIUS_MM and rfrom == "default"
    res = fr.results(rec, None, r)
    assert res["released"] is False
    assert res["rpm"] == rec["meta"]["summary"]["max_rpm_encoder"]
    assert res["force_mN"] is None and res["force_N"] is None
    assert res["force_per_g_mN"] == pytest.approx(res["accel_m_s2"])
    # typed values are used when the trial has none
    assert fr.inputs(rec, "7.5", "80")[:4] == (7.5, "typed", 80.0, "typed")


def test_zero_mass_is_unknown_and_presence_label():
    rec = {"meta": {"columns": ["t_s", "rpm_cmd", "rpm_encoder"], "lab": {"mass_g": 0, "radius_mm": 76.2},
                    "auto_slip": {"t_s": 2.0, "rpm": 120.0, "detector": "presence", "fire_t_s": 2.3, "delay_s": 0.01}},
           "events": [], "samples": [[0.0, 0.0, None], [1.0, 60.0, None], [2.0, 120.0, None]]}
    m, mfrom, _, _ = fr.inputs(rec)
    assert m is None and mfrom == "none"
    rel = fr.release(rec)
    assert rel["label"].startswith("frog gone") and rel["stop_delay_s"] == pytest.approx(0.31)
    rows = fr.csv_rows(rec, None, 76.2)
    assert rows[0] == ["t_s", "rpm_cmd", "rpm_encoder", "rpm_used", "accel_m_s2", "accel_g", "force_N"]
    assert rows[2][3] == 60.0 and rows[2][6] is None          # commanded speed used when nothing was measured


def test_csv_rows_force_column():
    rec = load(SIM_AUTO)
    rows = fr.csv_rows(rec, 5, 76.2)
    assert len(rows) == len(rec["samples"]) + 1
    for row in rows[1:]:
        if row[3] is not None:
            assert row[6] == pytest.approx(0.005 * fr.accel(row[3], 76.2), abs=1e-6)


# ---------------------------------------------------------------------------------------------------------------
# froggy_snaps.py: the frog gone pictures (store on the Pi, make in the app)
# ---------------------------------------------------------------------------------------------------------------
import base64  # noqa: E402

import froggy_snaps as fsn  # noqa: E402


def _jpeg(n=2000):
    return b"\xff\xd8" + b"\x00" * (n - 4) + b"\xff\xd9"


def _trials(tmp_path, *ids):
    d = tmp_path / "trials"
    d.mkdir()
    for tid in ids:
        (d / (tid + ".json.gz")).write_bytes(b"x")
    return str(d)


def test_snaps_store_info_image_and_route(tmp_path):
    td = _trials(tmp_path, SIM_AUTO)
    b64 = base64.b64encode(_jpeg()).decode()
    m = fsn.store(td, {"trial_id": SIM_AUTO, "app": "t", "frames": {
        "present": {"jpeg": b64, "t_s": 9.03, "frame": 3566, "box": [0.3, 0.4, 0.2, 0.2]},
        "gone": {"jpeg": b64, "t_s": 9.456, "frame": 3579, "box": None}}})
    assert m["gone"]["bytes"] == 2000 and m["present"]["box"] == [0.3, 0.4, 0.2, 0.2]
    i = fsn.info(td, SIM_AUTO)
    assert i["gone"]["url"] == "/api/frames/%s.gone.jpg" % SIM_AUTO and i["present"]["t_s"] == 9.03
    assert fsn.image(td, SIM_AUTO, "gone") == _jpeg() and fsn.image(td, SIM_AUTO, "other") is None
    assert fsn.info(td, LAB_MARK) is None and fsn.image(td, LAB_MARK, "gone") is None
    assert fsn.route("/api/frames/%s.json" % SIM_AUTO) == (SIM_AUTO, None)
    assert fsn.route("/api/frames/%s.present.jpg" % SIM_AUTO) == (SIM_AUTO, "present")
    assert fsn.route("/api/frames/../trials/x.json") is None and fsn.route("/api/frames/%s.x.jpg" % SIM_AUTO) is None


def test_snaps_store_refuses_bad_input(tmp_path):
    td = _trials(tmp_path, SIM_AUTO)
    ok = base64.b64encode(_jpeg()).decode()
    with pytest.raises(LookupError):
        fsn.store(td, {"trial_id": LAB_MARK, "frames": {"gone": {"jpeg": ok}}})           # no such trial
    assert fsn.store(td, {"trial_id": LAB_MARK, "frames": {"gone": {"jpeg": ok}}}, running_id=LAB_MARK)
    for body in ({"trial_id": "../x", "frames": {"gone": {"jpeg": ok}}},
                 {"trial_id": SIM_AUTO, "frames": {}},
                 {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": "not base64!"}}},
                 {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": base64.b64encode(b"GIF89a" * 50).decode()}}},
                 {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": base64.b64encode(_jpeg(300_001)).decode()}}}):
        with pytest.raises(ValueError):
            fsn.store(td, body)
    assert fsn.store(td, {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": base64.b64encode(_jpeg(300_000)).decode()}}})


def test_snaps_pruned_with_their_trial(tmp_path):
    td = _trials(tmp_path, SIM_AUTO, LAB_MARK)
    ok = base64.b64encode(_jpeg()).decode()
    fsn.store(td, {"trial_id": LAB_MARK, "frames": {"gone": {"jpeg": ok}, "present": {"jpeg": ok}}})
    os.remove(os.path.join(td, LAB_MARK + ".json.gz"))                    # the trial store pruned the trial
    (tmp_path / "trials" / "frames" / "notes.txt").write_text("kept")     # never touches files it did not make
    fsn.store(td, {"trial_id": SIM_AUTO, "frames": {"gone": {"jpeg": ok}}})
    left = sorted(os.listdir(os.path.join(td, "frames")))
    assert left == sorted(["notes.txt", SIM_AUTO + ".json", SIM_AUTO + ".gone.jpg"])


def test_gone_snaps_make_upright_jpegs_with_the_box():
    np = pytest.importorskip("numpy")
    pytest.importorskip("av")

    class Det:
        locked, last_seen_seq = True, None

        def box_norm(self):
            return [0.25, 0.25, 0.5, 0.5]
    det, s = Det(), fsn.GoneSnaps(rotate=180)
    grey = np.full((480, 640), 60, np.uint8)
    uv = (np.full((240, 320), 128, np.uint8), np.full((240, 320), 128, np.uint8))
    for seq in range(5):
        det.last_seen_seq = seq if seq < 3 else 2
        s.note(grey, uv, 100.0 + seq / 30.0, seq, det, {"fire": seq == 4})
    assert s.present[3] == 2 and s.gone[3] == 4 and s.error is None
    out = s.payload(t_offset=100.0)
    for w in ("present", "gone"):
        jpg = base64.b64decode(out[w]["jpeg"])
        assert jpg[:2] == b"\xff\xd8" and len(jpg) < fsn.MAX_JPEG_BYTES
    assert out["gone"]["t_s"] == pytest.approx(4 / 30.0, abs=1e-3) and out["present"]["frame"] == 2
    # decoded back: 640 x 480, and the box edge is drawn (bright green line on the dark picture)
    import av
    import io
    with av.open(io.BytesIO(base64.b64decode(out["present"]["jpeg"]))) as c:
        fr = next(c.decode(video=0)).to_ndarray(format="rgb24")
    assert fr.shape == (480, 640, 3)
    edge = fr[121, 320]
    assert edge[1] > 150 and edge[0] < 120, edge
    assert abs(int(fr[240, 320, 1]) - 60) < 20                                  # inside the box untouched
    assert fsn.GoneSnaps().payload() is None                                    # never fired: nothing to send
