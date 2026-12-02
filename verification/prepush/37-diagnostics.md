# Diagnostics Pre-Push

**Verdict: FAIL**

## Concrete Regression

**P2 — Individual zeroing permits concurrent motor commands.** `app/diagnostics.py:104–126` checks idle state but never reserves `controller.busy` or serializes against the drive writer. Consequently, `Controller.controls_enabled` remains true throughout the reset await (`app/controller.py:194–200,323–345`).

In-memory reproduction: construct a real `Controller` with copied default settings, disable route recovery/autosave, and attach an asynchronous fake robot with fresh telemetry. Begin `zero_motor(controller, 0)`, pause `reset_attachment` on an `asyncio.Event`, call `controller.set_keys(["e"])`, and await `_drive_task` before releasing the reset. Observed:

```text
busy='' controls_enabled=True
stop → reset_pending(0) → attachment(0, 400) → reset_completed(0)
ValueError: Release controls and stop recording before zeroing an attachment
```

The final check rejects too late: a positive attachment command already interleaved with encoder zeroing. Reserve controller-level ownership across STOP/reset/refresh and release it only for the same connection/operation.

## Verification

`PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_diagnostics_regressions.py`: **43 passed**. Covers independent ages, absent/unknown/stale semantics, selected-role readings, zero guards, replacement connections, and offline JavaScript expiry/remapping.

Additional framed-notification fixture passed: partial updates preserve independent motor/battery timestamps; invalidation clears inventory; old-generation packets cannot repopulate it.

All fixtures were in memory. Source remained unchanged; no full suite, hardware, live service/8765, or child agents were used.
