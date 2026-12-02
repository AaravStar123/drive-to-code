# Agent 12 — PID Functions and Test Coverage

## Scope and Validation

- Repository: `/Users/NotSmartMan/drive-to-code` (the supplied `drive-to-code hub/robot_pid.py` path resolves to this repository's `hub/robot_pid.py`).
- Reviewed `hub/robot_pid.py`, its original backup, README contracts, PID/export tests, and the settings/recorder/runtime integrations needed to reproduce failures.
- `hub/robot_pid.py` and `hub/original_backup/robot_pid_ORIGINAL.py` are byte-identical: SHA-256 `350ce25938aa543b5029c48685f2d12322d041698df548007ac3247056e269e6`. PID-local defects below are inherited, not modifications introduced by the recorder. References to PID lines apply to both copies.
- Executed `.venv/bin/python -B -m pytest tests/test_pid_conversion.py tests/test_codegen.py -q -p no:cacheprovider`: **20 passed in 0.22 s**.
- All seven findings below were reproduced offline using the existing runtime and/or recorder. No physical-hub behavior is claimed. Only this report was edited; no source or test files were edited and no agents were spawned.

## Findings

### PID-01 — High: Configured Drive Ports Disagree With the Exported PID and Arc Encoder

**Exact locations:** `hub/robot_pid.py:41`, `146-147`, `162-164`; `app/code_generator.py:40-46`, `261-263`, `277-278`. Configuration is accepted by `app/settings.py:128-143`, `163-168` and applied to the receiver by `app/robot_connection.py:239-252`.

**Reproduction:** Set the drive ports to A/B through `Settings.validated_update`, then export a 10/4 cm right arc at 20%, ending at 30°. The output still pairs F/E, but the added arc helper measures A/B:

```python
drive.pair(drive.PAIR_1, port.F, port.E)
# Inside generated gyroArc:
p = port.A if leftCm >= rightCm else port.B
```

The export has **no warnings**. Its offline preview times out at 5 seconds after reaching `(3.16, 40.46, 5.69)` instead of completing the short arc. The helper's selected encoder never advances because it is not one of the paired motors. Straight-only output also continues to address F/E, despite the configured receiver addressing A/B; the simulator's `pair()` reassigns its modeled physical ports (`app/spike_sim_runtime.py:316-317`), which can hide that mismatch for straights.

**Impact:** A documented settings workflow—README `365` even recommends changing the ports—produces exports that operate the wrong motors or never finish an arc. If motors remain connected on the hard-coded ports, they can remain commanded indefinitely.

**Fix:** Establish one explicit drive-port contract for receiver, PID pairing, distance measurement, and generated arcs. If the PID must remain immutable, validate its wiring against settings and reject mismatched exports with an actionable error. Any supported export-only remapping must cover both pairing and encoder references and be reported.

**Coverage gap:** `tests/test_receiver.py:99-103` verifies receiver templating alone. `tests/test_codegen.py:125-138` actually asserts the hard-coded F/E pair survives export. No test combines non-default ports with a full PID replay.

### PID-02 — High: Stalled Drive/Turn Functions Have No Exit or Motor Cleanup

**Exact locations:** `hub/robot_pid.py:109-117`, `125-136`, `146-152`, `162-170`; the generated arc has the same issue at `app/code_generator.py:43-53`.

**Reproduction:** Execute an ordinary generated forward drive, slow forward drive, or pivot with the simulator's physical integration held stationary (`physics._step = lambda dt: None`). Give the **test harness**, not the program, a five-second execution limit. All three calls remain in their inner loops until the harness interrupts them:

| Exported Movement | Result | Last Command Still Applied |
|---|---|---|
| `gyroDrive(10, 20, 0)` | Harness timeout | `[220, 220]` deg/s |
| `gyroDriveSlow(10, 20, 0)` | Harness timeout | `[220, 220]` deg/s |
| `doubleTurn(90, right, 20)` | Harness timeout | `[220, -220]` deg/s |

Encoders remain `[0, 0]`. The turn's outer `range(3)` does not bound its inner `while True`. There is no elapsed-time/progress condition, and each `drive.stop()` lies after the non-terminating loop.

**Impact:** A blocked wheel/robot or sensor that stops changing prevents every later route action and keeps the motors commanded. This is distinct from yaw wrapping. The README's communications watchdog belongs to `receiver.py` (`README.md:308-313`), which is not included in an exported autonomous program; it cannot terminate these PID loops.

**Fix:** Add bounded elapsed-time and no-progress checks to autonomous movements, return or raise a specific motion failure, and stop the pair in a `finally` cleanup. Propagate that failure to abort the generated route. If preserving the input PID is mandatory, expose an explicitly selected bounded adapter/export variant rather than silently changing it.

**Coverage gap:** `tests/test_pid_conversion.py:81-83` only verifies the simulator's external time limit on a synthetic sleep loop. It does not test a PID stall or require a motor stop after failure.

### PID-03 — Medium: Legitimate Long Attachment Moves Are Truncated and the Route Continues

**Exact locations:** `hub/robot_pid.py:187-190`, `207-219`; `app/code_generator.py:158-162`.

**Reproduction:** With default settings, use `VirtualHub` to record attachment C running at 400 deg/s from 0.5 to 5.0 seconds, followed by a one-second forward movement. The recorder correctly produces an attachment target of **1800° at 40%**. Export and preview it.

Observed result:

```text
warnings: []
status: finished
console: attachment timed out at 1200 target was 1800
final attachment C: 1201
final robot position: (0.0, 10.35, 0.0)
```

`attachmentTo` always defaults to a 3000 ms timeout, although the valid commanded movement needs 4500 ms even without acceleration. It returns `False` on timeout, but generated code discards that return value and executes the following drive. The same propagation defect occurs on an actual attachment stall.

**Impact:** Recorded movements lasting longer than three seconds cannot replay faithfully at their recorded speed. The preview labels a partially executed route `finished`; subsequent robot motion runs with the attachment in the wrong position. This is not the README's documented serialization of overlapping attachment/drive movements: the reproduction uses strictly sequential actions.

**Fix:** Derive a bounded timeout from remaining angular travel and requested velocity, with appropriate startup margin, or pass an explicit adequate timeout from generated code. Check `attachmentTo`'s result and abort/report failure before continuing. Do not report successful completion merely because the Python function returned normally.

**Coverage gap:** `tests/test_pid_conversion.py:111-129` covers only short, unobstructed attachment actions. `tests/test_codegen.py:106-117` checks call/reset syntax but not failures or duration.

### PID-04 — Medium: Slow Approach Accelerates Low-Speed Routes

**Exact locations:** `hub/robot_pid.py:155-165` (especially `159-160`); low-speed manual commands are supported by `app/controller.py:54-60` and `README.md:138-139`.

**Reproduction:** Export a 10 cm forward move at 5% with `slow=True` and capture `RobotPhysics.set_tank` calls. Initially both wheels are commanded at **55 deg/s**. At approximately **7.003 cm**, both commands increase to **120 deg/s**. At 10%, the commands rise from 110 to 120 deg/s. A reverse move at 5% similarly changes from -55 to -120 deg/s.

**Cause:** `MIN_SLOW_DEG` is applied without bounding it by the original speed. With default `MAX_DEG`, every base speed below about 10.91% is lower than the supposed slow-phase minimum. Lowering `MAX_DRIVE_PCT` can also make this floor exceed the configured base-speed ceiling.

**Impact:** Selecting the documented slow-approach option accelerates the final approach precisely when the operator expects more precision, in both directions.

**Fix:** Keep the slow-phase magnitude at or below the commanded base magnitude. If a requested speed is below the hardware's sustainable minimum, validate/report that incompatibility instead of silently accelerating. Handle zero speed separately.

**Coverage gap:** `tests/test_codegen.py:63-65` only checks that the slow function's name is emitted. No existing replay test executes `gyroDriveSlow`.

### PID-05 — Medium: Positive Precision Turns Exceed Their Requested Speed

**Exact locations:** `hub/robot_pid.py:56-62`, `108-115` (also affects `singleTurn` at `124-134`); recording source is `app/controller.py:54-59`; export is `app/code_generator.py:145`.

**Reproduction:** `keys_to_command({'d', 'shift'}, 10, settings)` returns a positive 2% pivot, wheel speeds **22/-22 deg/s**. Export that same pivot with a 30° target. Every captured turn command is **50/-50 deg/s**, with no export warning.

**Cause:** `limitTurnSpeed` first caps to `maxDeg`, then raises the magnitude to `MIN_TURN_DEG`, undoing the cap whenever the maximum is below the minimum. This happens with valid **positive** speeds from the normal precision-mode workflow.

**Impact:** Low-speed recorded pivots replay more than twice as fast in this example; reducing a pivot's requested speed below 4.55% has no further effect with the shipped tuning.

**Fix:** Resolve minimum/maximum incompatibility explicitly: preserve the requested maximum, or reject/report speeds below the calibrated turn minimum. Cover positive small speeds and zero separately.

**Coverage gap / known-issue distinction:** README `348-349` documents **negative** turn-speed misbehavior and says generated turns are positive. That does not cover this positive-speed failure. The test suite has no test of `limitTurnSpeed`'s bounds or a low-speed recorded pivot replay.

### PID-06 — Medium: Export Rounding Creates Zero Arguments That Break PID Preconditions

**Exact locations:** `app/route_model.py:202-213`; `app/code_generator.py:67-71`, `121-132`; `hub/robot_pid.py:143-151`, `163-164`.

**Reproduction:** Both of these edits pass `Route.update` and export without warnings:

| Accepted Edit | Emitted Call | Offline Result |
|---|---|---|
| Distance `0.01`, slow approach enabled | `gyroDriveSlow(0, 20, 0)` | `ZeroDivisionError: division by zero` |
| Speed `0.1`, distance 10 cm | `gyroDrive(10, 0, 0)` | Harness timeout, robot remains stationary |

The generator checks nonzero distance **before** rounding it to one decimal place, and formats speeds with zero decimal places. The route model accepts arbitrary positive fractional speeds. The editor's Apply handler (`app/web/app.js:269-278`) sends numeric values directly, without checking the number inputs' validity; route JSON also accepts these values.

**Impact:** Accepted route edits can crash or hang the exported program despite passing compilation and generating no warning. The zero-distance slow call divides by zero; zero-speed straight driving never advances the encoder. Actual zero distances are skipped, but positive values rounded to zero escape that guard.

**Fix:** Validate the final emitted values, preserve supported precision, or reject movements below the representable distance/speed resolution. Independently make PID functions handle nonpositive distance and zero speed deliberately before resetting encoders or entering a loop.

**Coverage gap:** `tests/test_codegen.py:58-65` exercises negative-distance normalization and normal slow-call formatting, not quantization boundaries. Existing replay tests use positive integer speeds and substantial distances.

### PID-07 — Medium: Attachment Speed Calibration Is Ignored by Exported PID Calls

**Exact locations:** `app/controller.py:69-72`; `app/settings.py:13-16`, `51-55`, `81`; `app/code_generator.py:192-211`; `hub/robot_pid.py:32`, `213-217`.

**Reproduction:** Set `attachments.att_max_deg` to **500** through `validated_update`, keep attachment speed at 40%, and record C moving for one second using the actual `keys_to_attachments({'e'}, settings)` velocity. The recording reaches 200°. The exported `attachmentTo(port.C, 200, 40)` invokes `motor.run_to_relative_position` with velocity **400**, not the recorded **200 deg/s**. `calibration_mismatches(settings, pid_source)` returns `{}` and export warnings are empty.

**Cause:** Manual attachment control uses `attachments.att_max_deg`; the PID uses `ATT_MAX_DEG`. `ATT_MAX_DEG` is absent from `CALIBRATION_KEYS`, so the export patcher and mismatch detector do not connect these two values. The UI exposes the setting (`app/web/app.js:409`), and its range explicitly permits this value.

**Impact:** After a supported settings change, the attachment can replay at a different speed from recording, without the calibration change report promised by `README.md:253-255`. Replacing the PID with one whose `ATT_MAX_DEG` differs creates the same disagreement in the opposite direction.

**Fix:** Make attachment speed scale a shared calibration value, or explicitly map `attachments.att_max_deg` to the exported `ATT_MAX_DEG` with a change report and mismatch indication. Use the same source when loading calibration from the PID.

**Coverage gap:** Attachment round-trip tests run only with the shared default value of 1000; calibration export coverage at `tests/test_codegen.py:141-148` changes only `DEG_PER_CM`.

## Reproducible Offline Script

Run from the repository root with `.venv/bin/python -B -` and provide the following script on stdin. It neither writes application files nor contacts a hub. Timeouts below are deliberate harness limits to make non-termination reproducible.

```python
import copy
from pathlib import Path

from app.code_generator import build_program
from app.controller import keys_to_attachments, keys_to_command
from app.route_model import Movement, Route
from app.settings import DEFAULTS, Settings, calibration_mismatches
from app.spike_sim_runtime import (
    RobotPhysics, SimTimeout, SpikeRuntime, VirtualClock, simulate_program,
)
from tests.virtual_hub import VirtualHub

pid = Path('hub/robot_pid.py').read_text()

def settings():
    s = Settings()
    s.data = copy.deepcopy(DEFAULTS)
    return s

def route(*movements):
    r = Route('PID audit')
    for movement in movements:
        r.add(movement)
    return r

def compact(result):
    return {key: value for key, value in result.items() if key != 'trace'}

def wheel_commands(program):
    ph = RobotPhysics()
    rt = SpikeRuntime(ph, VirtualClock(limit_s=30))
    commands = []
    original = ph.set_tank
    def capture(left, right, accel):
        commands.append((left, right))
        original(left, right, accel)
    ph.set_tank = capture
    rt.run_source(program)
    return sorted(set(commands))

# PID-01: configured arc encoder is not one of the actual paired ports.
s = settings()
s.validated_update({'hub': {'left_port': 'A', 'right_port': 'B'}})
r = route(Movement(type='arc_fwd_right', distance_cm=10, right_cm=4,
                   target_heading=30, end_heading=30, speed=20))
b = build_program(pid, r, s)
print('PID-01', b.warnings, compact(simulate_program(b.text, s, limit_s=5)))

# PID-02: frozen physical motion models a blocked robot, not a stalled clock.
for movement in (
    Movement(type='forward', distance_cm=10, speed=20),
    Movement(type='forward', distance_cm=10, speed=20, slow=True),
    Movement(type='pivot_right', target_heading=90, end_heading=90, speed=20),
):
    ph = RobotPhysics()
    ph._step = lambda dt: None
    rt = SpikeRuntime(ph, VirtualClock(limit_s=5))
    try:
        rt.run_source(build_program(pid, route(movement), settings()).text)
    except SimTimeout:
        print('PID-02', movement.type, movement.slow, ph.target, ph.travel)

# PID-03: a real recorder round trip with a >3 second attachment operation.
s = settings()
h = VirtualHub(s)
h.config(0)
h.at(0.2, 'Y 900\n')
h.hold_attachment(0.5, 5.0, 0, 400, 40)
h.hold(6.0, 7.0, 'forward', 220, 220, 20)
h.run(8.0)
r, _ = h.record_route(start_after=0.3)
b = build_program(pid, r, s)
print('PID-03', [(m.type, m.position) for m in r.movements], b.warnings,
      compact(simulate_program(b.text + '\nprint(motor.relative_position(port.C))\n', s)))

# PID-04: the two phases of low-speed slow approach command increasing speeds.
for kind, speed in [('forward', 5), ('forward', 10), ('reverse', 5)]:
    r = route(Movement(type=kind, distance_cm=10, speed=speed, slow=True))
    print('PID-04', kind, speed, wheel_commands(build_program(pid, r, settings()).text))

# PID-05: normal Shift+D control creates a positive turn speed below the floor.
s = settings()
kind, left, right, speed = keys_to_command({'d', 'shift'}, 10, s)
r = route(Movement(type=kind, target_heading=30, end_heading=30, speed=speed))
print('PID-05', 'recorded', (left, right), 'pct', speed,
      'replayed', wheel_commands(build_program(pid, r, s).text))

# PID-06: accepted nonzero edits become zero after generation.
for change in ({'distance_cm': 0.01, 'slow': True}, {'speed': 0.1}):
    s = settings()
    r = route(Movement(type='forward', distance_cm=10, speed=20))
    r.update(0, change, max_speed=s.max_speed_pct())
    b = build_program(pid, r, s)
    print('PID-06', change, b.warnings, compact(simulate_program(b.text, s, limit_s=3)))

# PID-07: actual manual attachment speed and PID motor argument disagree.
s = settings()
s.validated_update({'attachments': {'att_max_deg': 500}})
velocity = keys_to_attachments({'e'}, s)[0]
h = VirtualHub(s)
h.config(0)
h.at(0.2, 'Y 900\n')
h.hold_attachment(0.5, 1.5, 0, velocity, 40)
h.run(2.0)
r, _ = h.record_route(start_after=0.3)
rt = SpikeRuntime(RobotPhysics(), VirtualClock(limit_s=5))
original = rt.modules['motor'].run_to_relative_position
commands = []
def capture_attachment(port, position, velocity, **kwargs):
    commands.append((port, position, velocity))
    return original(port, position, velocity, **kwargs)
rt.modules['motor'].run_to_relative_position = capture_attachment
rt.run_source(build_program(pid, r, s).text)
print('PID-07', 'manual', velocity, 'replay', commands,
      'mismatches', calibration_mismatches(s, pid))
```

## Already Documented — Not New Findings

| Limitation | README Lines | Treatment |
|---|---|---|
| `getYaw`/PID/turn error does not handle ±180° wrapping | `334-339` | Known; not counted again. Tests explicitly cover generator warnings at `tests/test_codegen.py:68-82`. |
| No settling pause between generated movements; optional `codegen.settle_ms` workaround | `340-344` | Known; not counted again. Existing tests at `tests/test_pid_conversion.py:30-57` demonstrate both behaviors. |
| Existing mission speeds 80/100 are capped at `MAX_DRIVE_PCT` | `345-347` | Documented intentional behavior, not a defect. |
| Negative turn speed confuses `limitTurnSpeed` | `348-349` | Known; excluded. PID-05 concerns reachable positive precision speeds. |
| No physical-hub/Windows validation; simulator assumptions | `326-330`, `351-352` | Validation boundary, not a newly discovered failure. |
| New arc helper, serialized simultaneous attachment/drive actions, slow approach is opt-in | `353-356` | Known. None explains the sequential long-attachment timeout, port mismatch, or accelerating slow approach above. |

## Coverage Assessment

The passing PID/export tests establish nominal round trips with default wiring, normal integer speeds, short attachment moves, and ideal sensors. They do not establish bounded failure behavior, low-speed limits, duration-aware attachments, alternate calibration/ports, or safe export quantization. The test suite's single slow-approach assertion is a generated-string assertion, and its timeout test checks the simulator watchdog rather than any autonomous PID timeout. These omissions account for the concrete failures above despite a green baseline.
