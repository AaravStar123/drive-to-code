# Server Boundary Audit — Coordinator Completion

The assigned server reviewer failed before saving its report. The coordinator completed this scope independently against `app/ui.py` from **commit `3212f9679e306aa49c028e47756f2276e54f0122`**, loaded with `git show`. Current implementation files were not used as the server under test.

## Verification

```sh
.venv/bin/python -B audit/repro_server_baseline.py
```

**6/6 baseline findings reproduced.** The script uses loopback aiohttp clients and an inert in-memory controller. It cannot construct a physical transport, execute a PID program, or modify application settings. All client connections and deliberately blocked send tasks are cleaned up. Output: `audit/server-reproduction-output.txt`.

## S10-01 — High: No Origin or Host Boundary

**Baseline lines:** `app/ui.py:20-22,38-41,91-159`.

A WebSocket opened with `Origin: https://foreign.invalid` was accepted and dispatched an E-stop command. An HTTP request with `Host: foreign.invalid` returned settings with status 200. Neither header is checked before exposing control/read endpoints.

**Impact:** The server itself does not restrict browser access to its own origin or reject a rebound hostname. A site reaching localhost can access the unauthenticated control surface. Browser-specific local-network permission, mixed-content, and other reachability restrictions were **not** bypassed or assessed; the reproduction proves missing server enforcement, not universal remote browser reachability.

**Fix:** Require the expected local Host and same-origin browser requests/WebSockets. Retain loopback binding and reject cross-origin writes before parsing/dispatch.

## S10-02 — Medium: State-Changing Endpoints Accept Read and Unrelated HTTP Methods

**Baseline lines:** `app/ui.py:91-96,112-115,143-146,159`.

GET, HEAD, OPTIONS, and DELETE requests to `/api/route_new` each called the mutation successfully. The wildcard route and dispatcher enforce no per-operation HTTP method. The same pattern reaches disconnect, export, settings-from-PID, and quit.

**Impact:** Navigation, prefetch, embedding, or a client using an incorrect verb can change application state. This is a separate method-contract defect from S10-01; a same-origin GET must still be read-only.

**Fix:** Declare read endpoints explicitly; require POST for mutations and return 405 for unsupported methods. Include Origin checks for browser writes.

## S10-03 — Low: Malformed JSON Escapes the API Error Envelope

**Baseline lines:** `app/ui.py:93-97,147-149`.

Posting `{` to `/api/settings` returns `500 text/plain`, because JSON parsing happens before the dispatcher's `try`. The frontend expects JSON error data and loses the useful parsing diagnostic. The process remains running; this is not a demonstrated service-wide crash.

**Fix:** Parse and validate the body inside the handled request boundary; return a structured 400 response for invalid JSON or a non-object body.

## S10-04 — Medium: Awaited Recording Preparation Blocks Later E-stop Messages

**Baseline lines:** `app/ui.py:48-52,81-85`; normal waits in original `app/controller.py:403-430`.

Gate `start_recording()` on an event, send record-start, then E-stop on the same WebSocket. E-stop remains undispatched until the recording event is released. This was verified with a bounded negative observation followed by positive delivery immediately after release.

**Impact:** The receive loop cannot prioritize control interruptions during asynchronous preparation. The fake does not measure physical motor motion; it demonstrates delayed dispatch of an emergency command behind unrelated awaited work.

**Fix:** Run managed recording preparation outside the receive loop, preserve generation-based cancellation, and cancel owned preparation tasks on stop/disconnect/shutdown.

## S10-05 — Medium: Closing an Idle Observer Stops Another Window's Robot

**Baseline lines:** `app/ui.py:41,55-58`.

Open two WebSockets and leave the first connected. Closing the second increments the global stop counter despite that socket never driving or owning an action.

**Impact:** Opening and closing a monitoring/duplicate tab interrupts another window's active driving/recording. The baseline has no control ownership, and an observer's keepalive can likewise refresh shared state.

**Fix:** Track an explicit control owner/lease; restrict held-state updates/keepalives accordingly and stop on owner loss. Keep intentional stop/E-stop available independently.

## S10-06 — Medium: Broadcast Creates Unbounded Blocked Send Tasks

**Baseline lines:** `app/ui.py:27-31,165-169`.

Place a socket whose send waits on an event into the broadcast set, then emit 200 telemetry updates. The actual broadcaster creates **200 simultaneously pending send tasks**. There is no queue bound, write deadline, coalescing, or slow-client disconnect.

**Impact:** A slow/non-reading client accumulates pending messages, coroutine state, and route/code snapshots proportional to continued broadcasting. The reproduction uses a deterministic blocked transport stub; it does not claim a measured network saturation threshold.

**Fix:** Use a bounded per-socket queue and a single sender, with a write deadline and deterministic slow-client teardown. Drop/coalesce disposable telemetry if that is the chosen policy.

## Overlap and Implementation Note

Other server-reachable defects—metadata code injection, route import corruption, preview nontermination, autonomous stops, connection races, and filename collision—are covered by the other scope reports or implementation work. They are not counted again here.

The current `app/ui.py` implementation adds local-origin/Host checks, verb checks, structured parsing errors, managed recording tasks, control ownership, and bounded send queues. The report remains a historical record of the audited commit; current-code tests belong in `tests/test_setup_api.py`.
