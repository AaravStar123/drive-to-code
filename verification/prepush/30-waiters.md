# Waiters Pre-Push Verification

**Verdict: FAIL.** One reproducible connection-generation defect.

## Finding

**P2 — Old Bleak callbacks inherit the new connection generation.**
`app/robot_connection.py:64,72` creates callbacks that resolve `self.on_disconnect` / `self.on_data` when invoked. Reconnecting the same `HubConnection`/`BleTransport` replaces those attributes with new-generation handlers (`:293–296`), so an old client's delayed event bypasses generation rejection.

An offline probe substituted only `bleak.BleakClient`, completed connect → close → reconnect, and withheld the current client's STOP response. Calling the old client's notification callback with `PROGRAM_FLOW_RESPONSE,0` made the new `stop_program(19)` return `True`. Calling its old disconnect callback then set `hub._active=False` while the new client remained connected. Calling the captured old **HubConnection** handlers directly was correctly rejected, isolating the defect to transport callback rebinding.

Bind each physical client's callbacks to the handlers present when that client opens, rather than looking them up dynamically.

## Checks

- Five targeted regression cases passed in **0.07s**: receiver waiter cleanup; official deadlines with blocked/unblocked writes; disconnect cleanup; malformed-notification isolation. Pytest subprocess deadline: 12 seconds; cache disabled.
- Additional in-memory probes, under one 3-second deadline, passed: timeout/cancellation poisoning and cleanup, rejection of late replies and retries, unconfirmed best-effort STOP, receiver ACK sequence/command matching, timeout cleanup, and reset failure propagation.

Production files were read-only. No full suite, hardware, live service, or subagents were used.

## Resolution

**Current verdict: PASS (offline).** Fixed generation-bound BLE callbacks, bounded setup cleanup, and queued START admission (reports 28/29). Response/write-lock regressions transmit zero invalidated STARTs; STOP remains unconditional. **65 targeted tests passed.**
