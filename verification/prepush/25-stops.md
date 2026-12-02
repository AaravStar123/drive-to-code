# STOP Ordering And Admission

**Verdict: FAIL** — one remaining cancellation regression.

## New Regression

**P1 — Cancelling attachment-zero preparation cancels the shared STOP and re-enables manual motion before confirmation.** `app/controller.py:442–463` directly awaits `_drive_task` (line 452), unlike the shielded recording path at lines 589–609. Cancellation propagates into the STOP writer; `finally` clears `busy`, without latching `_control_fault`.

Deterministic in-memory reproduction: create the existing `LifecycleRobot` controller; start `zero_attachments()`; wait for `stop_entered`; cancel the zeroing task while `stop_release` remains unset. Asserted: the operation and writer are cancelled, `robot.stop_cancelled=True`, `busy=''`, `controls_enabled=True`, `_control_fault=False`; `set_keys(['w'])` admits W without any confirmed STOP. Defaults were copied in memory and route recovery disabled; all tasks were cleaned up.

Apply the recording STOP ownership barrier to zeroing: preserve the shared writer and keep admission blocked through confirmation or a latched fault. Add this cancellation case as a regression test.

## Passing Evidence

Targeted pytest selection: **16 passed in 0.37s**, using `python -B -m pytest -q -p no:cacheprovider`. Covered in-flight attachment STOP/coalescing, in-flight drive release, E-stop run rejection, upload-generation invalidation, autonomous STOP/focus-loss/E-stop/shutdown, and recording cancellation/admission barriers (`tests/test_control_regressions.py`, `tests/test_lifecycle_followup.py`).

Source remained read-only. Only fake/in-memory robots were used; no hardware, live server, full suite, or subagents.
