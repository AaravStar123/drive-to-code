# Receiver Fault Pre-Push Verification

**Verdict: PASS — offline receiver fault checks.**

**New regressions: 0.** Production files remained read-only.

Six selected `tests/test_receiver.py` tests passed (`6 passed in 0.03s`): attachment-stop retry, pair-stop fallback, encoder-read exception cleanup, reset failure acknowledgment, single-attachment reset/inversion, and interruption of gyro settling. Execution used `.venv/bin/python -m pytest -q -p no:cacheprovider` with explicit test node IDs and bytecode writes disabled.

Two additional injected-failure probes ran the real receiver through `VirtualHub`; all five variants passed:

1. **Failed attachment start/update and independent stops:** Previous speed `0` and `300`; fake C `motor.run(500)` applied motion then raised. Pair stop failed; F/C stops and C reads failed temporarily. F/E/C/D stop attempts remained independent, C retained its stop obligation, queued drive was blocked, failed STOP had no ACK, and retries stopped all motors before a later successful STOP ACK. All four inversion flags correctly transformed raw commands/encoder telemetry (`receiver.py:104–168,214–225,267–295`).
2. **Reset acknowledgment integrity:** C reset raised or silently did nothing. D was still reset, C remained nonzero, and neither case emitted success ACK. A throwing gyro reset likewise emitted no success ACK, exited resetting state, and allowed subsequent STOP acknowledgment (`receiver.py:226–242,278–292`).

**Hardware uncertainty:** Fake firmware verifies control flow, not HubOS encoder-cache timing, actual HOLD behavior, tunnel compatibility, or center-button coroutine cleanup. No hardware, live port 8765, full suite, or subagents were used.
