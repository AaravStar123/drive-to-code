# Attachment Startup Pre-Push

**Verdict: PASS** — scoped offline verification; no confirmed regressions.

## Evidence

- Source: `app/code_generator.py:432–469,563–579,610–643,754–761`. Startup initializes both configured ports independently of route usage. `none` emits no initialization; `zero` holds/resets without movement; `absolute` uses raw physical encoders, shortest-path motion, then zeroes.
- Targeted existing checks: `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_pid_profiles.py tests/test_pid_compat_regressions.py -k 'test_startup_ or test_async_startup_yields'` → **10 passed, 106 deselected, 0.04s**. Includes asynchronous yielding, timeout abort, missing-motor filtering, and inversion independence.
- Two additional ephemeral probe groups exercised generated programs in `SpikeRuntime`, each case capped at **1.5 virtual seconds**, process capped at **10 wall seconds**:
  1. Both `none`, both `zero`, both `absolute`, and mixed `none/zero`, with swapped/inverted D/C ports unused by the route: all passed. Absolute wraparound completed in **0.399s**, within two integer encoder degrees; both relative encoders became zero. Disabled ports received no startup API calls.
  2. ENODEV/ENXIO skipped only when enabled; strict missing policy, EIO, ETIMEDOUT, unavailable absolute encoder, reset failure, and stalled positioning aborted before driving. Remaining optional port initialized after skips. A **50ms** positioning deadline aborted at **57ms**; cleanup issued HOLD and simulated attachment velocities were zero.

Source remained read-only. No hardware, network/server contact, full suite, or child agents used.
