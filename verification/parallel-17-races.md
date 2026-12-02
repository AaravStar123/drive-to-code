# PID Async Race Review

Static inspection of `app/web/setup.js`; one concrete lifecycle race found. The file changed during review, so function anchors identify the relevant code more reliably than shifted line numbers.

## P1 — A Queued Close Event Invalidates the Reopened Dialog

**Locations:** `createDialog()` close listener (line 376), `openRobotSetup()`, and its “Retry loading” handler (line 1560 in the later snapshot).

**Sequence:**
1. Loading fails; click “Retry loading.”
2. The handler executes `dialog.close(); openRobotSetup();` synchronously. Native `close()` queues the `close` event rather than dispatching it immediately.
3. Reopening increments `epoch`, captures that generation, sets `busy = true`, and starts the new setup request.
4. The previous dialog’s queued `close` listener runs and increments `epoch` and `inferSequence` again.
5. The new request resolves. Its generation now mismatches, so the success branch and guarded `finally` skip their work. The reopened dialog remains loading with controls disabled. Rapid close/reopen can produce the same ordering.

**Fix:** Invalidate the closing session synchronously in a shared close helper, before calling `dialog.close()`. Route every close through it. Do not let an unqualified delayed `close` event mutate the new session’s generation. Alternatively, reopen only after the matching close event has completed. Keep generation checks on success, failure, and cleanup.

**Verification sequence:** With deferred setup responses, reject the initial load, invoke Retry, deliver the queued close event, then resolve the retry. The retry must render and unlock; old responses must have no effect.

## Other Inspected Paths

- Rapid pastes: `sourceEdited()` immediately increments `inferSequence`; `inferAutomatic()` checks generation, sequence, mode, and source before committing. Its error/finally branches are also generation/sequence guarded.
- Port changes during inference: the response replaces derived PID/calibration/simulator fields, not desired hub/attachment ports. `assignPort()` therefore survives the inference await, including occupied-port swaps.
- Advanced inspection uses `busy` plus a disabled fieldset to prevent ordinary edits during its await, and checks `epoch` before committing.

The initial save implementation was inspected; concurrent edits introduced a new inference-before-save branch whose complete body was not captured. No finding about that new branch is asserted here. This report is static analysis, not a runtime reproduction.
