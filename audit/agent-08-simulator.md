# Agent 08 — Simulator And Preview Audit

## Scope And Validation

- Audited `app/simulator.py` and `app/spike_sim_runtime.py` at commit `3212f9679e306aa49c028e47756f2276e54f0122`. Line references below refer to that revision.
- Read receiver, preview-controller, code-generation, PID, settings, and test callers to establish reachability and expected behavior.
- No production source changes. All reproductions ran offline against simulated motors, in disposable Python processes. Potentially nonterminating examples were terminated by `subprocess.run(..., timeout=0.75)`.
- Environment: macOS, Python 3.14.6. Targeted existing tests: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_receiver.py tests/test_pid_conversion.py` → **21 passed in 0.17s**.
- An additional five-movement record → generate → preview smoke completed with 0.1788 cm position error and 0.1464° heading error using the supplied PID and 400 ms settling pauses.
- The compatibility findings below concern APIs that the runtime exposes with incorrect behavior, rather than demanding full SPIKE emulation. The bundled synchronous, single-drive-pair happy path passes. Physical-hub execution was not performed; hardware-dependent fidelity, wheel slip, and gyro noise are outside this validation.

## Summary

| ID | Severity | Confirmed Defect |
|---|---|---|
| SIM-01 | High | Preview timeout does not bound Python execution or several simulated polling loops |
| SIM-02 | High | Long sleeps overshoot the deadline and force unbounded physics catch-up after timeout |
| SIM-03 | Medium | Allowed standard-library imports share mutable state with the host and other previews |
| SIM-04 | Medium | `runloop.run` serializes coroutines; simulated sleeps never yield |
| SIM-05 | Medium | Exposed async motor operations and `runloop.until` return non-awaitable `None` |
| SIM-06 | Medium | Individual commands for drive motors operate on invisible attachment state |
| SIM-07 | Medium | Absolute-position commands incorrectly use the resettable relative encoder frame |
| SIM-08 | Medium | Motor velocity and absolute-position feedback always return zero |
| SIM-09 | Medium | Pair IDs are ignored; pairing attachments replaces the chassis drive pair |
| SIM-10 | Medium | Accepted motor-pair deceleration setting is ignored |
| SIM-11 | Medium | Live simulator reports a successful connection after configuration acknowledgment fails |
| SIM-12 | Low | Closing and reconnecting a simulator instance reuses stopped clock and stale READY state |

## Reproduction Setup

Run Python snippets from the repository root. Unless a snippet supplies its own imports, prepend:

```python
from app.settings import Settings
from app.spike_sim_runtime import (
    RobotPhysics, SpikeRuntime, VirtualClock, simulate_program,
)

s = Settings()  # Reads config; these reproductions never save it.

def preview(source, **kwargs):
    return simulate_program(source, s, **kwargs)

def runtime(source):
    ph = RobotPhysics()
    rt = SpikeRuntime(ph, VirtualClock())
    rt.run_source(source)
    return ph, rt
```

## SIM-01 — Timeout Is Cooperative And Can Be Bypassed By Ordinary Code

**Severity:** High.

**Exact lines:** `app/spike_sim_runtime.py:21-25,47-61,235-237,310-311,388-407,417-427`. UI reachability: `app/controller.py:547-553` runs this function in the application's default thread executor.

`SimTimeout` is raised only when a fake operation advances `VirtualClock`. Python execution itself has no budget, deadline, or cancellation mechanism. `motor.velocity`, `motor.absolute_position`, several sensor methods, and `time.time` also omit clock advancement. Furthermore, `SimTimeout` inherits from `Exception`, so ordinary broad exception handling can swallow every timeout indefinitely.

**Executable repro:** This script was run; all three child processes exceeded the 0.75-second wall deadline despite a 0.01-second simulation limit and were terminated by the parent.

```python
import subprocess
import sys

sources = [
    "while True: pass",
    "import motor\nwhile motor.velocity(2) == 0: pass",
    "import time\nwhile True:\n"
    "    try: time.sleep_ms(10)\n"
    "    except Exception: pass",
]
for source in sources:
    code = (
        "from app.settings import Settings\n"
        "from app.spike_sim_runtime import simulate_program\n"
        f"print(simulate_program({source!r}, Settings(), limit_s=0.01)['status'])"
    )
    try:
        subprocess.run([sys.executable, "-B", "-c", code],
                       timeout=0.75, check=True, capture_output=True)
    except subprocess.TimeoutExpired:
        print("Preview failed to terminate; test child killed")
```

**Impact:** A normal PID bug can permanently occupy a preview worker. Repeated previews can occupy the executor, and cancellation of the awaiting asyncio task cannot kill the executing Python thread. Executor shutdown can also wait indefinitely for that work.

**Fix:** Execute preview code in a separately terminable process with a parent-enforced wall deadline and cancellation. Keep the virtual-time limit for simulation semantics. Merely inserting more `_sync()` calls or changing the timeout's exception base does not bound arbitrary Python or native-library execution.

## SIM-02 — Timeout Cleanup Integrates The Entire Oversized Sleep

**Severity:** High.

**Exact lines:** `app/spike_sim_runtime.py:47-55,60-61,122-131,334-336,421-430`.

`VirtualClock.advance()` first adds the full requested duration and only then checks the limit. `sleep_ms()` therefore raises before synchronizing physics. After catching the timeout, `simulate_program()` unconditionally integrates to `clock.now() + 0.3`. Integration uses 1 ms steps and retains a trace approximately every 20 ms. A timeout caused by one very long sleep consequently starts a very long, uncancellable integration loop outside the exception handler.

**Repro:**

```python
r = preview("import time\ntime.sleep(10)", limit_s=0.01)
print(r["status"], r["seconds"], r["trace"][-1][0], len(r["trace"]))
# Observed: timeout 10.0 10.293 503
```

The SIM-01 subprocess harness with source `import time\ntime.sleep(1000000000)` also remained running after 0.75 wall seconds and was killed. Unlike SIM-01's busy loop, execution has already raised the intended timeout here; the work is in final physics catch-up.

**Impact:** A mistyped sleep or wait duration defeats `max_sim_seconds`, consuming CPU and potentially enormous trace memory even after the runtime detects timeout. Reported elapsed time can exceed the configured limit by arbitrary amounts.

**Related observable:** Final synchronization also models 300 ms of additional powered motion when the source finishes without stopping. `preview("import motor_pair\nmotor_pair.move_tank(0, 300, 300)")` returns `seconds=0.0`, `final=(0.0, 2.38, 0.0)`, and trace timestamps extending to 0.281. Settling and reported execution duration are not distinguished, and the target has not been stopped.

**Fix:** Clamp advancement at the deadline before dispatching events or synchronizing physics. Bound final integration independently and apply an explicit termination/settling policy. Include any settling duration in the result or label it separately. Apply a hard worker deadline as in SIM-01.

## SIM-03 — Import Isolation Does Not Cover Shared Host Modules

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:390-398,403-407`; host physics consumes the same `math` module at `:141-145`.

Fake SPIKE modules are per-runtime, but `json`, `math`, `random`, `struct`, and `sys` are imported through the real interpreter and returned by reference. State and attribute changes survive a preview and are visible to concurrently executing previews and the application. In particular, `random.seed()` changes a process-global generator, and modifying `math` changes the module used by physics itself.

**Repro:** Run this in a disposable process; the `finally` restores the changed attribute.

```python
import math

source = (
    "import motor_pair, time\n"
    "motor_pair.move_tank(0, 300, 300)\n"
    "time.sleep(1)\n"
    "motor_pair.stop(0)"
)
saved_cos = math.cos
try:
    preview("import math\nmath.cos = lambda angle: 0.0")
    print(preview(source)["final"])
finally:
    math.cos = saved_cos
print(preview(source)["final"])
# Observed: (0.0, 0.0, 0.0), then (0.0, 13.7, 0.0).
```

**Concurrent confirmation:** Two `SpikeRuntime` instances were run in a `ThreadPoolExecutor`, with `threading.Event` gates exposed through each runtime's own `hub.config`. A seeded `random` with 1, B seeded it with 2, then A called `random.random()`. A printed **0.9560342718892494**, the first result for seed 2, rather than its isolated expected **0.13436424411240122** for seed 1. The host PRNG state was restored after the test.

**Impact:** One preview can change later route physics, and concurrent previews are not independent. Seeding otherwise ordinary randomized code affects another program's results. The allowed real `sys` module additionally exposes the host module registry rather than a simulated one.

**Fix:** Prefer process isolation. If retaining in-process execution, provide per-runtime wrappers and an independent `random.Random` instance; do not hand simulated programs mutable references to modules consumed by the host. Swapping global `sys.modules` entries would introduce additional cross-thread interference.

## SIM-04 — Runloop Coroutines Execute Sequentially

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:357-366`.

`rl_run()` exhausts each coroutine before starting the next. `rl_sleep_ms()` calls a synchronous clock sleep and has no suspension point. Consequently, `runloop.run(a(), b())` cannot model SPIKE's cooperative concurrency; a perpetual first task starves all later tasks.

**Repro:**

```python
r = preview('''
import runloop, time
async def first():
    print('first start', time.ticks_ms())
    await runloop.sleep_ms(1000)
    print('first end', time.ticks_ms())
async def second():
    print('second start', time.ticks_ms())
    await runloop.sleep_ms(1000)
    print('second end', time.ticks_ms())
runloop.run(first(), second())
''')
print(r['seconds'], r['console'])
# Observed: 2.0 seconds; first start 0, first end 1000,
# second start 1001, second end 2002.
```

**Expected:** Both tasks start before either one-second sleep completes, and total virtual duration is about one second.

**Impact:** Concurrent attachment/drive programs have incorrect timing and paths; monitors, stop tasks, and periodic feedback can be starved. The bundled receiver uses one main coroutine, so existing receiver tests do not detect this.

**Fix:** Implement a cooperative task scheduler with yielding sleep awaitables and wake times, advancing virtual time to the next scheduled event. Do not use a synchronous sleep implementation inside the async sleep shim.

## SIM-05 — Motor Awaitables And `runloop.until` Are Non-Awaitable

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:201-202,290-297,307-308,370`.

Position-move methods return `None`; `runloop.until` is an `_Anything` instance whose call also returns `None`. Valid await-based usage fails immediately, even though these functions are exposed by the fake API.

**Repro:**

```python
r = preview('''
from hub import port
import motor, runloop
async def main():
    await motor.run_to_relative_position(port.C, 90, 180)
    print(motor.relative_position(port.C))
runloop.run(main())
''')
print(r['status'], r['error'])
# error TypeError: 'NoneType' object can't be awaited
```

Replacing the awaited operation with `await runloop.until(lambda: True)` produces the same confirmed error. `run_to_absolute_position` has the same missing return contract.

**Impact:** A custom PID implementation using normal SPIKE async completion cannot be previewed. A motor command can already have changed the model before the await raises, leaving a misleading partial path.

**Fix:** Return completion awaitables from motor operations, preserving the immediate-start behavior needed by existing non-awaited callers. Implement `until` as a predicate-wait awaitable integrated with the scheduler from SIM-04.

## SIM-06 — Per-Motor Drive Commands Do Not Affect The Drive Wheels

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:157-164,282-302`.

Every individual motor operation writes `ph.attach[p]`, including drive ports F/E. Encoder reads for those same ports instead use `ph.travel`. Thus one port has two independent states: writes update the unused attachment, and reads/physics use the wheel. Individual stop commands also leave the chassis drive target untouched.

**Repro 1:**

```python
ph, rt = runtime('''
from hub import port
import motor, time
motor.run(port.F, 360)
time.sleep(1)
print(motor.relative_position(port.F))
''')
print(rt.console, ph.v, ph.attach[5], (ph.x, ph.y, ph.heading))
# Encoder ['0']; wheel speeds [0.0, 0.0]; pose (0.0, 0.0, 0.0).
# Meanwhile the invisible attachment at port 5 reached about 360.18 degrees.
```

**Repro 2:** Pair F/E, command both at 360 deg/s, sleep one second, call `motor.stop(port.F)` and `motor.stop(port.E)`, then sleep another second. Verified result: both actual wheel speeds and targets remain **360**, and the left encoder reads **-656**. Neither stop affects the wheel.

**Impact:** Preview paths for programs controlling wheels individually are wrong, encoder-driven loops can time out, and apparent individual-wheel stops do not stop simulated motion.

**Fix:** Model each physical port once. Route paired and individual operations to the same motor state, applying the configured raw-encoder/forward-motion sign conversion for drive ports.

## SIM-07 — Absolute Target Is Offset By Relative Encoder Reset

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:166-169,290-297`.

`run_to_absolute_position()` simply calls `run_to_relative_position()`. The latter adds `enc_offset`, so resetting the relative encoder incorrectly moves the absolute coordinate frame as well. Direction/wrap options passed in `**k` are also discarded by the forwarding call.

**Repro:**

```python
ph, rt = runtime('''
from hub import port
import motor, time
motor.run_to_relative_position(port.C, 90, 180)
time.sleep(1)
motor.reset_relative_position(port.C, 0)
motor.run_to_absolute_position(port.C, 0, 180)
time.sleep(1)
print(motor.relative_position(port.C))
''')
print(rt.console, ph.attach[2])
# Observed: ['0']; physical position 90.0; target 90.
```

**Expected:** Under this model's initial absolute-zero assumption, the shaft returns from 90° to physical 0°, leaving relative position -90° after the reset. Absolute zero is independent of the relative encoder origin.

**Impact:** Absolute attachment moves can incorrectly do nothing or select a wrong target after homing/reset. The supplied `hub/robot_pid.py:341` already uses this exposed API in `run3()`.

**Fix:** Keep physical absolute angle modulo a revolution separate from resettable relative position, and resolve the requested absolute target using direction/wrap semantics rather than the relative offset.

## SIM-08 — Velocity And Absolute Feedback Are Constant Zero

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:310-311`.

Both methods are unconditional zero-returning lambdas, despite the model having actual velocity and position state. They also do not advance virtual time.

**Repro:**

```python
ph, rt = runtime('''
from hub import port
import motor, time
motor.run(port.C, 180)
time.sleep(0.5)
print(motor.relative_position(port.C),
      motor.velocity(port.C), motor.absolute_position(port.C))
''')
print(rt.console, ph.attach[2])
# Observed: ['90 0 0']; actual attachment position ~90.09, velocity 180.
```

**Impact:** Velocity-based waits, stall detection, and absolute-position control make incorrect decisions. Tight polling of these reads also triggers the nonterminating behavior in SIM-01.

**Fix:** Synchronize and return actual signed motor velocity and wrapped absolute angle for the selected port. Mark finite-target attachment motion complete when it reaches its target rather than treating its retained command velocity as actual velocity.

## SIM-09 — Motor Pair IDs Share One Global Chassis Pair

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:314-330`.

`pair(pr, left, right)` ignores `pr` and overwrites the physics chassis ports. `move_tank` and `stop` also ignore `pr`, while `unpair` is a no-op. The three exposed pair constants therefore do not represent independent pairs.

**Repro:**

```python
ph, rt = runtime('''
from hub import port
import motor_pair, time
motor_pair.pair(motor_pair.PAIR_1, port.F, port.E)
motor_pair.pair(motor_pair.PAIR_2, port.C, port.D)
motor_pair.move_tank(motor_pair.PAIR_2, 300, 300)
time.sleep(1)
motor_pair.stop(motor_pair.PAIR_2)
''')
print(ph.left_port, ph.right_port, ph.y, ph.attach)
# Observed: 2 3 13.472295514512124 {}
```

**Expected:** Pair 2 controls the C/D attachments while the F/E chassis remains stationary. Instead, pairing C/D replaces the chassis ports and moves the robot approximately 13.47 cm.

**Impact:** Multiple-pair programs move the wrong simulated physical components, with misleading chassis paths and encoder readings.

**Fix:** Maintain a pair-ID-to-port mapping independently of the configured chassis drive ports. Resolve pair commands through shared per-port motor state; validate pairing/unpairing semantics.

## SIM-10 — Deceleration Keyword Is Accepted But Ignored

**Severity:** Medium.

**Exact lines:** `app/spike_sim_runtime.py:133-138,182-184,319-321`.

`move_tank()` accepts `deceleration` but only forwards `acceleration`. `_step()` uses that same acceleration value for all speed changes, including slowing and reversing.

**Repro:**

```python
ph, rt = runtime('''
import motor_pair, time
motor_pair.move_tank(0, 360, 360, acceleration=10000)
time.sleep(0.1)
motor_pair.move_tank(0, 0, 0, acceleration=10000, deceleration=1)
time.sleep(0.1)
''')
print(ph.v, ph.accel)
# Observed: [0.0, 0.0], [10000.0, 10000.0].
```

**Expected:** At 1 deg/s² deceleration, a wheel starting at 360 deg/s remains close to 359.9 deg/s after 100 ms, rather than stopping in about 36 ms.

**Impact:** Braking distances, reversals, and PID overshoot can differ substantially from the requested motor profile. This is distinct from the documented idealized/no-slip model: an exposed numeric control parameter is discarded entirely.

**Fix:** Store acceleration and deceleration separately and choose the correct rate for speeding up, slowing down, and reversing. Keep explicit stop-mode braking behavior separate from move-command ramping.

## SIM-11 — Configuration Failure Still Reports A Running Simulator

**Severity:** Medium.

**Exact lines:** `app/simulator.py:55-60`. Contrast `app/robot_connection.py:308-310,383-387`, where `configure()` returns a Boolean and the real connection checks it.

The simulator sets `connected=True`, ignores a false result from `configure()`, and announces `Simulator running.`. This breaks the advertised shared ReceiverClient handshake semantics.

**Executable fault-injection repro:** This only drops a local simulated configuration packet.

```python
import asyncio
from app.settings import Settings
from app.simulator import SimulatedRobot

async def main():
    s = Settings()
    s.cal['MAX_DRIVE_PCT'] = 10  # Requested cap: 110 deg/s.
    robot = SimulatedRobot(s)
    original_deliver = robot.runtime.tunnel.deliver
    robot.runtime.tunnel.deliver = (
        lambda b: None if b.startswith(b'C ') else original_deliver(b)
    )
    progress = []
    try:
        await robot.connect(progress.append)
        await robot.drive(440, 440, 10000)
        await asyncio.sleep(0.08)
        print(robot.connected, progress[-1], robot.physics.target)
    finally:
        await robot.close()

asyncio.run(main())
# Observed after the configuration timeout:
# True Simulator running. [440.0, 440.0]
```

**Impact:** The simulator can run with receiver defaults instead of requested settings while reporting success. Tests using it can therefore pass a failed initialization path that a real robot connection rejects.

**Fix:** Check the acknowledgment, raise on failure, and only expose a fully connected state after successful configuration. Ensure failed startup tears down the worker.

## SIM-12 — A Closed Instance Cannot Reconnect Cleanly

**Severity:** Low. The current controller normally constructs a fresh instance for each connection (`app/controller.py:153`), limiting normal UI reachability.

**Exact lines:** `app/simulator.py:28-31,50-59,77-86`.

`close()` permanently sets `clock.stopped=True`. `connect()` reuses this clock/runtime and never clears `ready`; it can consume the old READY state before its new worker immediately exits through `SimStop`. Repeated `connect()` calls also lack an active-thread guard.

**Repro:**

```python
import asyncio
from app.settings import Settings
from app.simulator import SimulatedRobot

async def main():
    robot = SimulatedRobot(Settings())
    await robot.connect()
    await robot.close()
    try:
        await robot.connect()
        await asyncio.sleep(0.05)
        print(robot.connected, robot.thread.is_alive(),
              robot.ready.is_set(), robot.clock.stopped)
    finally:
        await robot.close()

asyncio.run(main())
# Observed: True False True True.
```

The observed run announced a successful reconnection with a dead thread. Depending on scheduling, `_send_text()` can instead fail because the new worker has already exited; neither outcome is a usable reconnection.

**Repeated-start confirmation:** Calling `connect()` twice without closing, retaining each `robot.thread` reference, produced two distinct threads that were both alive after 50 ms. Both were stopped and joined during reproduction cleanup.

**Impact:** Reuse/retry through this class leaves misleading connected state or fails immediately. Overlapping connects can start multiple receivers against the same runtime and physics object.

**Fix:** Either explicitly enforce a one-shot lifecycle or reconstruct/reset runtime, clock, readiness, and acknowledgment state before restart. Serialize connection transitions and refuse a second start while the existing worker is active.

## Priorities

1. Isolate preview execution in a terminable worker and bound both clock advancement and final integration (SIM-01/02/03).
2. Implement proper scheduler/awaitable contracts (SIM-04/05).
3. Unify physical motor state and correct feedback/pair/target/ramp semantics (SIM-06 through SIM-10).
4. Align live-simulator connection acknowledgment and lifecycle with the real client (SIM-11/12).
