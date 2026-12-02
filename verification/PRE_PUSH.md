# Pre-Push Verification — 2026-12-02

## Outcome

**50 verification agents completed 50 distinct review scopes.** Their initial snapshots contained 18 PASS, 30 FAIL, and 2 LIMITED verdicts. Confirmed regressions were reproduced, fixed, and covered by new regression tests before publication.

- Complete Python suite: **933 passed in 36.58s** (macOS arm64, Python 3.14.6), including the Windows CI follow-up. All release regressions are in the normal `tests/` discovery directory.
- Complete Node suite: **97 passed**, discovered by `scripts/run_node_tests.cjs`.
- Isolated Chromium acceptance: automatic PID inference → motor selection → save → simulator preview; malformed-source recovery; retained motor choices; live Log dialog; desktop STOP dock without covering route actions.
- Focused Ruff, JavaScript/Bash syntax, and Git whitespace checks passed.
- Original `hub/robot_pid.py` and its backup remained unchanged.
- Repository scan found no candidate private keys or common live secret-token patterns in publishable text.

## Corrections Made From The Reviews

| Area | Corrected Behavior | Regression Coverage |
|---|---|---|
| Automatic PID inference | Statement-ordered aliases; augmented arithmetic and helper defaults; delegated gyro resets; unstable constant dependencies; sign-erasing reverse contracts; original wiring | `tests/test_release_inference.py` |
| Source and code generation | Physical newline/UTF-8 spans; scope-correct port aliases; selected mission aliases; helper import collisions; precision-preserving gains; expression/default attachment deadlines | `tests/test_release_source_spans.py`, `tests/test_release_codegen.py` |
| Route state | Atomic generated-code preflight; consistent precision/calibration history; bounded UTF-8 serialization and recovery | `tests/test_release_history.py` |
| Recording and zeroing | Telemetry ordering/epochs; inversion-aware odometry; conservative mounting-sign calibration; shielded bulk/individual zeroing and fresh-position checks | `tests/test_release_recording.py`, `tests/test_release_diagnostics.py` |
| Settings and HTTP | Coherent timers; strict numeric types; overflow-safe extraction; structured malformed-Host, Origin/method/body-size errors; versioned route snapshots | `tests/test_release_settings.py`, `tests/test_release_http.py` |
| Connection and receiver | Open-generation callbacks; failed-open cleanup; START cancellation checks at serialized send boundaries; reset/STOP queue barriers | `tests/test_release_transport.py`, `tests/test_release_receiver.py` |
| Simulator | Validate paired commands before mutating either motor | `tests/test_release_physics.py` |
| Controls | Primitive-string binding validation; atomic malformed import handling; chorded mouse release | `tests/test_controls.cjs` |
| Browser state | Newer telemetry/status wins over delayed polls; advanced settings survive motor-only edits; move/Apply acknowledgment guard; ordered HTTP/WS route replacement | `tests/test_release_diagnostics.cjs`, `tests/test_release_setup.cjs`, `tests/test_release_log_ui.cjs` |
| Desktop UX | Accessible live Log dialog; copied history; reserved STOP dock; named controls/dialogs | `tests/test_release_log_ui.cjs`, real Chromium acceptance |
| macOS lifecycle | Token-bound startup cancellation; executable/audit-token identity; bounded shutdown of the owned host | `tests/test_release_macos_launcher.py` |

Native macOS audit-token/executable-identity APIs were also checked against the coordinator's own probe process. No signals were sent to the running app or any hub during that probe.

## Review Records

The 50 numbered files under [`prepush/`](prepush/) are point-in-time records. Some retain the original FAIL heading followed by a resolution. Use the final combined test results and this summary when assessing the corrected tree. The older `parallel-*.md` files describe the earlier 30-agent development review; `BUG_REPORT.md` describes the original repository commit.

## What This Verification Does Not Establish

- Real-hub driving, firmware fault behavior, and a complete successful receiver startup on AURA still require a physical test. The operator previously chose to finish without another connection attempt.
- Arbitrary unknown Python cannot always be inferred reliably; unsupported/ambiguous contracts are rejected rather than guessed. The original legacy PID's documented physical-motion limitations are preserved.
- Simulator attachment acceleration/deceleration fidelity remains limited; successful simulation is not proof of identical mechanics.
- The GitHub Actions workflow supplies macOS/Windows/Linux automated checks for Python 3.11 and 3.14. Native Bluetooth/USB and desktop interaction on Windows/Linux are separate from those automated checks.

The current matrix results are available under [Desktop checks](https://github.com/AaravStar123/drive-to-code/actions/workflows/desktop-tests.yml).

The first matrix run passed both macOS/Linux Python versions. Windows identified a POSIX-permission-only test assertion and a snapshot ordering race; both were corrected before the next matrix run. Snapshot reply correlation has three added deterministic regressions in `tests/test_snapshot_request_order.py`.
