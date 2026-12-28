# Froggy Turntable

Software for the Froggy Turntable, a motor-driven drum that spins a tree frog until it slips, to measure how well its toe pads stick. The machine has two small computers inside (the motor Pi in the electronics box and a camera Pi inside the drum) and its own Wi-Fi. You control it from a web page on any laptop or phone. A free laptop app watches the camera and marks the moment the frog slips.

**Download the slip detector app (Windows):** https://github.com/partypancake8/froggy-setup/releases/latest/download/FroggyDetector-windows.exe
(The simple start page for the machine's owner is https://github.com/partypancake8/froggy-setup . Mac with Apple silicon, for developers: https://github.com/partypancake8/froggy-control/releases/latest/download/FroggyDetector-macos.zip .)

## Where things are

- **Motor Pi** (Raspberry Pi 3 B+): in the **electronics box**. Its micro SD card is at the board's edge, opposite the USB ports.
- **Camera Pi** (Raspberry Pi Zero W) and its **battery switch**: inside the drum, under the clear acrylic top. To reach them, undo the two screws that hold the top to the internal standoffs, then lift the acrylic top off. Put it back the same way before the drum turns.

## Quick start: take over the machine with one app (card setup)

Do this once, the first time the machine is yours. You need the machine, a Windows laptop with a micro SD card slot (or a USB card reader), and the app above. No internet, no password to type, no web address to type, no terminal. Allow 30 minutes the first time. Charge the camera battery the day before: the charger is a separate 12.6 V lithium-ion charger (not part of the machine), and its plug only reaches the battery with the clear top and the clear tube off (see the picture guide).

1. **Download the app** (link above) while the laptop still has internet. Double-click it once to check it opens (if Windows says "Windows protected your PC": "More info", then "Run anyway"), then close its black window.
2. **Switch the machine off and unplug it.** Open the drum (two screws, lift the clear top) and switch the camera battery off. Wait 10 seconds.
3. **Take out the motor Pi's card** in the electronics box.

   > PHOTO HERE: the motor Pi (Raspberry Pi 3 B+) in the electronics box, with an arrow at its micro SD card slot.

4. **Put it into the laptop and open the app.** If Windows offers to format the card, choose Cancel. The app says "This is the card of the motor Pi (the box with the motor)." and, a few seconds later, **"Card ready: take it out and put it back into the motor box."** (the motor box is the electronics box). Put it back (contacts facing the board, push until it sits flush).
5. **Take out the camera Pi's card** inside the drum and do the same: the app says **"Card ready: take it out and put it back into the camera on the drum."** Put it back.

   > PHOTO HERE: the camera Pi (Raspberry Pi Zero W) inside the drum, with an arrow at its micro SD card slot.

6. **Switch everything on.** Camera battery on, clear top back on with its two screws, then plug the machine in. Keep the drum at rest and leave it alone. The two computers set themselves up (about 5 minutes) and then find each other over their own Wi-Fi called `froggy` (up to 15 minutes the first time: they try up to three ways and remember the one that works).
7. **Open the app again.** It joins the `froggy` Wi-Fi by itself, says "Camera warming up" until the video arrives, then shows the live picture and the **Motor controls** button. Carry on with "Using the machine" below.

If the app says the setup did not finish, press **Copy help report** and paste it into ChatGPT: it explains the machine, the step that failed and what to try, and contains no passwords. Putting a card into the laptop again shows what happened on it and offers **Undo** (before the machine was switched on) or **Set it up again**. A network cable from the laptop to the motor Pi's network jack in the electronics box also works if the Wi-Fi does not.

Never erase or re-flash a card (the lab's trials are on it), and never let the drum spin with nobody watching. Details for helpers and AI agents: [AGENTS.md](AGENTS.md).

## Using the machine (every time, on a Windows laptop)

You need the machine, the Windows laptop that did the card setup above (the app on that laptop holds the machine's Wi-Fi password and joins by itself; you never type it), and a few minutes. Nothing gets installed on the machine and you never need a terminal.

1. **Power on.** Switch the camera battery on (inside the drum, under the clear top) and close the drum. Plug in the machine. Keep the drum at rest.
2. **Open the app** (`FroggyDetector-windows.exe`, in Downloads unless you moved it).
   - The first time on a laptop, Windows may show "Windows protected your PC". Click "More info", then "Run anyway". This happens because the app is not signed by a company.
   - A black window opens and stays open. That window is the app: leave it open (minimise it if you like). Closing it quits the detector.
   - Its own page opens in your browser. The app joins the machine's Wi-Fi `froggy` by itself; while the laptop is on `froggy`, normal websites will not load. Windows may say "No internet, secured": that is fine.
   - When it has found the machine, the top right says "Machine: 10.42.0.1", the camera picture is live, and the Camera reading shows a frame rate. Until the video arrives it says "Camera warming up". If it says "Cannot find the Froggy machine", wait a minute (the machine needs about 3 minutes after power-on), then press Try again.
3. **Open the control page.** On the app's page, press **Motor controls** at the top right. The control page opens in a new browser tab. The browser may call the page "Not secure": that is normal for a local machine. The top right first says "CONNECTING to the motor server", then changes to a green link.
4. **Check "Setup and help".** Click "Setup and help" at the top of the control page. Every line should be green: Motor box running, Motor alarm clear, Emergency stop ready, Camera Pi found, Camera speed, Network "own Wi-Fi froggy". A red or amber line says what to do. Close the panel with the X.
5. **Pick the detector mode** (on the control page). The control page has two buttons, in the detector box right above START in both the Lab and the Motor view:
   - **Off**: nothing watches the drum; you mark the slip by hand with MARK SLIP.
   - **Demo**: see "Demo with the blue eraser" below.
   - The app picks the change up within about a second, and the box only shows the new choice once the app confirms it (until then it says "waiting for the detector app"). If no detector app is running, the buttons are greyed out and the box says how to start it. The detector page only shows what the app sees.
6. **Run one trial** (on the control page). Click "Lab" at the top.
   1. Fill in **1 Subject** (Species, Frog ID, Mass, Operator) and **2 Conditions** (Surface, Temperature, Humidity, Radius from axis, which starts at 76.2 mm). Fields with a star are required; the line under START says what is still missing.
   2. In **3 Trial**, check Target RPM (300 to start) and Ramp time (30 s), and that the band right above START says **DETECTOR: OFF** (mark slips by hand). The line under it says whether the app is running at all. It drops back to OFF by itself if the detector app stops reporting for 3 seconds.
   3. Press **START**. The first time, confirm "Yes, spin the motor".
   4. The drum ramps up to the target speed and holds it. While the detector follows the frog, the Camera picture on the control page shows its box around the frog in green ("FROG, tracking"); the box turns red and says SLIP when the detector fires. When the frog slips, the detector shows "SLIP DETECTED" on both pages; press **MARK SLIP** on the control page too if you saw it yourself (it always works, in every mode, and starts the normal slow-down). If the frog never slips, press **STOP**. STOP and the red EMERGENCY STOP button always work.
   5. When the drum is at rest, **4 Outcome** appears: pick slipped, held to max, aborted or invalid, then press **SAVE TRIAL**. The next START waits until this is saved.
   6. In the **Trial log**, use **Trial CSV**, **Trial PDF** and **Video** to download the newest trial (click a row first to pick another one). The **Download video** button on the Camera picture gets the latest trial's video straight away. Files land in your Downloads folder. "All trials CSV" gets everything.
7. **Shut down.** When the drum is at rest and the trial is saved, open "Setup and help" and press **Shut down**, then confirm. Wait until the page says "Safe to unplug now." Then unplug the machine and switch off the camera battery inside the drum. On the detector page press Quit (or close its black window). The laptop goes back to your normal Wi-Fi by itself, or pick it from the Wi-Fi list.

### Demo with the blue eraser

For showing the machine without a frog. A 2 x 2 inch blue eraser stands in for the frog. The detector app watches the frog (the eraser, which it finds by its colour) on the drum and stops the drum when the frog flies off.

1. Start the detector app on the laptop as in step 2 and open the control page (step 3).
2. In the detector box (Lab or Motor view), press **Demo**. The box turns green and Demo is checked.
3. With the drum stopped, put the eraser on the top face, near the middle, and take your hand away. After about a second the box says **DEMO: FROG ON, ready** and the camera picture shows a FROG box around it.
4. Set Target RPM and Ramp time as usual and press **START**. You don't need the frog fields: the trial is saved with DEMO placeholders and a `[demo]` note, so it never mixes with frog data. START stays grey until the eraser is locked on and the camera picture is live. While Demo is on, the Motor view's START is held back the same way.
5. When the eraser leaves the top face the drum stops like a slip stop, and the box says **Frog gone at N rpm, stopped**. That speed is saved as the trial's slip speed.
6. Put the eraser back to go again. Press **Off** to leave Demo.

### If something is wrong

| What you see | What to do |
| --- | --- |
| App says "Cannot find the Froggy machine" right after power-on | Wait 3 minutes (15 the first time after a card setup) and press Try again. Still nothing: unplug the machine for 10 s and plug it back in. |
| "Can't reach this page" after Motor controls | The laptop left `froggy`. Close the tab, wait until the app shows the machine again, then press Motor controls again. |
| Page stuck on "CONNECTING to the motor server" | Wait 30 s and reload the page. The motor program restarts by itself after a crash. |
| Setup and help: "Camera Pi not found" | Check the camera battery (inside the drum, under the clear top) is charged and switched on, then wait a minute. To charge it, take off the clear top and the clear tube and use a separate 12.6 V lithium-ion charger. |
| Setup and help: "Motor alarm ALARM" or "Emergency stop PRESSED" | Do what the line says (twist the red button to release it, then press STOP). |
| START stays grey | Read the line under START: it lists the missing fields, or asks you to save the last trial's outcome first. |
| Asked for a PIN | Only happens if someone set `control_pin` in `motor.local.toml`. By default there is no PIN. |
| Blue "Windows protected your PC" box | Click "More info", then "Run anyway" (step 2). |
| Detector page: "Cannot find the Froggy machine" later on | Press Try again. Still nothing: press Copy help report and paste it into ChatGPT. |
| Detector page: "No camera picture" | Check "Camera Pi" in Setup and help on the control page. The motor still runs; use MARK SLIP by hand. |
| Control page "Slip detector: not connected" | The detector app is closed or lost the Wi-Fi. Double-click it again; meanwhile MARK SLIP works by hand. |
| Detector page says "The detector program is not running" | Its black window was closed. Double-click the app again. |

If the detector app or the Wi-Fi stops during a trial, the motor simply keeps its programmed run: press MARK SLIP or STOP on the control page.

## For developers

Control and bench-test software for the ROB450 Froggy Turntable: the motor program and control page for the Raspberry Pi 3 B+ in the electronics box, the Pi Zero W camera relay, the Pi setup that makes the pair a plug-in appliance with its own Wi-Fi, the slip detector and its laptop app, and the October and November bench tools. The motor runs closed loop on a STEPPERONLINE CL57T-V41 driver with a 17HS19-2004D-E1K motor on a 24 V supply; the Pi reads the driver's ALM output on GPIO 22 and taps the encoder's EA+ line on GPIO 5. **Loaded runs, the camera latency and the slip detector on real frogs are still to be validated on the machine.**

| Location | Contents |
| --- | --- |
| `motor/froggy_motor.py` | PWM step generation, ramps, direction, stop/e-stop handling, CL57T ALM and encoder tap, closed-loop test, per-trial store, CSV logging and the HTTP API for the control page |
| `motor/motor.defaults.toml` | November 9 CL57T-V41 bench configuration (pin map, 1/16 microstep, encoder 1000 PPR, ALM, trial limits) |
| `motor/ui/` | Control (HMI) page served by `froggy-motor ui`: start/stop, live RPM chart, closed-loop tile, trial list with CSV and PDF export; vendored uPlot, jsPDF and Tabler icons |
| `motor/WIRING-CL57T.md` | CL57T-V41 wiring, switch settings, ALM divider, encoder tap and manual page references |
| `motor/TEST-PLAN-CL57T.md` | Closed-loop bench procedure and dated observations |
| `motor/schematic-cl57t.html`, `.png` | CL57T wiring drawing and its render; image sources in `schematic-img/sources.txt` |
| `motor/test_motor.py`, `motor/ui/test_ui.py` | Hardware-free controller and API tests using fake pigpio, and headless browser tests of the page (need Playwright) |
| `motor/froggy_slip.py`, `motor/test_slip.py` | Slip detector core (frog finding, tracking, slip decision, H.264 helpers) and its tests; version 1.2.0 also ignores the drum's own parts using `testdata/frog-assets/camera/drum_mask.npy` |
| `motor/frogsim.py`, `motor/test_frogsim.py` | Frog simulator: slip physics and a rendered camera picture of a frog on the drum (see Frog simulator below) |
| `motor/app/` | Froggy Detector laptop app, its page, the PyInstaller build (`build_app.py`) and the bundled self-test clip |
| `motor/tools/` | `make_slip_clips.py` (synthetic slip test clips), `slip_replay.py` (offline replay with a pass table), and the simulator tools `frogsim_camera.py` (simulated drum camera), `frogsim_score.py` (detector scorer), `frogsim_blender.py` and `frogsim_cadview.py` (headless Blender renders) |
| `motor/testdata/` | A short real camera capture, the synthetic slip clips (`slip/`), simulator example clips with their truth files (`slip2/`), and the simulator's frog model, skin and camera assets (`frog-assets/`, every source and licence in its `SOURCES.txt` files) |
| `motor/pi/` | Appliance setup: `install.sh` (motor Pi), `install-zero.sh` (camera Pi), systemd units, the camera relay, Wi-Fi helpers and `test_appliance.sh`; fresh-card steps in `pi/README.txt` |
| `motor/pi/cardsetup/` | Card setup run once at boot from the card (`froggy-setup-run`, `froggy-fixup`), the three-way Wi-Fi link (`froggy-link`) and the status page unit; see [AGENTS.md](AGENTS.md) |
| `motor/app/froggy_card.py`, `froggy_rig.py`, `froggy_help.py`, `froggy_sshkey.py` | The app's card preparation, Wi-Fi join and machine finding, help report, and key making |
| `motor/deploy.sh` | Copies the code to the motor Pi and runs `pi/install.sh` (never restarts a running motor) |
| `.github/workflows/build-app.yml` | On a `v*` tag: builds the Windows and macOS apps, runs their self-tests and attaches them to the release |
| `motor/WIRING.md`, `motor/TEST-PLAN.md`, `motor/schematic.png` | October DM320T open-loop setup, kept as history |
| `motor/debs/` | SHA256-checked offline pigpio packages for the main Pi's Bookworm arm64 OS |
| `motor/logs/` | Four original October 21 ramp CSVs |
| `bin/froggy-motor` | Mac SSH/deployment wrapper, UI tunnel, closed-loop test, trial list/export and log collection |
| `bin/froggy-pi-flash` | Mac SD-card provisioning for Pi 3 B+ and original Pi Zero W |
| `bin/froggy-pi-net` | Campus network profile, phone-home discovery and Tailscale setup |
| `bin/froggy-cam-live` | Pi camera H.264 live stream to Mac over UDP or TCP |
| `bin/froggy-cam-latency` | QR-clock camera latency tool and synthetic self-test |
| `bin/froggy-cam-view` | Local page (127.0.0.1:7885) for the Pi Zero camera: shows Pi offline, Pi online with no camera, or the live stream (H.264 decoded in-process, served as MJPEG), with `/status.json` and a headless `--self-test` |
| `bin/froggy-motor-song` | Unloaded motor tone experiment using generic scales |
| `docs/STATUS.md` | What worked, what remains, and team assignments |
| `docs/import-manifest.json` | Sanitized source labels and historical import hashes |

## Local simulation

Python 3.11 or later is sufficient for controller simulation. No Pi or GPIO dependency is needed for these commands:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pip install -r motor/app/requirements.txt playwright Pillow
python -m playwright install chromium
python -m pytest -q motor/test_motor.py motor/ui/test_ui.py motor/test_slip.py motor/test_frogsim.py tests
bash motor/pi/test_appliance.sh
python motor/froggy_motor.py --dry-run --sim-fast ramp --rpm 60 --accel-s 3 --hold-s 2 --decel-s 3
python motor/froggy_motor.py --dry-run ui --no-open
```

The simulated UI is at http://127.0.0.1:7895. Simulation validates software behavior, not the wiring or loaded machine. CI runs the same commands on every push (the frog simulator's Blender rendering tests skip there because the runner has no Blender).

In a dry run the page shows a **SIMULATION** band under the title bar, so nobody mistakes it for the real machine. The band has a checkbox, "Simulation: skip required fields" (on by default), which fills any empty required lab field with a SIM placeholder (and starts the notes with `[sim]`) so you can press START without typing a whole subject. The real machine never shows the band or the checkbox, and its required fields always apply.

### Frog simulator

`motor/frogsim.py` simulates a tree frog on the drum so the slip detector can be tested without a frog. The physics follows the commanded drum speed (centripetal force, gravity on the tube wall, Coriolis, toe pad adhesion and friction from literature ranges) and picks a failure: partial slip, creep, stick-slip, clean slide or fly-off, or a frog that never slips but breathes, repositions a foot, walks a step or turns. The picture is rendered headless in Blender through the camera pose and fisheye lens of the V12.8 CAD model, with the drum's own parts and the room behind them, then encoded as H.264 like the camera Pi. `tools/frogsim_camera.py` serves that picture on a TCP port exactly like the camera Pi, so the dry-run page, the camera hub and the detector app all see the simulated frog.

A dry frog is the default and its picture is clean: nothing is drawn on the acrylic. Only a wet frog (`--surface wet`, and the wet trials in the scorer) gets a few small water drops (0.5 to 1.5 mm, spread over the acrylic and drawn through the real camera projection), a light smear and glints. Earlier versions put large made-up drops on every wet frog's picture; they are gone.

To score the detector (needs Blender, numpy, PyAV and Pillow; at most 4 worker processes):

```sh
python motor/tools/frogsim_score.py --trials 200 --seed 1
python motor/tools/frogsim_score.py --trials 200 --seed 1 --detector path/to/other/froggy_slip.py
```

Results on 200 random trials per row, with the corrected camera view:

| Detector | Seed | Slips detected | Missed | Early | False alarms | Latency median | Latency p95 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| old (1.0.0) | 1 | 7 of 137 | 127 | | 16.1 % | 87 ms | 213 ms |
| 1.2.0 | 1 | 135 of 137 | 0 | 2 | 1.6 % | 100 ms | 467 ms |
| old (1.0.0) | 2 | 6 of 140 | 130 | | 8.3 % | 104 ms | 199 ms |
| 1.2.0 | 2 | 140 of 140 | 0 | 0 | 0 % | 92 ms | 438 ms |
| 1.2.0, clean dry picture (Dec 6) | 1 | 136 of 137 | 0 | 1 | 3.2 % | 96 ms | 434 ms |
| 1.2.0, clean dry picture (Dec 6) | 2 | 138 of 140 | 1 | 1 | 0 % | 92 ms | 396 ms |

The last two rows are the same detector on the same frogs and drum speeds, with the made-up drops, smears and glints taken off the dry pictures and the wet ones redrawn as a few small drops. These are simulation numbers only. They have not been measured on the real machine with a real frog yet, and the 200 ms target for p95 latency is not met (1.2.0 is at 396 to 467 ms).

The frog model is "Frog" by Quaternius (CC0), from poly.pizza. Its skin is cropped from the photo "Tree frog underside" by Bubba73 on Wikimedia Commons (CC BY-SA 3.0). The room behind the drum comes from a real frame of the drum camera, and the drum parts from the V12.8 CAD render. Details and every other candidate model are in `motor/testdata/frog-assets/SOURCES.txt` and [THIRD-PARTY.md](THIRD-PARTY.md).

### Settings that stay on one machine

`motor/motor.defaults.toml` is the shipped configuration: the camera Pi at its hotspot address `10.42.0.2` first, and no control PIN (since December 7 nothing asks for one; older versions made a random PIN in `control-pin.txt`, which is no longer read). A lab's own settings go in `motor/motor.local.toml`, read after `motor.defaults.toml`, copied to the Pi by `deploy.sh`, and ignored by Git. For example:

```toml
pi_user = "your_pi_login"                     # deploy.sh logs in as this account
drum_camera = ["tcp://10.42.0.2:8554", "tcp://froggy-zero.local:8554", "tcp://192.0.2.10:8554"]
# control_pin = "1234"                        # only if you want a PIN for starting the motor
```

### Releasing the app

The app reports the slip detector's version (`VERSION` in `motor/froggy_slip.py`), so bump that first and tag the same number. Push a version tag (for example `git tag v1.2.0 && git push origin v1.2.0`). The `build-app` workflow builds `FroggyDetector-windows.exe` and `FroggyDetector-macos.zip`, runs each one's `--self-test` (which also checks that the heartbeats carry the frog box and that the drum mask loads from inside the bundle), and attaches both to that release, so the releases/latest link above always has them.

## Main Pi and motor

Set `FROGGY_PI_USER` to your Pi login; the default for new installations is `froggy`. Existing cards keep their existing accounts. The shell wrappers target macOS with Bash, Zsh, SSH and `nc`. Add this checkout's `bin/` to PATH:

```sh
export PATH="$PWD/bin:$PATH"
export FROGGY_PI=froggy-pi
export FROGGY_PI_USER=your_pi_login
froggy-motor --dry-run status
```

`FROGGY_PI` selects the main Pi. Without it, the motor wrapper tries `froggy-pi.local`, the address saved by `froggy-pi-net --listen`. Live `froggy-motor` commands deploy the checkout's `motor/` directory before running, unless `FROGGY_SKIP_DEPLOY` is set. They can change the Pi and drive hardware. Read [WIRING-CL57T.md](motor/WIRING-CL57T.md) and [TEST-PLAN-CL57T.md](motor/TEST-PLAN-CL57T.md) before bench use.

The committed `motor.defaults.toml` is the November 9 **CL57T-V41 bare-motor** configuration: 24 V supply, GPIO 18 PUL, GPIO 17 DIR, GPIO 27 ENA (low enables the driver), GPIO 25 e-stop, ALM on GPIO 22 through a 10 k / 15 k divider, encoder EA+ tap on GPIO 5, 1/16 microstep, `enc_ppr = 1000`, no Hall sensor and no camera on the bench Pi. An active ALM refuses starts and stops a run (`alm_blocks_start`). For the old open-loop bench set `[driver] model = "DM320T"`, see [WIRING.md](motor/WIRING.md). It is not yet a commissioned configuration for the loaded belt-driven assembly. The bench still uses an e-stop jumper; a passed simulation does not establish a functioning physical stop circuit.

`froggy-motor ui` starts the control page on the Pi and tunnels it to the laptop. `froggy-motor cl-test --rpm R` ramps, holds and stops while logging ALM and encoder RPM every 100 ms, and prints a verdict. Every actuation, rest to rest, is saved on the Pi as one `trials/<id>.json.gz` record; `froggy-motor trials list`, `trials export <id> --csv PATH` and the page's CSV and PDF buttons get it back out. `trials_keep` and `trials_max_mb` cap the store.

## Camera Pi and networking

The original Zero W uses the flash script's `--zero` armhf path and hostname `froggy-zero`. The main Pi uses the arm64 path. Do not install `motor/debs/` on the Zero: the bundled binaries are arm64. Since December the camera Pi relays its H.264 stream on TCP 8554 to a camera hub on the motor Pi (picture for the page, one video per trial) over the machine's own `froggy` Wi-Fi; see `motor/pi/README.txt`. This path has not yet been verified end to end on the machine.

The Mac camera tools need FFmpeg (`ffplay` included); the latency tool also needs `requirements-camera.txt`. Select the camera Pi with `FROGGY_PI` or the latency tool's `--host`. Since December the camera stream also goes to the motor Pi's camera hub, which the control page and the slip detector read.

Provisioning scripts write or erase SD cards and may install services. They are retained for deliberate setup, not executed by tests. `froggy-pi-flash` now requires an explicit target disk. It reads your public SSH key from `~/.ssh/id_ed25519.pub` or `FROGGY_SSH_PUBLIC_KEY`; new accounts have password login locked unless `FROGGY_PASSWORD_HASH` is supplied. Wi-Fi credentials are prompted for or supplied at runtime. Generated profiles, keys, images and staging folders do not belong in Git.

Run/cache files use `~/.cache/froggy` (`FROGGY_RUN_DIR` override). Camera test results use this checkout's ignored `testing/` directory (`FROGGY_TESTING_DIR` override). Provisioning is Mac-specific. Campus credentials must be supplied at runtime. The main-Pi phone-home target is optional and uses `FROGGY_MAC_HOST`; without it the phone-home script sends nothing.

## Import scope

Imported from `ROB450/Frog/software/motor` and the six `~/bin/froggy-*` tools on October 26, 2026; the CL57T closed-loop work was ported on November 10, 2026. Original files remain in place. Motor control logic, wiring documents and bench evidence were preserved. Import edits make Mac paths relative/configurable, prefer the explicit motor-host override, remove an embedded historical login hash, require an explicit flash target and avoid printing generated credential-bearing setup content. See [STATUS.md](docs/STATUS.md) for limitations.

## Model and simulation assets

The V12.5 turntable CAD lives in [`model/`](model/README.md): the headless build123d source and viewer (`model/cad/`), ready-made GLB, STEP and STL exports with camera-simulation renders (`model/exports/`), and one machine-readable parameter file for rotor, drum, camera, motor, drive, frog and target numbers (`model/sim-params.json`). [docs/SIMULATION.md](docs/SIMULATION.md) explains how to rebuild the model, run the viewer, load the GLB into a simulator, and which numbers feed a slip model and synthetic camera video.

## Public distribution

See [PUBLIC-REVIEW.md](docs/PUBLIC-REVIEW.md) for the publication review and [THIRD-PARTY.md](THIRD-PARTY.md) for bundled package notices and links to the vendor manuals the wiring notes cite. This repository is publicly readable; no additional license for the project-authored code is granted by publication alone.
