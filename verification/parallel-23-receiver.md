# Receiver Runtime Compatibility Review

Scope: current `hub/receiver.py` and its working-tree diff; target SPIKE HubOS 1.8.149. Static review only. No hardware, scanning, live API calls, production edits, or delegated work.

## Verdict

**No confirmed unsupported API or MicroPython syntax was identified. This is not certification for firmware 1.8.149.** The added comprehensions, full-list slice assignment with list RHS, argument unpacking, tuple assignment, `OSError`, and coroutine `try/finally` are ordinary MicroPython constructs; none establishes an incompatibility by inspection. `time.ticks_add` already existed in the baseline telemetry loop; the new gyro deadlines reuse it correctly with `ticks_diff`. Stop keywords, HOLD, continuous-motion calls, and encoder-reset calls also predate this patch.

## Findings (Three)

1. **Unknown: cleanup on firmware-controlled termination** — `receiver.py:253–295`, especially `293–295`. The new `finally: stop_motors()` covers normal Python stack unwinding. It does not itself establish that HubOS center-button termination or `runloop.run` cancellation unwinds this coroutine before terminating the VM. The center-button statement at line 12 remains firmware-dependent. No confirmed unsupported syntax/API; do not treat passing desktop exception tests as proof of this shutdown guarantee. Resolve with version-pinned HubOS/runloop termination documentation or an existing captured shutdown trace.

2. **Confirmed exception conflation; physical consequence unknown** — `receiver.py:104–112,142–146`. The newly strengthened optional-attachment stop accepts failure as harmless when cached motion is zero and `att_pos()` returns `NO_MOTOR`. However, `att_pos()` maps *every* exception to that sentinel, including an API/signature failure or a transient read fault. Thus the source cannot distinguish an absent device from an unreadable connected one. This is a confirmed logic limitation, **not evidence that `motor.stop` or `relative_position` is unsupported on 1.8.149**. Narrow absence classification using firmware-documented error types/codes; otherwise retain the stop fault when presence is uncertain.

3. **Unknown: immediate encoder-reset verification contract** — `receiver.py:234–238`. The new code reads `relative_position()` immediately after `reset_relative_position()` and requires exact zero. Available local API-review evidence corroborates the callable signature but does not establish encoder-cache visibility timing on 1.8.149. A delayed update or residual movement could produce a false reset failure and global stop. Do not label this an asynchronous API mismatch without evidence; resolve from a version-specific contract, or use bounded readback settling while keeping motion blocked.

## Evidence Limits

Inspected the complete receiver and Git diff. Existing `audit/agent-07-receiver.md:181–211` records public API corroboration and explicitly unverified firmware semantics. Its references are not independently version-pinned evidence. A targeted public-document retrieval attempt failed before execution; no new documentation evidence or runtime execution was obtained.
