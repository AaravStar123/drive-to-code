# Units And Turn Semantics

**Verdict: FAIL**

Offline verification used `.venv/bin/python`, disabled bytecode/cache writes, and left source unchanged. No hardware, services, restarts, or full-suite execution.

**Passing evidence:** 15 targeted pytest cases passed in 0.13s across `test_pid_inference.py`, `test_pid_profiles.py`, and `test_pid_compat_regressions.py`: stock percent/absolute profiles; custom dps mapping; explicit relative-error forms; direct gyro reset; contradictory metadata/mixed-speed rejection; reverse units; keyword-only arguments; wrapped/edited relative targets.

**Two actionable regressions:**

1. **Augmented percent scaling is silently inferred as dps.** Starting from `tests/test_pid_inference.py:CUSTOM`, insert `velocity *= MAX_DEG / 100` into both movement wrappers. Inference returns `ready=True`, `speed_unit='dps'`, no issues. Equivalent `velocity = velocity * MAX_DEG / 100` correctly returns percent. At MAX_DEG=1000, 20% generates `drive_straight(200, 10, 30, timeout_ms=4000)`; its wrapper multiplies again, commanding 2000 instead of 200 dps. Cause: `app/pid_inference.py:404–409` joins AugAssign flows without applying the arithmetic/unit rules. Apply BinOp semantics to augmented assignments.

2. **Delegated gyro reset loses relative-turn semantics.** Replace a direct `zero_heading()` inside `turn_to` with `prepare_turn()`, whose body calls `zero_heading()`. Direct reset infers relative; delegation infers absolute, both ready without issues. For recorded 30°→−20°, generation emits `turn_to(100, -20, 'left')` instead of relative −50°. `app/pid_inference.py:435–439` scans only immediate function syntax for resets. Propagate reset evidence through supported plain helper calls, or reject ambiguous inference.

Generator faithfully follows both incorrect profiles (`app/code_generator.py:682,698–709`).
