# FLL Drive Recorder

Drive your LEGO SPIKE Prime robot with W A S D, record what it **actually** did
(motor encoder on port F and the gyro), edit the movements, and turn them into
autonomous Python that calls **your own** `gyroDrive`, `gyroDriveSlow` and
`doubleTurn` functions.

```
  you drive (WASD) ──► hub/receiver.py on the hub ──► encoder + gyro telemetry
                                                           │
   exported .py  ◄── code generator ◄── route editor ◄── recorder
 (your PID file + generated route)
```

It is a local web app: a small Python program runs on your laptop and the
interface opens in Chrome or Edge at `http://127.0.0.1:8765`. Nothing is put
on the internet and only your own computer can connect to it.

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
| **Python 3.12** (3.10 to 3.14 work) | runs the app | https://www.python.org/downloads/ |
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
`requirements.txt`, and then runs the self-tests. You should finish with a line
like `84 passed`. You only need to do this once.

## 3. Where to put your PID file

Your file is already included as **`hub/robot_pid.py`**, and an untouched
copy is kept in `hub/original_backup/robot_pid_ORIGINAL.py`.

- The app **never writes to your PID file**. It only reads it.
- If you change your PID file later, replace `hub/robot_pid.py` with the new
  version (same name), or point the setting `pid_file` in `config.json` at it.
- The app reads your tuning numbers straight from the file. Open the ⚙ settings
  to see them. If a value in the app differs from the file, it is highlighted.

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

To quit, click **⏻** in the top right. It stops the robot and disconnects. If
you just close the black window instead, the hub's watchdog stops the motors
within half a second.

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

| Key | Action |
|---|---|
| `W` / `S` (or ↑ / ↓) | forward / reverse while held |
| `A` / `D` (or ← / →) | spin left / right on the spot while held |
| `W`+`A`, `W`+`D`, `S`+`A`, `S`+`D` | **arc**: steer while driving |
| hold `Shift` | precision mode: 40 % of the normal speed, for lining up |
| `1` `2` `3` `4` | speed 10 / 20 / 30 / 40 % |
| `Q` / `E` | attachment 1 (port C) backwards / forwards while held |
| `Z` / `X` | attachment 2 (port D) backwards / forwards while held |
| `Space` | **emergency stop**, latched until you press `Enter` or click *Clear E-stop* |
| `Esc` | stop now |
| `R` | start / stop recording |
| `Backspace` | undo the last change |

**Steering like a car:** hold `W` to drive, press `A` to curve left, let go of
`A` and the robot goes straight again at once, still holding `W`. The **Arc**
slider sets how tight the curve is (tight = the inner wheel almost stops, wide =
gentle curve). With a mouse, the corner buttons ↖ ↗ ↙ ↘ on the pad drive the arcs.

- The robot only moves **while you hold a key** (deadman). Let go and it stops.
- Spins on the spot run at 60 % of the drive speed (setting `turn_factor`) so
  they are easier to stop at the right angle.
- Opposite keys cancel (`W+S` = stop).
- The speed cannot go above your `MAX_DRIVE_PCT` (**40 %**). Speed is converted
  exactly like your gyroDrive: `MAX_DEG * speed / 100` deg/s.
- Speeds ramp up smoothly (setting `accel`). Stops use `motor.HOLD`.

### Attachments

The **Attachments** box shows each attachment's live position in degrees.
Ports, names and speed are in ⚙ settings (`attachments`); the speed slider
works like your `attachmentTo` speed (% of `ATT_MAX_DEG`, 1000 deg/s). If no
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

- **Distance** = `abs(port F encoder degrees) / DEG_PER_CM`. This is exactly
  what your gyroDrive measures, so `gyroDrive(distance)` turns port F by the
  same number of degrees. Key-hold time is never used.
- **Headings** from the gyro in your `getYaw()` frame (clockwise positive),
  continuous across ±180°.
- Start and end heading, duration, raw encoder values for F and E, speed and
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

**Arcs** are recorded with how far **each** wheel went (left = port F, right =
port E) and the heading at the end. They export as
`gyroArc(left_cm, right_cm, speed, end_heading)`. Your PID file has no arc
function, so the export adds a small `gyroArc` helper below your code. It
reuses your `HeadingPID`, `KP_DRIVE`, `MAX_DEG` and `DEG_PER_CM`, keeps the wheels at the
recorded ratio and lets the gyro steer the heading smoothly to the end heading.
Your own functions are not changed. If you prefer only your own functions,
select the arc and click **Convert to turn + drive** (same end position and
heading, straighter path).

**Attachment moves** are recorded when you let go of `Q`/`E`/`Z`/`X` and the
attachment stops. They export as `attachmentTo(port.C, 241, 40)` (your
function), with `resetAttachment(port.C)` at the start of the route. Pressing
the same attachment key twice in a row merges into one move.

## 11. Export autonomous code

The bottom panel always shows the generated code. Example of the format:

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

- Headings are **absolute** gyro headings, never relative turn angles.
- Reverse = **positive distance, negative speed**. Distances are never negative.
- Turn direction (`right`/`left`) is filled in from the recorded turn, even
  though your doubleTurn decides direction from the heading error.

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
`motor.relative_position(port.F/E)` and `motion_sensor.tilt_angles()[0]`.

`spikecomm` was not used. USB is offered as *experimental*: LEGO documents only
Bluetooth, and community tools report the same framing over the USB serial port.

## 14. Safety features

The robot stops when: you release the keys · Space (latched) · Esc · STOP
button · the browser window loses focus or is hidden · the browser tab closes ·
the app quits · no telemetry arrives for 1.2 s (controls disabled, *LINK LOST*)
· the browser stops confirming held keys for 0.4 s · **the hub hears nothing for
0.5 s** (watchdog inside `receiver.py`, works even if the laptop crashes or
Bluetooth drops).

Also: controls are disabled until you connect; the speed is capped by the app
**and** again on the hub (`MAX_DEG * MAX_DRIVE_PCT / 100` = 440 deg/s, never
above 1100); connecting or exporting never starts a route; the simulator never
sends motor commands.

## 15. Known limitations and things to check

**Tested here:** 84 automated tests, including the real-robot code path against a fake hub that speaks the LEGO protocol byte for byte (see `tests/`), the app launched and driven
in a headless Chromium browser in simulator mode, including recording, arc conversion,
preview, emergency stop and settings.

**Not tested here: anything with a physical hub.** I did not have your robot,
so Bluetooth connection, receiver upload, the tunnel API, real telemetry and
real driving are untested. The `.bat` scripts were written for Windows but could
not be run on Windows here. Please do your first real test with the wheels
lifted and tell me what the log says.

Things the tools found in your PID system (nothing was changed):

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
