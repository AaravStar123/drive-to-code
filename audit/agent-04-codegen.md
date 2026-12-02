# Code Generator Audit

Scope: `app/code_generator.py`, checked against the execution contracts in `hub/robot_pid.py` and the relevant settings, route-model, recorder, controller, and simulator callers. Production files were not modified. All reproductions were offline; no hardware was contacted.

## Summary

**13 confirmed finding groups: 7 High, 6 Medium.** The highest-impact failures are lost arc winding, inconsistent drive-port overrides, unintended execution of the original mission, executable route metadata, and generated programs that hang, recurse, or continue after incomplete attachment movements.

Existing tests passed:

```sh
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_codegen.py tests/test_pid_conversion.py
# 20 passed in 0.20s
```

Additional in-memory reproductions below exposed cases those tests do not cover. Physics results establish reproducibility in the project's simulator, not measurements of real hardware. Source transformations, emitted calls, symbol collisions, and PID contract violations are independently visible in the source.

### Common Reproduction Setup

Run from the repository root with `.venv/bin/python`. These helpers do not save settings or routes:

```python
from pathlib import Path
from app.code_generator import (
    build_program, generate_route_code, patch_constants,
    disable_top_level_calls,
)
from app.settings import Settings
from app.route_model import Movement, Route
from app.spike_sim_runtime import simulate_program

PID = Path("hub/robot_pid.py").read_text()

def fresh():
    return Settings(Path("/__codegen_audit_missing_config__.json"))

def route(*moves, name="audit"):
    r = Route(name)
    r.movements = list(moves)
    return r

def replay(source, settings, limit=15):
    result = simulate_program(source, settings, limit_s=limit)
    return {k: v for k, v in result.items() if k != "trace"}
```

## CG-01 — Generated Names Collide With Each Other, Imports, and Builtins

**Severity: High**

**Locations:** `app/code_generator.py:84-91, 229-237, 255-260, 277-284`; validation entry point `app/settings.py:163-170`.

**Trigger/reproduction:** Each of these names is accepted by `Settings.validated_update`:

```python
for name in ("main", "gyroArc", "time", "port", "drive", "int"):
    s = fresh()
    s.validated_update({"codegen": {"function_name": name}})
    movement = (
        Movement(type="arc_fwd_right", distance_cm=10, right_cm=4,
                 target_heading=30, end_heading=30)
        if name == "gyroArc"
        else Movement(type="forward", distance_cm=1)
    )
    print(name, replay(build_program(PID, route(movement), s).text, s))
```

Observed failures:

| Setting | Result |
|---|---|
| `main` | Wrapper overwrites the route and calls itself: `RecursionError`. |
| `gyroArc` with an arc | Route overwrites the generated helper: `TypeError: gyroArc() takes 0 positional arguments but 4 were given`. |
| `time` | Shadows the imported module: `AttributeError: 'function' object has no attribute 'sleep_ms'`. |
| `port` | Shadows the imported namespace: missing attribute `F`. |
| `drive` | Shadows the imported motor-pair module: missing attribute `move_tank`. |
| `int` | Shadows the builtin used by PID functions: zero-argument route is called with one argument. |

`defined_names` excludes imports, tuple targets, and names used only as builtins. The three generated names are selected independently from the original source; none is reserved for the others. Fallback suffixes are also tried only once: adding both `def recorded_run(): pass` and `def recorded_run_generated(): return 42` to the PID source produces **two** `recorded_run_generated` definitions in the export. The original fallback-name function is overwritten. The same issue applies to `recorded_main` and `gyroArcRecorded` fallbacks.

Related invalid-name case: `function_name="class"` passes `isidentifier()`, but `build_program` raises `SyntaxError` at the generated definition. The route-only generator returns this invalid Python without compiling it.

**Impact:** Ordinary configuration changes make exports unusable or silently replace user functions. The full-program syntax check does not detect runtime name collisions.

**Fix direction:** Allocate route, helper, and entry-point names together from one occupied-symbol set; include imports and destructured/annotated bindings, protect referenced builtins, and loop until the chosen name is unused. Validate identifiers against Python keywords before generating either export form.

## CG-02 — Arc Helper Discards Recorded Winding and Chooses the Shortest Sweep

**Severity: High**

**Locations:** `app/code_generator.py:38-39, 48-50, 102, 147-157`; continuous-heading contract `app/route_model.py:50-53`; recorded arc construction `app/recorder.py:263-275`.

The route retains continuous start/end headings, but generation passes only the normalized endpoint. The helper then forces `(target - start)` into `[-180, 180)`. A clockwise arc longer than 180 degrees becomes a counterclockwise requested sweep; a full circle becomes a requested zero-heading-change drive. Exactly positive 180 degrees also becomes negative 180 degrees.

**Executed normal-recording reproduction:**

```python
from tests.virtual_hub import VirtualHub

s = fresh()
hub = VirtualHub(s)
hub.config(0)
v = s.pct_to_dps(30)
hub.hold(0.5, 7.5, "arc_fwd_right", v, int(v * 0.4), 30)
hub.run(9)
r, _ = hub.record_route()
export = build_program(PID, r, s)
print([(m.distance_cm, m.right_cm, m.start_heading,
        m.end_heading, m.target_heading) for m in r.movements])
print(hub.physics.x, hub.physics.y, hub.physics.heading)
print(export.warnings)
print(replay(export.text, s, 20))
```

Observed:

- Recorded arc: left `118.7 cm`, right `48.3 cm`, heading `0 -> 360.4`, target `360`.
- Recorded end pose: approximately `(0.017, 1.410, 360.390)`.
- Generated replay: **`(13.9, 117.34, 6.94)`**, status `finished`.
- Export warnings: **`[]`**.

**Impact:** A route produced by ordinary driving changes from a near-complete circle into approximately 117 cm of forward travel. The helper's wrapped feedback fights the wheel ratio because the intended sweep was discarded.

**Fix direction:** Preserve and pass the signed continuous arc sweep (including full revolutions), then interpolate that sweep against encoder progress. Do not infer winding solely from two wrapped headings. Add round-trip cases for positive/negative sweeps above 180 degrees and complete revolutions.

## CG-03 — Drive-Port Overrides Are Applied to the Helper but Not the PID Program

**Severity: High**

**Locations:** `app/code_generator.py:89-90, 192-211, 261-262, 277-278`; PID wiring/encoder contracts `hub/robot_pid.py:41, 146-147, 162-164`.

**Trigger/reproduction:**

```python
s = fresh()
s.validated_update({"hub": {"left_port": "A", "right_port": "B"}})
r = route(Movement(type="arc_fwd_right", distance_cm=10, right_cm=4,
                   target_heading=30, end_heading=30))
export = build_program(PID, r, s)
print(replay(export.text, s, 3))
```

The same export contains:

```python
drive.pair(drive.PAIR_1, port.F, port.E)
# Inside generated gyroArc:
p = port.A if leftCm >= rightCm else port.B
```

`gyroDrive` and `gyroDriveSlow` also still reset/read `port.F`. The export report mentions only disabling `run5`; it does not identify the mismatch.

Observed arc replay timed out after 3 seconds at `(2.82, 30.15, 5.69)`: F/E were being driven while the helper waited for the stationary A encoder to reach its distance.

**Impact:** Manual recording and autonomous replay can use different motors. Arcs can drive indefinitely waiting on the wrong encoder; straight exports ignore the configured wiring too. Swapping E/F also changes left/right semantics while the PID pairing remains unchanged.

**Fix direction:** Validate the PID's drive-pair/encoder wiring against the configured ports before export. Either reject a mismatch with a precise diagnostic or consistently remap the exported copy's drive wiring and encoder references, with all changes reported.

## CG-04 — Startup-Call Disabling Misses Common Ways of Starting a Mission

**Severity: High**

**Locations:** `app/code_generator.py:214-226, 262-263, 284`; original startup `hub/robot_pid.py:362`.

The transformer only recognizes a bare top-level expression whose callee is a directly defined function name. It does not inspect calls inside a module-level `if`, assignment, wrapper call, or alias.

**Executed full-program reproduction:** Replace the final `run5()` in the real PID source with either of these valid forms:

```python
legacy_result = run5()
```

```python
if __name__ == "__main__":
    run5()
```

Then:

```python
s = fresh()
src = PID.rsplit("run5()", 1)[0] + "legacy_result = run5()\n"
export = build_program(src, route(), s)
print(export.report)
print(replay(export.text, s))
```

Both variants yielded report **`[]`** and replay status `finished`, but an **empty generated route moved to `(-28.27, -113.21, 0.06)`** by executing the old mission first.

Additional miniature-source reproductions confirmed that `go = run5; go()` and `print(run5())` also remain executable. A `runloop.run(main())` style startup is likewise outside the detected expression shape.

**Impact:** Running an export can execute an unrelated original mission before the requested route, contradicting the generated file's run-once behavior and its change report.

**Fix direction:** Analyze module initialization statements and supported entry-point patterns, rather than only bare call expressions. Remove designated mission entry points while preserving setup; explicitly reject unresolved startup forms instead of silently shipping a second mission.

## CG-05 — Constant Patching Can Change the Wrong Text or Corrupt Valid Python

**Severity: Medium**

**Locations:** `app/code_generator.py:189, 192-210`; constant discovery `app/settings.py:182-194`.

The old value is obtained from AST assignments, but replacement uses the first matching physical line anywhere in the text. The regex does not identify the assignment whose value was read and does not respect statement/value boundaries.

**Executed reproductions:**

```python
s = fresh()
s.cal["DEG_PER_CM"] = 19.4
cases = {
    "duplicate": "DEG_PER_CM = 18.95\nDEG_PER_CM = 20\n",
    "string": 'DOC = """\nDEG_PER_CM = 99\n"""\nDEG_PER_CM = 18.95\n',
    "multiline": "DEG_PER_CM = (18.95\n)\n",
    "semicolon": "DEG_PER_CM = 18.95; KEEP = 42\n",
}
for label, source in cases.items():
    patched, report = patch_constants(source, s)
    print(label, repr(patched), report)
```

| Input | Confirmed outcome |
|---|---|
| Duplicate assignments | Rewrites the first value to `19.4`; final effective value stays `20`. Report incorrectly claims `20 -> 19.4`. |
| Assignment-looking text inside a triple-quoted string | Rewrites the string; actual constant stays `18.95`. Report claims successful calibration override. |
| Multiline parenthesized literal | Replaces only its first line, leaving `)` behind; `SyntaxError: unmatched ')'`. |
| Semicolon followed by another assignment | Deletes `KEEP = 42` as part of the matched RHS. |

Also confirmed: `DEG_PER_CM = 18 + 0.95` receives no override and no report because literal-only discovery skips it. This needs an explicit unsupported-override diagnostic rather than silent divergence.

**Impact:** Distance/speed calibration can remain stale despite a success report. Otherwise valid PID files become invalid or lose unrelated initialization, so an export either fails or drives with unintended constants.

**Fix direction:** Use AST/token source spans for the actual assignment value, handle effective repeated assignments explicitly, and preserve neighboring statements and strings. Verify that each requested override was applied to the effective binding; report/reject unsupported computed definitions.

## CG-06 — Call Removal Also Deletes Required Initialization and Neighboring Statements

**Severity: Medium**

**Locations:** `app/code_generator.py:217, 220-225`.

There are two independently reproduced collateral-deletion cases in this transformer:

1. **It treats every direct call to a locally defined function as a mission start.** A valid PID module with `def setup(): ...` followed by `setup()` loses that setup. An offline miniature PID contract that initializes `ready` in `setup` and reads it in `gyroDrive` exported successfully, reported `disabled top-level call ... setup()`, then failed with `NameError: name 'ready' is not defined`. The same transformation would remove motor pairing performed by a setup function.
2. **It comments entire lines rather than the selected statement.** `run5(); KEEP = 42` loses both statements. With the real PID source, move `MAX_DEG = 1100` from line 14 to `run5(); MAX_DEG = 1100` on the final line. The exported route fails with `NameError: name 'MAX_DEG' is not defined`, while the report says only the `run5()` call was disabled.

Minimal second-case reproduction:

```python
source = "def run5(): pass\nrun5(); KEEP = 42\n"
patched, report = disable_top_level_calls(source)
namespace = {}
exec(patched, namespace)
assert "KEEP" not in namespace
```

**Impact:** The exporter changes more of the PID module than its report says and can remove necessary initialization from a valid program.

**Fix direction:** Distinguish designated mission entry points from setup. Perform statement-span edits that preserve other semicolon-separated statements and maintain syntactically valid enclosing suites; report the exact removed statements.

## CG-07 — Validation Before Rounding Allows Zero-Speed Loops and Zero-Distance Division

**Severity: High**

**Locations:** `app/code_generator.py:67-71, 103-106, 122-124, 131-132, 148-155`; accepted editing inputs `app/route_model.py:202-213`; PID loops `hub/robot_pid.py:141-152, 155-170`.

The generator tests the original positive distance but emits one decimal place, and emits speed with zero decimal places. It never validates the resulting call arguments.

**Executed reproductions:**

```python
s = fresh()
for speed in (0, 0.1, 0.49):
    r = route(Movement(type="forward", distance_cm=5, speed=speed))
    export = build_program(PID, r, s)
    print(generate_route_code(r, s).code, export.warnings)
    print(replay(export.text, s, 1))

r = route(Movement(type="forward", distance_cm=0.01, speed=25, slow=True))
print(replay(build_program(PID, r, s).text, s))
```

Observed:

- Speeds `0`, `0.1`, and `0.49` all emit `gyroDrive(5, 0, 0)` with **no warning**. All three simulations timed out without moving. The real PID's encoder loop has no timeout.
- Positive `distance_cm=0.01` emits `gyroDriveSlow(0, 25, 0)` and raises **`ZeroDivisionError`** in the PID's progress calculation.
- Fractional positive speeds and short positive distances are accepted by `Route.update`; this does not require a malformed route file. Zero speed is also accepted by `Movement`/loaded route construction.

**Impact:** Valid edits create programs that never finish or fail immediately. Small nonzero arc distances can likewise round away after passing the pre-rounding check.

**Fix direction:** Validate the exact numeric literals to be emitted. Preserve sufficient precision or reject distances/speeds below the supported executable minimum. Enforce positive finite magnitudes and function-specific bounds at the export boundary, including imported routes.

## CG-08 — Attachment Replay Times Out at Three Seconds and Continues as if It Succeeded

**Severity: High**

**Locations:** `app/code_generator.py:158-162`; PID contract `hub/robot_pid.py:187-210, 213-220`.

The generated call supplies only `(port, position, speed)`, so every attachment movement inherits `timeout=3000`. `attachmentTo` returns `False` on timeout or stall, but the generated route discards the result and starts the next movement.

**Executed reproduction:**

```python
s = fresh()
r = route(
    Movement(type="attachment", port="C", position=2000,
             speed=40, duration_s=5),
    Movement(type="forward", distance_cm=5),
)
source = build_program(PID, r, s).text
print(replay(source + "\nprint(motor.relative_position(port.C))\n", s))
```

Observed status **`finished`**, console `attachment timed out at 1200 target was 2000`, final attachment position **1201** instead of 2000, and chassis final position **`(0.0, 5.21, 0.0)`**. The route drove forward after the incomplete attachment move.

At the default `ATT_MAX_DEG=1000` and speed 40%, the intended travel needs about five seconds even without acceleration. The recorder permits such a held attachment movement and stores its duration; the generator does not use it.

**Impact:** Long recorded attachment actions are predictably truncated, and later actions run from the wrong mechanism position. Preview reports success because no exception is raised.

**Fix direction:** Generate a sufficient timeout from the required position delta/effective speed and/or recorded duration with margin. Check the function's boolean return and stop/report route execution when the target was not reached.

## CG-09 — Route Metadata Is Interpolated Into Executable Source Without Escaping

**Severity: High**

**Locations:** `app/code_generator.py:88, 118-120, 267`; load path `app/route_model.py:317-319`; export preview execution `app/controller.py:547-553`.

**Executed harmless reproduction:**

```python
s = fresh()
r = route(name="audit\nprint('INJECTED')\n#")
export = build_program(PID, r, s)
print(replay(export.text, s))
```

The program compiles and its console contains **`['INJECTED', 'INJECTED']`**: once from the export header and once from the route header. A route name is copied after `# Route:` with no handling of embedded newlines, so subsequent lines are code. `Route.from_json` preserves such names. The controller's rename path strips only the ends and truncates length; it also does not remove interior newlines.

**Impact:** Merely importing route data and previewing/running an export can execute code embedded in a nominal name field. Unintentional multiline metadata can also break exports. The final `compile` verifies syntax, not that metadata remained a comment.

Other string interpolation sites, including imported `source`, encoder comment values, and attachment port identifiers, should be validated under the same boundary; they are not safely escaped by general string formatting.

**Fix direction:** Render each metadata line as its own comment or replace line breaks with escaped representations. Strictly validate identifiers/ports and primitive field types before code generation. Keep arbitrary route text out of executable syntax.

## CG-10 — The Copyable Route Form Calls an Arc Helper It Does Not Supply

**Severity: Medium**

**Locations:** `app/code_generator.py:147-156, 174-175, 277-279`; UI route-code path `app/controller.py:530-532`; documented copying workflow `README.md:246-247`.

`generate_route_code` emits `gyroArc(...)` but returns only the route function. The provided PID file has no `gyroArc`, and the helper is added only by `build_program`. No warning marks the route-only output as requiring additional code.

**Executed reproduction of pasting the route into the supplied PID project:**

```python
s = fresh()
r = route(Movement(type="arc_fwd_right", distance_cm=10, right_cm=4,
                   target_heading=30, end_heading=30))
source = (disable_top_level_calls(PID)[0] + "\n"
          + generate_route_code(r, s).code + "\nrecorded_run()\n")
print(replay(source, s))
# NameError: name 'gyroArc' is not defined
```

**Impact:** The advertised route-tab copy/paste workflow fails for any arc unless the helper happened to be installed separately. Full-program exports do contain it.

**Fix direction:** Include required generated helpers in the copyable fragment, or provide an explicit dependency-bearing fragment and make the UI copy that complete unit.

## CG-11 — Attachment Maximum-Speed Override Is Ignored During Export

**Severity: Medium**

**Locations:** `app/code_generator.py:162, 195-198, 261`; override key list `app/settings.py:13-16`; manual speed calculation `app/controller.py:72`; PID conversion `hub/robot_pid.py:32, 215`.

**Trigger:** Set `attachments.att_max_deg=500` through `validated_update`, then export an attachment route with speed 40. Manual control uses `500 * 0.40 = 200 deg/s`; the export retains `ATT_MAX_DEG = 1000` and commands **400 deg/s**. The export report has no attachment-speed change or mismatch warning.

This was verified by wrapping the simulator's `motor.run_to_relative_position` and recording its velocity argument: expected `[200]`, actual **`[400]`**. The tested route moved C to 200 degrees, avoiding the separate timeout issue.

**Impact:** Autonomous attachments run at a different configured speed from their recorded/manual movement, affecting timing, contact force, and attachment timeout behavior.

**Fix direction:** Map `attachments.att_max_deg` to `ATT_MAX_DEG` in the exported copy and report that edit, or convert each emitted attachment percentage to preserve the intended deg/s under the PID file's constant. Validate unsupported constant definitions as with other overrides.

## CG-12 — The Speed-Cap Warning Makes a False Promise for Turns and Attachments

**Severity: Medium**

**Locations:** `app/code_generator.py:103-106, 145, 162`; turn contract `hub/robot_pid.py:105-115`; attachment contract `hub/robot_pid.py:213-215`.

The same warning is attached to every movement above `MAX_DRIVE_PCT`: **“your gyroDrive will cap it”**. However, `doubleTurn` does not cap its speed to `MAX_DRIVE_PCT`, and attachments use their independent 1–100% range.

**Executed reproduction:** Export `Movement(type="pivot_right", target_heading=90, start_heading=0, end_heading=90, speed=100)` under default `MAX_DRIVE_PCT=40`. The export emits `doubleTurn(90, right, 100)` with the cap warning. Capturing `drive.move_tank` calls in the simulator measured a peak command of **1080 deg/s**, versus **440 deg/s** implied by the advertised drive cap.

This can occur through imported routes or by lowering the configured cap after recording; generation does not revalidate existing speeds. Attachments above 40% also receive the same misleading warning even though their percentage convention explicitly permits up to 100.

**Impact:** The warning reassures the operator that a limit is enforced where it is not, while producing noise for valid attachment speeds.

**Fix direction:** Apply movement-specific speed contracts. Enforce a turn cap if it is intended to be global; otherwise accurately report the turn's actual uncapped behavior. Do not use the drive-cap warning for attachments.

## CG-13 — Full-Program Validation Checks Names, Not the Dependencies It Generates

**Severity: Medium**

**Locations:** `app/code_generator.py:229-254, 170, 277-278, 287`; helper dependencies `app/code_generator.py:31-53`.

The accepted symbol set can contain non-callable assignments, while the helper and settling code introduce dependencies that are never checked. It also rejects some valid bindings it cannot recognize.

**Executed cases:**

1. Rename `HeadingPID` to `DrivePID` everywhere in the real PID source. Its original movement functions remain internally consistent. An arc export passes `build_program` but fails with **`NameError: name 'HeadingPID' is not defined`** because the new helper hardcodes the old class name. `clamp`, `KP_DRIVE`, `KI_DRIVE`, `KD_DRIVE`, `MAX_DEG`, `MAX_DRIVE_PCT`, `DEG_PER_CM`, `drive`, `motor`, and `port` are likewise helper requirements outside the preflight checks.
2. Change `import time` to `import time as clock`, and change the PID's `time.` references to `clock.`. Enable `codegen.settle_ms=100` and export two straight movements. The valid original PID functions run, then generated settling fails with **`NameError: name 'time' is not defined`**.
3. Rename the original `gyroDrive` function and assign `gyroDrive = 0`. The “required functions” check passes, but replay raises **`TypeError: 'int' object is not callable`**.
4. Replace the valid original direction assignments with `right, left = "right", "left"`. Generation incorrectly rejects the file with **`ValueError: your PID file must define right = "right" for doubleTurn`**. A function imported using `from another_pid import gyroDrive` is also ignored by name collection.

**Impact:** A syntactically valid export may fail only on the hub, and compatible PID refactors may be rejected unnecessarily. `compile` at line 287 does not validate runtime bindings or callability.

**Fix direction:** Define a route-dependent dependency contract: distinguish required callable functions from constants/modules; validate the arc helper's full requirements only when arcs are emitted and the sleep dependency only when settling is emitted. Recognize supported binding forms, and report dependencies that cannot be verified statically rather than implying a name-only check establishes compatibility.

## Coverage Notes

- The existing reverse-distance/sign convention matches `gyroDrive`: positive distances and negative speed are emitted correctly for reverse movements.
- The existing short-arc correction sign matches the supplied `HeadingPID` contract: `pid.update(-err)` with target zero produces a correction of the intended sign. The confirmed arc defect is discarded winding, not a blanket reversed PID sign.
- The documented raw-yaw wrap limitation of `doubleTurn`/`HeadingPID` and the documented default lack of settling pauses were not counted as new findings. The arc winding failure above is distinct: it is introduced by the generated helper and can occur with no warning.
- Source edits and runtime tests were performed in memory. The only owned report artifact is `audit/agent-04-codegen.md`.
