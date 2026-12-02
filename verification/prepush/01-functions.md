# Function Contract Verification

**Verdict: FAIL** — two reproduced release blockers.

1. **Canonical alias identity survives a later function definition.** `app/pid_inference.py:165–179` initializes aliases from all definitions, then processes assignments without advancing definitions; selection consumes that stale identity at `186–192`. Starting with `tests/test_pid_inference.py:15–51` (`CUSTOM`), rename `drive_straight` to `sail`, append `gyroDrive = sail`, then define a distinct plain `gyroDrive(speed, distance, target=0)` with the same encoder loop and half-speed motor commands. Inference returns `ready=True`, drive=`sail`, no issues; generated reverse code calls `sail(-200, 10, 0, timeout_ms=4000)`. The final canonical wrapper is silently bypassed. Track alias bindings in statement order.

2. **Negative-speed incompatibility is accepted as ready.** In `CUSTOM`, replace drive motor arguments `velocity, velocity` with `abs(velocity), abs(velocity)`. Inference still returns `ready=True`, no issues. A reverse route emits `drive_straight(-200, 10, 0, timeout_ms=4000)`; an isolated function-only stub captures `(200, 200)`, versus baseline `(-200, -200)`. `app/pid_inference.py:355–365` preserves dependencies through `abs` but checks only units, then declares readiness at `712`. Generator sign handling is correct (`app/code_generator.py:681–692`). This incompatible source requires rejection/wrapping, not automatic support: documented reverse requires positive distance/negative speed (`app/pid_profile.py:3–8`; `README.md:368`), and unsupported contracts promise errors (`README.md:84–86`).

**Passing evidence:** 10 focused inference tests passed (28 deselected). Additional offline probes confirmed reordered canonical arguments, order-independent canonical precedence, shared-target aliases, structural ambiguity rejection, and rejection of documented unsupported decorators/generators/variadics. Production remained read-only; no hardware, servers, or full suite.

## Resolution

**PASS:** Scoped inference regressions fixed; built-in/Blocks remain ready. `test_pid_inference.py` + `test_release_inference.py`: **92 passed**. Ruff: **passed**. Implementation: `app/pid_inference.py`; shared helper APIs preserved.
