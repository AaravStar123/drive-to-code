# WebSocket Ownership, Preparation, and Send Queues

Reviewed `app/ui.py` against its previous implementation and controller/browser callers. Verification used bounded local aiohttp TestClient runs (8-second and 5-second overall limits), isolated settings, disabled route autosave, mocked settings persistence, and an in-memory simulator. No hardware or external API calls; no production edits.

## 1. P1 — Failed Initial Send Permanently Strands Driver Ownership

**Location:** `app/ui.py:84–93,109–132`.

**Trigger:** The first WebSocket loses its transport while sending initial status, route, or replayed logs. Socket registration and driver assignment precede these sends, but cleanup starts only after all initial sends succeed.

**Impact:** The failed socket remains `server.driver`; every replacement connection is an observer and cannot acquire control. Reloading cannot recover ownership because the stale handler never executes its cleanup.

**Verified:** Injected `ConnectionResetError` into the initial server send, restored the sender, and connected a second client. State retained two sockets and the original driver. The new client's valid `drive_forward` action returned `Close the other control window before driving here` despite the original connection already failing.

**Fix direction:** Protect everything after registration with `try/finally`, including initial serialization and sends.

## 2. P2 — Broad Setup Saves Disconnect Healthy Clients

**Location:** `app/ui.py:66–74,92–104`; producer: `app/controller.py:936–957`.

**Trigger:** A valid setup/profile save changes enough fields to emit more than 32 messages synchronously. Each changed field produces a log, followed by status and route updates. The sender cannot drain until that synchronous save yields.

**Impact:** Healthy sockets are classified as slow and closed with code 1013. The setup response succeeds while its UI connection is dropped; driver cleanup also issues a stop. This is server-generated bursting, independent of client/network speed.

**Verified:** Submitted a validated 55-field setup edit through TestClient. HTTP returned 200 and 55 changes; the otherwise idle, promptly reading WebSocket received close code 1013.

**Fix direction:** Batch setup logs or coalesce updates; distinguish synchronous producer bursts from sustained transport backpressure.

## 3. P2 — Another Socket Cannot Cancel Pending Recording Preparation

**Location:** `app/ui.py:164–194`.

**Trigger:** Socket B sends `record(on=true)` and preparation waits on gyro reset; socket A sends `record(on=false)` before recording becomes active. Recording commands are global, but pending-task lookup is socket-local.

**Impact:** A finds no pending task and calls `stop_recording()`, which does nothing while preparation is pending. B subsequently activates recording after the stop request.

**Verified:** Real Controller with SimulatedRobot, paused only at gyro reset: after A's stop was processed, preparation remained pending and its generation was unchanged. Releasing reset completed preparation with `recording=True`.

**Fix direction:** Track preparation globally or apply consistent ownership to both recording-start and recording-stop commands.
