# Drive-to-Code Bug Audit

Repository: https://github.com/AaravStar123/drive-to-code

Reviewed commit: `3212f9679e306aa49c028e47756f2276e54f0122`

Audit date: 2026-12-01

**Baseline audit complete: 103 deduplicated findings — 34 High, 60 Medium, 9 Low.** Findings describe the original commit, not the current implementation. Full reproduction scripts, source references, expected/actual behavior, and fix directions are retained in the linked evidence reports. Later feature development and fixes are tracked separately in `IMPLEMENTATION.md`.

## Baseline and Method

- All **84 existing tests passed**. All tracked Python files parsed; JavaScript syntax validation passed.
- A headless launcher check passed. An additional HTTP/WebSocket workflow recorded drive, turn, and attachment actions, round-tripped the route through JSON, and completed a simulated generated-program preview.
- Launched **12 review subagents**, not the requested 1,000, for this 48-file repository. Eleven produced completed specialist reports; the server reviewer failed, so the coordinator completed that scope independently. The coordinating review re-ran reproductions and reconciled overlapping findings.
- All source locations below refer to the reviewed commit. Subsequent implementation changes do not rewrite this historical evidence.
- Severity: **High** = uncontrolled/nonterminating motion, loss of unsaved work, or substantial trust-boundary failure; **Medium** = incorrect route/control behavior, crashes, or bounded availability failure; **Low** = narrower robustness/contract defect without a demonstrated normal UI trigger. Each issue's specific prerequisite still applies.
- Validation is offline. Hardware behavior and Windows execution are not asserted. A simulator result establishes the code path, not physical accuracy. See [baseline and allocation](audit/BASELINE.md).

## PID and Generated Motion

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B001 | High | `hub/robot_pid.py:41,146-147`; `app/code_generator.py:40-46` | Set drive ports to A/B and export an arc. The PID still pairs F/E while the arc watches A/B; preview times out. Straight exports also retain the old wiring. | Reconcile or reject mismatched receiver/PID/export wiring. [PID-01](audit/agent-12-pid-tests.md#pid-01--high-configured-drive-ports-disagree-with-the-exported-pid-and-arc-encoder) |
| B002 | High | `hub/robot_pid.py:109-170`; `app/code_generator.py:43-53` | Freeze physical progress during a generated drive/turn: encoder/heading loops never finish and motor commands remain applied. The receiver watchdog is absent from autonomous exports. | Add elapsed-time/no-progress limits and guaranteed motor cleanup. [PID-02](audit/agent-12-pid-tests.md#pid-02--high-stalled-driveturn-functions-have-no-exit-or-motor-cleanup) |
| B003 | Medium | `hub/robot_pid.py:187-219`; `app/code_generator.py:158-162` | Record an 1800° attachment move at 40%. Export stops near 1200° at the fixed 3-second timeout, ignores the failure, continues driving, and preview reports `finished`. | Compute adequate bounded timeouts and propagate attachment failure. [PID-03](audit/agent-12-pid-tests.md#pid-03--medium-legitimate-long-attachment-moves-are-truncated-and-the-route-continues) |
| B004 | Medium | `hub/robot_pid.py:155-165` | A 5% slow-approach drive increases from 55 to 120 deg/s in its final phase; reverse has the same defect. | Bound slow-phase speed by the original requested magnitude. [PID-04](audit/agent-12-pid-tests.md#pid-04--medium-slow-approach-accelerates-low-speed-routes) |
| B005 | Medium | `hub/robot_pid.py:56-62,108-115` | A normal 2% precision pivot records 22/-22 deg/s but replays at 50/-50 because the minimum speed overrides the maximum. | Resolve minimum/maximum conflict without silently exceeding the request. [PID-05](audit/agent-12-pid-tests.md#pid-05--medium-positive-precision-turns-exceed-their-requested-speed) |
| B006 | Medium | `app/route_model.py:66-72,202-213`; `app/code_generator.py:67-71,121-132` | A positive 0.01 cm slow move rounds to zero and divides by zero. An accepted 0.1% speed rounds to zero and hangs a straight drive; imported speed zero also passes validation. | Validate finite, representable final command values on import/edit/export; guard PID preconditions. [PID-06](audit/agent-12-pid-tests.md#pid-06--medium-export-rounding-creates-zero-arguments-that-break-pid-preconditions), [R05](audit/agent-03-route.md#r05--medium-accepted-speeds-round-to-zero-and-hang-straight-drives) |
| B007 | Medium | `app/controller.py:69-72`; `app/code_generator.py:192-211`; `hub/robot_pid.py:32,213-217` | Set attachment maximum to 500: manual 40% motion uses 200 deg/s, export still uses 400, with no calibration warning. | Map attachment calibration into PID overrides and mismatch checks. [PID-07](audit/agent-12-pid-tests.md#pid-07--medium-attachment-speed-calibration-is-ignored-by-exported-pid-calls) |

## Protocol Parsing

These issues require malformed/noisy peer input or the stated API input; they do not demonstrate a network-to-robot attack path by themselves.

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B008 | Medium | `app/lego_protocol.py:133-158` | Repeated unterminated bytes grow both low/high frame buffers without bounds or errors. | Bound encoded frames and discard overflow through a real boundary. [P06-01](audit/agent-06-protocol.md#p06-01--receive-frame-buffers-have-no-size-bound) |
| B009 | Medium | `app/lego_protocol.py:82-105,117-122` | Invalid wire bytes `07 0e fc 02` decode to a successful upload response with no sync error. | Strictly validate COBS block sizes and literal domains. [P06-02](audit/agent-06-protocol.md#p06-02--invalid-cobs-frames-can-become-successful-responses) |
| B010 | Medium | `app/lego_protocol.py:248-250,279-290`; `app/robot_connection.py:150-160` | Impossible declared lengths are accepted; a short tunnel/device header raises and discards a subsequent valid frame already extracted from the same callback. | Validate complete lengths/records and isolate parser exceptions per frame. [P06-03](audit/agent-06-protocol.md#p06-03--message-lengths-are-not-validated-and-short-headers-drop-following-frames) |
| B011 | Medium | `hub/protocol.py:145-151` | Feeding 1,000 short acknowledgements together delivers only 683; trimming an oversized line can manufacture a valid acknowledgement from its suffix. | Drain complete lines first; discard an overlong individual line through its newline. [P06-04](audit/agent-06-protocol.md#p06-04--linebuffer-truncation-loses-valid-lines-and-invents-new-line-boundaries) |
| B012 | Low | `app/lego_protocol.py:184-189` | Embedded NUL in an upload filename shifts slot/CRC interpretation. Current UI uses a fixed safe name; this is a builder contract defect. | Reject NUL filenames before encoding. [P06-05](audit/agent-06-protocol.md#p06-05--embedded-nul-in-upload-filename-shifts-slot-and-crc-fields) |

## Route Editing, Persistence, and Calibration

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B013 | High | `app/route_model.py:251-281`; `app/controller.py:480-486` | Insert an arc and convert it: nonzero travel becomes a skipped zero-distance straight. Converting an edited recorded arc instead reinstates stale geometry/final heading. | Require valid planned geometry and honor edited targets. [R01](audit/agent-03-route.md#r01--high-arc-conversion-uses-missing-or-stale-recorded-poses) |
| B014 | Medium | `app/route_model.py:207-208,299`; `app/controller.py:420-429,477-486` | Edit a 90° pivot to 45°, then insert a forward move: it still targets 90°. Summary and resumed recording also use that stale endpoint. | Separate measured and planned endpoints; update consumers after edits. [R02](audit/agent-03-route.md#r02--medium-edited-headings-are-ignored-by-endpoint-consumers) |
| B015 | High | `app/route_model.py:66-94,311-320`; `app/controller.py:509-513` | Open JSON with `encoder: null`. Publication fails after replacing the unsaved current route and recorder; its undo history is lost although opening reports failure. | Validate/build the complete candidate before atomically swapping state. [R03](audit/agent-03-route.md#r03--high-failed-import-destroys-the-current-in-memory-route) |
| B016 | Medium | `app/route_model.py:69-71,202-222,303-312` | Edit a distance to `NaN`: generation raises after mutation; saved JSON contains nonstandard `NaN`. Nonfinite import values are accepted too. | Reject nonfinite numbers before mutation and enforce strict JSON serialization. [R04](audit/agent-03-route.md#r04--medium-nonfinite-numbers-pass-validation-and-break-serialization) |
| B017 | Medium | `app/route_model.py:223-227`; `app/code_generator.py:96-98,162` | Attachment port `AB` passes substring validation; generated `port.AB` fails at runtime. Imports bypass port validation entirely. | Validate exactly one allowed port on all entry paths. [R06](audit/agent-03-route.md#r06--medium-multi-letter-attachment-ports-are-accepted) |
| B018 | Medium | `app/controller.py:497-498`; `app/route_model.py:111-139` | Rename A, insert, undo, rename B, redo: name silently reverts to A. Rename is not itself undoable and leaves redo history active. | Use the route history mechanism for rename. [R07](audit/agent-03-route.md#r07--medium-rename-bypasses-undoredo-bookkeeping) |
| B019 | Medium | `app/controller.py:613-621`; `app/route_model.py:232-233` | Change `DEG_PER_CM` from 10 to 20: recorded straight distance halves, arc wheel distances do not. A note-only edit also prevents recalibration. | Recompute both arc wheels and track distance provenance separately from general edits. [R08](audit/agent-03-route.md#r08--medium-recalibration-skips-arc-distances-and-notes-only-edits) |
| B020 | Medium | `app/controller.py:619-620`; `app/route_model.py:111-139` | Recalibrate 10→20, then undo an unrelated pivot: old distance 10 cm returns under new calibration 20, doubling commanded encoder travel. | Reconcile calibration with restored history/provenance. [R09](audit/agent-03-route.md#r09--medium-undo-restores-precalibration-distances-under-new-settings) |

## Settings, Startup, and Deployment

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B021 | High | `app/settings.py:76,128-143`; `app/robot_connection.py:393-415` | Set run slot equal to receiver slot (19). Route upload replaces the receiver; Restart receiver executes the route again. Reproduced with a harmless fake-hub program. | Require distinct slots on load/update/upload and verify receiver identity. [S11-01](audit/agent-11-settings.md) |
| B022 | High | `app/controller.py:606-632`; `app/robot_connection.py:239-252` | Change ports while connected: UI/settings adopt A/B and swapped attachments, but active receiver still controls F/E and the original attachments. Only numerical configuration is sent. | Stop and redeploy topology changes or explicitly require refresh before activating them. [S11-02](audit/agent-11-settings.md) |
| B023 | High | `app/settings.py:133-173`; `app/controller.py:347-368` | Submit watchdog 2000 ms plus duplicate ports. Save rejects and settings show 400 ms, but the drive loop retains the mutated old dictionary and permits 2000 ms. | Validate detached candidates; make committed settings references coherent. [S11-03](audit/agent-11-settings.md) |
| B024 | Medium | `app/settings.py:156-162`; `app/recorder.py:267-298` | Set distance decimals to 1.5: recording raises `TypeError`. Correcting to 1 stores float 1.0 and still fails. Fractional slots are displayed then silently truncated. | Define a fixed schema and enforce/canonicalize integral fields. [S11-05](audit/agent-11-settings.md) |
| B025 | Medium | `app/settings.py:67-85,156-160`; `app/controller.py:83-86` | Track width zero is accepted and divides by zero in preview. Maximum speed 1 with minimum 5 makes clamping return 5. | Validate positive physical domains and cross-field constraints. [S11-07](audit/agent-11-settings.md) |
| B026 | Medium | `app/settings.py:88-104,153-170` | Valid JSON with `driving:null` breaks startup; a string-valued calibration changes future numeric validation into string acceptance. | Apply the same fixed schema to file loading and updates, with explicit recovery diagnostics. [S11-08](audit/agent-11-settings.md) |
| B027 | Medium | `scripts/install.bat:37-41` | Static control flow unconditionally prints installation success after pytest, even if tests fail. **Not executed on Windows.** | Check pytest's exit status before reporting success. [S11-09](audit/agent-11-settings.md) |
| B028 | Low | `app/hub_tools.py:54-60,73-74` | Make the CLI handshake fail after transport opening: `close()` is never called because connection precedes `try/finally`. | Include partial connection/handshake in cleanup scope. [S11-10](audit/agent-11-settings.md) |
| B029 | Low | `launcher.py:50-57,65-75,84` | `--port 0` prints/opens port zero rather than the actual ephemeral port; negative or >65535 input raises uncaught `OverflowError`. | Validate range and discover the actual bound port; cap fallback search. [S11-11](audit/agent-11-settings.md) |

Settings finding S11-04 corroborates B001/B007. S11-06 is consolidated into B030 below.

## Additional Code-Generation Defects

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B030 | Medium | `app/code_generator.py:84-91,229-260,277-284`; `app/settings.py:169-170` | Accepted route names `main`, `gyroArc`, `time`, `port`, `drive`, or `int` shadow generated/dependency names and fail at runtime. `class` is accepted but produces invalid Python. Fallback names can collide too. | Allocate all generated names from one complete occupied-symbol set; reject keywords. [CG-01](audit/agent-04-codegen.md), [S11-06](audit/agent-11-settings.md) |
| B031 | High | `app/code_generator.py:38-50,102,147-157` | Record a 360.4° arc ending near its start. Export discards winding and replays about 117 cm forward with no warning. Sweeps >180° and positive 180° also select the wrong sweep. | Preserve signed continuous sweep and interpolate it directly. [CG-02](audit/agent-04-codegen.md) |
| B032 | High | `app/code_generator.py:214-226,262-284` | Replace the PID's startup with `legacy_result = run5()` or a normal main guard. Export fails to remove it; even an empty generated route executes the old mission first. | Identify supported mission entry points structurally and reject unresolved startup behavior. [CG-04](audit/agent-04-codegen.md) |
| B033 | Medium | `app/code_generator.py:189-211` | Constant overrides hit the wrong repeated assignment or text inside strings, leave unmatched multiline parentheses, or delete a semicolon neighbor. Reports can claim an override that never affects the effective constant. | Replace actual AST/token value spans and verify effective bindings. [CG-05](audit/agent-04-codegen.md) |
| B034 | Medium | `app/code_generator.py:214-226` | Startup stripping removes legitimate `setup()` calls and entire lines containing unrelated statements after `run5();`. Valid PID initialization disappears. | Distinguish mission calls from setup and edit exact statement spans. [CG-06](audit/agent-04-codegen.md) |
| B035 | High | `app/code_generator.py:88,118-120,267`; `app/controller.py:547-553` | Put a newline and harmless `print('INJECTED')` in a route name. It escapes generated comments and executes twice during preview. Imported names preserve it. | Keep metadata in escaped comments/data; validate all identifier-like and numeric fields. [CG-09](audit/agent-04-codegen.md) |
| B036 | Medium | `app/code_generator.py:147-175,277-279` | Copy the route-function tab containing an arc into the supplied PID project: `gyroArc` is referenced but its helper is absent, producing `NameError`. | Include required helpers in the copyable unit or expose dependencies clearly. [CG-10](audit/agent-04-codegen.md) |
| B037 | Medium | `app/code_generator.py:103-106,145,162`; `hub/robot_pid.py:105-115` | Import a 100% turn: warning promises `gyroDrive` will cap it, but `doubleTurn` emits up to 1080 deg/s rather than the implied 440. Valid attachment speeds receive the same incorrect warning. | Apply and describe movement-specific speed contracts. [CG-12](audit/agent-04-codegen.md) |
| B038 | Medium | `app/code_generator.py:229-254,170,277-287` | Compatible PID refactors (renamed PID class/time alias) pass preflight but generated helpers/settling fail. Non-callable required names pass; valid tuple/import bindings may fail preflight. | Validate route-dependent callable/module/helper requirements and supported bindings. [CG-13](audit/agent-04-codegen.md) |

CG-03, CG-07, CG-08, and CG-11 are corroborating evidence for B001, B006, B003, and B007 respectively. Severity in this consolidated register supersedes differing reviewer ratings.

## Hub Receiver and Its Test Harness

Fault-injected issues B039/B040/B046 establish defective Python control flow. Whether a real firmware error preserves an old motor command, and whether HubOS stops motors after program failure, remain hardware-unverified.

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B039 | High | `hub/receiver.py:71-77,99-100,149-160` | Fail one attachment stop/update while preserving its prior command. Cached speed is cleared, subsequent stop/watchdog skips it, and stops are falsely acknowledged. | Retain a stop obligation until confirmed; attempt all motors on explicit stop and expose faults. [R07-01](audit/agent-07-receiver.md) |
| B040 | High | `hub/receiver.py:80-108,178-207` | Inject an encoder-read error: periodic telemetry exits the safety loop without cleanup. Inject pair-stop failure: healthy attachments never receive their stop calls. | Isolate stop attempts per motor and add robust outer cleanup/fault transitions. [R07-02](audit/agent-07-receiver.md) |
| B041 | High | `hub/receiver.py:53-64,189-192` | Queue a stop followed by 30 heartbeats: truncation drops the stop, and continuing heartbeats keep the old drive active. | Prioritize stops and fail closed on overflow; invalidate queued motion. [R07-03](audit/agent-07-receiver.md) |
| B042 | High | `hub/receiver.py:114-116,139-148,189-200` | Queue three gyro resets then drive and disconnect. Drive starts >750 ms after the final received bytes despite the 500 ms watchdog, because execution refreshes command age. | Timestamp receipt, reject stale motion, and keep resets/watchdog servicing nonblocking. [R07-04](audit/agent-07-receiver.md) |
| B043 | Medium | `hub/receiver.py:117-130,169-173` | While driving at 400, acknowledge a new zero/lower cap; only heartbeats follow, and active targets stay 400. | Apply caps to existing targets before acknowledging configuration. [R07-05](audit/agent-07-receiver.md) |
| B044 | Medium | `hub/receiver.py:111-117,149,169-175` | Truncated `D` commands every 100 ms return errors but renew liveness and preserve the last valid moving command. | Validate before renewing motion leases; reject malformed motion fail-closed. [R07-06](audit/agent-07-receiver.md) |
| B045 | Medium | `hub/receiver.py:149-156` | Attachment indices -1 and 99 are clamped to actual channels 0 and 1, operating different motors instead of rejecting invalid selectors. | Reject selectors outside the exact channel domain. [R07-07](audit/agent-07-receiver.md) |
| B046 | Medium | `hub/receiver.py:161-168` | Inject an attachment encoder-reset failure: receiver still acknowledges success while telemetry remains nonzero, invalidating the recording reference. | Report and verify per-port zeroing; distinguish absent motor from failed reset. [R07-08](audit/agent-07-receiver.md) |
| B047 | Low | `hub/receiver.py:53-60` | Split `M 1 0 300\n` into callbacks ending at `3`: the prefix executes as speed 3 and suffix fails. Current client sends whole lines, so ordinary BLE failure is not established. | Preserve partial lines until newline, with bounded buffering. [R07-09](audit/agent-07-receiver.md) |
| B048 | Low | `hub/receiver.py:80-100,139-145,193-195` | A malformed drive stops motor targets but telemetry stays driving; invalid yaw reset leaves it resetting indefinitely. | Transition to explicit idle/fault state on every error path. [R07-10](audit/agent-07-receiver.md) |
| B049 | Low | `hub/receiver.py:121,126-130` | Send unchanged velocity with acceleration 100→2000: deduplication drops the update, retaining the old ramp. | Include acceleration in the applied-command identity. [R07-11](audit/agent-07-receiver.md) |
| B050 | Medium | `tests/virtual_hub.py:29-37,59-64`; `app/spike_sim_runtime.py:47-58,222-224` | Schedule nondefault configuration at time zero. Clock dispatch precedes callback registration, so setup is dropped and tests silently run default limits. | Gate setup on READY and assert configuration acknowledgment. **Test-harness defect.** [R07-12](audit/agent-07-receiver.md) |

## Browser Controls and UI

Browser evidence uses the actual JavaScript in an offline Node VM and native HTML parsing, plus server-contract checks. It is not a physical robot or browser-rendering measurement.

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B051 | High | `app/web/app.js:13,37-40,51-65,78-89` | Hold forward with one pointer and forward-left with another; release the first and the remaining input becomes left-only pivot. W/ArrowUp aliases also lose each other's held state. | Track physical input ownership and derive logical key unions. [WEB-01](audit/agent-09-web.md) |
| B052 | High | `app/web/app.js:17-26,51-55,74-75,155` | Drop/reconnect the WebSocket while W is held. The browser preserves it and sends it after reconnection without a fresh keydown, reversing the disconnect stop. | Invalidate inputs and control availability on transport loss; require fresh input. [WEB-02](audit/agent-09-web.md) |
| B053 | High | `app/web/app.js:29,54-55,74-75,98-100,155-156` | Receive another client's E-stop while holding W, then clear it. Local held state survives and the next timer resends W without a fresh input. | Clear sources on received/requested E-stop and on rearm. [WEB-03](audit/agent-09-web.md) |
| B054 | High | `app/web/app.js:45-50,67-75,365,376,416` | Open Settings while holding W: keepalive maintains motion, but dialog suppression intercepts Space before E-stop handling. | Stop before opening modals and retain a deliberate emergency shortcut. [WEB-04](audit/agent-09-web.md) |
| B055 | High | `app/web/app.js:37-55`; `app/web/index.html:56,61,83` | Focus a slider and press ArrowUp to adjust it: global handler prevents native adjustment and sends forward drive. Button Enter activation is also intercepted. | Respect focused interactive controls for normal shortcuts. [WEB-05](audit/agent-09-web.md) |
| B056 | High | `app/web/app.js:218-220,251-255` | Imported encoder strings and attachment ports reach `innerHTML` without escaping; a marker image event handler is preserved as active markup. | Use text nodes and validate imported primitive fields. **Static sink + VM/HTML parsing evidence; no browser exploit run.** [WEB-06](audit/agent-09-web.md) |
| B057 | Medium | `app/web/app.js:294,429-431` | Save attachment name `My "claw"`: quote-unsafe attribute interpolation truncates it on reload, and crafted values can introduce attributes. | Set DOM `.value` or use attribute-context escaping. [WEB-07](audit/agent-09-web.md) |
| B058 | Medium | `app/web/app.js:30,307-325` | Resolve old full-program request after a newer one: old code wins. A late error overwrites the route tab; Copy during loading returns empty/stale code. | Version requests/cache by generation and gate Copy on readiness. [WEB-08](audit/agent-09-web.md) |
| B059 | Medium | `app/web/app.js:30,194-249` | Type an unapplied movement draft, then receive a route broadcast: rendering overwrites every editor field with server values. | Preserve dirty drafts keyed by stable movement identity. [WEB-09](audit/agent-09-web.md) |
| B060 | Medium | `app/web/app.js:498-499,536` | Import `start_xy:null`: draw throws before scheduling the next frame. Correcting/clearing the route never resumes canvas updates. | Validate coordinates and make scheduling resilient to per-frame failures. [WEB-10](audit/agent-09-web.md) |
| B061 | Medium | `app/web/app.js:341-349,234-249,269-278` | Open a file with an existing selection; deliver WebSocket update before HTTP success. Editor stays visible after selection becomes -1, and Apply sends invalid index -1. | Reset route identity/selection and render atomically. [WEB-11](audit/agent-09-web.md) |
| B062 | Medium | `app/web/index.html:247`; `app/web/app.js:365-369` | Set run slot to 17: confirmation still says 18 while the server targets 17. | Populate and bind confirmation to the authoritative destination. [WEB-12](audit/agent-09-web.md) |
| B063 | Medium | `app/web/app.js:104-107`; `app/ui.py:77-80,129-131` | HTTP preference save can run before its independent WebSocket update, persisting old values although the UI displays new ones. | Save explicit values/revision atomically and surface failures. [WEB-13](audit/agent-09-web.md) |

## Simulator and Preview Runtime

API compatibility findings concern supported-looking exposed methods and custom PID programs; the supplied nominal single-pair synchronous PID path passes its existing tests.

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B064 | High | `app/spike_sim_runtime.py:21-25,47-61,388-427`; `app/controller.py:547-553` | A busy loop, velocity-polling loop, or caught `SimTimeout` ignores the virtual deadline indefinitely in a host executor thread; shutdown can hang. Bounded subprocess probes were killed by the harness. | Use a terminable worker process with parent-enforced wall timeout. [SIM-01](audit/agent-08-simulator.md) |
| B065 | High | `app/spike_sim_runtime.py:47-61,122-131,421-430` | Sleep 10 seconds with a 0.01-second limit: clock jumps to 10 before throwing; cleanup still integrates all 10 seconds. Huge sleeps cause unbounded CPU/trace growth after timeout. | Clamp time before advancement and independently bound cleanup/integration. [SIM-02](audit/agent-08-simulator.md) |
| B066 | Medium | `app/spike_sim_runtime.py:390-407` | A preview changing `math.cos` alters the next preview's physics; parallel previews share `random` state. Allowed modules reference host objects. | Isolate processes/modules and per-preview random state. [SIM-03](audit/agent-08-simulator.md) |
| B067 | Medium | `app/spike_sim_runtime.py:357-366` | Two one-second runloop tasks execute sequentially in two seconds; the first perpetual task starves all others. | Implement cooperative scheduling with yielding awaitables. [SIM-04](audit/agent-08-simulator.md) |
| B068 | Medium | `app/spike_sim_runtime.py:201-202,290-308,370` | Normal `await motor.run_to_relative_position(...)` or `await runloop.until(...)` raises because the exposed APIs return `None`. | Implement completion/predicate awaitables consistent with SPIKE behavior. [SIM-05](audit/agent-08-simulator.md) |
| B069 | Medium | `app/spike_sim_runtime.py:157-164,282-302` | `motor.run(port.F,...)` writes invisible attachment state while its wheel encoder stays zero; individual stops do not stop a paired drive wheel. | Unify per-port physical state for paired and individual operations. [SIM-06](audit/agent-08-simulator.md) |
| B070 | Medium | `app/spike_sim_runtime.py:166-169,290-297` | Move to physical 90°, reset relative encoder, command absolute 0: model stays at 90° because absolute targeting uses the relative offset. | Separate absolute and relative frames and honor direction/wrap. [SIM-07](audit/agent-08-simulator.md) |
| B071 | Medium | `app/spike_sim_runtime.py:310-311` | An attachment at 90° moving 180 deg/s reports velocity 0 and absolute position 0 unconditionally; polling also fails to advance virtual time. | Return synchronized real modeled feedback. [SIM-08](audit/agent-08-simulator.md) |
| B072 | Medium | `app/spike_sim_runtime.py:314-330` | Pair attachments C/D as pair 2 after F/E pair 1: global chassis ports are replaced, and attachment motion moves the simulated chassis. | Keep pair mappings separate from the chassis definition. [SIM-09](audit/agent-08-simulator.md) |
| B073 | Medium | `app/spike_sim_runtime.py:133-138,182-184,319-321` | Request deceleration 1 with acceleration 10000: the model brakes using 10000 and ignores the accepted deceleration argument. | Model acceleration/deceleration separately. [SIM-10](audit/agent-08-simulator.md) |
| B074 | Medium | `app/simulator.py:55-60` | Drop the configuration packet: connect reports success and runs default 440 cap rather than requested 110. | Require configuration acknowledgment before exposing connected state. [SIM-11](audit/agent-08-simulator.md) |
| B075 | Low | `app/simulator.py:28-31,50-59,77-86` | Reconnect the same closed instance: stale READY and stopped clock can report connected with a dead thread. Repeated connect can launch two workers. Normal controller creates fresh instances. | Enforce one-shot lifecycle or rebuild/reset state and serialize transitions. [SIM-12](audit/agent-08-simulator.md) |

## Recording and Odometry

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B076 | High | `app/recorder.py:130-174`; `app/controller.py:324-326` | Extend an attachment 0→180°, then retract to zero: opposite actions merge into a no-op. Quick reversals disappear even with merging disabled; held speed changes retain the old recorded speed. | Record signed command/speed identity and merge only compatible segments. [REC-01](audit/agent-02-recorder.md) |
| B077 | High | `app/recorder.py:122-127,188-194`; `app/controller.py:318-323,445-448` | At supported 500 ms telemetry, forward→pivot loses >5 cm of translation; stopping capture before the next sample can save an empty route after >3 cm of travel. | Correlate transitions/stop with telemetry-backed hub-time boundaries. [REC-02](audit/agent-02-recorder.md) |
| B078 | High | `app/recorder.py:143-177,196-230` | Finish a drive, then start/finish a short attachment action while drive settling is pending. Finalization order appends attachment before drive although motion was sequential. | Assign sequence order when segments begin and commit in that order. [REC-03](audit/agent-02-recorder.md) |
| B079 | Medium | `app/controller.py:414-415,430-434` | With 500 ms telemetry and an attachment initially at 180°, successful recording reset zeros the motor but seeds recording with stale 180° telemetry. A first 0→180° move can disappear. | Require a telemetry sample known to follow reset before recording. [REC-04](audit/agent-02-recorder.md) |
| B080 | Medium | `app/recorder.py:60-66`; `app/settings.py:70,77,80` | Supported 100% turn/500 ms telemetry permits >180° per sample: physical +1192° unwraps to -248°, corrupting recorded direction and magnitude. | Accumulate yaw faster on the hub or constrain/detect ambiguous sample intervals. [REC-05](audit/agent-02-recorder.md) |
| B081 | Medium | `app/controller.py:292-295,315-323`; `app/recorder.py:186-187` | Change arc ratio while holding W+A: motor commands change 110/275→0/275 but recording remains one averaged-ratio arc. | Include wheel ratio/full command in segment identity. [REC-06](audit/agent-02-recorder.md) |
| B082 | Medium | `app/controller.py:321-322`; `app/recorder.py:68-75` | Reverse immediately after forward under default acceleration: residual forward travel is counted backward, producing about 6.25 cm pose error. Pivot transitions can discard residual translation. | Integrate calibrated signed measured wheel motion, not current requested direction. [REC-07](audit/agent-02-recorder.md) |
| B083 | Medium | `app/controller.py:319-326,378-387` | Switch W→D while recording: the forward segment is added internally but no route broadcast occurs; later telemetry snapshots miss the already-changed revision. | Publish every command- and sample-driven route mutation centrally. [REC-08](audit/agent-02-recorder.md) |

## Connection, Command Ordering, and Autonomous Stops

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B084 | High | `app/robot_connection.py:393-406`; `app/controller.py:249-256,570-576` | Hold upload completion, acknowledge STOP/E-stop, then release upload: the pending operation starts the program anyway while E-stop remains latched. | Invalidate pending starts with a stop generation/cancellation token; keep STOP preemptive. [Connection C01](audit/agent-05-connection.md), [Controller C02](audit/agent-01-controller.md) |
| B085 | High | `app/robot_connection.py:408-415`; `app/controller.py:583-590` | Drop receiver configuration during restart: it returns success after timeout, re-enabling controls with default cap/watchdog instead of requested limits. | Require the checked configuration handshake before enabling controls. [Connection C02](audit/agent-05-connection.md) |
| B086 | High | `app/robot_connection.py:226-230,405-406` | Respond to program STOP with explicit rejection and leave it running: caller still returns normally. Timeouts are also swallowed. | Validate STOP status and distinguish confirmed stop, rejection, and timeout. [Connection C03](audit/agent-05-connection.md) |
| B087 | High | `app/robot_connection.py:140,172-178,201-220`; `app/controller.py:561-576` | Start two uploads concurrently. Frame locking permits transfer transactions to interleave; one reports success although no slot is committed. | Serialize full uploads/lifecycle transactions while allowing preemptive STOP. [Connection C04](audit/agent-05-connection.md) |
| B088 | Medium | `app/robot_connection.py:166-187,298-306` | Time out one response, then retry: a retained cancelled waiter consumes the new response, poisoning subsequent requests. Send failure/cancellation also leaks ACK waiters. | Remove owned waiters in `finally`; define late-reply resynchronization for uncorrelated responses. [Connection C05](audit/agent-05-connection.md) |
| B089 | Medium | `app/robot_connection.py:176,180-185,298-303` | Stall transport write or its lock: a request with a 10 ms timeout is still pending after 50 ms because its deadline starts only after send. | Bound lock/send/wait end-to-end and invalidate partially transmitted sessions on failure. [Connection C06](audit/agent-05-connection.md) |
| B090 | Medium | `app/robot_connection.py:142-148,235-236,353-356,417-426` | Disconnect while a request waits: readiness remains set, pending work waits its original deadline, and stale buffers/callbacks survive reuse. Program termination also only logs. | Centralize generation-scoped teardown, fail waiters, and clear readiness/freshness/framing. [Connection C07](audit/agent-05-connection.md) |
| B091 | High | `app/robot_connection.py:281-296,336-337`; `app/controller.py:354-367` | Drop telemetry but allow STOP acknowledgements: controller declares link lost, sends STOP, then treats its ACK as fresh telemetry and re-enables driving with the same old sample. | Track last valid telemetry separately from any received line. [Connection C09](audit/agent-05-connection.md), [Controller C05](audit/agent-01-controller.md) |
| B092 | Medium | `app/robot_connection.py:92-109` | A synchronous serial write delayed 80 ms blocks a 10 ms event-loop callback until it returns. Default write timeout is unlimited; reads' `timeout=0` does not change that. | Use bounded asynchronous/worker serial I/O and fair reader scheduling. [Connection C10](audit/agent-05-connection.md) |
| B093 | Low | `tests/fake_hub.py:37-45,74-75,109-124` | A fake program returning normally leaves `running` set and sends no STOP notification, falsely preventing a later upload. Fake close also kills execution instead of modeling radio loss. | Model execution termination and radio disconnect independently. **Test-double defect.** [Connection C11](audit/agent-05-connection.md) |
| B094 | High | `app/controller.py:561-576` | Latch E-stop, then confirm Run on robot: admission never checks the latch, and a generated forward route starts with `estop=True`. | Enforce E-stop and lifecycle admission at both request and final start. [Controller C01](audit/agent-01-controller.md) |
| B095 | High | `app/controller.py:197-220,259-275` | During an autonomous route, Esc/pad STOP/browser loss/quit use receiver tunnel STOP or do nothing; receiver is no longer running, so no hub ProgramFlow STOP is sent. | Centralize mode-aware stopping and await program STOP before disconnecting. [Controller C03](audit/agent-01-controller.md) |
| B096 | High | `app/controller.py:277-280,315-343` | Pause an attachment write in a W+E update, queue E-stop, resume: wire order becomes attachment, STOP, then stale nonzero drive. A later tick may correct it, after STOP has already been superseded. | Use one coalescing drive worker and revalidate stop generation after awaits. [Controller C04](audit/agent-01-controller.md) |
| B097 | Medium | `app/controller.py:145-186,197-207` | Let old real connect await READY, connect a new simulator, then let old attempt fail: its cleanup closes the newer `self.robot`. Late success after disconnect can also publish impossible connected state. | Scope attempts/cleanup/callbacks to connection generation and local ownership. [Controller C06](audit/agent-01-controller.md) |

Connection C08 corroborates B010's per-frame exception containment defect and adds the throwing-observer variant; it is not counted again.

## Local HTTP and WebSocket Server

This scope was independently completed against the original `ui.py` after the specialist failed to deliver a saved report. All six cases have bounded loopback reproductions using an inert controller.

| ID | Severity | Location | Reproduction and Impact | Fix Direction / Evidence |
|---|---|---|---|---|
| B098 | High | `app/ui.py:20-22,38-41,91-159` | Foreign-Origin WebSocket commands and foreign-Host HTTP reads are accepted. Browser-specific localhost reachability restrictions were not bypassed/tested. | Enforce local Host and same-origin browser control boundaries. [S10-01](audit/agent-10-server.md) |
| B099 | Medium | `app/ui.py:91-96,112-115,143-159` | GET/HEAD/OPTIONS/DELETE each mutate `route_new`; wildcard dispatch exposes other write operations through read/unrelated methods too. | Require operation-specific methods, with POST for mutations. [S10-02](audit/agent-10-server.md) |
| B100 | Low | `app/ui.py:93-97,147-149` | Malformed JSON is parsed outside the error handler and produces unstructured text/plain 500 rather than JSON 400. | Handle parsing/schema errors inside the API boundary. [S10-03](audit/agent-10-server.md) |
| B101 | Medium | `app/ui.py:48-52,81-85` | E-stop sent after recording-start on one WebSocket cannot dispatch until awaited preparation finishes. | Manage long preparation in cancellable tasks without blocking message reception. [S10-04](audit/agent-10-server.md) |
| B102 | Medium | `app/ui.py:41,55-58` | Closing an idle second WebSocket sends a global stop while the first remains connected. | Track control ownership and scope disconnect/keepalive behavior. [S10-05](audit/agent-10-server.md) |
| B103 | Medium | `app/ui.py:27-31,165-169` | A blocked socket plus 200 broadcasts creates 200 pending send tasks, with no bound or deadline. | Bound per-client queues and disconnect slow clients through one sender. [S10-06](audit/agent-10-server.md) |

## Previously Documented Defects and Limitations

These are retained for completeness rather than presented as new discoveries:

- **K001 — Yaw wrap:** PID subtraction does not normalize ±180°; a short crossing can command a nearly full revolution. `README.md:334-339`, `hub/robot_pid.py` turn/PID error calculations.
- **K002 — Inter-movement settling:** consecutive generated movements can carry residual motion into the next step. `README.md:340-344` documents `codegen.settle_ms=150` as a workaround.
- **K003 — Negative turn speed:** `limitTurnSpeed` mishandles it. `README.md:348-349`; normal generation makes turn speeds positive. B005 is the separate reachable positive-speed problem.
- **Other explicit limitations:** idealized physics, no physical-hub validation, sequential replay of simultaneous drive/attachment actions, and opt-in slow approach (`README.md:326-330,351-356`).

## Repair Priorities

1. **Make stops authoritative across all modes and outstanding work:** B039–B044, B084–B086, B091, B094–B097. Stop must invalidate queued starts/drives, stop autonomous programs, survive individual API faults, and require actual telemetry for rearming.
2. **Close data-to-code/HTML boundaries and bound preview execution:** B035, B056–B057, B064–B066. Validate imported routes before committing them (B015–B017/B060).
3. **Make deployment/configuration coherent:** B001/B007, B021–B026, B085/B087–B090. Treat configured ports, slots, running receiver identity, and effective limits as one verified contract.
4. **Preserve recorded behavior through editing/export:** B003–B006, B013–B014/B019–B020, B031–B038, B076–B083.
5. **Expand failure-path coverage and improve UI/simulator contracts:** B050/B093 describe false assumptions in test doubles; the remaining UI, parser, and simulator issues have targeted repros for regression work.

## Validation Receipts

The coordinating review independently executed the reviewed examples from **eight report groups** (PID, protocol, route, settings, receiver, codegen, simulator, recorder) through `audit/reproduce_report_examples.py`. It completed successfully; outputs are preserved in [reproduction-output.txt](audit/reproduction-output.txt). Illustrative incomplete code fragments in the codegen report are deliberately excluded by an explicit selection list. Each group runs in its own bounded process.

The browser VM harness independently reproduced **23 cases / 114 assertions**, saved in [web-reproduction-output.txt](audit/web-reproduction-output.txt). DOM/canvas/transport/timers are stubbed. Passing these assertions means the documented defect exists, **not** that it has been fixed; it does not establish native-browser layout or physical motor behavior.

The coordinating review also ran the preserved controller and connection harnesses: **7/7 controller cases** and **11/11 connection cases** reproduced, with bounded waits and cleanup. See [controller output](audit/controller-reproduction-output.txt) and [connection output](audit/connection-reproduction-output.txt). These verify the autonomous-stop and stale-command races against protocol-level fake transports rather than only mocked controller return values.

The baseline-only server harness independently reproduced **6/6 findings** using `git show` to load the original server after implementation began: [server output](audit/server-reproduction-output.txt). Other audit harnesses target the pre-fix working tree and may intentionally fail once their defects are repaired; use the original commit to replay them unchanged.

Some original reviewer reports state pytest was unavailable in their system interpreter. The coordinator installed the repository's pinned dependencies in `.venv`, ran the complete baseline suite successfully, and used that environment for the independent reproduction pass. Those historical per-review notes do not contradict the baseline result.

Replay recorded evidence:

```sh
.venv/bin/python -B audit/reproduce_report_examples.py
node audit/repro_web.cjs
.venv/bin/python -B audit/repro_controller.py
.venv/bin/python -B audit/repro_connection.py
.venv/bin/python -B audit/repro_server_baseline.py
```

End-to-end smoke check (promoted from the audit into the regular suite):

```sh
.venv/bin/python -m pytest -q tests/test_end_to_end_smoke.py
```

Baseline command:

```sh
.venv/bin/python -m pytest -q
```
