# Settings Pre-Push Verification

**Verdict: FAIL**

Read-only production review plus one isolated `python -B` probe: 92 assertions, 38 rejected schema/domain cases. Temporary configuration files and in-memory controllers only; no full suite, hardware, live server, or subagents.

## Release Regressions

1. **P1 — Individually valid timers create false disconnects.** `app/settings.py:90–100,231–239` accepts `hub.telemetry_ms=500`, `driving.link_timeout_ms=300`, `hub.watchdog_ms=150`, and `driving.send_interval_ms=250` together. Running the real `Controller._tick_loop` against an in-memory connected robot with telemetry age 400 ms produces `link_lost` and one STOP, although its next sample is not due until 500 ms (`app/controller.py:545–549`). Command refresh also exceeds the receiver watchdog (`hub/receiver.py:271–274`). Enforce cross-field timing relationships with headroom; regression checks should reject both incompatible timer pairs atomically.

2. **P2 — Numeric fields still accept strings.** `app/settings.py:198–213` calls `float(value)` without requiring a numeric JSON type. All 48 non-PID numeric fields accept stringified defaults; loading `{"hub":{"watchdog_ms":"250"},"calibration":{"KP_DRIVE":"2_5"}}` silently produces 250 and 25. This violates literal numeric-type validation and normalizes malformed profiles instead of rejecting them. Require actual integers/floats, excluding booleans, before finite/range checks; cover both load and update.

## Verified Passing

Unknown keys/invalid sections, booleans, nonfinite/oversized numbers, fractional integer fields, duplicate ports/slots, and minimum-speed/cap conflicts reject atomically. Constants maps replace and clear correctly; recognized constants migrate. Injected `os.replace` failure restores all values and nested dictionary identities, preserves existing disk bytes and odometry calibration, and removes temporary files.
