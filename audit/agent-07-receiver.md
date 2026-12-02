# Agent 07 — Receiver Audit

## Scope And Evidence

- Audited repository: `/Users/NotSmartMan/drive-to-code`, commit `3212f9679e306aa49c028e47756f2276e54f0122` (2026-12-01). The requested `/Users/NotSmartMan/drive-to-code hub/receiver.py` resolves to this repository's `hub/receiver.py`; no directory named `drive-to-code hub` exists.
- Primary files: `hub/receiver.py`, `hub/protocol.py`, `app/spike_sim_runtime.py`, `app/simulator.py`, `tests/test_receiver.py`, `tests/virtual_hub.py`, `tests/fake_hub.py`, and `tests/test_real_robot_path.py`. Read receiver-client/controller integration to establish reachability and impact.
- No physical hub, BLE discovery, serial connection, uploads, or production edits. Only this report was edited. Reproductions executed the receiver through the existing fake runtime; fault probes replaced fake module functions in memory.
- Existing checks: `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_receiver.py tests/test_real_robot_path.py` — **18 passed in 3.81s**.
- **Confirmed logic** means the supplied Python/runtime reproduced the behavior. For injected API failures, the defective control flow is confirmed; whether a particular real firmware raises that failure or automatically stops motors afterward remains hardware-unverified.

## Findings At A Glance

| ID | Severity | Finding | Evidence |
|---|---|---|---|
| R07-01 | High | Failed attachment operations erase the state needed to stop/watchdog the motor | Fault-injected, confirmed logic |
| R07-02 | High | A drive API/telemetry exception can terminate the safety loop without stopping other motors | Fault-injected, confirmed logic |
| R07-03 | High | Queue overflow silently discards a stop command | Ordinary fake-runtime repro |
| R07-04 | High | Old commands queued behind gyro resets execute after the watchdog interval | Ordinary fake-runtime repro |
| R07-05 | Medium | Acknowledged lower speed limits do not constrain an already-running drive | Ordinary fake-runtime repro |
| R07-06 | Medium | Rejected/incomplete commands keep an old motion alive | Ordinary fake-runtime repro |
| R07-07 | Medium | Invalid attachment indices operate a different valid motor | Ordinary fake-runtime repro |
| R07-08 | Medium | Attachment reset acknowledges success after an encoder reset failed | Fault-injected, confirmed logic |
| R07-09 | Low | Receiver executes incomplete newline-framed commands | Confirmed parser defect; normal client does not fragment lines |
| R07-10 | Low | Error stops leave telemetry in driving/resetting state | Ordinary fake-runtime repro |
| R07-11 | Low | Acceleration-only drive changes are ignored | Ordinary fake-runtime repro |
| R07-12 | Medium | Time-zero test configuration is silently dropped | Confirmed test-harness defect |

## Confirmed Findings

### R07-01 — Failed Attachment Operations Lose The Stop Obligation

**Lines:** `hub/receiver.py:71-77`, `99-100`, `149-160`; subsequent stop/watchdog callers at `86-89`, `131-134`, `197-200`.

`stop_attachment()` sets `att_v[i] = 0` **before** calling `motor.stop()` and swallows any failure. A later explicit stop skips that port, and `moving()` no longer regards it as active. The `motor.run()` exception handler also sets an already-running attachment's cached speed to zero, although rejecting an update does not establish that the earlier command stopped.

**Offline repro/result:** Start `M 1 0 300` at 0.1 s; make the first fake `motor.stop()` raise without applying a stop; send `S 2` at 0.2 s and `S 3` at 0.3 s. At 1.204 s the attachment velocity remains 300, both `A 2 S` and `A 3 S` were sent, and only **one** attachment stop was attempted. A second probe rejects only the update `M 2 0 400`; the prior 300 velocity likewise survives `S 3` and silence past the watchdog.

**Impact:** A recoverable API error can permanently remove a moving attachment from the receiver's safety accounting while falsely acknowledging successful stops. This does not depend on the main loop crashing.

**Fix direction:** Preserve active/unknown state until a stop is confirmed; on a failed update retain the obligation to stop the old motion. Attempt every configured attachment on explicit/emergency stops, retry failures under a bounded policy, and report a fault rather than unconditional stop success. Retain an independent fault/stop-required flag if desired speed is set to zero.

**Hardware boundary:** The simulated failures deliberately leave the old motor command active. Whether specific HubOS failures do so needs hardware evidence; the receiver currently assumes they cannot without checking.

### R07-02 — Fault Handling Can Remove The Watchdog And Skip Healthy Motors

**Lines:** `hub/receiver.py:80-89`, `103-108`, `178-207`, especially `193-195` and `201-203`.

Periodic `telemetry()` is outside the command exception handler. An exception reading a drive encoder or gyro exits `main()` with no `finally` stop. Separately, `stop_motors()` calls the unguarded drive-pair stop before either attachment. A persistent pair-stop failure skips both attachments, then escapes the handler's second call to `stop_motors()` or the watchdog's call.

**Offline repro/result:**

1. Drive and run attachment 0 at 300 from 0.1 s; inject a left encoder `OSError` after 0.2 s. The receiver exits at 0.227 s with drive targets `[300, 300]` and attachment velocity 300. The only pair stop was startup at 0.001 s.
2. Run both attachments at 300; inject pair-stop failure after startup; send `S 3` at 0.2 s. The receiver exits at 0.205 s, neither attachment is stopped, and no stop acknowledgment is sent.

**Impact:** One motor/read fault disables application-level telemetry and the watchdog, and may prevent healthy motors from even receiving a stop. Host stop messages cannot help once the receiver coroutine has exited.

**Fix direction:** Make all-motor stopping best-effort independently per pair/port, with an individual drive-port fallback where supported. Add outer lifecycle cleanup and explicit fault state. Treat read/format failures as controlled faults that stop motion before deciding whether to retry telemetry or exit; ensure cleanup failure cannot suppress attempts on other motors.

**Hardware boundary:** Uncaught exception and skipped stop calls are confirmed. Actual post-exception motor behavior, including any automatic HubOS program-cleanup braking, is **not** established by this simulator; do not report indefinite physical run-on as measured fact.

### R07-03 — Queue Overflow Can Discard An Emergency Stop

**Lines:** `hub/receiver.py:53-64`, specifically `61-62`; dispatch at `189-192`.

Overflow retains only the newest 30 lines, without treating `S` specially. A received stop can be discarded before execution while later heartbeats preserve the old motion.

**Offline repro/result:** Send `D 1 300 300 800` at 0.1 s. At 0.2 s deliver `S 2\n` followed by 30 valid heartbeat lines in one callback. Continue ordinary heartbeats. At 1.1 s the drive target remains `[300, 300]`; no `A 2 S` and no watchdog event were emitted.

**Impact:** “Stop now” is not reliable under backlog/overflow. Continued non-motion traffic can keep the pre-stop drive active indefinitely. A burst can arise while a reset handler sleeps; this repro establishes the receiver queue policy, not an observed BLE throughput limit.

**Fix direction:** Preserve/priority-handle a validated stop, clear pending motion when it arrives, and fail closed on overflow. Bound work per loop iteration so queue processing cannot indefinitely postpone watchdog servicing. Prefer latest-per-actuator motion state over replaying a FIFO of obsolete velocities.

### R07-04 — Reset Backlogs Refresh Stale Motion At Execution Time

**Lines:** `hub/receiver.py:53-62`, `114-116`, `139-148`, `189-200`.

Inbox entries carry no receipt timestamp. `Z` blocks the only dispatcher for 250 ms; draining the inbox happens before the watchdog check, and each command refreshes `st['last']` when **executed**, not when received.

**Offline repro/result:** At 0.1 s deliver `Z 1 0\nZ 2 0\nZ 3 0\nD 4 300 300 800\n`, then send nothing. Reset acknowledgments occur at 0.354, 0.609, and 0.864 s. The first driving telemetry appears at 0.871 s, over 750 ms after the last input despite the 500 ms watchdog. At 1.103 s drive targets are still `[300, 300]`.

**Impact:** A disconnected client can cause motion to start well after its command should have expired. The advertised “hub hears nothing for 0.5 s” guarantee does not hold during queued resets. Multiple resets are not required at the minimum configured 150 ms watchdog: one reset already exceeds that interval.

**Fix direction:** Timestamp complete validated commands at receipt, reject expired drive/attachment commands, and check deadlines between dispatches. Implement settling as a nonblocking reset state machine; invalidate queued motion across reset/stop boundaries or require a fresh post-reset command.

### R07-05 — Lowering The Drive Cap Only Affects Future Drive Commands

**Lines:** `hub/receiver.py:117-130`, `169-173`; live settings integration at `app/controller.py:626-630`.

`C` changes `cfg['max_dps']` and acknowledges it without reclamping/stopping the current motor targets.

**Offline repro/result:** `D 1 400 400 800` at 0.1 s, `C 2 0 500 50` at 0.2 s, followed only by heartbeats. `A 2 C` arrives at 0.204 s, but targets and telemetry still report 400 at 1.005 s. The same problem occurs with any reduced cap below the active target, not only zero.

**Impact:** The acknowledgment does not mean the configured safety ceiling is currently enforced. The controller ordinarily sends a new drive command on its next tick while driving, which mitigates duration in that path; the receiver alone has no such bound while valid heartbeats continue.

**Fix direction:** Parse configuration atomically, then immediately apply its ceiling to current drive targets (or stop before committing), and acknowledge only after enforcement. Test live downward changes, including zero.

### R07-06 — Invalid Commands Are Treated As Watchdog Keep-Alives

**Lines:** `hub/receiver.py:111-117`, `149`, `169`, `174-175`.

Sequence and liveness are updated before command recognition/arity validation. A truncated `D` or unknown command returns an error but leaves motion unchanged and resets its timeout. This differs from a bad integer, which takes the error-stop path.

**Offline repro/result:** Send a single valid 300/300 drive at 0.1 s. From 0.2 through 1.4 s send `D <seq> 0\n` every 100 ms. At 1.507 s targets remain `[300, 300]`, state is driving, 13 `E unknown D` messages were emitted, and no watchdog fired.

**Impact:** Broken command generation/framing can silently preserve an earlier motor command rather than fail closed. Valid `H` extending the watchdog is intentional; rejected/incomplete drive input doing so is the defect.

**Fix direction:** Validate opcode, exact field count, types and permitted ranges before committing liveness/state. Give invalid motion input a consistent fail-closed behavior; never renew its motion lease merely because a sequence parsed.

### R07-07 — Clamping A Selector Activates The Wrong Attachment

**Lines:** `hub/receiver.py:149-156`; documented selector domain at `hub/protocol.py:13`.

`i = clamp(int(p[2]), 0, 1)` maps invalid indices to real motors instead of rejecting them.

**Offline repro/result:** Deliver `M 1 -1 300\nM 2 99 -300\n` at 0.1 s. At 0.305 s port C runs at 300 and port D at -300; no error was emitted.

**Impact:** An off-by-one or invalid channel field moves a different mechanism. Speed saturation is appropriate; silently changing a motor identity is not.

**Fix direction:** Reject every selector outside `{0, 1}` before any motor operation or liveness update. Include negative, 2, and very large selectors in parser tests.

### R07-08 — Failed Attachment Zeroing Still Returns A Success Ack

**Lines:** `hub/receiver.py:161-168`; consumer at `app/robot_connection.py:325-327` and `app/controller.py:304-309`, `414-416`.

`Y` suppresses all `reset_relative_position()` failures and always sends `A <seq> Y`. The client interprets that as successful zeroing.

**Offline repro/result:** Run attachment 0 at 300 from 0.1 s, send `Y 2` at 0.3 s, and inject a reset failure for C only. `A 2 Y` arrives at 0.306 s, yet final attachment telemetry is **61 degrees**, not zero.

**Impact:** Recording/export can use the wrong absolute attachment reference while the UI says positions were set to zero. Ignoring a genuinely absent optional motor is reasonable, but it must be distinguishable from failure on a connected motor or unsuccessful stopping (R07-01).

**Fix direction:** Report per-port success/absence/error, verify connected-port resets, and do not acknowledge aggregate success when a required reset failed. Take/surface a post-reset telemetry snapshot before recording relies on the new reference.

### R07-09 — Newline Framing Is Not Preserved Across Callbacks

**Lines:** `hub/receiver.py:53-60`; protocol contract `hub/protocol.py:3-4`; the laptop's proper accumulator is `hub/protocol.py:138-151`.

The receiver enqueues the final `split('\n')` element even without a newline, so an incomplete prefix can execute. It has no partial-line accumulator.

**Offline repro/result:** Deliver `M 1 0 3` at 0.1 s and `00\n` at 0.2 s. The intended complete command is `M 1 0 300\n`, but port C runs at **3**, and the suffix produces `E unknown 00`.

**Impact/qualification:** Confirmed mismatch with the documented line protocol. The current real client sends each full command in one TunnelMessage (`app/robot_connection.py:358-361`); splitting BLE packets happens **below** TunnelMessage assembly and is not evidence that hub callbacks split commands. Therefore this is low-severity parser interoperability/robustness, not a proven ordinary BLE-driving failure.

**Fix direction:** Accumulate bytes until newline with an explicit byte-length bound. If callbacks are deliberately the command boundary instead, document/enforce that transport contract and reject incomplete arity instead of accepting command prefixes.

### R07-10 — Error Stops Leave Misleading Telemetry State

**Lines:** `hub/receiver.py:80-89`, `139-145`, `193-195`, `99-100`.

The generic error path stops motor targets but never resets `st['mode']`. A parse error after a drive leaves state 1; an invalid yaw argument leaves state 3 after entering the reset branch.

**Offline repro/result:** Valid drive followed by `D 2 invalid 0 800` yields targets `[0, 0]` but telemetry state **1**. `Z 1 bad`, followed by a heartbeat, yields telemetry state **3** at 0.6 s despite the reset having failed. The former can also generate a later misleading watchdog event because `moving()` trusts mode 1.

**Impact:** Status consumers cannot reliably distinguish active drive/reset from failed commands and can remain “resetting” indefinitely.

**Fix direction:** Use an explicit idle/fault transition on every error stop; restore reset mode in `finally` or a state machine, preserving the fault cause separately.

### R07-11 — Acceleration Updates Are Dropped At Unchanged Velocity

**Lines:** `hub/receiver.py:121`, `126-130`.

Deduplication compares only velocities and mode, even though acceleration is part of each `D` command.

**Offline repro/result:** At 0.1 s send `D 1 300 300 100`, at 0.2 s send `D 2 300 300 2000`. At 0.4 s the simulator still has acceleration `[100, 100]`, so the requested ramp change never reaches the API.

**Impact:** Changing the acceleration setting while ramping at an unchanged target has no effect until another velocity/mode change. This does not prove that a real hub would modify an existing ramp identically; it proves the second API call is never made.

**Fix direction:** Include the last applied acceleration in command deduplication, or explicitly document acceleration as applicable only when velocity changes.

### R07-12 — VirtualHub Drops Commands Scheduled At Time Zero

**Lines:** `tests/virtual_hub.py:29-37`, `59-64`; `app/spike_sim_runtime.py:47-58`, `222-224`, `342-344`; `hub/receiver.py:31`, `181`.

The receiver's initial `time.ticks_ms()` advances virtual time and dispatches scheduled t=0 events before `tunnel.callback()` is registered. `FakeTunnel.deliver()` silently drops them. Existing receiver tests use `hub.config(0.0, ...)` at `tests/test_receiver.py:28`, `41`, `50`, but request the same defaults, hiding this defect.

**Offline repro/result:** `hub.config(0.0, max_dps=100, wd=150, tel=20)` followed by `D 2 300 300 800` at 0.1 s leaves targets `[300, 300]` at 0.4 s. Output contains `READY 1 500 440`, **no configuration ack**, and never applies the requested settings.

**Impact:** Future tests can claim to exercise alternate watchdog/limits while actually testing defaults. Current tests passing cannot validate those time-zero configuration requests.

**Fix direction:** Define command scheduling relative to receiver-ready, queue transport deliveries until callback registration, or schedule setup after readiness and assert its ack/config values. Use deliberately non-default test settings so silent loss is observable.

## Real Hub API Compatibility And Hardware-Unverified Concerns

No definite public SPIKE App 3 call-signature mismatch was found in the receiver. The public API references corroborate synchronous `motor.run`, `motor.stop(..., stop=motor.HOLD)`, `motor_pair.pair`, `move_tank(..., acceleration=...)`, `motor_pair.stop(..., stop=...)`, `relative_position`, `reset_relative_position`, `tilt_angles`, `reset_yaw`, and `light_matrix.show_image(IMAGE_ARROW_N)`. The receiver correctly awaits `runloop.sleep_ms`, not synchronous continuous-motion calls.

The following are **validation gaps/conditional concerns, not confirmed physical-hub failures**:

| Concern | Severity If It Fails | Exact Local Lines / Evidence | Validation And Fix Direction |
|---|---|---|---|
| Undocumented tunnel availability, callback scheduling and send behavior | High: no reliable control channel | `hub/receiver.py:37-50`, `53-64`, `181`; fake API at `app/spike_sim_runtime.py:208-224`, `267` simply implements the desired contract | Community source below corroborates byte `send()` and one-argument callback, but is not proof for this hub's firmware. Pin supported firmware; validate interface attributes/startup handshake and report failures explicitly. Callback registration itself is outside the lookup exception handler. |
| Actual stop/error semantics and program termination | High: motor stop timing or cleanup may differ | `hub/receiver.py:35`, `71-89`, `193-207`; fake pair/stop methods at `app/spike_sim_runtime.py:285-325` never fail naturally | Validate disconnected/stalled/overloaded motors, stop failure and automatic HubOS cleanup. R07-01/R07-02 establish unsafe Python assumptions, not physical coast/HOLD duration. The center-button claim (`receiver.py:12`) relies on firmware; receiver code does not implement it. |
| Motor-type limits differ from the universal 1100 cap | Medium: rejection/saturation at allowed settings | `hub/receiver.py:27`, `119-120`, `151`, `170`; public motor docs give medium ±1110, large ±1050, small ±660 deg/s | Verify installed motor types and firmware range behavior; use per-device supported caps. Defaults 440 drive/400 attachment are below these maxima. Do not claim that 1100 definitely crashes a large motor without hardware evidence. |
| Startup attachment HOLD is skipped when cached speed is zero | Medium if prior actuation survives program transition | `hub/receiver.py:33`, `71-77`, `178-182` | Startup `stop_motors()` only actually stops the drive pair; attachment cache starts zero. Validate firmware takeover behavior, or unconditionally attempt HOLD on connected configured attachment ports. No prior physical motion was tested. |
| Gyro face, settle time, nonzero reset units/range | Medium: wrong heading reference | `hub/receiver.py:107`, `139-148`; ideal gyro/reset at `app/spike_sim_runtime.py:171-180`, `250-258`; reset test only zero at `tests/test_receiver.py:73-80` | `tilt_angles()[0]` decidegrees and clockwise-negative sign match the reviewed references and protocol conversion. The source reviewed does not independently pin the nonzero `reset_yaw` argument's unit/range. Current client sends zero (`robot_connection.py:334`). Validate installed orientation and bounded settling rather than declaring a proven tenfold-unit bug. |

### External Evidence Consulted

- [Public Python API help](https://spike.legoeducation.com/prime/modal/help/lls-help-python) appeared in indexed results; direct fetch returned an app shell. Signature checks also used the readable community API reference, so this audit does not claim a firmware execution test or fully version-pinned official specification.
- [Motor API reference](https://jvolkening.github.io/lego-spike-python-v3-docs/generated/motor.html), [motor_pair](https://jvolkening.github.io/lego-spike-python-v3-docs/generated/motor_pair.html), [motion_sensor](https://jvolkening.github.io/lego-spike-python-v3-docs/generated/hub.motion_sensor.html), and [light_matrix](https://jvolkening.github.io/lego-spike-python-v3-docs/generated/hub.light_matrix.html).
- [RemoteHub `src/hub_program.py`, commit `33d1f977bb7a6d7c161f331a13f63102a184c5db`](https://github.com/Zylex2902/RemoteHub/blob/33d1f977bb7a6d7c161f331a13f63102a184c5db/src/hub_program.py): line 37 uses `hub.config['module_tunnel']`; lines 61-71 send encoded bytes and decode callback data; line 365 registers `tunnel.callback(on_data)`. This corroborates the undocumented interface's community usage, not its continued presence on an untested hub.

## Test Coverage Assessment

The existing tests meaningfully exercise normal drive/stop, clamping, heartbeat/watchdog, zero-yaw reset, attachment motion and older telemetry parsing. A separate injected missing-attachment read returned `NO_MOTOR == -999999` without crashing, matching the guarded `att_pos()` design (`receiver.py:92-96`).

They do not test the findings above. In particular:

- `FakeTunnel` mirrors the receiver's assumed tunnel interface, and protocol-path tests reuse the same `SpikeRuntime` (`tests/fake_hub.py:103-107`); passing both suites is not independent firmware/API validation.
- Fake motor reads create missing attachment state instead of modeling absent hardware (`app/spike_sim_runtime.py:157-164`, `282-288`). Pairing accepts any ports and fake APIs omit motor range/error/status behavior (`316-329`).
- `_Anything` accepts every display/attribute call (`195-205`, `259-266`), so constants/signature mistakes would not be detected there.
- Attachments stop instantaneously in the simulator (`299-302`); drive deceleration and gyro stability are idealized. Real stop distance, settling, encoder reset under load and motor stall behavior remain unverified.
- Fake ticks never wrap (`342-352`), and the fake runloop does not model cooperative task scheduling (`357-366`). The receiver uses wrap-aware `ticks_diff`/`ticks_add` correctly in its ordinary loop, but wrap-boundary and callback scheduling behavior have not been tested here.
- Prioritize strict fake-device errors and assertions on actual stop **attempts**, not only cached telemetry. Add readiness-aware scheduling, overflow/stale-queue tests and fault-injected failure cleanup tests before extending normal-path coverage.

## Reproduction Appendix

Run the following from the repository root with `PYTHONDONTWRITEBYTECODE=1 .venv/bin/python - <<'PY'` and a closing `PY`. It edits no project files and never constructs a physical transport. These snippets mirror the probes executed during this audit; each new `VirtualHub` isolates state.

```python
from pathlib import Path
from app.settings import Settings
from tests.virtual_hub import VirtualHub

settings = Settings(Path('/nonexistent/receiver-audit-config.json'))

def fresh():
    return VirtualHub(settings)

def events(h):
    return [s for _, s in h.received if s.startswith(('A ', 'E '))]

# R07-03: Stop is dropped by queue truncation.
h = fresh()
h.at(.1, 'D 1 300 300 800\n')
h.at(.2, 'S 2\n' + ''.join(f'H {i}\n' for i in range(3, 33)))
for i in range(3, 11):
    h.at(i / 10, f'H {i + 40}\n')
h.run(1.1)
assert h.physics.target == [300, 300] and 'A 2 S' not in events(h)

# R07-04: A stale motion starts more than 500 ms after all input ceased.
h = fresh()
h.at(.1, 'Z 1 0\nZ 2 0\nZ 3 0\nD 4 300 300 800\n')
h.run(1.1)
first_drive = next(t for t, m in h.telemetry() if m.left_dps)
assert first_drive > .6 and h.physics.target == [300, 300]

# R07-05: Configuration acknowledgment does not enforce the new active cap.
h = fresh()
h.at(.1, 'D 1 400 400 800\n')
h.at(.2, 'C 2 0 500 50\n')
for i in range(3, 10):
    h.at(i / 10, f'H {i}\n')
h.run(1)
assert 'A 2 C' in events(h) and h.physics.target == [400, 400]

# R07-06: Truncated drives preserve the previous valid drive.
h = fresh()
h.at(.1, 'D 1 300 300 800\n')
for i in range(2, 15):
    h.at(i / 10, f'D {i} 0\n')
h.run(1.5)
assert h.physics.target == [300, 300] and 'E watchdog' not in events(h)

# R07-07: Invalid indices move both actual attachments.
h = fresh()
h.at(.1, 'M 1 -1 300\nM 2 99 -300\n')
h.run(.3)
assert (h.physics.attach[2]['vel'], h.physics.attach[3]['vel']) == (300, -300)

# R07-09: Execute a prefix before its terminating newline arrives.
h = fresh()
h.at(.1, 'M 1 0 3')
h.at(.2, '00\n')
h.run(.4)
assert h.physics.attach[2]['vel'] == 3 and 'E unknown 00' in events(h)

# R07-10/R07-11: Stale mode and discarded acceleration-only updates.
h = fresh()
h.at(.1, 'D 1 300 300 800\n')
h.at(.2, 'D 2 invalid 0 800\n')
h.run(.4)
assert h.physics.target == [0, 0] and h.telemetry()[-1][1].state == 1
h = fresh()
h.at(.1, 'Z 1 bad\n')
h.at(.4, 'H 2\n')
h.run(.6)
assert h.telemetry()[-1][1].state == 3
h = fresh()
h.at(.1, 'D 1 300 300 100\n')
h.at(.2, 'D 2 300 300 2000\n')
h.run(.4)
assert h.physics.accel == [100, 100]

# R07-12: A time-zero configuration never arrives at the receiver.
h = fresh()
h.config(0, max_dps=100, wd=150, tel=20)
h.at(.1, 'D 2 300 300 800\n')
h.run(.4)
assert h.physics.target == [300, 300] and 'A 1 C' not in events(h)

# R07-01a: One failed attachment stop prevents all future stop attempts.
h = fresh()
h.at(.1, 'M 1 0 300\n')
calls = []
original_stop = h.runtime.modules['motor'].stop
def flaky_stop(p, *, stop):
    calls.append(p)
    if len(calls) == 1:
        raise OSError('injected one-shot stop failure')
    return original_stop(p, stop=stop)
h.runtime.modules['motor'].stop = flaky_stop
h.at(.2, 'S 2\n')
h.at(.3, 'S 3\n')
h.run(1.2)
assert calls == [2] and h.physics.attach[2]['vel'] == 300
assert 'A 2 S' in events(h) and 'A 3 S' in events(h)

# R07-01b: A failed speed update forgets the old active command.
h = fresh()
original_run = h.runtime.modules['motor'].run
def flaky_run(p, velocity):
    if velocity == 400:
        raise OSError('injected rejected velocity update')
    return original_run(p, velocity)
h.runtime.modules['motor'].run = flaky_run
h.at(.1, 'M 1 0 300\n')
h.at(.2, 'M 2 0 400\n')
h.at(.3, 'S 3\n')
h.run(1.2)
assert h.physics.attach[2]['vel'] == 300 and 'A 3 S' in events(h)

# R07-02a: An ordinary periodic encoder read escapes with targets active.
h = fresh()
original_position = h.runtime.modules['motor'].relative_position
def failing_position(p):
    if p == 5 and h.clock.now() >= .2:
        raise OSError('injected disconnected drive encoder')
    return original_position(p)
h.runtime.modules['motor'].relative_position = failing_position
h.at(.1, 'D 1 300 300 800\nM 2 0 300\n')
try:
    h.run(1.2)
except OSError:
    pass
else:
    raise AssertionError('expected receiver to exit on periodic read failure')
assert h.physics.target == [300, 300] and h.physics.attach[2]['vel'] == 300

# R07-02b: A failed pair stop prevents attempts on both healthy attachments.
h = fresh()
original_pair_stop = h.runtime.modules['motor_pair'].stop
def failing_pair_stop(*args, **kwargs):
    if h.clock.now() >= .2:
        raise OSError('injected pair stop failure')
    return original_pair_stop(*args, **kwargs)
h.runtime.modules['motor_pair'].stop = failing_pair_stop
h.at(.1, 'M 1 0 300\nM 2 1 300\n')
h.at(.2, 'S 3\n')
try:
    h.run(1.2)
except OSError:
    pass
else:
    raise AssertionError('expected receiver to exit on pair stop failure')
assert h.physics.attach[2]['vel'] == h.physics.attach[3]['vel'] == 300

# R07-08: An unsuccessful reset is acknowledged as successful.
h = fresh()
original_reset = h.runtime.modules['motor'].reset_relative_position
def failing_reset(p, value):
    if p == 2:
        raise OSError('injected encoder reset failure')
    return original_reset(p, value)
h.runtime.modules['motor'].reset_relative_position = failing_reset
h.at(.1, 'M 1 0 300\n')
h.at(.3, 'Y 2\n')
h.run(.5)
assert 'A 2 Y' in events(h) and h.telemetry()[-1][1].att1 != 0
print('All reported offline reproductions confirmed.')
```
