# Diagnostic UI Pre-Push Verification

**Verdict: FAIL**

Scope: `app/web/diagnostics.js`; offline source review and Node DOM/API stubs only.

## Confirmed Regressions

1. **Medium — Delayed poll overwrites newer telemetry and enables stale Zero controls.** Establish a fresh snapshot with attachment C at 25°, start another poll, then deliver `robot-telemetry` with `att: [-999999, 50]` after 100 ms. C correctly shows “No motor” and disables Zero. Resolve the pending poll with its earlier snapshot: C returns to 25° and Zero enables; invoking `zero(0)` dispatches the stubbed `zero_motor` request. HTTP serial ordering (`117–123`) never accounts for telemetry updates (`159–179`); `accept()` replaces the complete snapshot (`101–114`). Preserve newer per-motor telemetry/presence across delayed responses using shared ordering evidence.

2. **Medium — Delayed idle poll reverses the recording interlock.** Start a poll while idle; emit connected status with `recording: true`; Zero disables. Resolve the earlier idle snapshot within 100 ms: Zero enables again and `zero(0)` dispatches a request. Status handling (`181–188`) retains only connectivity and changes generation only on connection transitions. Gate accepted snapshots and zero actions against the latest recording/busy/estop state. Backend recording checks still reject this request (`app/diagnostics.py:88–89,113–117`); this reproduces a frontend authorization-state regression, not a demonstrated hardware reset.

## Passing Evidence

`pytest -q tests/test_diagnostics_regressions.py -k frontend_expiry_and_control_contracts_offline`: **7 passed**. Covers local/receipt expiry, disconnect clearing, old-response suppression, role remapping, missing motors, failure ordering, and concurrent-zero blocking. Two additional Node-stub probes reproduced both findings. No production edits, browser, live API, hardware, or full-suite execution.
