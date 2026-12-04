# Froggy Turntable

Software for the Froggy Turntable, a motor-driven drum that spins a tree frog until it slips, to measure how well its toe pads stick. The machine has two small computers inside (a motor box and a camera on the drum) and its own Wi-Fi. You control it from a web page on any laptop or phone. A free laptop app watches the camera and marks the moment the frog slips.

**Download the slip detector app:** https://github.com/partypancake8/froggy-control/releases/latest
(Windows: `FroggyDetector-windows.exe`. Mac with Apple silicon: `FroggyDetector-macos.zip`.)

## Using the machine

1. **Power on.** Plug in the motor box and switch on the camera battery on the drum. Wait about two minutes.
2. **Join its Wi-Fi.** On your laptop, join the Wi-Fi network `froggy` with the password on the machine's label. Your laptop may say "no internet": that is normal.
3. **Open the control page.** In a browser go to http://10.42.0.1/ . Open "Setup and help": every line should be green. The first START asks for the control PIN on the label.
4. **Start the slip detector.** Download the app from the link above and double-click it. The first time only: on Windows click "More info", then "Run anyway"; on a Mac unzip it, double-click FroggyDetector, then open System Settings, Privacy and Security, and click "Open Anyway". Its page opens in your browser and finds the machine by itself.
5. **Run trials.** Use the Lab view on the control page: enter the frog, press START, and watch. The detector reports a slip on both pages. In "Shadow" mode it only records the slip; in "Active" mode it also stops the drum. MARK SLIP on the control page always works by hand, and STOP and EMERGENCY STOP always work.

If the page does not open, check that your laptop is on the `froggy` Wi-Fi and wait another minute. Trial results download from the Lab view as CSV or PDF. Shut the machine down from "Setup and help" before unplugging it.

## For developers

Control and bench-test software for the ROB450 Froggy Turntable: the motor program and control page for the Raspberry Pi 3 B+ motor box, the Pi Zero W camera relay, the Pi setup that makes the pair a plug-in appliance with its own Wi-Fi, the slip detector and its laptop app, and the October and November bench tools. The motor runs closed loop on a STEPPERONLINE CL57T-V41 driver with a 17HS19-2004D-E1K motor on a 24 V supply; the Pi reads the driver's ALM output on GPIO 22 and taps the encoder's EA+ line on GPIO 5. **Loaded runs, the camera latency and the slip detector on real frogs are still to be validated on the machine.**

| Location | Contents |
| --- | --- |
| `motor/froggy_motor.py` | PWM step generation, ramps, direction, stop/e-stop handling, CL57T ALM and encoder tap, closed-loop test, per-trial store, CSV logging and the HTTP API for the control page |
| `motor/motor.toml` | November 9 CL57T-V41 bench configuration (pin map, 1/16 microstep, encoder 1000 PPR, ALM, trial limits) |
| `motor/ui/` | Control (HMI) page served by `froggy-motor ui`: start/stop, live RPM chart, closed-loop tile, trial list with CSV and PDF export; vendored uPlot, jsPDF and Tabler icons |
| `motor/WIRING-CL57T.md` | CL57T-V41 wiring, switch settings, ALM divider, encoder tap and manual page references |
| `motor/TEST-PLAN-CL57T.md` | Closed-loop bench procedure and dated observations |
| `motor/schematic-cl57t.html`, `.png` | CL57T wiring drawing and its render; image sources in `schematic-img/sources.txt` |
| `motor/test_motor.py`, `motor/ui/test_ui.py` | Hardware-free controller and API tests using fake pigpio, and headless browser tests of the page (need Playwright) |
| `motor/froggy_slip.py`, `motor/test_slip.py` | Slip detector core (frog finding, tracking, slip decision, H.264 helpers) and its tests |
| `motor/app/` | Froggy Detector laptop app, its page, the PyInstaller build (`build_app.py`) and the bundled self-test clip |
| `motor/tools/` | `make_slip_clips.py` (synthetic slip test clips) and `slip_replay.py` (offline replay with a pass table) |
| `motor/testdata/` | A short real camera capture and the synthetic slip clips with their truth files (about 10 MB) |
| `motor/pi/` | Appliance setup: `install.sh` (motor Pi), `install-zero.sh` (camera Pi), systemd units, the camera relay, Wi-Fi helpers and `test_appliance.sh`; fresh-card steps in `pi/README.txt` |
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
python -m pip install -r motor/app/requirements.txt playwright
python -m playwright install chromium
python -m pytest -q motor/test_motor.py motor/ui/test_ui.py motor/test_slip.py tests
bash motor/pi/test_appliance.sh
python motor/froggy_motor.py --dry-run --sim-fast ramp --rpm 60 --accel-s 3 --hold-s 2 --decel-s 3
python motor/froggy_motor.py --dry-run ui --no-open
```

The simulated UI is at http://127.0.0.1:7895. Simulation validates software behavior, not the wiring or loaded machine. CI runs the same commands on every push.

### Settings that stay on one machine

`motor/motor.toml` is the shipped configuration: the camera Pi at its hotspot address `10.42.0.2` first, and no fixed control PIN (the motor Pi makes a random 4-digit PIN at first start and keeps it in `control-pin.txt`; the Setup panel shows it once unlocked). A lab's own settings go in `motor/motor.local.toml`, read after `motor.toml`, copied to the Pi by `deploy.sh`, and ignored by Git. For example:

```toml
pi_user = "your_pi_login"                     # deploy.sh logs in as this account
drum_camera = ["tcp://10.42.0.2:8554", "tcp://froggy-zero.local:8554", "tcp://192.0.2.10:8554"]
control_pin = "1234"
```

### Releasing the app

Push a version tag (for example `git tag v1.0.1 && git push origin v1.0.1`). The `build-app` workflow builds `FroggyDetector-windows.exe` and `FroggyDetector-macos.zip`, runs each one's `--self-test`, and attaches both to that release, so the releases/latest link above always has them.

## Main Pi and motor

Set `FROGGY_PI_USER` to your Pi login; the default for new installations is `froggy`. Existing cards keep their existing accounts. The shell wrappers target macOS with Bash, Zsh, SSH and `nc`. Add this checkout's `bin/` to PATH:

```sh
export PATH="$PWD/bin:$PATH"
export FROGGY_PI=froggy-pi
export FROGGY_PI_USER=your_pi_login
froggy-motor --dry-run status
```

`FROGGY_PI` selects the main Pi. Without it, the motor wrapper tries `froggy-pi.local`, the address saved by `froggy-pi-net --listen`. Live `froggy-motor` commands deploy the checkout's `motor/` directory before running, unless `FROGGY_SKIP_DEPLOY` is set. They can change the Pi and drive hardware. Read [WIRING-CL57T.md](motor/WIRING-CL57T.md) and [TEST-PLAN-CL57T.md](motor/TEST-PLAN-CL57T.md) before bench use.

The committed `motor.toml` is the November 9 **CL57T-V41 bare-motor** configuration: 24 V supply, GPIO 18 PUL, GPIO 17 DIR, GPIO 27 ENA (low enables the driver), GPIO 25 e-stop, ALM on GPIO 22 through a 10 k / 15 k divider, encoder EA+ tap on GPIO 5, 1/16 microstep, `enc_ppr = 1000`, no Hall sensor and no camera on the bench Pi. An active ALM refuses starts and stops a run (`alm_blocks_start`). For the old open-loop bench set `[driver] model = "DM320T"`, see [WIRING.md](motor/WIRING.md). It is not yet a commissioned configuration for the loaded belt-driven assembly. The bench still uses an e-stop jumper; a passed simulation does not establish a functioning physical stop circuit.

`froggy-motor ui` starts the control page on the Pi and tunnels it to the laptop. `froggy-motor cl-test --rpm R` ramps, holds and stops while logging ALM and encoder RPM every 100 ms, and prints a verdict. Every actuation, rest to rest, is saved on the Pi as one `trials/<id>.json.gz` record; `froggy-motor trials list`, `trials export <id> --csv PATH` and the page's CSV and PDF buttons get it back out. `trials_keep` and `trials_max_mb` cap the store.

## Camera Pi and networking

The original Zero W uses the flash script's `--zero` armhf path and hostname `froggy-zero`. The main Pi uses the arm64 path. Do not install `motor/debs/` on the Zero: the bundled binaries are arm64. Since December the camera Pi relays its H.264 stream on TCP 8554 to a camera hub on the motor Pi (picture for the page, one video per trial) over the machine's own `froggy` Wi-Fi; see `motor/pi/README.txt`. This path has not yet been verified end to end on the machine.

The Mac camera tools need FFmpeg (`ffplay` included); the latency tool also needs `requirements-camera.txt`. Select the camera Pi with `FROGGY_PI` or the latency tool's `--host`. Existing streaming goes between a Pi and the Mac. Connecting it to the main Pi is Jun's remaining task.

Provisioning scripts write or erase SD cards and may install services. They are retained for deliberate setup, not executed by tests. `froggy-pi-flash` now requires an explicit target disk. It reads your public SSH key from `~/.ssh/id_ed25519.pub` or `FROGGY_SSH_PUBLIC_KEY`; new accounts have password login locked unless `FROGGY_PASSWORD_HASH` is supplied. Wi-Fi credentials are prompted for or supplied at runtime. Generated profiles, keys, images and staging folders do not belong in Git.

Run/cache files use `~/.cache/froggy` (`FROGGY_RUN_DIR` override). Camera test results use this checkout's ignored `testing/` directory (`FROGGY_TESTING_DIR` override). Provisioning is Mac-specific. Campus credentials must be supplied at runtime. The main-Pi phone-home target is optional and uses `FROGGY_MAC_HOST`; without it the phone-home script sends nothing.

## Import scope

Imported from `ROB450/Frog/software/motor` and the six `~/bin/froggy-*` tools on October 26, 2026; the CL57T closed-loop work was ported on November 10, 2026. Original files remain in place. Motor control logic, wiring documents and bench evidence were preserved. Import edits make Mac paths relative/configurable, prefer the explicit motor-host override, remove an embedded historical login hash, require an explicit flash target and avoid printing generated credential-bearing setup content. See [STATUS.md](docs/STATUS.md) for limitations.

## Model and simulation assets

The V12.5 turntable CAD lives in [`model/`](model/README.md): the headless build123d source and viewer (`model/cad/`), ready-made GLB, STEP and STL exports with camera-simulation renders (`model/exports/`), and one machine-readable parameter file for rotor, drum, camera, motor, drive, frog and target numbers (`model/sim-params.json`). [docs/SIMULATION.md](docs/SIMULATION.md) explains how to rebuild the model, run the viewer, load the GLB into a simulator, and which numbers feed a slip model and synthetic camera video.

## Public distribution

See [PUBLIC-REVIEW.md](docs/PUBLIC-REVIEW.md) for the publication review and [THIRD-PARTY.md](THIRD-PARTY.md) for bundled package notices and links to the vendor manuals the wiring notes cite. This repository is publicly readable; no additional license for the project-authored code is granted by publication alone.
