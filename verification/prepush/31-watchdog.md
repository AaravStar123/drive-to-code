# Receiver Watchdog Pre-Push

**Verdict: FAIL**

Scope: `hub/receiver.py`; VirtualHub execution of the current receiver, with isolated temporary settings.

## Regression 1 — Motion Received During Reset Replays After Completion

**High:** `hub/receiver.py:88,191–194,211–213,284–285`.

Reset increments the epoch only when starting. Commands received during settling inherit that new epoch. If a heartbeat backlog delays their execution until settling finishes, both reset and epoch checks pass, unexpectedly starting wheels and attachments without another motion command.

Reproduction using default 500 ms watchdog and a fresh VirtualHub `h`:

```python
h.at(.1, 'Z 1 0\n')
h.at(.12, ''.join(f'H {i}\n' for i in range(2, 27))
     + 'D 27 300 300 800\nM 28 0 400\n')
h.run(.6)
```

Observed: `A 1 Z` at 0.378 s; telemetry at 0.493 s reports wheel targets `(300, 300)` and attachment position `14`, increasing to `37` at 0.550 s. Expected: motion submitted during settling stays rejected. Reject such motion at enqueue, or invalidate its epoch when reset completes.

## Verification

Seven selected existing VirtualHub checks passed: STOP overflow barrier, pre-reset backlog, STOP interrupting reset, unknown-command watchdog lease, invalid attachment index, drive watchdog, attachment watchdog.

Additional 150 ms watchdog probe queued 28 heartbeats followed by D/M: stale commands were rejected and all motors remained stationary. The reproduction above exposes the reset-backlog coverage gap.

Production files were read-only. No full suite, hardware, live port 8765, or child agents were used. Firmware scheduling remains unverified.
