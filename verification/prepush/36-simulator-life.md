# Simulator Lifecycle Pre-Push

Verdict: PASS

Scope: `app/simulator.py`, shared receiver state/acknowledgments in `app/robot_connection.py`, `RealClock`/runloop cleanup in `app/spike_sim_runtime.py`, and `hub/receiver.py`.

## Verification

- Four targeted lifecycle regressions passed (`tests/test_simulator_regressions.py`, lines 403–456): configuration rejection cleanup, concurrent/idempotent connection and fresh reconnect, immediate startup error, and cancelled startup. Command: `.venv/bin/python -m pytest -q -p no:cacheprovider` with those four explicit test node IDs. Result: **4 passed in 0.15s**.
- Bounded local probes against the actual receiver confirmed configured maximum speed/watchdog/telemetry values, gyro and attachment reset acknowledgments, close-before-connect, pending-reset rejection during close, repeated/concurrent close, pose-preserving fresh-runtime reconnect, and rejection of stale-generation READY/worker-exit callbacks.
- Dropping the actual CONFIG acknowledgment rejected startup in **2.010s**; dropping READY rejected it in **3.010s**; incompatible protocol rejected it in **0.020s**. Each left cleared receiver state, empty waiter collections, stopped clock, and terminated worker.
- Forced cooperative worker termination invalidated pending reset and notified disconnect. Final check found **zero simulator threads and zero outstanding asyncio tasks**.
- A 60-second `RealClock.sleep()` interrupted and joined in **0.0106s** after setting `stopped`.

Issues: None found within this scope.

Production files were read-only. No full suite, hardware, live service/port 8765, or child agents were used.
