# FLL Drive Recorder

Drive your LEGO SPIKE Prime robot with W A S D, record what it **actually** did
(the configured motor encoders and gyro), edit the movements, and turn them into
a **self-contained SPIKE Prime Python program**. No PID file or tuning values
are needed: the program brings its own gyro-steered drive, turn, arc and
attachment helpers and only uses the standard SPIKE App 3 modules.

```
  you drive (WASD) ──► hub/receiver.py on the hub ──► encoder + gyro telemetry
                                                           │
   exported .py  ◄── code generator ◄── route editor ◄── recorder
 (self-contained program)
```

It is a local web app: a small Python program runs on your laptop and the
interface opens in Chrome or Edge at `http://127.0.0.1:8765`. Nothing is put
on the internet and only your own computer can connect to it.

### Hosted browser version

The Vercel build runs the same Python controller in a **Pyodide browser worker**.
It needs no local Python installation or desktop server. Use Chrome or Edge and
**Connect → Scan for hubs** to choose a SPIKE Prime hub with Web Bluetooth.
The simulator also runs in the browser. Python previews use a separate worker
with an execution deadline, so a long preview cannot block hub communication.

Robot settings and routes stay in this browser's local storage; download routes
to keep an independent copy. The first load downloads the Python runtime.
`node scripts/build_web.cjs` builds `dist/`; `vercel --prod` deploys it.

### Accurate playback and attachment return

Receiver protocol **7** runs recorded routes inside the persistent receiver.
Bluetooth, live telemetry and STOP remain available throughout replay; normal
completion returns directly to manual driving. Uploaded custom Python keeps the
Bluetooth session open and automatically restarts the receiver on completion.

Replay commands use compact, preallocated binary pages on the hub, and playback
reads the trajectory directly without making another full sample list. Reload
the hosted app (or restart the desktop app) and reconnect to upload this receiver.
Long-trace preparation and playback catch-up yield to the communication loop,
so STOP and heartbeat handling remain responsive without extending the watchdog.
Playback caps catch-up commands at the recorded segment speeds and slows its
timeline when a motor lags, verifying attachment peaks before reversing.
Center travel and gyro heading are controlled independently so wheel slip does
not make encoder correction fight the gyro. Successful attachment return also
establishes encoder zero; STOP or an error cancels the return movement.

New recordings retain synchronized wheel, gyro and attachment samples, including
overlapping movement. Replay uses encoder feedback and a gyro trim across the
whole trajectory instead of inserting stops between every key transition.
Older recordings can use their measured segment endpoints; recording again
captures the more detailed timing needed for faithful playback.

Generated programs capture each attachment's actual run-start encoder position,
verify target arrival after braking, and return both attachments to the captured
positions after successful completion. A STOP/E-stop interrupts motion immediately
and does not initiate a return movement. **Reset to START** resets the saved
position/heading reference; on a real mat, physically place the robot at START.

## Quick start for a new team

Works on **Windows, macOS and Linux** with **Python 3.11 or newer** and a laptop
with Bluetooth. You need no robot for the first try: the built-in simulator
runs the same receiver program the hub runs.

1. **Install Python 3.11+** from <https://www.python.org/downloads/>.
   On Windows tick **"Add python.exe to PATH"** on the first installer screen.
2. **Get the app:** download the ZIP from GitHub (*Code → Download ZIP*) and
   unzip it somewhere easy such as `Documents/drive-to-code`, or
   `git clone https://github.com/AaravStar123/drive-to-code.git`.
3. **Install once** (needs internet, about 2 minutes). It makes a private
   `.venv` folder, so nothing else on the computer changes, then checks the
   setup and runs the offline self-tests:

   | Computer | Install (once) | Start the app |
   |---|---|---|
   | Windows | double-click `scripts\install.bat` | double-click `scripts\run.bat` |
   | macOS | double-click `scripts/Install.command` | double-click `scripts/Launch.command` |
   | Linux | `./scripts/install.sh` | `./scripts/run.sh` |

4. **Start the app.** A terminal window opens (leave it open: it is the app's
   engine) and your browser shows the app at `http://127.0.0.1:8765`.
5. **Connect → Simulator** and drive with **W A S D**. Press **Space** to stop.
6. **Robot setup:** pick your motor ports (left/right wheels, attachments). Nothing else to enter.
7. **Connect → Scan for hubs** with the hub on and its Bluetooth button pressed.
   Close the LEGO SPIKE App first; only one program can talk to the hub.
8. **Record** a run, edit it, then **Export** the autonomous Python.

Something not working? Run the setup check. It never touches the robot and
prints a fix for every problem it finds:

```sh
./scripts/run.sh --check          # Windows: scripts\run.bat --check
```

The app runs only on your computer. It listens on `127.0.0.1`, refuses requests
that name any other host (including DNS-rebinding tricks), and refuses control
requests started by other websites, so a web page you visit cannot drive your
robot or read your settings.

## Robot setup features

### Robot Setup: Your Motors, Your Robot

Open **Robot setup** before connecting and assign the left/right drive motors
and the two attachment roles on the A–F hub diagram, mark any motor that is
mounted the other way round, and save. That is all the setup there is: there is
no PID to paste and nothing to tune. Disconnect before changing motor
assignments or motor directions.

`DEG_PER_CM` (wheel degrees per centimeter) only changes how distances are
*displayed and edited*: recordings are stored as encoder degrees and replayed
as the same encoder degrees, so a recorded route replays faithfully even with
the default value. Set it for your wheel (`360 / (pi * wheel diameter in cm)`,
about 20.5 for the 56 mm SPIKE wheel) if you want centimeters to be exact.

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

> **Upgrading from an older version? Re-upload the receiver once.** The app now
> speaks receiver protocol **3** (hub-side gyro wrap counting, exact move
> boundaries, batched drive commands). A hub still running the old receiver is
> refused with *incompatible receiver protocol*. Normal *Connect* uploads the
> new `hub/receiver.py` automatically; if you turned off
> `upload_receiver_on_connect`, run `scripts\upload_receiver.bat` (Windows) or
> `./scripts/upload_receiver.sh` (macOS/Linux) once before connecting.

Completed route changes are autosaved to `routes/autosave.route.json` and
recovered on the next launch. Creating a new empty route replaces that recovery
draft; explicit downloaded route files remain independent.

Developer checks (tests, lint and CI) are in [For developers](#18-for-developers).

---

## Contents

1. [What to install](#1-what-to-install)
2. [Install the dependencies](#2-install-the-dependencies)
3. [Set up your robot](#3-set-up-your-robot)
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
18. [For developers](#18-for-developers)

---

## 1. What to install

| What | Why | Where |
|---|---|---|
| **Python 3.11 or newer** (3.12+ recommended) | runs the app | <https://www.python.org/downloads/> |
| Chrome, Edge, or another current desktop browser | shows the interface | you already have one |
| A laptop with Bluetooth | talks to the hub | built in on most laptops |

- **Windows:** when the Python installer opens, **tick "Add python.exe to PATH"**
  at the bottom of the first screen before clicking *Install Now*. This is the
  step beginners most often miss. Check it worked: press the Windows key, type
  `cmd`, press Enter, then type `py --version`.
- **macOS:** install Python from python.org (or Homebrew). The first time you
  scan for hubs, macOS asks to allow Bluetooth for *FLL Drive Recorder*: click
  **Allow**. If you clicked *Don't Allow*, turn it on in **System Settings →
  Privacy & Security → Bluetooth**.
- **Linux:** install `python3`, `python3-venv` and BlueZ (for example
  `sudo apt install python3 python3-venv bluez`) and make sure the Bluetooth
  service is running.

## 2. Install the dependencies

Run the installer for your computer once (see [Quick start](#quick-start-for-a-new-team)).
It:

1. creates a private Python environment in `.venv` (nothing else on your
   computer is changed; an existing `.venv` is never replaced),
2. installs the pinned packages from `requirements-dev.txt` (which includes
   `requirements.txt`),
3. runs `launcher.py --check`, the offline setup check, and
4. runs the self-tests with the simulator (no robot needed).

It reports success only if every step passes; otherwise it stops and says which
step failed. To use a particular Python on macOS/Linux:
`PYTHON=python3.12 ./scripts/install.sh`.

Updating to a newer version of the app: replace the files (or `git pull`) and
run the installer again. Your `config.json`, `routes/` and `exports/` stay.

## 3. Set up your robot

After launching, open **Robot setup**, select your actual motors and save
before connecting (see [Robot Setup](#robot-setup-your-motors-your-robot)).
Everything else has working defaults.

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
other slots are not touched. (Change the slot in ⚙ settings: `receiver_slot`.
It must differ from `run_slot`, where exported routes are uploaded.)

To do it by hand, close the app and run **`scripts\upload_receiver.bat`**
(Windows) or **`./scripts/upload_receiver.sh`** (macOS/Linux). It scans for
hubs, uploads the receiver to slot 19 and does *not* start it. Add
`--hub AA:BB:CC:DD:EE:FF` to pick one hub.

After updating the app, the hub needs the new receiver (protocol 4) once;
*Connect* does this for you unless automatic upload is turned off.

## 6. Start the receiver

Again automatic when you click *Connect*. By hand: **`scripts\start_receiver.bat`**
or **`./scripts/start_receiver.sh`**. When the receiver is running, the hub's
light matrix shows an arrow. Press the hub's center button to stop it at any time.

## 7. Launch the app

Use the start script from the [Quick start](#quick-start-for-a-new-team) table.
A terminal window opens (leave it open, it is the app's engine) and your
browser opens the interface. If the browser does not open, go to the address
printed in that window, normally `http://127.0.0.1:8765`.

- If another program already uses port 8765, the app takes the next free port
  and prints the address it chose.
- If the app is **already running**, starting it again just reopens the
  existing window instead of starting a second copy that would fight over the hub.
- If `config.json` is broken (for example after a hand edit), the app does not
  crash: it prints the file, the exact problem and how to fix or reset it.

Options (add them after `run.sh`/`run.bat`, or after `python launcher.py`):

| Option | What it does |
|---|---|
| `--check` | Check Python, packages, settings, web files, folders, Bluetooth library and port, then exit. Never touches the robot. |
| `--port 9000` | Use another port (`0` = any free port). |
| `--no-browser` | Do not open a browser window. |
| `--config robots/blue.json` | Use another settings file, for example one per robot. |
| `--reset-config` | Move the settings file aside (kept as `config.broken-<date>.json`) and write defaults. |
| `--debug` | Verbose log in the terminal window. |

To quit, click **⏻** in the top right. It requests a stop and disconnects.
During manual driving with the receiver running, closing the terminal window
leaves the receiver's watchdog to stop the motors after communication ceases
(0.5 s by default). Autonomous programs replace the receiver: closing the app
or losing Bluetooth does not stop a program that is already running on the hub.

**macOS note.** On macOS the launcher creates a small private host in
`.venv/FLL Drive Recorder.app` with the required Bluetooth purpose text. It
uses the same Python framework and venv dependencies; system Python's bundle
and permission metadata are never edited. It is started through LaunchServices
so macOS attributes Bluetooth access to that app instead of an embedding editor
or terminal host. Startup output is in `.venv/drive-recorder.log` and errors in
`.venv/drive-recorder.err.log`; if the app stops with an error, the end of those
logs is shown in the Terminal window.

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
| `W` / `S` | forward / reverse while held |
| `A` / `D` | spin left / right on the spot while held |
| `W`+`A`, `W`+`D`, `S`+`A`, `S`+`D` | **arc**: steer while driving |
| hold `Shift` | precision mode: 40 % of the normal speed, for lining up |
| `↑` / `↓` | drive speed up / down by 5 % (between `min_speed` and the configured cap, up to 100 %) |
| `1` `2` `3` `4` | speed 25 / 40 / 60 / 75 % |
| `Q` / `E` | attachment 1 (default port C) backwards / forwards while held |
| `Z` / `X` | attachment 2 (default port D) backwards / forwards while held |
| `U` | **unified attachment motor** on / off: both attachments on one set of keys |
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
- Manual drive speed cannot go above the effective `MAX_DRIVE_PCT` (**100 %**
  by default, and it can never be set higher). It is converted as `MAX_DEG * speed / 100` deg/s.
- Speeds ramp up smoothly (setting `accel`). Stops use `motor.HOLD`.

### Attachments

The **Attachments** box shows each attachment's live position in degrees.
Ports, names and speed are in ⚙ settings (`attachments`); the speed slider
uses percent of `ATT_MAX_DEG` (1000 deg/s by default). If no
motor is plugged in, it shows *no motor*. *Set attachment positions to 0*
calls the current position 0.

Both attachment motors run **inverted by default** (`att1_inverted` and
`att2_inverted` are `true`): `E`/`X` turn the motor the other way than in
earlier versions. Manual control, the hub receiver and exported programs all
use the same direction. Untick *Reversed* for an attachment in **Robot setup** to
flip it back. An existing `config.json` keeps the values it already has.

### Unified attachment motor

For a mechanism driven by both attachment motors, switch on **Unified
attachment motor** in the Attachments box (or press `U`). Then:

- **Turning it on lines them up first.** Both attachments stop, attachment 2
  runs to attachment 1's current position (in the same logical direction, so
  *Reversed* settings are respected), and only then do the keys work again.
  The app refuses with a clear message if either attachment motor is not
  plugged in, or if you are not connected.
- **One set of keys.** `Q`/`E` and `Z`/`X` both move *both* attachments with the
  same speed and direction (opposite keys cancel). Both rows in the
  Attachments box move together.
- **Recording.** A unified move is recorded as one *Both attachments*
  movement to a single target. Turning the mode on while recording also
  records the line-up (a *Both attachments* movement to attachment 1's
  position), and the route remembers that it used the mode. If the mode is
  already on when recording starts, both attachments are zeroed together.
- **Export and simulator.** *Both attachments* movements export as
  `attachments_together(position, speed)`: both motors run to that target at
  the same time. The program stays self-contained and the simulator replays it.
- **Turning it off** returns to separate control. The setting
  (`attachments.unified`, default off) is saved; when it is on, *Connect* lines
  the attachments up again (or turns it off for that connection, with a
  message, if a motor is missing). Change it with the switch, not ⚙ settings.
- Lining up uses the receiver's `P` command (protocol 4). *Connect* uploads the
  new receiver automatically.

## 10. Record

### Choose your FLL mat

The field defaults to **BIOGLOW Founders Edition**. Use the **FLL mat** selector
above the field to choose **BIOGLOW Future Edition (preview)**,
**UNEARTHED (2025–26)**, or a plain practice field. The choice and optional
**10 cm grid** are remembered in this browser. Maps are bundled locally and
work offline; source credit is shown under the selector.

Routes, live robot positions, and Python playback are drawn on the selected
mat in centimeters, with the origin at the bottom-left. Future Edition uses
its narrower 120.7 × 114.3 cm field; the full-size mats use 236.2 × 114.3 cm.

The field opens in **3D**, with the published RoboVibe mission models for
UNEARTHED and BIOGLOW Founders. Drag to orbit, scroll to zoom, or right-drag to
pan. **2D** switches to an overhead view, **Fit view** resets the camera, and
**Expand** gives the field more room. **Layers** controls models, mission labels,
and table walls. Future Edition uses its photo and mission locations.

Hover a model or mission marker for its name, official mission photo, and scoring
conditions. You can also choose a mission from **Mission guide**, or click a marker
to keep its card open. The card links to the official rulebook.

Drag the yellow **START** handle to set the launch position; release to save it.
Its arrow keys move it 1 cm (Shift + arrows: 10 cm). Repositioning is available
while idle, and translates the existing route and its undo history to the new
origin. The simulator and Python preview use this saved start. For a physical
robot, place it at the matching location on your mat.

Use **Robot size** for the overall **width, length, and height in centimeters**,
including attachments. The footprint previews live in both views; **Save robot
size** keeps the dimensions in `config.json`.

### Make a recording

**First recording, step by step:**

1. Click **Connect** and choose the simulator or your SPIKE hub.
2. Click **Start recording** (or press **R**). Hold still during **GETTING READY**.
3. Wait for the large red **RECORDING** strip, then hold **W A S D** or the drive
   pad to drive your route. Releasing a key stops that movement.
4. Click **Stop & save recording** (or **R** again). Wait for **NOT RECORDING**
   and the saved move count. Driving while not recording does not save moves.
5. In **Run Python**, leave **Recorded route** selected. Choose **Run in simulator**
   to replay the generated program here, or **Run on hub** to upload and start it
   directly on your connected robot. No separate SPIKE app is needed.

Starting again asks whether to make a **New recording** or **Continue this route**.
A new recording downloads the previous route first, then clears the route and
old playback. Continuing explicitly appends more moves. Preview shows one
playback path by default; turn on **Compare route** to add the recorded reference.
Return the physical robot to the original launch position before replaying.

### Run an existing SPIKE Prime .py file

Open the **Python file** tab, paste a complete SPIKE App 3 program or choose
**Open .py**, then run it using the same buttons. **Use recorded code** makes
an editable copy of the generated program. The **Program** selector always
shows whether you will run the recorded route or the Python editor.

The simulator shows printed output and errors beneath the run buttons, plus
field playback for motion. It supports the app's simulated SPIKE APIs; a program
using other hub modules may need the real hub. On the hub, the source runs as
written, including its port assignments. After a hub run, click **Return to
manual driving** to restart the receiver and record again.

The Python draft stays in this browser tab's session. Your recorded route and
robot settings are independent of the editor.

1. Put the robot at its start position, facing the way heading 0 should be,
   and put the attachments in their starting position.
2. Press **R** (or *Start recording*). The app stops the robot, waits for it to
   settle, **resets the gyro to 0** and sets the attachment positions to 0, exactly
   as the generated program does when it starts.
3. Drive one movement at a time: hold `W`, let go, hold `D`, let go, and so on.
   Each key press becomes one movement in the timeline on the right.
4. Press **R** again to stop.

What is recorded for every movement:

- **Distance in centimeters** = `abs(configured left motor encoder change) / DEG_PER_CM`.
  Key-hold time is never used. The generated program turns that back into the
  same wheel degrees.
- **Headings** from the gyro (clockwise positive),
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
*slow approach* option (the last 30 % at reduced speed), and notes. You can also move it
up or down, duplicate, delete, insert a new movement, clear the route, undo and
redo. *Save route* downloads a `.route.json` file you can open again later.

**Arcs** are recorded with how far **each configured wheel** went and the
heading at the end. The generated `arc(left_cm, right_cm, speed, heading, sweep)` helper keeps the
wheels at the recorded ratio and lets the gyro steer through the recorded
sweep (so arcs past 180° or full circles keep their winding). Select an arc and
click **Convert to turn + drive** for the same end position and heading on a
straighter path; inserted or edited arcs convert from their planned geometry.

**Attachment moves** are recorded when you let go of `Q`/`E`/`Z`/`X` and the
attachment stops, for example `attachment(ATTACHMENT_1, ATT1_SIGN, 241, 40)`.
Startup resets follow the attachment startup settings. Pressing
the same attachment key twice in a row merges into one move.

## 11. Export autonomous code

The bottom panel always shows the generated program. Its route function looks
like this; the helpers it calls are defined above it in the same file:

```python
async def recorded_run():
    await reset_gyro()
    await attachment_startup(ATTACHMENT_1, 'zero', 0, 200, 5000, True)
    await drive(35.2, 30, 0)              # #1 Forward, 35.2 cm (port F: 667 deg)
    await arc(6.5, 13.3, 25, -34, -34)    # #2 Forward-left arc
    await turn(90, 124, 15)               # #3 Pivot right
    await drive(22.8, -25, 90)            # #4 Reverse
    if not await attachment(ATTACHMENT_1, ATT1_SIGN, 198, 40):  # #5 Attachment C
        raise RuntimeError('Attachment movement #5 did not reach its position')
```

Rules the generator follows:

- Route headings are **absolute** gyro headings; `turn(heading, sweep, speed)`
  also receives the recorded turn so turns past 180° keep their direction and
  turns across ±180° take the recorded short way.
- Reverse = **positive distance, negative speed**. Distances are never negative.
- Every movement ends on completion, stall (no progress for 0.8 s) or a
  deadline derived from its length, and always stops its motors. A stuck
  attachment stops the run before the robot drives on.
- The program imports only `hub`, `motor`, `motor_pair`, `runloop` and `time`
  and is checked to be self-contained before it is shown or exported.

Buttons:

- **Copy code** copies the complete program so you can paste it into a SPIKE
  App Python project.
- **Export .py** downloads the same program. A copy is also saved in the
  `exports` folder. **Exporting never runs anything.** Wiring, motor
  directions and calibration from Robot setup are written at the top.
- **Preview (simulated)** runs the exported program in the physics simulator
  and draws the path it would drive in purple. Use it to catch mistakes before
  the robot moves.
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
telemetry). The receiver reads the same values the generated program reads:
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
receiver watchdog and manual-input leases do not apply. Every generated
movement has its own stall and deadline exit and stops its motors, and the
program stops all motors when it ends or fails. App stop actions request a hub
program stop while communication is available; the hub's center button also
stops it.

Manual controls stay disabled until the receiver handshake completes. Manual
drive speed is capped by the app **and** receiver (`MAX_DEG * MAX_DRIVE_PCT / 100`,
1100 deg/s with the default calibration, with a 1100 deg/s receiver ceiling
for both wheels and attachments).
An older `config.json` with a higher `MAX_DRIVE_PCT`, `default_speed` or
`min_speed` is lowered to 100 % when it loads. Existing lower limits are preserved;
set **Top drive speed (%)** to 100 in Settings to enable the full slider range.
Reconnect after updating so automatic receiver upload replaces the old 75 % ceiling.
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
commit, not a claim that all findings are fixed.

1. **Settling between movements.** Drives decelerate into their target, so the
   next movement starts from (nearly) rest. If replays still drift on your
   robot, set ⚙ `codegen → settle_ms` to 150 to pause between movements.
2. Drive and arc speeds are capped at `MAX_DRIVE_PCT` (100 % by default and at most); spins are capped too; the
   generator warns when a recorded speed is above it.

Other limitations: the simulator is a model (no wheel slip, perfect gyro);
the position on the field for a real robot is estimated from gyro + encoders;
test new routes with the wheels lifted first; if you move an attachment while
driving, the export does them one after the other; *slow approach* is never
chosen automatically, tick it where you want it.

## 16. Troubleshooting

Start with the setup check: `./scripts/run.sh --check` (Windows:
`scripts\run.bat --check`). Every `FAIL` line says how to fix it.

| Problem | Try |
|---|---|
| `Python was not found` (Windows) | Reinstall Python with *Add python.exe to PATH* ticked, then rerun `install.bat`. |
| *needs Python 3.11 or newer* | Install a newer Python. On macOS/Linux: `PYTHON=python3.12 ./scripts/install.sh`. |
| *The existing .venv needs a working Python 3.11+* | Close the app, rename the `.venv` folder (for example to `.venv-old`), rerun the installer. |
| *Missing Python package* | Rerun the installer; it installs the pinned packages into `.venv`. |
| *the settings file is invalid* | Fix the value it names in `config.json`, restore `config.json.bak`, or start fresh with `--reset-config`. |
| The browser shows *Use the localhost address printed by the launcher* | Open exactly the `http://127.0.0.1:…` address from the terminal window, not a network name or IP address. |
| *Cross-origin robot control is not allowed* | The app was opened from another page or address. Open the printed address directly in a new tab. |
| Port 8765 busy | The app picks the next free port; read the address in the terminal window. |
| The app opens an old window instead of starting | It is already running. Use that window, or click ⏻ there and start again. |
| No hubs found | Close the SPIKE App, press the hub's Bluetooth button, scan again. Check that Bluetooth is on (macOS: allow *FLL Drive Recorder* under Privacy & Security → Bluetooth; Linux: `systemctl status bluetooth`). |
| *incompatible receiver protocol* | The hub has the receiver from an older version. Connect with *upload receiver on connect* on, or run `upload_receiver` once (see [Upload the receiver](#5-upload-the-receiver)). |
| *receiver did not report READY* | Update the hub in SPIKE App 3, then retry. Look at the log for a hub console message. |
| Robot drives backwards on W | Swap `left_port` and `right_port` in settings, or check your motor pair wiring. |
| Turns go the wrong way | Check the hub is mounted flat with the same face up as in your runs. |
| macOS: the window closes right away | Read `.venv/drive-recorder.log` and `.venv/drive-recorder.err.log`; the launcher also prints their last lines. |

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
    code_generator.py     route -> self-contained SPIKE program
    program_check.py      checks a program needs nothing that is not on the hub
    robot_connection.py   BLE/USB transport, LEGO protocol session, receiver client
    lego_protocol.py      official framing + messages (LEGO docs)
    simulator.py          simulator mode (runs the real receiver.py)
    spike_sim_runtime.py  fake SPIKE modules + physics, used by simulator/preview/tests
    hub_tools.py          command line upload/start/stop (used by the .bat files)
    settings.py           config.json (robot wiring, calibration, preferences)
    web/                  index.html, style.css, app.js
  hub/
    receiver.py           runs ON THE HUB during manual driving
    protocol.py           app <-> receiver text protocol
  tests/                  pytest + Node suites (simulated hub, real local server, launcher, scripts)
  scripts/                install/run/run_tests/upload_receiver/start_receiver for .bat (Windows),
                          .sh (macOS/Linux) and .command (macOS double-click)
  audit/  verification/   historical review evidence (not part of the test run)
  exports/  routes/       your exported programs and saved routes
```

## 18. For developers

Everything runs offline with the simulator; no hub is needed.

```sh
./scripts/run_tests.sh                      # Windows: scripts\run_tests.bat  (pytest)
node scripts/run_node_tests.cjs             # browser logic tests (Node 22+)
python -m pip install ruff==0.17.6 && ruff check .   # bug-finding lint (see ruff.toml)
python launcher.py --check                  # what the installer checks
```

- All Python tests live in `tests/` (pytest collects only that folder; a CI
  guard fails if a test file appears anywhere else). Node tests are
  `tests/test_*.cjs`.
- `tests/test_launcher.py` starts the real `launcher.py` process;
  `tests/test_end_to_end_smoke.py` records, saves, exports and previews a route
  through the real HTTP/WebSocket server; `tests/test_server_boundary.py` covers
  the local-only security rules; `tests/test_scripts.py` checks the install and
  run scripts, including the Windows ones CI cannot double-click.
- CI (`.github/workflows/desktop-tests.yml`) runs lint and syntax checks once,
  then the setup check, pytest and the Node tests on Windows, macOS and Linux
  with Python 3.11 and 3.14 (plus 3.13 on Linux).
- Pass `--direct` to run the launcher on macOS without the Bluetooth app host
  (scripts and CI). Bluetooth scanning may then be refused by macOS.

**Local server security.** The server binds to `127.0.0.1` only and every
request must name a loopback host (`127.0.0.1`, `localhost`, `[::1]`), which
defeats DNS rebinding. A browser `Origin` must equal the app's own origin, for
HTTP and the WebSocket. Control endpoints (`/api/*`, `/ws`) also refuse requests
that browsers mark `Sec-Fetch-Site: cross-site`/`same-site`, and `POST` bodies
must be `application/json`, which HTML forms cannot send. No CORS headers are
ever granted, responses carry `Cross-Origin-Resource-Policy: same-origin`, and
the page cannot be framed. Mutating API calls accept only `POST`.

The baseline audit in `BUG_REPORT.md` refers to the original commit;
implementation changes and verification are documented separately in
`IMPLEMENTATION.md` rather than changing the historical evidence.
