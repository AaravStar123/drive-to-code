# Desktop Feature Implementation

## Delivered

### Robot Setup

- Default two-step setup: **Your PID → Your motors → Save**. The original six-step workshop remains optional under Advanced.
- Automatic, non-executing inference of supported numeric values/expressions, function arguments, units, original wiring, and mission entries. The source is re-inferred server-side on save; existing motor choices are preserved and old PID overrides are cleared.
- Paste Python or upload a `.py` file; statically inspect functions, parameters, constants, original wiring, and startup calls.
- Assign left/right drive motors and both attachments on the A–F diagram; name attachments and invert their logical direction.
- Keep original PID wiring separate from desired wiring, allowing consistent simultaneous port swaps in full-program exports.
- Explicit argument maps, optional trailing defaults, async functions, distance units, speed units, and absolute/relative turn contracts.
- Editable detected/custom constants; recognized calibration values share one effective configuration across driving, recording, preview, and export.
- Named robot profile import/export, dirty-draft handling, built-in restoration, validation before committing, and atomic configuration persistence.
- The shipped `hub/robot_pid.py` and its original backup remain byte-identical to the reviewed commit.

### Attachment Startup

- Independent `none`, `zero`, or `absolute` startup modes for both configured attachments, including attachments unused later in the route.
- `zero` changes the encoder reference without moving; `absolute` moves to the selected 0–359° shaft angle, holds, then establishes route zero.
- Configurable speed, bounded timeout, missing-motor policy, failure propagation, and motor cleanup.
- Receiver protocol 2 prevents older receivers from silently interpreting individual-zero requests as resetting both attachments.

### Controls and Desktop QoLs

- Every listed control action is rebindable: driving, precision, attachment directions, presets, recording, stops, undo/redo, route editing, file actions, setup, and diagnostics.
- Physical key codes, aliases, modifiers/chords, conflict detection, capture UI, resets, persistent named control profiles, and JSON import/export.
- Source-owned keyboard/pointer state; release one alias without erasing another, and require fresh input after reconnect, E-stop, focus loss, or modal/profile changes.
- Help and labels reflect bindings. Native slider navigation and button activation are preserved; letter driving works after clicking Record.
- Draft-preserving route editing, current-generation code copying, synchronized run-slot confirmation, and explicit preference persistence.
- Atomic route autosave/recovery, history-aware calibration, renamed-route history, validated imports, and collision-resistant exports.

### Live Robot Health

- Battery percentage with simulated/stale/unavailable labels.
- Motor role and port, live relative encoder degrees, available absolute angles, unused-port inventory, and missing/stale motor state.
- Fresh-telemetry refresh and individual attachment encoder-zero actions while idle.

### Runtime and Correctness Work

- Mode-aware stopping for autonomous/manual operation; invalidate pending starts and stale drive commands on STOP.
- Checked stop/configuration acknowledgments, serialized uploads, bounded requests, waiter cleanup, connection-generation ownership, and actual telemetry freshness.
- Receiver stop barriers, stale-command handling, fault cleanup, per-motor inversion, and immediate drive-cap changes.
- Preserve attachment reversals/speed changes and segment start order; use signed encoder odometry, planned route endpoints, and fresh final recording telemetry.
- AST-span constant/startup transforms, generated-name allocation, metadata escaping, full-circle arc sweeps, helper-bearing fragments, and attachment timeout propagation.
- Process-isolated, wall-bounded previews; bounded traces/console/IPC; improved async motor/runloop, absolute position, feedback, pair, and ramp simulation.
- Local-origin/Host enforcement, operation-specific HTTP methods, structured input errors, responsive WebSocket stop dispatch, control ownership, and bounded output queues.

## Desktop Launchers

| Host | Install | Launch |
|---|---|---|
| macOS | `scripts/Install.command` | `scripts/Launch.command` |
| Windows | `scripts/install.bat` | `scripts/run.bat` |
| Linux | `bash scripts/install.sh` | `bash scripts/run.sh` |

Python minimum: **3.11**. The macOS launcher builds a private, ad-hoc-signed Python host with the required Bluetooth usage description. It does not modify the system Python installation. The copied host's main bundle, dependency imports, purpose text, and signature were verified on this machine.

Follow-up launch correction: the host is opened through LaunchServices, rather than directly as a child of the embedding editor. A real scan attempt exposed that direct launch could inherit the editor's privacy attribution even with correct bundle metadata. The corrected running host was verified to be parented by launchd (PID 1); a new physical scan was not initiated as part of the follow-up.

The GitHub Actions matrix covers macOS, Windows, and Linux with Python 3.11 and 3.14. That workflow has been added, not executed remotely during this session.

## Verification

- **933 Python tests passed in 36.58 seconds** on macOS arm64 / Python 3.14.6 (including release regressions and the Windows CI follow-up).
- **97 Node tests passed**, covering controls, persistence, diagnostics, setup, logs, and HTTP/WebSocket route ordering.
- JavaScript syntax checks, Bash syntax checks, and diff whitespace checks passed.
- A real Chromium desktop acceptance workflow passed at 1440×1080 and 1280×800:
  1. Paste PID, inspect, remap F/E to A/B, name an attachment, change calibration, configure 90° startup, review/save.
  2. Capture a new forward binding and retain it through browser reload.
  3. Connect the simulator; read battery and assigned motor degrees.
  4. Record with the rebound key and an attachment; generate the custom program; complete an isolated preview.
  5. Verify native slider keys, modal release, fresh-input E-stop rearm, and clean disconnect.
  6. Confirm no page exceptions or horizontal overflow at the smaller desktop size.

Screenshots: [desktop](verification/desktop-overview.png), [setup review](verification/robot-setup-review.png), [control editor](verification/controls-editor.png), [1280px desktop](verification/desktop-1280.png).

### Screenshot Controller Follow-Up

- Added `hub/examples/blocks_pid.py` and read-only Python/profile download endpoints.
- **13 controller-specific checks passed**, including extraction, profile units, full forward/reverse distances, sub-50° travel, generated drive/turn/attachment routes, forward/reverse arc helpers, correction direction, wrap crossing, long attachment movement, and stall cleanup.
- The combined controller-example and setup/API check run passed **37 tests**.
- Active settings are not changed by downloading either template. Original PID files remain untouched.

### Automatic Setup and Connection Follow-Up

- Used 30 focused agents: two automatic-setup builders and 28 narrow compatibility reviews. Point-in-time review notes are in `verification/parallel-*.md`; some intentionally describe intermediate implementation states, not final defects.
- Verified the default browser flow against the real local API: paste the Blocks source, infer degrees/gains/functions, select A/B instead of source B/A, save, replace the source with a changed gain, retain chosen motors, generate and successfully preview. No manual calibration/function/unit fields were required. Screenshots: [source](verification/auto-source.png), [motors](verification/auto-motors.png).
- Connection preparation now distinguishes an explicit program-STOP NACK from timeout/malformed responses. A preparatory NACK does not claim the hub is stopped; receiver upload, START, READY, configuration, and fresh telemetry must all succeed. Explicit/emergency STOP remains strict.
- Empty-slot clear NACK can proceed to the authoritative upload acceptance check. Negotiated local BLE packet size, logical message size, and CRC-aligned chunks are enforced.
- An optional expected hub name is checked before any program write, protecting a targeted retry when an advertisement name differs from its RPC name.
- Corrected static port aliases in the Blocks template, relative-turn wrap, arc correction caps, source binding invalidation, shortcut/focus handling, diagnostic freshness, stop cancellation, and desktop installer checks.
- Live retry found no currently advertising hub. The operator selected **Finish without retry**; the updated app is left running for a manual connection. A successful receiver startup on AURA has not yet been claimed.

### Fifty-Agent Pre-Push Verification

All 50 review scopes completed. Initial results were 18 PASS, 30 FAIL, and 2 LIMITED; the confirmed regressions were then corrected and checked in the combined suites. Read the [pre-push verification summary](verification/PRE_PUSH.md) for the fixes, test evidence, and remaining validation boundaries. Individual initial FAIL headings are historical review snapshots, not the final regression-test result.

The header now has a **Log** button with live history and copying. Persistent STOP controls use reserved layout space. A real isolated Chromium pass verified automatic PID setup, remapped preview, live logging, and non-overlapping controls at desktop sizes.

The first native CI matrix passed macOS/Linux on both Python versions. Windows exposed a POSIX-only permission assertion and a recording snapshot race. The assertion now applies only where POSIX permissions exist; telemetry requests now correlate replies with their command sequence instead of accepting an already-in-flight periodic packet. Three deterministic regressions cover same-tick replies, sequence wrap, and concurrent requests.

## Audit and Remaining Boundaries

`BUG_REPORT.md` records **103 distinct findings in the original commit**, with reproductions. It is a historical baseline, not a claim that every finding was fixed in this feature build.

- Physical hub/firmware behavior and native Windows/Linux execution were not exercised here. The platform scripts and CI matrix provide those verification paths.
- Arbitrary dynamic/imported/decorated PID callables require plain wrapper functions with explicit contracts. Custom arc generation requires the documented heading-PID dependencies. Wiring/inversion and constant adaptation require full-program export; the route fragment reports that dependency.
- Exact unsampled movement transitions and high-speed/sparse-telemetry yaw aliasing still require a protocol/rate design change. Final recording stop now obtains fresh telemetry, but that does not reconstruct missing intermediate samples.
- The immutable legacy PID retains its documented yaw-wrap behavior and some audited physical-motion limitations, including stalled-loop termination and low-speed floors. Process timeouts protect previews; they do not add a hardware watchdog to arbitrary exported PID loops.
- Some lower-level parser/test-double audit findings remain separate repair work. Preview isolation is a bounded process boundary, not an OS security sandbox for untrusted Python.

## No-PID Code Generation (supersedes the PID sections above)

The user-PID workflow described under **Robot Setup**, **Screenshot Controller
Follow-Up** and **Automatic Setup** has been removed. There is one mode:

- Generated programs are self-contained SPIKE App 3 Python using only `hub`,
  `motor`, `motor_pair`, `runloop` and `time`. They define their own bounded
  helpers (`drive`, `turn`, `arc`, `attachment`, `attachment_startup`,
  `reset_gyro`) with stall/deadline exits and guaranteed motor stops, and
  `app/program_check.py` verifies that every name and import resolves on the
  hub before a program is shown, exported, previewed or run.
- Wiring, inversion, `DEG_PER_CM`, `MAX_DEG`, `MAX_DRIVE_PCT`, `att_max_deg`
  and manual-driving acceleration come from robot settings. PID gains are no
  longer settings; old `config.json` files with `pid`, `pid_file` or gain keys
  still load and those keys are ignored.
- Removed modules: `app/pid_profile.py`, `app/pid_inference.py`,
  `app/example_profiles.py`. Removed endpoints: `/api/pid_analyze`,
  `/api/pid_infer`, `/api/pid_template`, `/api/robot_template`,
  `/api/settings_from_pid` and `/api/setup`; robot setup (ports and motor
  directions) saves through `/api/settings`.
- `hub/robot_pid.py`, its backup and `hub/examples/blocks_pid.py` were deleted;
  nothing in the app or tests used them (they remain in git history).
- Round-trip simulator replay (drive, turn, reverse) ends within ~1.3 cm of the
  recorded pose without settle pauses (previously up to 15 cm) and within
  ~0.2 cm with `settle_ms = 400`.

## Dev-team integration (branch `dev-team-upgrade`)

Four squads' branches merged onto `main`: Platform & CI (server boundary,
launcher, scripts, ruff, CI matrix), Robot Link (receiver protocol 3, strict
COBS, connect retries), Motion & Codegen (no PID, self-contained programs,
settle between moves, B013 arcs) and the UI revamp (stepper layout, themes,
ports-only setup, preview playback). Integration fixes:

- `/api/health` from Platform kept; every PID endpoint and `/api/setup` gone,
  and the server-boundary test lists updated to the surviving endpoints.
- `Settings` load keeps Platform's typed `SettingsError` (also for unreadable
  files) and Motion's silent drop of retired PID keys.
- `launcher.py --check` no longer checks a PID file.
- The moved pre-push callable test (user-PID function binding) was removed; the
  moved route-geometry test now expects edited arcs to convert from their
  planned geometry (B013) instead of being refused.
- Settings dialog calibration is `DEG_PER_CM`, `MAX_DRIVE_PCT`, `MAX_DEG`;
  code-panel highlighting names the generated helpers.
- Receiver protocol 3 requires uploading `hub/receiver.py` once (automatic on
  Connect unless disabled); documented in the README.
