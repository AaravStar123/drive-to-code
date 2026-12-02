# Function Selection Integration Review

Reviewed the current working-tree snapshot of `app/pid_profile.py`, `app/code_generator.py`, and the setup mapping integration. No `pid_inference.py` existed at review time. Static/local checks only; no hardware, live API, production edits, or test suite.

## Must-Fix Findings

1. **Source-only profiles still inherit stock function names instead of inferred aliases.** `pid_profile.py:63–83,118–123` merges a pasted source into `DEFAULT_PID` and returns it without inference. `code_generator.py:443–446,510–516` consumes those mappings directly. Local reproduction: `validate_profile({'source': 'def drive(distance, speed, heading):\n    pass\n'})` leaves `drive` mapped to `gyroDrive`; `_Calls.call('drive', ...)` raises “mapped function gyroDrive is missing.” The PID+motors flow needs to persist a fully inferred profile, or resolve it at the shared backend boundary, before export. Merely exposing source analysis does not integrate function selection.

2. **Recognized canonical names can silently receive the wrong argument order.** `pid_profile.py:26–31` supplies fixed stock argument tokens; `_Calls.call` (`code_generator.py:465–486`) validates argument count/requiredness, not semantic correspondence. For pasted `def gyroDrive(speed, distance, heading): ...`, the local reproduction emits `gyroDrive(10, 30, 0)` for distance 10 and speed 30. This is syntactically valid but swaps motion values. Automatic setup must infer parameter tokens even when the function name matches the stock canonical name; unresolved parameter semantics must block automatic readiness rather than retain defaults.

3. **The existing alias suggester silently chooses between multiple plausible functions.** `app/web/setup.js:809–820` preserves any existing mapped function, otherwise takes the first source-order alias match with `.find`. With both `drive_straight(...)` and `drive(...)`, reversing their definition order changes selection; an inherited `gyroDrive` wins whenever present. There is no ambiguity result from `analyze_source` (`pid_profile.py:216–265`). Before reusing this logic for automatic setup, define explicit canonical precedence and reject multiple equally qualified candidates, including stale mappings inherited from a previous source. The normal two-step UI otherwise has no function-selection review where this can be corrected.

These findings describe the inspected snapshot; an inference module added concurrently should be checked against these exact cases.
