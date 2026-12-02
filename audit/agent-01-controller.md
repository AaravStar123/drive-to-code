# Controller Audit — Agent 01

**Commit:** `3212f9679e306aa49c028e47756f2276e54f0122`

**Scope:** `app/controller.py`, key/deadman/E-stop behavior, connection lifecycle, and asynchronous command ordering. Dependencies inspected where needed.

**Result:** Six confirmed bugs: five High/P1, one Medium/P2.

All six were reproduced offline with direct Python assertions. Tests used the shipped simulator and/or `tests.fake_hub.FakeHubTransport`, with the production `Controller`, `RealRobot`, `HubConnection`, receiver, and generated route code. No physical hardware was accessed. No production files were changed. The preserved harness was run successfully with the project's `.venv/bin/python` (Python 3.14.6). This agent did not run the existing pytest suite.

## Preserved Assertion Harness

**File:** `audit/repro_controller.py`

Run from the repository root:

```sh
.venv/bin/python -B audit/repro_controller.py
```

**Verified result:** exit code **0**, **7/7 cases reproduced**, covering all six findings. A passing assertion means the audited bug was observed; this is a reproducer, not a claim that the controller is correct.

| Case | Asserted Coverage |
|---|---|
| C01 | Already-latched E-stop still permits a generated route to start and command both wheels to 275 deg/s. |
| C02 | An acknowledged E-stop during a gated upload is followed by `START 18` and nonzero motion. |
| C03 | Autonomous motion continues after Esc/pad-stop's `stop_now()` path, focus loss, and shutdown; no ProgramFlow STOP is sent. |
| C04 | Manual attachment/drive interleaving produces `M 2 0 400`, `S 3`, then stale `D 4 275 275 800` while E-stop remains latched; a subsequent controller application corrects it. |
| C05 | Dropping every telemetry line still produces `link_lost → connected`; the same old telemetry object remains, and W commands motion. |
| C06a | A real-protocol READY timeout closes the newer simulator connection. |
| C06b | A delayed successful simulator connection completion after disconnect publishes `connected`/controls-enabled with `robot=None`, `mode='none'`. |

The retained code uses default settings in memory, replaces both transport constructors with the fake hub, and tracks every simulator/fake-hub worker. Each case has a 16-second deadline; event waits, disconnects, task cancellation, and thread joins are bounded. Cleanup explicitly cancels owned tick/drive/run/connect tasks, stops all worker clocks, joins workers, and asserts that none remain alive. The autonomous shutdown case deliberately models radio close without killing the hub program, then stops that worker during cleanup. No settings, exports, or production files are written.

Captured final output:

```text
7/7 cases reproduced (C01-C06); all owned tasks and workers cleaned up.
```

## C01 — High/P1: Run On Robot Bypasses An Already-Latched E-Stop

**Location:** `app/controller.py:561-576`, particularly the admission checks at **562-567**. Supporting manual-only gate: `app/controller.py:282-289`.

`run_on_robot()` checks mode, robot presence, confirmation, and recording, but never checks `self.estop`. The E-stop guards in `current_command()` and `current_attachments()` only protect receiver-based manual commands. A generated autonomous program does not use those methods.

**Trigger/repro:**

1. Connect `Controller` to the protocol-level fake real hub.
2. Add `Movement('forward', distance_cm=1000, speed=25)` to the route.
3. Call `emergency_stop()` and allow its STOP to complete.
4. Call `await run_on_robot(True)` without clearing E-stop.
5. Inspect the fake hub's program-flow requests and running physics after 0.45 seconds.

**Observed and asserted:**

```text
estop=True
last ProgramFlow=('start', 18)
wheel targets=[275.0, 275.0]
```

This is reachable through the ordinary UI: `app/web/app.js:153` shows Run whenever mode is real; `365-370` submits the confirmed run without an E-stop check.

**Impact:** A latched emergency stop does not prevent an autonomous route from moving the robot. The UI can simultaneously say E-stop is latched and the robot is stopped while the route is driving.

**Fix direction:** Reject autonomous starts while E-stop is latched. Validate connected/not-busy state as well, and enforce the same stop generation immediately before the eventual hub start; an entry-only check does not fix C02.

## C02 — High/P1: E-Stop During Upload Is Followed By A New Program Start

**Location:** `app/controller.py:249-256` and **570-576**. Supporting sequence: `app/robot_connection.py:393-403`.

`run_on_robot()` awaits a single upload-and-start operation. `emergency_stop()` sends a separate `stop_program()` request but does not cancel or invalidate the pending operation. Once upload finishes, `RealRobot.run_program()` unconditionally starts the run slot, even if E-stop was pressed and successfully processed during that upload.

**Trigger/repro:**

1. Start the same long route with `asyncio.create_task(c.run_on_robot(True))`.
2. Wrap the fake robot's `hub.upload` with two `asyncio.Event`s, pausing on entry before calling the original uploader. This represents a slow upload; the production upload/start sequence remains unchanged.
3. Once upload is pending, call `emergency_stop()` and wait until the fake hub has processed `ProgramFlow STOP 18`.
4. Release the upload event and await the original run operation.

**Observed and asserted:**

```text
last ProgramFlow requests=[('stop', 18), ('start', 18)]
estop=True
wheel targets=[275.0, 275.0]
```

**Impact:** Pressing E-stop while the upload progress is running can appear to succeed, then the robot begins its route afterwards. The receiver and its watchdog are no longer running to stop that route.

**Fix direction:** Track the pending run task and a cancellation/stop generation. E-stop must invalidate the upload-to-start transition and stop any program already started. Coordinate the final start and stop ordering; sending one early program-stop packet is insufficient. Keep this distinct from C01: checking E-stop only at `run_on_robot()` entry leaves this race intact.

## C03 — High/P1: Esc, Pad STOP, Focus Loss, And Shutdown Do Not Stop Autonomous Routes

**Location:** **`app/controller.py:259-261`**, `271-275`, `197-220`. Contrast the mode-aware program stop at `254-256`.

`stop_now()` only schedules receiver command `S`. During an autonomous route, `RealRobot.run_program()` has already stopped the receiver, and the generated program has no receiver tunnel callback. Consequently the command has no motor-stopping effect. `focus_lost()` can do nothing at all because autonomous operation leaves `last_cmd` idle and the held keys empty. Shutdown similarly sends receiver STOP and closes the transport without a hub ProgramFlow stop.

**Trigger/repro:**

1. Start the long generated forward route on the fake real hub.
2. Call `stop_now('Stop (Esc).')`; observe physics for 0.65 seconds.
3. Call `focus_lost()`.
4. Call `shutdown()`.

For step 4, the fake transport's `close()` was overridden to disconnect the radio only. The shipped fake additionally kills its simulated program in `tests/fake_hub.py:37-39`, which would hide this bug. The override matches production `BleTransport.close()` (`app/robot_connection.py:67-72`), which disconnects BLE without issuing ProgramFlow STOP. Fake program threads were explicitly stopped afterwards for cleanup.

**Observed and asserted:**

```text
Esc:       wheel targets=[275.0, 275.0], moved another 9.63 cm, no ProgramFlow request
Focus loss: wheel targets=[275.0, 275.0], no ProgramFlow request
Shutdown:  status='disconnected', program thread still alive,
           wheel targets=[275.0, 275.0], no ProgramFlow request
```

The path is used by Esc and the pad STOP (`app/web/app.js:47,91`; `app/ui.py:69-70`), browser disconnect (`app/ui.py:55-58`), and quit (`app/ui.py:143-145`). The exact travel is timing-dependent; nonzero motion and the missing ProgramFlow stop were asserted. The UI explicitly promises STOP will stop the autonomous run (`app/web/app.js:158`; `app/controller.py:573-574`).

**Impact:** Ordinary stop controls and quitting the app leave the autonomous robot running. Only the separately implemented E-stop/program-stop path or the hub button stops it.

**Fix direction:** Centralize mode-aware stopping. When an autonomous run is pending or active, invalidate pending starts and send/await hub ProgramFlow STOP for the active run before disconnecting. Focus-loss and browser-disconnect handling must account for autonomous execution, not only manual key/cache state.

## C04 — High/P1: An In-Flight Manual Command Sends Nonzero Drive After E-Stop

**Location:** `app/controller.py:277-280`, **315-316**, **332-343**. Supporting frame-level locking: `app/robot_connection.py:172-178`.

Every input change spawns an independent `_apply_drive()` task. Each task snapshots motion before awaiting attachment writes and later uses that stale snapshot without checking whether E-stop, key release, or connection state changed. `HubConnection` serializes individual frames, not the complete attachment-plus-drive operation. A STOP can therefore be written between an old attachment command and the old nonzero drive command.

**Trigger/repro:**

1. Connect to the fake real hub and pause the periodic tick to isolate the event-driven tasks.
2. Delay the fake transport's next write with an `asyncio.Event`; leave production `HubConnection.send()` and its lock intact.
3. Call `set_keys(['w', 'e'])`. Its attachment frame holds the write lock while paused.
4. Call `emergency_stop()` and yield once so the STOP task queues on that lock.
5. Release the transport write.

**Observed wire order and asserted state:**

```text
M 2 0 400
S 3
D 4 275 275 800

estop=True
last_cmd=('forward', 275, 275, 25.0)
wheel targets=[275.0, 275.0]
```

Calling one subsequent `await c._apply_drive()` corrected the wheel targets to `[0.0, 0.0]`. The tick was paused only to make the bad ordering deterministic and observable. In normal operation, the next tick may correct it, but the STOP has already been superseded; correction waits for tick/write availability.

**Impact:** A successful STOP is followed by renewed movement from pre-stop input. Key release and focus-loss stops are susceptible to the same stale snapshot. The normal tick can limit the duration, but the E-stop invariant is still broken and write congestion can delay correction.

**Fix direction:** Serialize drive-state application through a single worker/coalesced desired state, give stops priority, and invalidate old command generations. Recheck current stop/key/connection state after each awaited attachment write and before issuing motion. Prevent queued pre-stop transitions from writing after the stop generation.

## C05 — High/P1: STOP Acknowledgements Falsely Restore A Lost Telemetry Link

**Location:** **`app/controller.py:354-367`**, especially `360` followed by recovery at `364-366`. Supporting timestamp bug: `app/robot_connection.py:281-294,336-337`.

The controller uses `robot.telemetry_age()` to detect and recover from telemetry loss. That method actually returns age since **any receiver line**, because `ReceiverClient.feed()` updates `last_rx` before checking whether a line is telemetry. On timeout, the controller sends STOP. The receiver answers STOP with an acknowledgement; that acknowledgement resets the age, and the next controller tick announces “Telemetry is back” even though no telemetry returned.

**Trigger/repro:** Connect the shipped simulator, then filter out only `T ` lines before `ReceiverClient.feed`, leaving STOP acknowledgements intact. Wait 1.6 seconds (default link timeout is 1.2 seconds), then press W. See the complete executable repro below.

**Observed and asserted:**

```text
status transitions=['link_lost', 'connected']
telemetry object unchanged=True
final controls_enabled=True
wheel targets after W=[275.0, 275.0]
```

**Impact:** The controller re-enables driving while actual encoder/gyro telemetry remains unavailable. It repeatedly alternates between lost and connected based on its own STOP acknowledgements, contradicting the documented telemetry prerequisite for motion.

**Fix direction:** Track a separate last-valid-telemetry timestamp updated only when parsing `P.Telemetry`, and use it for both drive admission and recovery. READY, ACK, and error traffic must not restore telemetry freshness. This finding spans the receiver-client timestamp and controller recovery; deduplicate against any separate `robot_connection.py` audit finding covering the same behavior.

## C06 — Medium/P2: A Superseded Connect Failure Closes The New Connection

**Location:** **`app/controller.py:165-186`**, particularly `179-182`; lifecycle entry at `145-150` and disconnect at `197-207`.

Connection attempts have no task cancellation, lock, or generation identity. A newer connect disconnects the current robot and assigns another one while the old `robot.connect()` coroutine can still be waiting. When the old attempt eventually fails, its exception handler reads **the current `self.robot`**, clears it, and closes it, rather than cleaning up the old local `robot` that failed.

**Trigger/repro — production connection path:**

1. Connect to a `FakeHubTransport` subclass that drops only the receiver's `READY` tunnel reply. The production `RealRobot.connect()` waits up to six seconds for READY (`app/robot_connection.py:378-382`).
2. Once READY has been dropped, call `await c.connect('sim')` while the first connect is still pending.
3. Verify the simulator successfully connects.
4. Await the first connection's READY timeout.

**Observed and asserted:**

```text
Before old timeout: status='connected', replacement.connected=True
After old timeout:  status='disconnected', robot=None, replacement.connected=False
```

An additional controlled-handshake repro confirmed that a late **successful** connect after `disconnect()` sets `status='connected'` and `controls_enabled=True` while `self.robot is None` and `mode=='none'`. The initial variant used a gated handshake stub. Preserved case C06b also confirms this with the actual `SimulatedRobot`, pausing completion of its successful configuration while disconnect finishes. The stale-failure variant above uses the actual protocol stack and simulator.

**Impact:** Retrying a slow/failed real connection can silently destroy a later successful connection. Late completions can also publish contradictory connection state. Independent HTTP connect/disconnect handlers (`app/ui.py:100-104`) permit this overlap; no multiple threads are required.

**Fix direction:** Assign each connection attempt a generation/task identity and cancel or invalidate it on replacement/disconnect. Clean up only the local robot owned by that attempt; update shared state only if it is still current. Scope disconnect callbacks and pending drive work to the same connection identity.

## Standalone Offline Repro For C05

Run from the repository root. It imports only shipped code and the Python standard library, touches no settings files, and uses no hardware:

```sh
python3 -B - <<'PY'
import asyncio
from contextlib import suppress
from app.controller import Controller

async def main():
    c = Controller()
    await c.connect('sim')
    try:
        await asyncio.sleep(0.15)
        robot = c.robot
        original_feed = robot.feed
        old_telemetry = robot.telemetry
        transitions = []

        def drop_telemetry(payload):
            for line in payload.splitlines(keepends=True):
                if not line.startswith(b'T '):
                    original_feed(line)

        robot.feed = drop_telemetry
        c.listeners.append(lambda m: transitions.append(m['status'])
                           if m.get('type') == 'status' else None)
        await asyncio.sleep(1.6)
        assert transitions[:2] == ['link_lost', 'connected'], transitions
        assert robot.telemetry is old_telemetry
        assert c.controls_enabled
        c.set_keys(['w'])
        await asyncio.sleep(0.2)
        assert any(robot.physics.target)
        print(transitions, 'no fresh telemetry, wheel targets:', robot.physics.target)
    finally:
        await c.disconnect()
        if c._tick_task:
            c._tick_task.cancel()
            with suppress(asyncio.CancelledError):
                await c._tick_task

asyncio.run(main())
PY
```
