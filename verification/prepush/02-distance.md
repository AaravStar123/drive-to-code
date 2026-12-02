# Distance Pre-Push Verification

**Verdict: FAIL**

Read-only production review; seven tiny inference/code-generation probes and five targeted offline tests. No hardware, live API, restarts, or full suite.

## Confirmed Regressions

1. **High — Augmented conversion silently becomes degrees.** Starting from `tests/test_pid_inference.py:15–51` (`DEG_PER_CM=20`), replace the drive comparison with `cm *= DEG_PER_CM` followed by `while abs(motors.relative_position(LEFT_PORT)) < cm:`. Inference returns `ready=True`, `distance_unit='degrees'`, and no issues. A 10 cm route generates `drive_straight(200, 200, 0, timeout_ms=4000)` instead of distance argument `10`: the source then requests 4,000 encoder degrees rather than 200, a **20× distance error**. `app/pid_inference.py:404–409` handles augmented assignment by joining dependencies without applying its operator; multiplication unit tagging only occurs at `311–318`.

2. **High — Delegated helper defaults lose conversion units.** In the same fixture, replace `cm * DEG_PER_CM` with `_encoder_target(cm)` and append `def _encoder_target(distance, factor=DEG_PER_CM): return distance * factor`. Again, inference reports ready/degrees without issues and generates the same **20× distance error**. Passing the identical factor explicitly (`_encoder_target(cm, DEG_PER_CM)`) correctly infers centimeters and emits distance `10`. Helper binding at `app/pid_inference.py:346–354` omits default parameter values; `393–397` falls back to degrees.

## Passing Evidence

Stock centimeters, Blocks degrees, rotation conversion, and explicit helper delegation infer correctly. Five selected tests pass: Blocks forward/reverse travel, short travel, generated-route simulation, and comment-stripped/renamed delegation. Export conversion is at `app/code_generator.py:676–684`.
