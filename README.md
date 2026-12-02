# FLL Drive Recorder

Drive your LEGO SPIKE Prime robot with W A S D, record what it **actually** did
(the configured motor encoders and gyro), edit the movements, and turn them into
autonomous Python that calls **your own PID functions**. The bundled legacy PID
uses `gyroDrive`, `gyroDriveSlow` and `doubleTurn`.

```
  you drive (WASD) ──► hub/receiver.py on the hub ──► encoder + gyro telemetry
                                                           │
   exported .py  ◄── code generator ◄── route editor ◄── recorder
 (your PID file + generated route)
```

It is a local web app: a small Python program runs on your laptop and the
interface opens in Chrome or Edge at `http://127.0.0.1:8765`. Nothing is put
on the internet and only your own computer can connect to it.

## Desktop Setup And New Controls

Supported hosts: **macOS, Windows, and Linux**, with Python **3.11 or newer**.
The interface runs locally in a current desktop browser. Bluetooth is handled
by the Python host, so Web Bluetooth support in the browser is not required.

| Platform | First Install | Launch |
|---|---|---|
| Windows | Double-click `scripts\install.bat` | Double-click `scripts\run.bat` |
| macOS | Open `scripts/Install.command` | Open `scripts/Launch.command` |
| Linux | `./scripts/install.sh` | `./scripts/run.sh` |

On macOS/Linux, scripts also work from Terminal with `bash scripts/install.sh`
and `bash scripts/run.sh`. Use `PYTHON=python3.12 bash scripts/install.sh` to
select a particular interpreter. Linux needs Python's venv package and a
running Bluetooth/BlueZ service; macOS may ask for Bluetooth access for the
Python host/Terminal. All installers use an isolated `.venv` and stop when
installation or self-tests fail.

On macOS the launcher creates a small private host in
`.venv/FLL Drive Recorder.app` with the required Bluetooth purpose text. It
uses the same Python framework and venv dependencies; system Python's bundle
and permission metadata are never edited. It is started through LaunchServices
so macOS attributes Bluetooth access to that app instead of an embedding editor
or terminal host. Startup output is in `.venv/drive-recorder.log` and errors in
`.venv/drive-recorder.err.log`.

### Block-Based Controller Example

`hub/examples/blocks_pid.py` adapts the pictured forward/backward proportional
controller. It retains gain magnitudes 2.0/0.7, measures motor degrees, preserves
an absolute heading frame, removes the fixed 50-degree shortfall, and adds
bounded motion, wrap-safe turns, slow approach, and attachment functions.

While the app is running:

- `/api/pid_template` displays the complete paste-ready Python.
- `/api/robot_template` downloads `blocks-pid.robot.json` for **Robot setup → Advanced → Import profile**.

The template assumes **left/distance motor B, right motor A, attachments C/D**;
set the desired wiring to match your robot. Its `DEG_PER_CM=18.95` is a starting
calibration, not a value inferred from the screenshot. Paste the source in
**Robot setup**: its motor-degree units, gains, and function arguments are now
detected automatically. Choose the actual motor ports and save.

### Your PID, Your Motors, Your Values

Open **Robot setup** before connecting:

1. **Your PID:** paste Python or upload a `.py` file. Values, function arguments,
   original wiring, and supported units are read automatically without executing
   the input. Detected settings are shown as a read-only summary.
2. **Your motors:** assign the left/right drive motors and two attachment roles
   on the A–F hub diagram, then **Save robot setup**.

Normal setup does not ask for calibration, function mappings, units, or a profile
name. It rechecks the source on save and replaces old PID overrides. Your chosen
physical ports and existing attachment startup preferences are preserved.

**Advanced** retains optional manual mappings, tuning overrides, attachment
startup positioning, and profile import/export. Unrecognized or genuinely
ambiguous code produces a source-specific error instead of silently selecting
unknown units. Literal metadata such as `DRIVE_DISTANCE_UNIT = "degrees"` is
supported for otherwise ambiguous custom implementations.

The original PID file is preserved. Pasted source and profile values are saved
in `config.json`; exports use an adapted copy. Unsupported function contracts
are reported rather than silently guessed. Disconnect before changing a PID
profile, motor assignments, or motor directions.

### Attachment Startup Positions

In **Robot setup → Advanced**, configure each attachment's startup behavior for
generated routes independently:

- **Leave unchanged:** perform no startup positioning.
- **Use current position as zero:** reset the encoder reference; this does not
  physically move the attachment.
- **Absolute angle, then zero:** move to the selected shaft angle (0–359°),
  hold, and establish that as the route's zero reference.

Startup speed and timeout are configurable. The startup sequence applies to
both configured attachments, including one not used later in the route.
An absolute encoder angle identifies a shaft orientation within a revolution;
it is not a sensor-based search for a mechanical end stop.

### Rebind Every Control

Open **Controls**, choose an action, and capture a key or modifier combination.
Multiple aliases per action are supported. Bindings include driving, precision,
attachments, speed presets, recording, both stop actions, undo/redo, and app
commands. Conflict checks and per-action/default resets are built in.

Control profiles persist in the browser and can be exported/imported. Robot
profiles persist on the Python host. Active labels and shortcut help follow the
selected bindings. Reconnecting, changing profiles, losing focus, or opening a
configuration dialog releases drive inputs; a fresh press is needed to drive.

### Battery And Motor Degrees

**Robot health** shows battery percentage, selected motor roles/ports and live
relative encoder degrees. Official hub notifications also provide available
absolute angles and unused-port readings. Stale or absent readings are marked;
simulator battery values are explicitly labeled simulated.

**Refresh** requests fresh receiver telemetry. An attachment's **Zero encoder**
button marks its current position as zero while idle and not recording. It is
separate from physical startup positioning.

The new receiver uses protocol **2** for per-attachment zeroing and consistent
motor inversion. Normal connection uploads it automatically. If automatic
upload is disabled, upload the updated `hub/receiver.py` before connecting.

Completed route changes are autosaved to `routes/autosave.route.json` and
recovered on the next launch. Creating a new empty route replaces that recovery
draft; explicit downloaded route files remain independent.

### Development Checks

```sh
python -m pytest -q
node scripts/run_node_tests.cjs
```

`.github/workflows/desktop-tests.yml` defines offline checks on macOS, Windows,
and Linux with Python 3.11 and 3.14. The baseline audit in `BUG_REPORT.md` refers
to the original commit; implementation changes and verification are documented
separately rather than changing the historical evidence.

---

## Contents

1. [What to install](#1-what-to-install)
2. [Install the dependencies](#2-install-the-dependencies)
3. [Where to put your PID file](#3-where-to-put-your-pid-file)
4. [Connect the SPIKE hub](#4-connect-the-spike-hub)
5. [Upload the receiver](#5-upload-the-receiver)
6. [Start the receiver](#6-start-the-receiver)
7. [Launch the app](#7-launch-the-app)
8. [Connect over Bluetooth](#8-connect-over-bluetooth)
9. [Drive](#9-drive)
10. [Record](#10-record)
11. [Export autonomous code](#11-export-autonomous-code)
12. [Test the generated code safely](#12-test-the-generated-code-safely)
13. [How the communication works (and what is not official)](#13-how-the-communication-works)
14. [Safety features](#14-safety-features)
15. [Known limitations and things to check](#15-known-limitations-and-things-to-check)
16. [Troubleshooting](#16-troubleshooting)
17. [Project layout](#17-project-layout)

---

## 1. What to install

| What | Why | Where |
|---|---|---|
| **Python 3.12+ recommended** (minimum 3.11) | runs the app | https://www.python.org/downloads/ |
| Chrome or Microsoft Edge | shows the interface | you already have one |
| A laptop with Bluetooth | talks to the hub | built in on most laptops |

When the Python installer opens, **tick "Add python.exe to PATH"** at the
bottom of the first screen before clicking *Install Now*. This is the step
beginners most often miss.

How to check it worked: press the Windows key, type `cmd`, press Enter, then
type `py --version`. You should see `Python 3.12.x`.

## 2. Install the dependencies

1. Unzip `FLLDriveRecorder.zip` somewhere easy, for example `Documents\FLLDriveRecorder`.
2. Open the folder, open `scripts`, double-click **`install.bat`**.

It creates a private Python environment in a `.venv` folder (so nothing
else on your computer is changed), installs the packages listed in
`requirements-dev.txt` (including the runtime requirements), and then runs the
self-tests. Installation reports success only if they pass; the test count
changes as checks are added. You only need to do this once.

## 3. Where to put your PID file

After launching, open **Robot setup**: paste or upload your PID, select your
actual motors, and save before connecting. This is the default two-step flow;
manual units, function mappings, calibration, and profiles are optional under
**Advanced**. Pasted source is stored in `config.json`, so no file placement is
required.

The bundled legacy PID is **`hub/robot_pid.py`**, with an untouched copy in
`hub/original_backup/robot_pid_ORIGINAL.py`. The app never writes to either file.
When no pasted source is selected, `pid_file` in `config.json` selects the file
to read. The legacy examples below use F/E drive motors and centimeter distance
arguments; your selected PID and physical ports determine the actual export.

## 4. Connect the SPIKE hub

1. Charge the hub and turn it on (center button).
2. **Close the LEGO SPIKE App.** Only one program can be connected to the hub
   at a time.
3. Press the hub's **Bluetooth button** (top right). The Bluetooth light blinks:
   the hub is now waiting for a connection.

Your hub firmware must be the one installed by SPIKE App 3 (HubOS 3). Yours is,
since you use SPIKE App 3.6.0.

## 5. Upload the receiver

The robot needs a small program on the hub, `hub/receiver.py`, that listens
for drive commands and reports the encoders and gyro.

**You normally do not need to do anything:** when you click *Connect* in the
app, it uploads the receiver to **slot 19** and starts it. Your programs in
other slots are not touched. (Change the slot in ⚙ settings: `receiver_slot`.)

If you want to do it by hand, double-click **`scripts\upload_receiver.bat`**.
It scans for hubs, uploads the receiver to slot 19 and does *not* start it.

## 6. Start the receiver

Again automatic when you click *Connect*. By hand: **`scripts\start_receiver.bat`**.
When the receiver is running, the hub's light matrix shows an arrow. Press the
hub's center button to stop it at any time.

## 7. Launch the app

Double-click **`scripts\run.bat`**. A black window opens (leave it open, it is
the app's engine) and your browser opens the interface. If the browser does not
open, go to `http://127.0.0.1:8765` in Chrome or Edge.

To quit, click **⏻** in the top right. It requests a stop and disconnects.
During manual driving with the receiver running, closing the black window
leaves the receiver's watchdog to stop the motors after communication ceases
(0.5 s by default). Autonomous programs replace the receiver: closing the app
or losing Bluetooth does not guarantee that an arbitrary PID program stops.

## 8. Connect over Bluetooth

1. Click **Connect** (top right).
2. **Try the Simulator first.** It needs no hub and lets you learn the controls.
   The orange **SIMULATION** badge stays visible the whole time and no motor
   commands go anywhere.
3. For the real robot: click **Scan for hubs**, then click your hub's name.
   The log shows each step: connecting, uploading the receiver, starting it,
   and finally *Receiver running. Controls enabled.* The badge turns green:
   **REAL ROBOT**.

## 9. Drive

**Lift the wheels off the table for your first test.**

These are the default bindings; **Controls** shows your active bindings. Motor
roles use the ports selected in **Robot setup**.

| Key | Action |
|---|---|
| `W` / `S` (or ↑ / ↓) | forward / reverse while held |
| `A` / `D` (or ← / →) | spin left / right on the spot while held |
| `W`+`A`, `W`+`D`, `S`+`A`, `S`+`D` | **arc**: steer while driving |
| hold `Shift` | precision mode: 40 % of the normal speed, for lining up |
| `1` `2` `3` `4` | speed 10 / 20 / 30 / 40 % |
| `Q` / `E` | attachment 1 (default port C) backwards / forwards while held |
| `Z` / `X` | attachment 2 (default port D) backwards / forwards while held |
| `Space` | **emergency stop**, latched until you press `Enter` or click *Clear E-stop* |
| `Esc` | stop now |
| `R` | start / stop recording |
| `Backspace` | undo the last change |

**Steering like a car:** hold `W` to drive, press `A` to curve left, let go of
`A` and the robot goes straight again at once, still holding `W`. The **Arc**
slider sets how tight the curve is (tight = the inner wheel almost stops, wide =
gentle curve). With a mouse, the corner buttons ↖ ↗ ↙ ↘ on the pad drive the arcs.

- Manual driving only moves **while you hold a drive key or pad button**
  (deadman). Let go and it stops.
- Spins on the spot run at 60 % of the drive speed (setting `turn_factor`) so
  they are easier to stop at the right angle.
- Opposite keys cancel (`W+S` = stop).
- Manual drive speed cannot go above the effective `MAX_DRIVE_PCT` (**40 %**
  by default). It is converted as `MAX_DEG * speed / 100` deg/s.
- Speeds ramp up smoothly (setting `accel`). Stops use `motor.HOLD`.

### Attachments

The **Attachments** box shows each attachment's live position in degrees.
Ports, names and speed are in ⚙ settings (`attachments`); the speed slider
uses percent of `ATT_MAX_DEG` (1000 deg/s by default). If no
motor is plugged in, it shows *no motor*. *Set attachment positions to 0*
calls the current position 0, the same as your `resetAttachment()`.

## 10. Record

1. Put the robot at its start position, facing the way heading 0 should be,
   and put the attachments in their starting position.
2. Press **R** (or *Start recording*). The app stops the robot, waits for it to
   settle, **resets the gyro to 0** (like `resetGyro()`) and sets the attachment
   positions to 0 (like `resetAttachment()`).
3. Drive one movement at a time: hold `W`, let go, hold `D`, let go, and so on.
   Each key press becomes one movement in the timeline on the right.
4. Press **R** again to stop.

What is recorded for every movement:

- **Distance in centimeters** = `abs(configured left motor encoder change) / DEG_PER_CM`.
  Key-hold time is never used. Export converts that distance to the selected
  PID's supported units: centimeters, motor degrees, or rotations. The bundled
  legacy PID measures F and takes centimeters; the Blocks template measures B
  and takes motor degrees before any wiring remap.
- **Headings** from the gyro in your `getYaw()` frame (clockwise positive),
  continuous across ±180°.
- Start and end heading, duration, raw encoder values for the configured left
  and right motors, speed and
  notes (for example, a warning if the robot turned while driving straight).

Good to know:

- Tiny accidental taps (under 0.5 cm and under 2°) are ignored.
- Pressing the same key twice in a row at the same speed merges into one
  movement (setting `merge_repeated`).
- If you release one key of a combination (for example W of W+A), the robot
  stops briefly before the remaining key acts. This avoids recording a false
  little pivot.
- **Undo removes a movement from the list, but the robot does not drive back.**
  Drive it back to where the route now ends before recording more.

### Editing the route

Click a movement to edit it: type, distance, target heading, speed, the
*slow approach* option (uses `gyroDriveSlow`), and notes. You can also move it
up or down, duplicate, delete, insert a new movement, clear the route, undo and
redo. *Save route* downloads a `.route.json` file you can open again later.

**Arcs** are recorded with how far **each configured wheel** went and the
heading at the end. The generated helper takes centimeter wheel distances:
`gyroArc(left_cm, right_cm, speed, end_heading)`, independently of the PID's
straight-drive distance units. It requires compatible heading-PID dependencies
such as `HeadingPID`, `KP_DRIVE`, `MAX_DEG` and `DEG_PER_CM`, keeps the wheels at
the recorded ratio and lets the gyro steer toward the end heading. Full-program
export adapts wiring to the selected ports. If you prefer only your own functions,
select the arc and click **Convert to turn + drive** (same end position and
heading, straighter path).

**Attachment moves** are recorded when you let go of `Q`/`E`/`Z`/`X` and the
attachment stops. With the bundled PID and default attachment port, an example
is `attachmentTo(port.C, 241, 40)`. Actual calls and startup resets follow the
selected PID, ports, and attachment startup settings. Pressing
the same attachment key twice in a row merges into one move.

## 11. Export autonomous code

The bottom panel always shows the generated code. This example uses the bundled
legacy PID, default ports, and centimeter distance arguments. Other profiles
use their detected function arguments and units:

```python
def recorded_run():
    resetGyro()
    resetAttachment(port.C)
    gyroDrive(35.2, 30, 0)          # #1 Forward, 35.2 cm (port F: 667 deg)
    gyroArc(6.5, 13.3, 25, -34)     # #2 Forward-left arc
    doubleTurn(90, right, 15)       # #3 Pivot right
    gyroDrive(22.8, -25, 90)        # #4 Reverse
    attachmentTo(port.C, 198, 40)   # #5 Attachment C
```

Rules the generator follows:

- Route headings are **absolute** gyro headings. Generated turn arguments honor
  the selected PID's absolute/relative turn contract.
- Reverse = **positive distance, negative speed**. Distances are never negative.
- Turn direction comes from the recorded turn where the PID contract requires
  it. The bundled `doubleTurn` decides direction from the heading error.

Buttons:

- **Copy code** copies the route function (or the full program, depending on
  the tab) so you can paste it into your SPIKE App project.
- **Export .py** downloads a complete program: your PID file + the generated
  route + `main()`. A copy is also saved in the `exports` folder. **Exporting
  never runs anything.** In the export:
  - your top-level `run5()` line is commented out so it does not run instead
    of the route (this is reported at the top of the file);
  - if you changed a calibration value in the app (for example `DEG_PER_CM`),
    the exported copy uses the new value and says so next to it. Your PID file
    itself is never changed.
- **Preview (simulated)** runs the exported program, including your real PID
  functions, in the physics simulator and draws the path it would drive in
  purple. Use it to catch mistakes before the robot moves.
- **Run on robot…** (real robot only) uploads the program to slot 18 and
  starts it after you tick a safety checkbox. Afterwards click *Restart
  receiver* to drive manually again.

To use the export in the SPIKE App: create a new **Python** project, paste the
exported file's contents, and download it to a slot as usual.

## 12. Test the generated code safely

1. Watch the **Preview** first. Check every warning in the yellow/red boxes.
2. Run it on the robot with the **wheels lifted**. Check the wheels turn the
   right way and stop.
3. Then on the table at **low speed** (edit speeds in the route to 20 %).
4. Keep a hand near the robot. The hub's center button stops any program.
5. Only then raise the speed.

---

## 13. How the communication works

I checked the protocol against LEGO's official documentation before writing
any Bluetooth code: https://lego.github.io/spike-prime-docs (repository
`LEGO/spike-prime-docs`). Everything below marked *official* comes from there.

| Part | Source |
|---|---|
| BLE service `0000FD02-0000-…`, RX `…0001…` (write without response), TX `…0002…` (notify) | official |
| COBS + XOR 0x03 framing, 0x02 end delimiter | official |
| InfoRequest/Response, ClearSlot, StartFileUpload, TransferChunk, ProgramFlow (start/stop), ConsoleNotification, DeviceNotification, **TunnelMessage (0x32)** | official |
| Hub side of the tunnel: `hub.config['module_tunnel']` with `.callback()` and `.send()` | **not documented by LEGO** |

The last row matters. LEGO documents the TunnelMessage on the Bluetooth side
but not how a hub program reads it. Several independent open-source projects
use `hub.config['module_tunnel']` on stock HubOS 3 (see
`THIRD_PARTY_NOTICES.md`), and one warns that a firmware update could change it.
That is why all of it lives in one small file, `hub/receiver.py`. If it stops
working, the receiver prints an error, the app shows *receiver did not report
READY*, and everything else (simulator, editor, code generation) still works.

The text protocol between the app and the receiver is documented in
`hub/protocol.py` (`D` drive, `S` stop, `H` heartbeat, `Z` reset gyro, `T`
telemetry). The receiver reads the same values your PID code reads:
`motor.relative_position()` for the configured motor ports and
`motion_sensor.tilt_angles()[0]` for yaw. F/E are the legacy defaults.

`spikecomm` was not used. USB is offered as *experimental*: LEGO documents only
Bluetooth, and community tools report the same framing over the USB serial port.

## 14. Safety features

**Manual driving, with the receiver running:** stop triggers include releasing
the keys or pad buttons · Space (latched) · Esc · STOP
button · the browser window loses focus or is hidden · the browser tab closes ·
the app quits · no telemetry arrives for 1.2 s (controls disabled, *LINK LOST*)
· the browser stops confirming held keys for 0.4 s · **the receiver hears nothing
for 0.5 s**. These are default timeouts. The watchdog runs inside `receiver.py`
and does not depend on the laptop remaining alive or Bluetooth staying connected.

**Autonomous execution:** the generated program replaces the receiver, so the
receiver watchdog and manual-input leases do not protect arbitrary PID loops.
App stop actions request a hub program stop while communication is available;
laptop failure or Bluetooth loss does not guarantee an autonomous stop. An
export depends on its PID's own timeouts and cleanup. The bundled legacy PID
retains unbounded drive/turn loops; preview process timeouts do not add a physical
watchdog to those exports.

Manual controls stay disabled until the receiver handshake completes. Manual
drive speed is capped by the app **and** receiver (`MAX_DEG * MAX_DRIVE_PCT / 100`,
440 deg/s with the default calibration, with an 1100 deg/s receiver ceiling).
Connecting or exporting never starts a route; the simulator sends no physical
motor commands. These software behaviors are not a physical-hub verification.

## 15. Known limitations and things to check

**Original baseline verification:** 84 automated tests, including the real-robot code path against a fake hub that speaks the LEGO protocol byte for byte (see `tests/`), the app launched and driven
in a headless Chromium browser in simulator mode, including recording, arc conversion,
preview, emergency stop and settings.

**Baseline boundaries:** no physical hub or native Windows execution was tested
in that original review. Later checks and connection attempts are recorded in
[IMPLEMENTATION.md](IMPLEMENTATION.md); successful physical receiver startup,
real driving, and native Windows/Linux execution remain unverified. The CI
matrix defines checks, not evidence that they ran remotely.

The historical findings in [BUG_REPORT.md](BUG_REPORT.md) describe the original
commit, not a claim that all findings are fixed. The following limitations
describe the unchanged bundled legacy PID, not every imported PID:

1. **The ±180° wrap.** If SPIKE's yaw reads from -180 to +180 (a community
   report says it does), your `doubleTurn` and `HeadingPID` use
   `heading - getYaw()` without wrapping. A turn from 170° to -170° (20°
   clockwise) would make doubleTurn spin 340° the other way, and gyroDrive near
   180° could see a 360° error and jerk. The generator warns about both. Keep
   routes within about ±170°, or ask me to add an optional wrap-safe version.
2. **No pause between movements.** gyroDrive ends with `stop(HOLD)` and the
   next function starts at once. In the simulator the robot is still rolling
   and drifts a few cm per move. This may or may not match your real robot. If
   your replays drift, set ⚙ `codegen → settle_ms` to 150 to put a short
   `time.sleep_ms(150)` between generated movements. Your functions stay as they are.
3. Your run functions pass speeds like 80 and 100. Your gyroDrive caps them at
   `MAX_DRIVE_PCT` (40), so those runs already drive at 40 %. Not a bug, just
   worth knowing.
4. `doubleTurn` with a negative speed would misbehave in `limitTurnSpeed`. The
   generator always passes positive turn speeds.

Other limitations: the simulator is a model (no wheel slip, perfect gyro);
the position on the field for a real robot is estimated from gyro + encoders;
`gyroArc` is new code, so test arcs with the wheels lifted first; if you move an
attachment while driving, the export does them one after the other;
`gyroDriveSlow` is never chosen automatically, tick *slow approach* where you
want it.

## 16. Troubleshooting

| Problem | Try |
|---|---|
| `Python was not found` | Reinstall Python with *Add python.exe to PATH* ticked. |
| No hubs found | Close the SPIKE App, press the hub's Bluetooth button, scan again. Check Windows Bluetooth is on. |
| *receiver did not report READY* | Update the hub in SPIKE App 3, then retry. Look at the log for a hub console message. |
| Robot drives backwards on W | Swap `left_port` and `right_port` in settings, or check your motor pair wiring. |
| Turns go the wrong way | Check the hub is mounted flat with the same face up as in your runs. |
| Port 8765 busy | The app picks the next free port; read the address in the black window. |

## 17. Project layout

```
FLLDriveRecorder/
  launcher.py             starts the app
  config.json             your settings (calibration, slots, speeds)
  requirements*.txt       pinned packages
  app/
    ui.py                 local web server (127.0.0.1 only) + websocket
    controller.py         keys -> safe commands, recording, editing, export
    recorder.py           telemetry -> movements (encoder + gyro)
    route_model.py        movements, undo/redo, JSON, arc conversion
    code_generator.py     route -> your PID calls; full program export
    robot_connection.py   BLE/USB transport, LEGO protocol session, receiver client
    lego_protocol.py      official framing + messages (LEGO docs)
    simulator.py          simulator mode (runs the real receiver.py)
    spike_sim_runtime.py  fake SPIKE modules + physics, used by simulator/preview/tests
    hub_tools.py          command line upload/start/stop (used by the .bat files)
    settings.py           config.json + reading constants from your PID file
    web/                  index.html, style.css, app.js
  hub/
    receiver.py           runs ON THE HUB during manual driving
    protocol.py           app <-> receiver text protocol
    robot_pid.py          your PID file (read only)
    original_backup/      untouched copy of your PID file
  tests/                  pytest suite (simulated hub)
  scripts/                install.bat, run.bat, upload_receiver.bat, start_receiver.bat, run_tests.bat
  exports/  routes/       your exported programs and saved routes
```
