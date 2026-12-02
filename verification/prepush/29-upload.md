# Upload Pre-Push Verification

**Verdict: FAIL**

## Regression 1 — Queued START Survives Cancellation

`app/robot_connection.py:677–682` checks the generation before awaiting `start_program()`. However, `request():263` and `send():244` can wait on locks afterward without rechecking that generation. A STOP admission barrier during this interval does not prevent the queued START from reaching the transport; the later generation check only sends a corrective STOP.

Tiny offline reproduction: let upload complete while the `PROGRAM_FLOW_RESPONSE` lock is held; wait until START queues on that lock; call `invalidate_pending_program()`, schedule `stop_program(18)`, then release the lock. Captured flow messages:

- Before cancellation: `1e0113` (STOP receiver slot 19).
- After cancellation: `1e0012`, `1e0112`, `1e0112` (START slot 18, then two STOPs).

The run eventually raises `HubError`, but START has already been transmitted. Revalidate cancellation at the serialized send boundary, or cancel the pending START before STOP proceeds.

## Passing Checks

Two bounded Python fake-transport probes confirmed:

- Message/chunk combinations `(128,448)` and `(2048,5)` respect both logical limits and four-byte nonfinal alignment; final running CRC matches independently padded `zlib.crc32`.
- Invalid limits emit no CLEAR; oversized logical sends emit no packet.
- Concurrent multi-chunk uploads remain complete, noninterleaved transactions.
- STOP during pending upload prevents START.

Production files remained read-only. No full suite, hardware, live port 8765, or child agents were used. Firmware behavior remains unverified.
