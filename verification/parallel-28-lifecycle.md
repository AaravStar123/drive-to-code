# Scoped Lifecycle Review

Scope: current `app/controller.py` and `app/robot_connection.py`, automatic configuration admission, connection STOP-NACK handling, and recording cancellation. Two findings; no production edits, hardware, live APIs, subagents, or full-suite execution.

## 1. Recording Cancellation Cancels the Shared STOP Writer and Reopens Controls — P1

**Locations:** `app/controller.py:596–603`, `677–695`, `493–529`; caller cancellation at `app/ui.py:129–132,179–183`.

Both recording lifecycle operations directly await `_drive_task`. Cancelling the recording coroutine therefore cancels the shared writer while it is awaiting STOP confirmation. `_write_drive` catches `Exception`, not `CancelledError`, so it neither latches `_control_fault` nor disables the connection. The recording `finally` then clears `busy`, making controls eligible again without confirmed STOP. This also affects a queued STOP: websocket cancellation calls `stop_now()` while the existing writer is still pending cancellation, so scheduling can coalesce into the task being cancelled.

**Verified offline:** instantiated `Controller` with temporary settings and an in-memory robot whose STOP blocks on an event. Started recording, waited for STOP entry, then cancelled recording. Observed `stop-entered → stop-cancelled`, no confirmation, `controls_enabled=True`, `status='connected'`, `_control_fault=False`, `busy=''`, and `_drive_task.cancelled()==True`.

**Test gap:** the websocket E-stop test replaces `start_recording` entirely; the recording-finish regression exercises successful STOP only. Add cancellation barriers inside STOP for both start and finish, asserting controls remain gated until STOP is confirmed or a fault is latched. Isolate the shared writer from consumer cancellation and preserve admission gating through cleanup.

## 2. Automatic Configuration Is Admitted During Autonomous Execution — P2

**Locations:** `app/controller.py:952–978`, `run_on_robot`; `app/robot_connection.py:_run_program`.

`save_settings()` schedules receiver configuration whenever controller status is `connected`, even when `busy` identifies an autonomous route and `receiver_active` is false. Autonomous execution stops the receiver but leaves controller status connected. Saving an allowed setting—even an unchanged settings submission—therefore sends a receiver configuration command to a program without that receiver. Its missing ACK triggers `_configure_current_robot`'s fault handler and `stop_now()`, unexpectedly stopping the autonomous route.

**Verification:** static lifecycle trace; not dynamically exercised. The existing configuration regression tests failure while manually connected, not admission during autonomous execution. Add a test saving an allowed preference while an autonomous program owns the hub; assert no receiver configuration or program STOP is issued. Defer configuration until the receiver handshake can apply it.

## STOP-NACK Fix

The inspected startup path tolerates only explicit `ProgramStopRejected` during preparatory STOP; malformed replies and explicit operational STOP rejection remain errors. Existing startup tests cover those distinctions. No additional finding established; tests were inspected, not executed.
