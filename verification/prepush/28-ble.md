# BLE Pre-Push Review

**Verdict: FAIL** — two reproducible lifecycle defects; packet bounds pass offline.

## Evidence

Executed an in-memory `bleak.BleakClient` stub through real `BleTransport`/`HubConnection`: 20 combinations of local limits `{1,20,64,185,512}` and hub limits `{1,7,20,509}`. Every post-handshake packet respected their minimum; 2,048-byte payloads reconstructed exactly, 2,049-byte payloads were rejected before writing, and writes used `response=False`. Current-client disconnection failed pending requests, cleared waiters, and deduplicated loss notifications.

Targeted pytest: upload packet/message/CRC bounds, request deadlines, disconnect cleanup — **5 passed in 0.07s**.

## Actionable Findings

1. **P2 — Old BLE callbacks target a reconnected session.** `app/robot_connection.py:64,72` dynamically resolve `self.on_disconnect`/`self.on_data`; reconnect replaces these at `295–296`, defeating generation isolation. Stub reproduction: connect, retain client A, close, reconnect as B, invoke A's saved notification/disconnect callbacks. A's tunnel payload reached B's consumer; A's disconnect invalidated the hub while B remained connected. Capture session callbacks when opening and reject callbacks from obsolete clients. Add this reuse regression; ordinary controller reconnects allocate fresh transports.

2. **P2 — Failed BLE setup leaves the connection open.** `app/robot_connection.py:66–72,300` lacks failure cleanup. Missing RX characteristic and notification-registration failure both raised with `connected=True`, zero disconnect calls, and an active hub. `RealRobot.connect` cleans up, but CLI `app/hub_tools.py:56` connects before its `try/finally`. Close/invalidate failed connection attempts, including cancellation, or extend the CLI cleanup scope.

Scope: stubs/static inspection only; no BLE, port 8765, production edits, or full suite. Physical backend negotiation remains unverified.
