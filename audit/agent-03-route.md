# Route Model and Controller Integration Audit

Date: 2026-12-01

Scope: `app/route_model.py`, route editing/import/download in `app/controller.py` and `app/ui.py`, and their consumers in the editor, recorder, and code generator.

## Results

Nine confirmed findings: **2 High, 7 Medium**. All repros below were executed offline against the checked-out code. Simulator checks use the in-process virtual runtime; no robot or browser connection is needed.

| ID | Severity | Finding |
| --- | --- | --- |
| R01 | High | Arc conversion silently removes inserted movement or discards edited geometry/headings |
| R02 | Medium | Edited target headings do not update the endpoint used by insertion and recording continuation |
| R03 | High | A rejected import replaces the current unsaved route and its undo history |
| R04 | Medium | Nonfinite values pass validation, corrupt live edits, and serialize as invalid browser JSON |
| R05 | Medium | Imported zero speeds and accepted fractional speeds produce nonterminating drive commands |
| R06 | Medium | Attachment port validation accepts multi-letter substrings and imports bypass it entirely |
| R07 | Medium | Rename bypasses undo/redo bookkeeping and can be silently reverted by redo |
| R08 | Medium | Recalibration skips recorded arcs and distances whose only edit was a note |
| R09 | Medium | Undo after recalibration restores distances calculated with the previous calibration |

### Repro Setup

Run the snippets from the repository root with `PYTHONDONTWRITEBYTECODE=1 python3`. The shared setup below creates default settings without reading or writing the real configuration:

```python
import json
from pathlib import Path

from app.controller import Controller
from app.route_model import Movement, Route
from app.settings import Settings
from app.code_generator import build_program
from app.spike_sim_runtime import simulate_program

def controller():
    return Controller(Settings(Path('/__offline_route_audit__/config.json')))

def body(c):
    return [line.strip().split('  #')[0]
            for line in c.generated()['code'].splitlines()
            if line.startswith('    ')]
```

## R01 — High: Arc Conversion Uses Missing or Stale Recorded Poses

**Exact lines:** `app/route_model.py:251-261,274-281`; insertion initializes both positions identically at `app/controller.py:480-486`; edits change command fields without updating or invalidating that geometry at `app/route_model.py:202-208,218-222`. Conversion is exposed for every arc at `app/web/app.js:256,284`.

`convert_arc()` checks only the movement type, then derives the entire replacement from `start_xy`, `end_xy`, and recorded headings. An inserted arc has identical start/end positions even though it has nonzero wheel distances. Conversion replaces it with a zero-distance straight, which the generator skips. For a recorded arc whose wheel distances or target heading were edited, conversion silently restores the old endpoint and final heading.

**Minimal repro A (normal Insert → Convert UI path):**

```python
c = controller()
c.route_op('insert', kind='arc_fwd_right')
print(body(c))
c.route_op('convert_arc', index=0)
print(body(c))
print([(m.type, m.distance_cm) for m in c.route.movements])
```

**Observed:**

```text
['resetGyro()', 'gyroArc(10, 4, 25, 0)']
['resetGyro()']
[('forward', 0.0)]
```

**Minimal repro B (edit a recorded arc, then convert):**

```python
c = controller()
c.route.add(Movement(type='arc_fwd_right', distance_cm=40.2,
                     right_cm=22.6, target_heading=90,
                     start_heading=0, end_heading=90,
                     start_xy=[0, 0], end_xy=[20, 20]))
c.route_op('update', index=0,
           changes={'target_heading': 45, 'distance_cm': 80.4,
                    'right_cm': 45.2})
print(body(c))
c.route_op('convert_arc', index=0)
print(body(c))
```

**Observed:** `gyroArc(80.4, 45.2, 25, 45)` becomes `doubleTurn(45, right, 25)`, `gyroDrive(28.3, 25, 45)`, `doubleTurn(90, right, 25)`. The explicit 45° final target is lost and the doubled distances have no effect on conversion.

**Impact:** An ordinary editor operation silently changes the executable route, including removing travel altogether, while `app/controller.py:495-496` reports “Same end position and heading.” Saving preserves the incorrect replacement.

**Fix direction:** Track whether the pose remains valid for the current command. Reject conversion when no reliable geometry exists; compute planned geometry for inserted/edited arcs if conversion is to be supported. Distinguish immutable recorded measurements from current planned endpoints and respect the edited final heading.

## R02 — Medium: Edited Headings Are Ignored by Endpoint Consumers

**Exact lines:** `app/route_model.py:207-208,299`; `app/controller.py:477-486,420-429`.

The editor updates `target_heading`, but insertion and recording continuation use `end_heading`, which remains the historical measurement or original inserted target. The summary likewise reports the obsolete heading. Keeping measurements immutable is reasonable; using those measurements as the current route endpoint is the defect.

**Minimal repro:**

```python
c = controller()
c.route_op('insert', kind='pivot_right')
c.route_op('update', index=0, changes={'target_heading': 45})
print(c.route.summary()['final_heading'])
c.route_op('insert', kind='forward')
print(body(c))
```

**Observed:** summary reports `90`, and code is:

```text
['resetGyro()', 'doubleTurn(45, right, 25)', 'gyroDrive(10, 25, 90)']
```

The new forward movement inherits 90°, not the preceding turn's actual 45° target.

**Additional confirmed integration repro:** On a fresh controller with only the edited pivot above, assign an offline robot stub with `telemetry` containing zero `pos_left`, `pos_right`, `att1`, and `att2`; its async `stop()` does nothing and `reset_gyro()` / `reset_attachments()` return `True`. Set `status='connected'` and await `start_recording()`. The resulting `odo.heading` is `90`, while the preceding command's target is `45`; the continuation event explicitly instructs placement at heading 90.

**Impact:** New commands, displayed endpoint information, and resumed recording use the wrong heading after an otherwise valid edit. This also survives JSON save/reload because both conflicting values are serialized.

**Fix direction:** Maintain a planned endpoint/heading separately from recorded telemetry and use it in insertion, continuation, and the route summary. Invalidate or recompute it when movement parameters/order change.

## R03 — High: Failed Import Destroys the Current In-Memory Route

**Exact lines:** `app/route_model.py:66-72,92-94,311-320`; `app/controller.py:509-513,656-661`; triggering code-generation dereference at `app/code_generator.py:116`; API failure is returned at `app/ui.py:108-110,147-149`.

`Movement.from_dict()` accepts fields such as `encoder` without validating their types. `load_route_json()` immediately assigns the parsed candidate to `self.route`, replaces the recorder, then generates the published route. If generation or summary validation fails, the API reports a failed open, but the old route has already been discarded. The imported route has no undo history.

**Minimal repro:**

```python
c = controller()
c.route_op('rename', name='Unsaved work')
c.route_op('insert', kind='forward')
old_route = c.route
payload = {
    'format': 'fll-drive-recorder-route', 'version': 1,
    'name': 'Bad import',
    'movements': [{'type': 'forward', 'distance_cm': 10, 'encoder': None}],
}
try:
    c.load_route_json(json.dumps(payload))
except Exception as e:
    print(type(e).__name__, str(e))
print(c.route.name, c.route is old_route, c.route.can_undo)
```

**Observed:**

```text
AttributeError 'NoneType' object has no attribute 'get'
Bad import False False
```

**Impact:** Opening a malformed route loses unsaved work despite showing an import failure. Subsequent `route_dict()` calls also fail, including the initial WebSocket route publication at `app/ui.py:44`. The stale browser view can still show the previous route, while Save downloads the replacement.

**Fix direction:** Validate the full schema, then construct and validate the candidate's generated/summary representation before swapping the controller route and recorder. An unsuccessful import must leave the current route, recorder, history, and continuity untouched.

## R04 — Medium: Nonfinite Numbers Pass Validation and Break Serialization

**Exact lines:** `app/route_model.py:69-71,202-213,218-222,303-308,312`; committing/publishing an edit at `app/controller.py:473,504`; JSON transport at `app/ui.py:28,106-107`.

`float()` accepts strings such as `"NaN"` and `"Infinity"`; range checks like `d < 0` and `s == 0` do not reject NaN. Python's JSON decoder also accepts nonfinite constants and overflowed literals. Edits commit the bad value before code generation fails, and `json.dumps()` defaults to emitting nonstandard `NaN`/`Infinity` tokens.

**Minimal repro:**

```python
c = controller()
c.route_op('insert', kind='forward')
try:
    c.route_op('update', index=0, changes={'distance_cm': 'NaN'})
except Exception as e:
    print(type(e).__name__, str(e))
print(c.route.movements[0].distance_cm)
print('NaN' in c.route.to_json())
```

**Observed:** `ValueError: cannot convert float NaN to integer`, followed by stored `nan` and `True` for the NaN token in the saved route.

**Impact:** A rejected-looking edit remains applied and disables generation/publication until repaired or undone. Save produces JSON that browser `JSON.parse()` rejects. Nonfinite pose/metadata fields can also reach transport without hitting the numeric formatter first.

**Fix direction:** Require finite numbers for every movement numeric field and each coordinate, on both construction/import and update. Validate before mutation. Reject nonfinite JSON constants and use strict `allow_nan=False` serialization as an additional invariant check.

## R05 — Medium: Accepted Speeds Round to Zero and Hang Straight Drives

**Exact lines:** constructor/import validation at `app/route_model.py:66-72`; update validation at `app/route_model.py:209-213`; integer speed formatting at `app/code_generator.py:67-71,132`; unbounded encoder loop at `hub/robot_pid.py:141-151`. The editor sends values directly without validity checks at `app/web/app.js:269-278`.

Imports accept `speed=0`. Updates reject exactly zero but accept `0.1`; generation formats the speed with zero decimal places, producing zero anyway. The resulting straight drive has nonzero distance but no base motor speed and never reaches the encoder endpoint when initially on heading.

**Minimal repro:**

```python
c = controller()
c.route_op('insert', kind='forward')
c.route_op('update', index=0, changes={'speed': 0.1})
print(c.route.movements[0].speed, body(c))
c.settings.section('simulator')['max_sim_seconds'] = 2
program = build_program(c.pid_source(), c.route, c.settings).text
result = simulate_program(program, c.settings)
print(result['status'], result['error'])
```

**Observed:** stored speed `0.1`, generated `gyroDrive(10, 0, 0)`, and `timeout simulated program ran longer than 2 s`.

**Also confirmed:** importing a route with `{'type': 'forward', 'distance_cm': 10, 'speed': 0}` succeeds, produces the same zero-speed call with **no warnings**, and times out identically.

**Impact:** Valid-looking edits/imports produce a route that cannot complete. The HTML input's `min="1"` does not enforce validation for this manual click handler.

**Fix direction:** Apply the same finite, positive, representable speed constraints to imports and edits. Validate the quantized command value, or retain precision supported by the hub implementation. A nonzero-distance command must never be emitted with zero speed.

## R06 — Medium: Multi-Letter Attachment Ports Are Accepted

**Exact lines:** `app/route_model.py:223-227`; constructor/import omit port validation at `app/route_model.py:66-72,92-94`; generated port attributes at `app/code_generator.py:96-98,162`.

`p not in "ABCDEF"` performs substring membership, not membership in the six single-letter port names. Values including `AB`, `BC`, or `ABCDEF` pass. Import skips even that check.

**Minimal repro:**

```python
c = controller()
c.route_op('insert', kind='attachment')
c.route_op('update', index=0, changes={'port': 'AB', 'position': 90})
print(body(c))
program = build_program(c.pid_source(), c.route, c.settings).text
result = simulate_program(program, c.settings)
print(result['status'], result['error'])
```

**Observed:** generated `resetAttachment(port.AB)` / `attachmentTo(port.AB, 90, 25)`; export syntax-check succeeds, but simulation returns `error AttributeError: 'types.SimpleNamespace' object has no attribute 'AB'`.

**Impact:** Invalid edits through the controller API and invalid imported files are accepted and export as programs that fail before running their route.

**Fix direction:** Require exactly one character from a set of allowed ports, after normalization, and apply the same check to imported attachments. Require a nonempty valid port whenever the movement type is attachment.

## R07 — Medium: Rename Bypasses Undo/Redo Bookkeeping

**Exact lines:** `app/controller.py:497-498`; snapshot/history behavior at `app/route_model.py:111-124,126-139`.

Rename writes `r.name` directly rather than taking a snapshot, incrementing `rev`, and clearing redo. Although the name is included in other operation snapshots, rename itself is not undoable. Redo can restore an old name over a subsequent rename.

**Minimal repro:**

```python
c = controller()
c.route_op('rename', name='A')
c.route_op('insert', kind='forward')
c.route_op('undo')
c.route_op('rename', name='B')
print(c.route.name, c.route.can_redo)
c.route_op('redo')
print(c.route.name)
```

**Observed:** `B True`, then `A`.

**Impact:** Undo targets an earlier movement edit instead of the rename, and redo silently discards the new name. Saved/exported filenames can unexpectedly revert.

**Fix direction:** Add a model-level rename operation using the same history machinery as other edits, with a no-op check for unchanged names. Route the controller through it.

## R08 — Medium: Recalibration Skips Arc Distances and Notes-Only Edits

**Exact lines:** `app/controller.py:613-621`; source flag changed for any edit at `app/route_model.py:214-215,232-233`; arc encoder and wheel-distance storage at `app/recorder.py:268-275`.

Changing `DEG_PER_CM` recomputes only `STRAIGHT` movements whose overall `source` is exactly `recorded`. Arcs retain both wheel distances calculated with the previous calibration. Editing only notes also changes `source` to `edited`, preventing correction of an otherwise untouched encoder-derived straight distance.

**Minimal repro:**

```python
c = controller()
c.settings.cal['DEG_PER_CM'] = 10
c.settings.save = lambda: None  # Exercise logic without writing any files.
c.route.add(Movement(type='forward', distance_cm=10,
                     encoder={'left_delta': 100}))
c.route.add(Movement(type='arc_fwd_right', distance_cm=10, right_cm=4,
                     encoder={'left_delta': 100, 'right_delta': 40}))
c.save_settings({'calibration': {'DEG_PER_CM': 20}})
print([(m.distance_cm, m.right_cm) for m in c.route.movements])
```

**Observed:** `[(5.0, 0.0), (10.0, 4.0)]`; the arc's encoder-derived wheel distances should be `(5.0, 2.0)` under the new scale.

**Additional confirmed repro:** Use a single recorded 10 cm straight with `left_delta=100` under calibration 10, update only its notes, and change calibration to 20. Its distance remains 10 instead of 5 because `source == 'edited'`.

**Impact:** A calibration change makes different parts of the same recorded route use different conversion scales. At calibration 20 the retained arc requests 200/80 encoder degrees instead of its recorded 100/40. Merely annotating a movement changes its calibration behavior.

**Fix direction:** Recompute both wheel distances for encoder-derived arcs. Track distance provenance separately from movement-wide editing status, so notes/speed changes do not prevent recalibration while explicitly edited distances retain their intended semantics. Recompute or invalidate pose geometry used for conversion as needed.

## R09 — Medium: Undo Restores Precalibration Distances Under New Settings

**Exact lines:** direct route mutation at `app/controller.py:619-620`; snapshots contain movements but no calibration basis at `app/route_model.py:111-117`; undo/redo restoration at `app/route_model.py:126-139`.

Recalibration mutates current movements outside the history mechanism, while old undo/redo snapshots retain the previous distances. Undoing an unrelated route edit subsequently reinstates those old distances without restoring or reconciling the new settings.

**Minimal repro:**

```python
c = controller()
c.settings.cal['DEG_PER_CM'] = 10
c.settings.save = lambda: None
c.route.add(Movement(type='forward', distance_cm=10,
                     encoder={'left_delta': 100}))
c.route.add(Movement(type='pivot_right', target_heading=90,
                     start_heading=0, end_heading=90))
c.save_settings({'calibration': {'DEG_PER_CM': 20}})
print(c.route.movements[0].distance_cm, c.settings.cal['DEG_PER_CM'])
c.route_op('undo')  # Remove the pivot, not the calibration change.
print(c.route.movements[0].distance_cm, c.settings.cal['DEG_PER_CM'])
```

**Observed:** current distance/calibration are `5.0 20`; after undo they are `10.0 20`. The same failure was also confirmed with an arc as the second movement.

**Impact:** An ordinary Undo after calibration doubles this example's commanded encoder travel, although the action appears to remove only the final movement. Redo snapshots can carry the same inconsistent conversion basis.

**Fix direction:** Define a coherent calibration/history policy. Prefer storing encoder-derived values with their provenance and resolving them against the effective calibration on restoration, or migrate all undo/redo snapshots when calibration changes. Simply snapshotting recalibration as another movement edit still leaves settings inconsistent when that edit is undone.

## Verification Notes

- Re-executed all 11 Python blocks in this report in sequence; all completed and reproduced the documented outputs.
- Confirmed the normal reverse-arc chord convention as a control: start heading 0°, endpoint `[-3, -15]`, end heading 30° converts to a right pivot to 11°, a reverse drive of 15.3 cm at 11°, and a right pivot to 30°. No sign error was found in that ordinary case.
- The documented ±180° behavior of the supplied `doubleTurn()` and its existing generator warnings were inspected; they are not counted as a new route-model defect. The supplied PID implementation intentionally ignores the direction argument, so a stale direction label alone was not treated as a physical direction bug.
- The existing route-model pytest suite could not run with the available `python3`: `No module named pytest`. The standalone repros and virtual-runtime confirmations above executed successfully without pytest.
- Recalibration repros replace `Settings.save` with an in-memory no-op. No production/configuration files were edited, and no hardware operations were performed.
