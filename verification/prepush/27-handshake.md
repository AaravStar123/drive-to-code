# Handshake Pre-Push Verification

**Verdict: PASS (offline scope)**

**Regressions found: 0.**

Executed `.venv/bin/python -m pytest -q tests/test_connection_startup.py`: **9 passed in 0.15s**.

Verified:
- Preparatory STOP tolerates only typed `ProgramStopRejected`, produced by an exact two-byte status-1 reply. Truncated/unknown-status replies abort before upload; explicit STOP still raises (`app/robot_connection.py:351–361,605–618`).
- Empty-slot clear NACK proceeds to upload acceptance and CRC-checked transfer; malformed clear replies fail. Tests cover empty-slot success and upload refusal after idle STOP (`326–345`).
- Expected-name mismatch aborts before STOP, clear, or upload. The controller passes the expectation before connecting (`app/controller.py:235–245`; `app/robot_connection.py:597–602`).
- Startup resets receiver state, requires READY, matching protocol version, sequence/command-matched configuration ACK, and telemetry before setting `receiver_active` (`425–445,472–490,619–643`). Controller controls additionally require connected status and fresh telemetry (`app/controller.py:194–200`).
- Upload regression cases cover transport packet limits, negotiated message limits, and intermediate CRC alignment.

Coverage limits: missing READY, incompatible version, missing configuration ACK, missing telemetry, and clear timeout/malformed replies were inspected statically, not exercised by this test file. Hardware/firmware behavior remains unverified. No hardware, live port 8765, service restart, source changes, subagents, or full-suite execution; only this report was added.
