# Attachment Startup And Setup Review

## Must-Fix Findings

1. **P1 — Default setup cannot open: simple-mode helpers are undefined.** In the inspected `app/web/setup.js`, `setBusy()` calls `updateSimpleActions()` (line 223), but no definition exists. `openRobotSetup()` calls `setBusy(true, ...)` before its `try` (line 1238), so opening setup rejects before loading the profile. Additional undefined references include `updateModeChrome`, `renderAutomaticSource`, `automaticReady`, `inferAutomatic`, and `switchMode`. Complete the simple-mode implementation before shipping the PID-plus-motors default. Verify opening, source inference, Continue, Save, and Advanced with a mocked API. This is the on-disk snapshot reviewed; concurrent implementation may resolve it.

2. **P1 — Partial source-port inference retains conflicting built-in wiring.** `app/pid_profile.py:237–243` recognizes `ATT1_PORT`/`ATTACHMENT1`, but not the conventional `ATT1`/`ATT2` names already used in `tests/test_pid_profiles.py`. `app/web/setup.js:549–554` merges detected roles into the previous/default source mapping without clearing unresolved roles. For a source declaring `LEFT = port.C`, `RIGHT = port.D`, `ATT1 = port.A`, `ATT2 = port.B`, inference updates the drive ports to C/D but retains attachment defaults C/D. The source mapping becomes non-unique and a valid controller cannot be saved without manual correction. Recognize these aliases and resolve unmatched roles without silently retaining stale assignments; surface genuinely ambiguous roles. Verify this permutation and replacing one PID source with another.

## Verified Behavior

Command: `.venv/bin/python -m pytest -q tests/test_pid_profiles.py -k 'startup or ports'` — **9 passed, 61 deselected**.

- Zero mode resets the current relative encoder without issuing movement commands.
- Absolute mode uses raw physical shaft angles, moves before resetting the relative encoder, and ignores logical motor inversion.
- Startup initializes both configured attachments, including those absent from the route.
- A positioning timeout stops the active motor, does not reset its encoder, and aborts subsequent route movement.
- Missing-motor skipping accepts ENODEV/ENXIO; EIO and ETIMEDOUT abort.
- Static inspection confirms `none` returns before touching the motor; both attachment defaults are `zero`, with missing motors skipped.

No production edits, live API requests, hardware access, or subagents. Browser execution and real-device behavior were not verified.
