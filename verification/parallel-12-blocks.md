# Blocks PID Verification

## Result

The straight-drive implementation matches the supplied description: forward P=2.0, reverse P=0.7, motor B encoder degrees, no 50-degree subtraction, and no per-drive gyro reset. Two generated-arc integration issues remain.

## Verification

- Ran `.venv/bin/python -m pytest -q tests/test_blocks_pid_example.py`: **13 passed**.
- Reviewed the example, profile extraction/download, export generation, and simulator conventions. Validation used the supplied screenshot description; no screenshot was available in this task.
- `getYaw()` converts counterclockwise-positive decidegrees into clockwise-positive degrees. `HeadingPID.update()` converts percentage-point correction into motor deg/s using `MAX_DEG / 100`. Adding correction left/subtracting right works for both travel directions; existing tests verify convergence from +10 degrees.
- Distance uses the absolute change of the B encoder, preserving preexisting encoder offsets. `STOP_EARLY_DEG=0`; the 30-degree regression passes. Export converts route centimeters into degrees exactly once.
- Straight-drive commands are capped at ±440 deg/s with default settings, with correction capped at 80% of base speed. Additional offline +40/-40 probes reached the requested encoder distance and never commanded above 440. Stall cleanup is covered. Gyro reset occurs only explicitly or once at generated-route startup.

## Concrete Issues

1. **Medium — Reverse arcs use the forward gain.** `app/code_generator.py:414,649–653` constructs the helper PID with `KP_DRIVE` regardless of signed speed. With this example, reverse arcs consequently use 2.0 rather than 0.7 percentage points per heading degree. Straight reverse drives correctly select `KP_REVERSE` at `hub/examples/blocks_pid.py:114`. Existing arc tests check endpoints, not gain selection. Make generated reverse arcs select the profile's reverse gain when available, and verify the selected gain offline.

2. **Medium — Generated arcs bypass the example's configured wheel-speed cap.** `app/code_generator.py:403–429` caps base speed to `MAX_DRIVE_PCT`, but clamps corrected wheel commands to `MAX_DEG` (1100), whereas the example clamps to `MAX_DEG * MAX_DRIVE_PCT / 100` (440; lines 115,128–130). A saturated 440-deg/s outer wheel plus a positive 1-degree P correction requests 462 deg/s. Thus the same profile's arc path can exceed its straight-drive wheel-speed bound. Apply the configured wheel cap after arc correction and add a command-capture regression at maximum speed.

Only this report was added; no production edits, hardware, live APIs, subagents, or full-suite execution.
