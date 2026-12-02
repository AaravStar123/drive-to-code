# Port Detection Integration Review

Scope: offline source inspection and in-memory Python reproductions. No production edits, API calls, hardware, or delegated work.

## 1. High — Bundled Constant-Based Wiring Cannot Be Rewired

`analyze_source()` correctly recognizes import aliases and `LEFT_MOTOR`, `RIGHT_MOTOR`, `ATT1_PORT`, and `ATT2_PORT` (`app/pid_profile.py:236–254`). However, `_remap_ports()` requires literal port attributes in pairing arguments (`app/code_generator.py:256–260`), rejecting the constants used by `hub/examples/blocks_pid.py:9–13`.

**Verified:** Analyze the bundled example, apply its detected source wiring B/A/C/D to an in-memory Settings instance, retain desired physical wiring F/E/C/D, and call `build_program(..., Route(), settings)`. It raises `Port remapping requires literal hub.port attributes in motor_pair.pair`. Setup save invokes this same export check (`app/ui.py:241–244`), so selecting different physical ports prevents saving the supplied example.

**Fix:** Resolve static module-level port constants consistently during detection and pairing validation; rewrite their defining attributes while retaining constant references.

## 2. Medium — Partial Detection Retains Invented Or Stale Source Ports

`adoptDetectedPorts()` only overwrites detected roles (`app/web/setup.js:549–554`). Undetected roles retain defaults or values from the previously inspected controller. `validate_profile()` similarly merges partial source maps over defaults (`app/pid_profile.py:70–75`).

**Verified:** `from hub import port as socket; import motor_pair as wheels; wheels.pair(wheels.PAIR_1, socket.C, socket.D)` detects left=C/right=D. Merging this result leaves default attachment ports C/D and immediately raises `PID source ports must all be different`. The browser also rejects these duplicate original ports (`setup.js:920–927`). Selecting distinct physical ports cannot repair the independently invalid original map.

**Fix:** Track undetected original roles explicitly rather than retaining defaults across controllers; distinguish unused attachments from detected wiring. Require resolution only for source roles actually needed for rewriting.

## 3. High — Conflicting Constants And Pair Arguments Still Export Reversed Wiring

Detection retains named constants when pairing arguments disagree and emits advisory warnings (`app/pid_profile.py:249–254`). Export does not reject that ambiguity.

**Verified:** With LEFT_MOTOR=B, RIGHT_MOTOR=A, attachments C/D, but `wheels.pair(wheels.PAIR_1, socket.A, socket.B)`, inspection returns left=B/right=A plus two warnings. Export to desired F/E succeeds, producing LEFT_MOTOR=F, RIGHT_MOTOR=E, but pairing `(socket.E, socket.F)`: opposite the selected drive roles.

**Fix:** Treat contradictory role evidence as unresolved and block export until resolved; never present a warning-bearing guess as inferred original wiring.

## Checks That Passed

Aliased imports and named literal port constants are detected. Both duplicate source ports and duplicate desired ports are rejected by backend validation. Desired-port selection swaps occupied roles (`setup.js:559–566`) without changing source wiring.
