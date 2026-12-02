# Connection / Fake-Hub Audit

## Scope And Verification

- Audited `app/robot_connection.py`, `tests/fake_hub.py`, and `tests/test_real_robot_path.py`; followed framing, receiver, and controller call sites where necessary.
- All reproductions were offline: `FakeHubTransport`, simulated receiver threads, or in-memory transport stubs. No BLE scan, BLE connection, serial-port open, or physical hub operation was performed.
- No application/test source was edited. The two authorized audit artifacts are this report and `audit/repro_connection.py`.
- Environment: Python 3.14.6. Initial system-Python verification directly invoked 12 existing tests because that interpreter lacked pytest. Follow-up verification used the repository's pinned `.venv/bin/python`: **all 13 existing connection/framing tests passed**, including the previously skipped pytest-dependent slot-range test.
- Additional offline fault-injection reproductions below confirmed **4 High, 6 Medium, and 1 Low** findings. Baseline tests passing does not cover these failure paths.

## Saved Reproduction Harness

Run from the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python audit/repro_connection.py
```

**Executed result: 11/11 findings reproduced; 0 failures; exit status 0.** Each `REPRODUCED` line means assertions confirmed the faulty behavior, not that the application is correct. A source fix is expected to break that finding's current bug assertions.

The harness preserves all C01-C11 reproductions using only the existing fake hub, simulated receiver programs, and in-memory transport/receiver stubs. It additionally asserts the related official/receiver cancellation and send-error leaks (C05), both request-layer send deadlines (C06), close/partial-buffer retention (C07), throwing-observer batch loss (C08), all four non-telemetry line types (C09), and fake responses after close (C11).

Each case has its own event loop and a 12-second deadline. Individual waits and cleanup are bounded; injected faults are restored, pending tasks/futures are cancelled, simulated clocks are stopped, and tracked simulator threads are joined and checked. The serial reproduction sleeps for only 80 ms in an in-memory stub; its 10 ms timer fired after **82.9 ms** in the recorded run. No hardware transport is opened and no settings are read or saved.

Existing baseline verification was also executed with the pinned environment:

```bash
PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -q -p no:cacheprovider tests/test_real_robot_path.py tests/test_lego_protocol.py
```

**Result: 13 passed in 3.72s.**

## Findings

### C01 — High: STOP During An Upload Does Not Cancel The Pending Program Start

**Exact lines:** `app/robot_connection.py:393-406`, especially the unconditional `start_program(slot)` at **403** and independent stop at **405-406**. Actual E-stop entry point: `app/controller.py:249-256`; run dispatch: `561-576`.

**Trigger / offline reproduction:** Connect `RealRobot` to `FakeHubTransport`. Start `run_program(b'import time\ntime.sleep_ms(5000)\n', 18)`. Intercept and hold its `TRANSFER_CHUNK_RESPONSE`, leaving the run coroutine waiting inside upload. Call and await `robot.stop_program(18)`; the fake acknowledges STOP and has no running program. Release the held upload acknowledgment. The original coroutine completes upload and starts slot 18 anyway.

**Observed:**

```text
STOP during upload acknowledged; fake running: None
AFTER stop, original run resumes and starts program: True thread_alive: True
```

**Impact:** Pressing E-stop while a route is uploading can be followed by that route starting after STOP was acknowledged. `Controller.estop` prevents manual driving but is not checked by the pending upload/start operation. The same lifecycle race permits an earlier run to start after a newer stop request.

**Fix direction:** Give run/upload/start operations an explicit lifecycle generation or cancellation token. STOP must synchronously invalidate any pending start and send the stop command without waiting behind a complete upload. Check the generation immediately before starting. Serialize normal lifecycle transitions while retaining a preemptive stop path; merely locking STOP behind upload/start is insufficient.

### C02 — High: Receiver Restart Succeeds Without Confirming Its Safety Configuration

**Exact lines:** `app/robot_connection.py:408-415`, specifically the discarded boolean at **414-415**. Contrast initial connect at **383-386**, which checks the same result. Controller re-enables manual operation at `app/controller.py:583-590`.

**Trigger / offline reproduction:** Set `MAX_DRIVE_PCT=10` (110 dps) and `watchdog_ms=150`, then connect normally to the fake hub. Drop only tunneled `C ...` commands during `restart_receiver()`. The receiver starts and sends READY, but configuration never reaches it. After the two-second ACK timeout, restart returns normally. Send `drive(300, 300, 800)` and inspect telemetry.

**Observed:**

```text
{'return': None, 'duration': 2.1, 'ready': True,
 'configured_max': 110, 'actual_dps': 300}
```

**Impact:** The controller reports receiver restart success and can enable controls while the receiver retains its compiled defaults (440 dps / 500 ms watchdog, `hub/receiver.py:30`), rather than the selected limits. The reproduction demonstrates failure to enforce the requested maximum; default watchdog configuration also remains unconfirmed.

**Fix direction:** Apply the same checked configuration handshake as initial connect. A false result must fail restart, keep the receiver operational state disabled, and perform appropriate stop/cleanup. Clear that operational state on every failed handshake; READY alone is not successful configuration.

### C03 — High: Program STOP Discards Explicit Rejection And Reports Normal Completion

**Exact lines:** `app/robot_connection.py:226-230`; wrapper at **405-406**. Generic status parsing exists at `app/lego_protocol.py:239-241` and is used for START at `app/robot_connection.py:222-224`.

**Trigger / offline reproduction:** With a simulated receiver driving at 300 dps, intercept `PROGRAM_FLOW_REQUEST` STOP and respond with `bytes([PROGRAM_FLOW_RESPONSE, 1])` without stopping the simulated program. Await `robot.stop_program(19)`.

**Observed:**

```text
STOP rejection: {'return': None, 'running': True,
                 'motor_targets': [300.0, 300.0]}
```

**Impact:** A definite negative acknowledgment is treated exactly like successful STOP. The program remains running; the E-stop program-stop path has no rejection signal. Timeouts are also swallowed. Subsequent uploads may reveal the failure, but a standalone program STOP does not.

**Fix direction:** Parse and require acknowledged status. Surface explicit rejection and distinguish confirmed stop from an unconfirmed timeout. If empty-slot/no-program behavior needs tolerance, make that an explicit operation-specific result rather than blanket success for all stop failures.

### C04 — High: Concurrent Uploads Share One Hub Transfer And Can Return False Success

**Exact lines:** `app/robot_connection.py:201-220`; the existing lock at **140, 172-178** protects individual frames, not the upload transaction. Fake's single transfer state: `tests/fake_hub.py:70-87`. Multiple run requests are not excluded at `app/controller.py:561-576`.

**Trigger / offline reproduction:** On one connected `HubConnection`, run:

```python
results = await asyncio.gather(
    hub.upload(b"A" * 128, 1),
    hub.upload(b"B" * 128, 2),
    return_exceptions=True,
)
```

**Observed with the existing fake:**

```text
results: ['None', "HubError('hub rejected upload chunk at byte 0')"]
committed slots: []
active upload slot: 2
```

Both START requests are accepted; the second replaces the hub-side upload context. The first caller's chunks advance that context and receive successful chunk responses, so its upload returns `None` even though its slot was never committed.

**Impact:** Overlapping uploads/run requests can erase slots, fail unpredictably, and claim successful upload of a file that is absent. A later START may therefore fail or run an unintended existing program. This is a missing transaction boundary, despite correctly noninterleaved frame bytes.

**Fix direction:** Serialize the complete clear/start/chunk transaction and coordinate it with program lifecycle state. Reject or queue conflicting run/restart requests. Preserve the independent preemptive STOP behavior needed for C01. If the protocol exposes completion verification, validate the final stored file as well; successful chunk ACKs alone cannot establish transaction ownership.

### C05 — Medium: Timed-Out / Cancelled Requests Leave Waiters That Consume Later Replies

**Exact lines:** `app/robot_connection.py:180-187` (no waiter removal), **166-170** (pop exactly one entry even when already done). Receiver ACK leaks: **298-306**.

**Trigger / offline reproduction:** Drop one `PROGRAM_FLOW_RESPONSE` and call `hub.request(..., timeout=.02)`. Restore normal fake responses and repeat the same request. After the first timeout, the queue retains a cancelled future. The second request's valid reply pops that cancelled future and is discarded; the second request also times out, leaving its own stale entry.

**Observed:**

```text
TIMEOUT stale waiter: 1 True
TIMEOUT valid follow-up response lost: hub did not answer message 0x1E
```

Also confirmed: injecting `_send_text` failure during `configure()` leaves `_acks[(1, 'C')]` pending; cancelling `configure()` while awaiting its ACK leaves the cancelled entry in `_acks`.

**Impact:** One absent reply can poison subsequent requests of that response type indefinitely. `stop_program()` explicitly tolerates missing replies, so a timed-out STOP can make the next START falsely time out. Send errors and task cancellation leak waiters too. Receiver ACKs have sequence IDs, so those leaks do not have the same immediate FIFO poisoning behavior, but they accumulate until a matching ACK/sequence reuse.

**Fix direction:** Use `try/finally` covering registration, send, and wait to remove the exact owned waiter on every exit. Prune completed waiters during dispatch. Because LEGO status responses have no request identifier, also define how a late reply after timeout is quarantined: simple removal alone can otherwise let an old reply satisfy a new request. Serialize same-response exchanges and resynchronize/reset after an ambiguous timeout. Clean receiver ACK entries on exceptions and cancellation too.

### C06 — Medium: Request Timeouts Exclude Queueing And Transport Writes

**Exact lines:** `app/robot_connection.py:180-185` and **298-303**. Write-lock wait is inside `send()` at **176**, before the request deadline starts.

**Trigger / offline reproduction:** Replace the fake transport's `write` with an async function awaiting an unset `asyncio.Event`. Start `hub.request(L.info_request(), L.INFO_RESPONSE, timeout=.01)`. After .05 seconds, the task is still pending; it has never reached `asyncio.wait_for`.

**Observed:** `REQUEST timeout excludes stalled send: {'done_after_5x_timeout': False}`.

**Impact:** Advertised 1/2/3/5-second operation timeouts do not bound the operation. A stalled write or lock holder can hang connect, configuration, program stop, or disconnect-related work indefinitely and block every later frame behind `_write_lock`.

**Fix direction:** Apply an end-to-end deadline around lock acquisition, send, and reply wait, with the cleanup in C05. Cancellation after a partial frame must invalidate/recover the transport framing session; allowing the next frame to append to an incomplete transmitted frame is not safe. A deadline alone cannot interrupt blocking USB I/O, which needs C10 as well.

### C07 — Medium: Disconnect / Close Does Not Invalidate Pending Requests Or Receiver State

**Exact lines:** `app/robot_connection.py:142-148`, **235-236**, **353-356**, **417-426**; state allocated at **128, 132, 262-269**. Program-stop callback at **350** only logs.

**Trigger / offline reproduction:** Create a `RealRobot` with `connected=True`, `ready` set, and a silent fake transport. Start an INFO request with a ten-second timeout. Invoke `fake.on_disconnect()` and allow the event-loop callback to run.

**Observed:**

```text
DISCONNECT state: {'connected': False, 'ready': True, 'pending_done': False}
```

**Impact:** A known-dead connection leaves requests waiting for their original deadlines, preserves receiver READY and old telemetry, and retains official/receiver waiters and partial input buffers. Reusing the connection object can carry old response queues and frame/line fragments into the new session. Queued callbacks are not tied to a connection generation. Program termination similarly leaves READY asserted. `close()` delegates to the transport without terminating these protocol-level operations.

**Fix direction:** Centralize connection teardown: fail all pending operations immediately, clear readiness and freshness, reset framing/line buffers, and invalidate the callback generation. Make it idempotent for intentional close and spontaneous disconnect. Separate transport connectivity from a configured, currently running receiver. Await transport reader shutdown where applicable.

### C08 — Medium: One Malformed Frame Or Throwing Callback Discards Valid Trailing Frames

**Exact lines:** `app/robot_connection.py:150-170`, especially **156, 158, 160, 165**. Short tunnel parsing fails at `app/lego_protocol.py:248-250`; the assembler has already consumed the full batch at **138-159**.

**Trigger / offline reproduction:** Put a response future into `_waiters[PROGRAM_FLOW_RESPONSE]`, then call:

```python
hub._handle(
    L.pack(bytes([L.TUNNEL_MESSAGE]))
    + L.pack(bytes([L.PROGRAM_FLOW_RESPONSE, 0]))
)
```

**Observed:** `struct.error: unpack requires a buffer of 2 bytes`; the response future remains unfinished and the assembler buffer is empty. The valid trailing response was decoded and then permanently lost when dispatch aborted.

**Impact:** A malformed notification—or an application callback raising on an otherwise valid notification—can drop unrelated ACKs in the same BLE notification/USB read and cause timeouts/queue poisoning. Under normal `_on_data`, this becomes an unhandled event-loop callback exception rather than a clean protocol error.

**Fix direction:** Validate message lengths, isolate failures per decoded message and per application callback, and continue dispatching subsequent valid messages. Deliver protocol waiter completion independently of fallible observer callbacks. Log malformed messages without silently turning them into lost unrelated responses.

### C09 — Medium: `telemetry_age()` Measures Any Line, Including Garbage

**Exact lines:** `app/robot_connection.py:281-296`, especially unconditional timestamp update at **283**; age calculation at **336-337**. Controller's telemetry-loss interlock uses that age at `app/controller.py:354-365`.

**Trigger / offline reproduction:** Feed one valid telemetry line, retain its telemetry object, and set `last_rx` to 99 seconds ago. Feed `b'not a protocol message\n'`. `telemetry_age()` immediately returns approximately zero, with the exact same old telemetry object. READY, ACK, and error lines also refresh this timestamp.

**Observed:** `TELEMETRY garbage refresh: {'same_sample': True, 'age': 2.08e-05}`.

**Impact:** Error-only/ACK-only/garbage traffic can indefinitely suppress the controller's “No telemetry” condition while odometry and motion feedback remain stale. Non-telemetry traffic can also make a lost link look recovered.

**Fix direction:** Track last successfully parsed telemetry time separately from general receive activity. Update it only for `P.Telemetry`, use it for the controller interlock, and invalidate it during lifecycle transitions.

### C10 — Medium: USB Writes Block The Shared Async Event Loop Without A Write Deadline

**Exact lines:** `app/robot_connection.py:92-95` opens `serial.Serial(..., timeout=0)` without `write_timeout`; **108-109** calls synchronous `ser.write()` directly from an async method. Reader's nonempty-data branch also has no yield at **99-104**.

**Trigger / offline reproduction:** Assign an in-memory `ser` stub whose `write()` sleeps for .08 seconds and then returns. Schedule an event-loop callback for .01 seconds and await `SerialTransport.write(...)`.

**Observed:** The scheduled timer fires at approximately **.085 seconds**, after the write returns, not at .01 seconds. No serial device was opened. The code uses pyserial's blocking write API with its default unlimited write timeout; `timeout=0` configures reads, not writes.

**Impact:** A blocked/slow USB write freezes the controller heartbeat, browser/API processing, receive dispatch, and stop handling together. An indefinitely blocked write prevents even asyncio cancellation and timeout callbacks from running. The receiver's independent watchdog can still stop motors, but the application cannot service its own control loop.

**Fix direction:** Use a proper asynchronous serial transport or a dedicated serialized I/O worker, configure a finite write timeout, and propagate write failures into teardown. Ensure reader work yields fairly and close waits for its reader to exit. Preserve ordered frame writes across the worker boundary.

### C11 — Low: Fake-Hub Lifecycle Does Not Model Program Exit Or Link Loss Faithfully

**Exact lines:** `tests/fake_hub.py:37-45`, **74-75**, **109-117**, **119-124**; claimed Bluetooth-drop test at `tests/test_real_robot_path.py:70-83`, especially **79**.

**Trigger / offline reproduction:** Upload `b'pass\n'`, start it, and wait .05 seconds. The simulated thread has exited, but `fake.running` is still non-None and no STOP notification was sent. A subsequent upload is rejected because START_FILE_UPLOAD requires `self.running is None`.

**Observed:**

```text
FAKE normal exit: {'thread_alive': False, 'running_not_none': True,
                  'stop_notifications': []}
FAKE upload after exit rejected: hub refused the upload (is a program running?)
```

Additional concrete coverage gaps:

- `FakeHubTransport.close()` immediately stops the hub program, while `BleTransport.close()` disconnects the transport. That cannot model a receiver independently watchdog-stopping after a radio disconnect.
- The “Bluetooth drop” test substitutes a no-op `write`; it never calls `on_disconnect`, never marks the transport disconnected, and continues receiving notifications. It verifies receiver watchdog behavior under outbound silence, not connection teardown or request cancellation.
- `write()` accepts traffic regardless of `connected`; replies likewise ignore link state. `_reply_lock` orders frame fragments correctly but never injects drop, delay, malformed/coalesced messages, write failure, or late response behavior.

**Impact:** Current tests can pass while all production request/teardown bugs above remain untested. Natural program termination is represented incorrectly, producing false upload refusal and omitting the notification path that should invalidate receiver readiness.

**Fix direction:** Finalize simulated programs on normal/exceptional exit, clear `running` only if it still refers to that specific execution, and emit the appropriate stop notification. Add a distinct radio-link-drop operation that calls `on_disconnect`, gates traffic, and leaves hub execution alive for watchdog behavior. Keep explicit program stop separate from transport disconnect. Add fault-injection tests for the findings above.

## Compact Executable Reproduction Of The Highest-Impact Race

Run from the repository root. This uses only the existing fake hub and does not open hardware or write settings.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
import asyncio
import copy
from app import lego_protocol as L
from app.robot_connection import RealRobot
from app.settings import Settings, DEFAULTS
from tests.fake_hub import FakeHubTransport

async def main():
    settings = object.__new__(Settings)
    settings.data = copy.deepcopy(DEFAULTS)
    fake = FakeHubTransport(asyncio.get_running_loop())
    robot = RealRobot(settings, fake)
    await robot.connect()
    reply = fake._reply
    upload_waiting = asyncio.Event()
    held = []

    def hold_chunk_ack(payload):
        if payload[0] == L.TRANSFER_CHUNK_RESPONSE:
            held.append(payload)
            upload_waiting.set()
        else:
            reply(payload)

    fake._reply = hold_chunk_ack
    execution = asyncio.create_task(robot.run_program(
        b'import time\ntime.sleep_ms(5000)\n', 18))
    try:
        await asyncio.wait_for(upload_waiting.wait(), 1)
        await robot.stop_program(18)
        assert fake.running is None
        fake._reply = reply
        for payload in held:
            reply(payload)
        await execution
        assert fake.running is not None
        assert fake.running['thread'].is_alive()
        print('BUG: program starts after acknowledged STOP during upload')
    finally:
        fake._reply = reply
        if not execution.done():
            execution.cancel()
        await asyncio.gather(execution, return_exceptions=True)
        await robot.close()

asyncio.run(main())
PY
```

## Coverage Notes

- Existing happy-path tests substantiate framing round trips, split/combined assembly, high-priority frame interruption, upload CRC checks at a 64-byte chunk size, receiver startup, and basic tunnel commands. `_write_lock` correctly keeps a successfully completed frame's packets together, and `_on_data` marshals incoming bytes onto the event loop.
- No hardware-specific claim is made about negotiated BLE MTU, platform GATT write limits, serial firmware support, or physical disconnect timing. The audited LEGO documentation describes `InfoResponse.max_packet_size` as the maximum bytes per RX write, matching the intended split-frame design.
- Receiver protocol-version compatibility is not checked at `app/robot_connection.py:288-290`; current fake tests advertise only protocol 1. This is an additional coverage/validation gap, not counted as a demonstrated incompatible-firmware failure.
