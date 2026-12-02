# SPIKE Physics Pre-Push Verification

**Verdict: FAIL**

Read-only source review plus bounded in-memory simulations: each virtual clock capped at 1–2 seconds; each Python invocation protected by a 10-second alarm. No full suite, hardware, live service, or subagents.

**Passed:** Pair IDs 0/1/2 retain independent ports; stopping/unpairing attachments preserves drive pairing. Individual and paired wheel commands share encoder/velocity state. Relative resets preserve physical absolute angles; shortest-path absolute positioning and zero velocity on completion pass for attachment C and drive F. Wheel acceleration and independent deceleration respond correctly.

**Confirmed regression — P2: rejected paired commands partially start a motor.** `app/spike_sim_runtime.py:624–625` installs the left command before validating the right velocity. Reproducer: pair F/E, call `move_tank(0, 300, 'bad')`, catch `ValueError`, sleep 100 ms. HEAD remains stationary with targets `[0,0]`; working tree retains targets `[300,0]`, reaches wheel velocity `[100,0]`, and turns 1.3633°. Validate both commands before modifying either port.

**Additional model limitation:** Non-drive ports discard acceleration/deceleration (`app/spike_sim_runtime.py:288–290,210–219`). With acceleration 1000, identical 360°/s commands produce F/C feedback `-101/-360` after 100 ms. Requesting zero with deceleration 1 then produces `-102/0` after another 100 ms: C stops instantly. Attachment timing and ramp-sensitive feedback therefore remain inaccurate; store and integrate per-port ramp state.

Only this report was written; no source or test files changed.

## Resolution

**PASS — partial mutation fixed.** Paired commands validate before either write; rejected velocities/ramps preserve prior commands and awaitables. Added `tests/test_release_physics.py`. All 57 selected physics/PID tests pass (0.29s), including clock/pair compatibility. **LIMITED:** attachment ramp fidelity remains documented.
