# Distance Inference Review

Scope: static source inspection and local calls to `analyze_source` / `validate_profile`; no source execution, hardware, or live API. `pid_inference.py` was absent at the initial search; no pending-file polling. Findings describe the inspected baseline, not an unseen implementation.

## 1. Degrees Source Silently Inherits Centimeters

`app/pid_profile.py:33,70,264–265` defaults to centimeters and returns no distance inference. Verified: `validate_profile({"source": blocks_source})["distance_unit"] == "cm"`, although `hub/examples/blocks_pid.py:138–144` delegates unchanged distance to `_drive_degrees`; that helper compares encoder degrees against `max(0, abs(distance) - STOP_EARLY_DEG)` at lines 103,118–119. Both bundled sources declare `DEG_PER_CM = 18.95`, so detecting that constant's presence cannot distinguish them. `hub/robot_pid.py:147,163` actually multiplies distance by it.

Testcases: infer built-in → `cm`; blocks → `degrees`, for both drive roles. Strip comments and rename `_drive_degrees` consistently: outcomes must remain identical. For a 10 cm route at 18.95 deg/cm, generated arguments must be 10 and 189.5 respectively (`app/code_generator.py:598–602`). The current implicit blocks profile sends 10 degrees instead of 189.5.

## 2. Rotation Conversion Is Unrecognized

Local fixture analysis produces no unit or warning, and validation defaults to `cm`:

```python
def gyroDrive(distance, speed, target):
    motor.run_for_degrees(port.F, distance * 360, speed)
```

Testcases: infer `rotations` for this fixture, `360 * distance`, and a local helper receiving `distance * 360` and consuming its argument as encoder degrees. For 10 cm, generated argument must be `189.5 / 360` (rounded by code generation). A separate heading calculation `target * 360` must not imply rotational distance. Track the mapped distance argument's path to the degree-valued consumer, not arbitrary multiplication in the function.

## 3. Unknown And Conflicting Units Receive No Diagnostic

Verified: a wrapper calling unknown `external_driver(distance, speed, target)` returns `warnings == []` and defaults to `cm`. The same occurs when normal drive passes raw distance to `run_for_degrees` but slow drive passes `distance * 360`. A single global `distance_unit` cannot represent that mixed contract.

Testcases: external delegation → unresolved plus actionable diagnostic; normal-degrees/slow-rotations → conflict diagnostic; conditional centimeter/degree conversion → unresolved unless the branch is statically established. Do not promote the centimeter fallback to a confident inference. Check explicit unit selection separately from automatic inference, and reconcile both mapped drive roles before accepting a global unit.
