# Recording Pre-Push Review

**Verdict: FAIL**

## Regression

**P2 — Sample-order protection is bypassed through the real ingestion path.** `app/robot_connection.py:430–437` accepts every telemetry frame; `app/controller.py:563–570` replaces its acquisition identity/time with a new host receipt timestamp. Consequently, `app/recorder.py:312–314` cannot reject delayed hub samples or recognize repeated wire samples.

Verified offline through `ReceiverClient.feed()` → `Controller._on_telemetry()` → `Recorder`: baseline `(hub_ms=0, encoder=0)`, then `(200, 200)`, then delayed `(100, 100)`, received at monotonically increasing host times. Finalization records **100 encoder degrees instead of 200**, with empty movement notes. The receiver cache also regresses to `hub_ms=100`. This is stale-sample acceptance, distinct from missing intermediate transition samples.

Preserve and validate hub acquisition identity before updating odometry, cache, or recording, accounting for clock/sequence wrap and receiver restarts. Recheck ordering through `feed()`, rather than only passing already-timestamped `Sample` objects directly.

## Passing Verification

- Nine explicitly selected offline tests passed in 0.32 seconds: arc signatures/publication, measured transition/final boundaries, uncertainty reporting, duplicate/retroactive direct samples, ordered segment commits, final STOP snapshot, and continuation baseline.
- An additional in-memory receiver probe verified start ordering `S → Z → Y → G`; attachment baseline changed from stale `(180, 90)` to fresh `(0, 0)`.

Production remained read-only. No full suite, hardware, live service, or subagents. Transport reordering prevalence was not measured. Documented unsampled-transition limits are not new findings.
