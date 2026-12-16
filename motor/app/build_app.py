#!/usr/bin/env python3
"""Build the one-file Froggy Detector program with PyInstaller (run it on the system you are building for).

    python -m pip install -r app/requirements.txt pyinstaller
    python app/build_app.py                 # -> app/dist/FroggyDetector (macOS) or app/dist/FroggyDetector.exe (Windows)
    app/dist/FroggyDetector --self-test     # headless check, exit 0 = pass

The program runs in a small console window that shows what it is doing; closing that window quits it. The page
opens in the default browser.
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MOTOR = os.path.dirname(HERE)
SEP = os.pathsep            # PyInstaller --add-data uses ";" on Windows and ":" elsewhere


def main():
    work = os.environ.get("FROGGY_BUILD_DIR") or os.path.join(HERE, "build")
    dist = os.environ.get("FROGGY_DIST_DIR") or os.path.join(HERE, "dist")
    sprite = os.path.join(MOTOR, "ui", "vendor", "tabler-icons", "sprite.svg")
    lic = os.path.join(MOTOR, "ui", "vendor", "tabler-icons", "LICENSE")
    # the motor software and the card setup scripts the app writes to a motor card (froggy_card.software_list)
    sys.path.insert(0, HERE)
    import froggy_card
    rig = froggy_card.stage_rig(os.path.join(work, "rig"), MOTOR)
    print("staged %d motor software files in %s" % (len(froggy_card.software_list(MOTOR)), rig), flush=True)
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--console",
           "--name", "FroggyDetector", "--distpath", dist, "--workpath", work, "--specpath", work,
           "--paths", MOTOR,
           "--add-data", os.path.join(HERE, "web") + SEP + "web",
           "--add-data", sprite + SEP + os.path.join("web", "vendor"),
           "--add-data", lic + SEP + os.path.join("web", "vendor"),
           "--add-data", os.path.join(HERE, "selftest") + SEP + "selftest",
           "--add-data", rig + SEP + "rig",
           # the drum's own parts in the picture (froggy_slip drum_mask "auto"), next to froggy_slip in the bundle
           "--add-data", os.path.join(MOTOR, "testdata", "frog-assets", "camera", "drum_mask.npy") + SEP +
           os.path.join("testdata", "frog-assets", "camera"),
           "--hidden-import", "froggy_slip", "--hidden-import", "froggy_presence", "--hidden-import", "froggy_snaps",
           "--hidden-import", "froggy_card", "--hidden-import", "froggy_rig", "--hidden-import", "froggy_help",
           "--hidden-import", "froggy_sshkey",
           # not used by the detector: keeps the file small
           "--exclude-module", "tkinter", "--exclude-module", "matplotlib", "--exclude-module", "PIL",
           "--exclude-module", "playwright", "--exclude-module", "pytest",
           os.path.join(HERE, "froggy_detector_app.py")]
    print(" ".join(cmd), flush=True)
    r = subprocess.run(cmd)
    if r.returncode:
        return r.returncode
    exe = os.path.join(dist, "FroggyDetector" + (".exe" if sys.platform.startswith("win") else ""))
    print("built %s (%.1f MB)" % (exe, os.path.getsize(exe) / 1e6))
    return 0


if __name__ == "__main__":
    sys.exit(main())
