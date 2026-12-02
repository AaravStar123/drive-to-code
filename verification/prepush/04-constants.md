# Constants Pre-Push Verification

**Verdict: FAIL** — two reproducible regressions remain.

## 1. Conditional Dependencies Produce False Calibration

`app/pid_inference.py:127–145, 674–696` evaluates assignments before removing unstable names, leaving already-derived constants intact.

Replace `DEG_PER_CM = 20` in `tests/test_pid_inference.py:15–51` (`CUSTOM`) with:

```python
BASE = 10
if True:
    BASE = 20
DEG_PER_CM = BASE * 2
```

Observed: `infer_pid_setup()` returns `ready=True`, no issues, and calibration `DEG_PER_CM=20`; source semantics require 40. `BASE` disappears from detected constants, but its stale derivative survives. Invalidate dependent expressions when initialization writes are unsupported, or resolve statement order conservatively.

## 2. Huge Integer Escapes Legacy Reader

`app/settings.py:313–318` guards `literal_eval`, but leaves `math.isfinite()` outside the handler.

Reproducer: `read_pid_constants("KP_DRIVE=" + "9" * 400)`.

Observed: `OverflowError: int too large to convert to float`. `Controller.load_calibration_from_pid()` propagates it (`app/controller.py:1020–1023`); settings inspection reports PID failure (`916–928`). The bounded inference path correctly omits the same huge value. Guard magnitude/conversion in the legacy reader too.

## Verification Evidence

- Focused inference pytest selection: **10 passed, 28 deselected** (0.09s), including arithmetic aliases, unresolved calibration, nonexecution, huge integers/shared aliases, and unstable declarations.
- Offline probes: arithmetic operators/signs correct; booleans, infinity, oversized powers/results, division by zero, and calls omitted. Depth-40 expressions, depth-1600 AST, >30,000 nodes, and >200,000 characters return actionable failure contracts.
- Probe subprocess timeout: 5s each; observed maximum 0.039s. No submitted source executed. Production files unchanged; no full suite, hardware, live service, or subagents used.
