# Agent 09 — Browser/UI Audit

## Scope And Verification

- Audited `app/web/app.js` (553 lines), `app/web/index.html` (260 lines), and `app/web/style.css` (207 lines). Read the relevant controller, HTTP/WebSocket, route-import, settings, code-generation, and simulator contracts.
- No application source edits, browser windows, hub connections, or subordinate agents. The audit artifacts are this report and the subsequently authorized `audit/repro_web.cjs` reproduction harness.
- Executed the actual `app.js` in Node v25.9.0 using `node:vm`, a small DOM/event/WebSocket stub, manually triggered timers, and deferred `fetch` responses. This exercises real application handlers without a browser or network. DOM stubs record HTML strings; they do **not** prove event-handler execution in a browser.
- Independently checked import acceptance and route/code payload construction using `Route.from_json`, `Route.summary`, `Movement.to_dict`, and `generate_route_code`. Checked settings validation with an in-memory `Settings` instance. Python ran with `PYTHONDONTWRITEBYTECODE=1`; no configuration was saved.
- HTML attribute parsing was independently checked with Python's `html.parser`. Injection findings follow from accepted strings reaching native `innerHTML` sinks; no exploit was run against the app.
- Severity: **High** = unintended motor-control behavior or same-origin script injection; **Medium** = broken workflow, data loss/misdirection, or persistent display corruption.

## Executable Offline Reproduction

The original Node VM/DOM-stub harness is preserved in `audit/repro_web.cjs`, expanded with named cases and executable assertions. From the repository root:

```sh
node audit/repro_web.cjs
```

It loads the actual current `app/web/app.js` unchanged, seeds control identities/types from `index.html`, and prints the app source SHA-256. It requires Node.js 18+ and no package installation. All application HTTP, WebSocket, clipboard, timer, dialog, pointer-capture, and canvas interfaces are stubs; it opens no browser or server and writes no files.

**Interpretation:** Passing cases assert that the audited defects are reproducible, not that production behavior is correct. Fixing a finding should cause its corresponding reproduction assertion to fail until the harness is deliberately converted into a fixed-behavior regression test. Cases cover WEB-01 through WEB-05, the WEB-08 response/cache races, WEB-09 draft loss, WEB-10 animation termination, and WEB-11 file-open ordering. Supplemental checks preserve the WEB-06/07 HTML strings and verify the WEB-12 displayed slot and WEB-13 client-side cross-channel ordering; they do not execute injected HTML, upload a program, or exercise Python persistence. Control assertions verify ordinary keyup/blur/hidden-tab release and healthy animation scheduling.

**Recorded run:** Node v25.9.0 completed **23/23 cases, 114 assertions passed**, exit status 0. Source `app.js` SHA-256: `348716554c21120485308198aedd81275eb805f446b9ecfde2b9b2da1c45f9c1`. This is offline JavaScript/control-flow evidence, not browser DOM parsing, CSS layout, native default-action, real transport-timing, or hardware validation.

## Findings

### WEB-01 — High: Releasing One Input Deletes Another Input's Held Keys

**Locations:** `app/web/app.js:13`, `37–40`, `51–65`, `78–89`; pad combinations at `app/web/index.html:41–49`.

**Defect:** One `Set` represents logical actions across all physical keys and pointers. There is no per-`pointerId` or per-physical-key ownership. Every pointer's release deletes every logical key belonging to that pad element, even when another pointer or keyboard key still holds it. Keyboard aliases have the same defect.

**Repro:**

1. With controls enabled, hold the straight-forward pad (`w`) with pointer 1.
2. Hold forward-left (`w a`) with pointer 2.
3. Release pointer 1 while continuing to hold pointer 2.
4. The actual handlers leave `held = ["a"]` and transmit it. The still-held forward-left control now produces a pivot, rather than an arc. `Controller.set_keys` delays the arc-to-pivot transition briefly but does not restore the missing forward key (`app/controller.py:223–239`).

**Additional confirmed case:** Hold keyboard W and ArrowUp, then release ArrowUp. `held` becomes empty even though W is still down. W's repeat events cannot restore it because `e.repeat` is rejected. Mixing keyboard W with a forward-left pointer produces the same ownership loss.

**Impact:** Multi-touch steering can unexpectedly become a spin; mixed inputs or aliases can unexpectedly stop or change a commanded movement.

**Fix direction:** Track inputs by physical source (`KeyboardEvent.code`, pointer ID), derive the union of logical actions, and release only the ending source. Ignore release/capture-loss events for untracked pointers.

### WEB-02 — High: WebSocket Reconnect Replays Stale Drive State

**Locations:** `app/web/app.js:17–26`, `51–55`, `74–75`, `155`.

**Defect:** `ws.onclose` updates only the banner and schedules reconnection. It does not clear `held`, disable controls, or mark the transport unavailable in application state. The new socket's status snapshot can still contain `controls: true`, because the hub itself remained connected.

**Repro:** Hold W; close the app WebSocket without a window-blur/visibility event; invoke the scheduled reconnect; deliver the normal connected status; run the next keepalive interval. No new keydown is needed.

**Offline result:**

```text
WS closed: {"held":["w"],"controls":true}
WS reconnect without keydown: {"type":"keys","keys":["w"]}
```

**Contract:** The old socket's server cleanup stops the robot (`app/ui.py:55–58`), but `stop_now` does not make controls unavailable (`app/controller.py:259–263`, `133–135`). The replay therefore restarts driving after that connection-loss stop. During the outage, the stale enabled UI also accepts commands that `send()` silently drops.

**Impact:** Reconnection automatically rearms a stopped drive, and disconnected controls misrepresent whether commands can reach the app.

**Fix direction:** On socket loss, invalidate the transport and held-input state immediately. Require an established socket and authoritative enabled status for input acceptance, and a fresh physical input after reconnection.

### WEB-03 — High: Received E-stop State Does Not Invalidate Local Held Inputs

**Locations:** `app/web/app.js:29`, `54–55`, `74–75`, `98–100`, `155–156`.

**Defect:** The local `estop()` handler clears `held`, but receiving a status with `estop: true` does not. `renderStatus` clears held inputs only for `!s.controls`. The server intentionally reports controls independently of the E-stop latch (`app/controller.py:133–135`, `641–651`). Keepalives continue transmitting the retained input even while E-stop is latched.

**Repro:** With W held, deliver an E-stop status from another WebSocket client that does not blur this UI, then deliver the clear-E-stop status and run the 100 ms timer. The VM retained `["w"]` through both statuses and sent it again after clearing. A single-UI variant is pressing W after sending local E-stop but before its delayed status acknowledgment arrives; the stale `state.status.estop === false` still accepts W.

**Contract:** `Controller.emergency_stop` clears server keys, but subsequent `set_keys` accepts/repopulates them; `clear_estop` clears them again, and the next browser timer repopulates them (`app/controller.py:223–239`, `249–269`).

**Impact:** Clearing the latch can restart movement without a fresh drive-key press following the E-stop transition.

**Fix direction:** Clear every local input source on received E-stop, disable inputs locally as soon as E-stop is requested, and invalidate held input when clearing the latch. Rearm only on a new physical input.

### WEB-04 — High: Opening A Modal Leaves Driving Alive And Disables Space E-stop

**Locations:** `app/web/app.js:45–50`, `67–75`, `365`, `376`, `416`; modal markup at `app/web/index.html:210–255`.

**Defect:** Dialog openers call `showModal()` without `releaseAll()`. A modal does not itself constitute a window blur. Existing keyboard input therefore continues through the keepalive timer. Meanwhile `keydown` returns for **every open dialog before checking Space**, and the large background STOP button is inert behind a native modal.

**Repro:** While holding W, open Settings with the mouse (or, in real mode, open Run on robot). Keep W held and press Space. No `estop` message is sent; the timer continues sending W. The offline event test with an open dialog produced only:

```text
[{"type":"keys","keys":["w"]},{"type":"keys","keys":["w"]}]
```

**Impact:** Driving continues while attention is in a dialog and the advertised Space emergency shortcut is unavailable. Releasing W or pressing Escape still works; the defect is not a claim that all stopping paths are gone.

**Fix direction:** Stop/release inputs before any modal opens, including after awaited Settings loading. Keep an emergency-stop path available independently of dialog/typing shortcut suppression. Do not let ordinary dialog key handling maintain a previous drive command.

### WEB-05 — High: Native Slider Arrow Keys Start The Robot

**Locations:** `app/web/app.js:37–55`; range controls at `app/web/index.html:56`, `61`, `83`.

**Defect:** `isTyping()` explicitly excludes `type="range"` and `type="checkbox"`. Consequently a focused speed/arc/attachment-speed range sends ArrowUp/Down/Left/Right through the drive mapping and cancels the browser's native range adjustment.

**Repro:** Connect to the simulator, focus the speed slider, and press ArrowUp intending to adjust speed. The actual keyboard handler calls `preventDefault()` and sends `{ "type": "keys", "keys": ["w"] }`. Left/Right similarly request a pivot. The VM confirmed both the outgoing W command and cancellation of the native action.

**Related keyboard breakage:** Outside dialogs, Enter is always consumed by `clear_estop` (`app.js:50`), so tabbing to Connect, Settings, Save route, or Apply and pressing Enter does not activate that button. Space is also consumed globally. The pad itself consists of non-focusable `div`s (`index.html:41–49`, `72–80`).

**Impact:** Routine keyboard operation of an adjustment control can cause physical motion; ordinary buttons cannot be operated through their native keyboard activation outside dialogs.

**Fix direction:** Respect focused interactive controls for drive and ordinary action shortcuts. Preserve a deliberate emergency shortcut separately; do not translate native range navigation into drive inputs.

### WEB-06 — High: Imported Route Metadata Is Inserted As Active HTML

**Locations:** `app/web/app.js:218–220`, `251–255`; import acceptance at `app/route_model.py:55`, `66–72`, `92–94`, `311–320`; HTTP bridge at `app/ui.py:108–111`.

**Defect:** Raw encoder metadata is interpolated into `edRecorded.innerHTML`; attachment `port` is interpolated into timeline HTML. Imported fields are not restricted to numbers/valid port letters by `Movement.__post_init__`. Escaping of notes and the generated-code panel does not protect these separate sinks. Imported `label` was checked and is **not** an injection route: the server recomputes it from a validated movement type.

**Repro:** Open the following route and select its movement:

```json
{
  "format": "fll-drive-recorder-route",
  "version": 1,
  "name": "UI audit",
  "movements": [{
    "type": "forward",
    "distance_cm": 10,
    "source": "inserted",
    "encoder": {
      "left_start": "<img src=x onerror=\"document.body.dataset.audit=1\">",
      "left_end": 10,
      "left_delta": 10,
      "right_delta": 10
    }
  }]
}
```

The marker payload is only an illustration of the HTML boundary; it does not issue API calls. Python confirmed this file can be imported, summarized, and turned into a generated route/code payload. The actual JS produced:

```html
recorded: heading 0° → 0°, 0 s<br>port F <img src=x onerror="document.body.dataset.audit=1"> → 10 (Δ 10) · port E Δ 10
```

Attachment `encoder.att_start`/`att_end` reach the same sink. An imported attachment's arbitrary `port` reaches the timeline sink without requiring selection; Python confirmed such a value also survives route payload generation.

**Impact:** Opening/selecting a shared route can run script in the app's origin. That origin has access to the app's HTTP/WebSocket robot-control and file/export functionality.

**Fix direction:** Construct these text portions with text nodes/`textContent`, or escape every interpolated value. Validate imported encoder values and ports on the server as a second boundary.

### WEB-07 — Medium: Settings Escape Function Does Not Escape Attribute Quotes

**Locations:** `app/web/app.js:294`, `429–431`; settings validation at `app/settings.py:163–170`.

**Defect:** `esc()` escapes only `&`, `<`, and `>`, but Settings uses its output in a double-quoted `value` attribute. Attachment names permit arbitrary strings, including double quotes.

**Repro:** Save an attachment name `My "claw"` through Settings. The save handler reloads settings and creates `value="My "claw""`. HTML parsing yields the input value `My ` plus a stray `claw""` attribute. Save again and the truncated value replaces the original name.

**Confirmed output:**

```text
Quoted setting accepted: attachments.att1_name: Attachment 1 -> My "claw"
Parsed input attributes: value='My ', claw""=<empty>
```

An accepted name `Arm" onfocus="document.body.dataset.audit=1` parses into an actual `onfocus` attribute as well. This is a stored attribute-injection sink, though entering one's own name through the form is self-injection; an external exploitation path would require attacker-controlled configuration/settings data.

**Impact:** Ordinary quoted names are corrupted on reload/save; crafted values can add executable DOM attributes.

**Fix direction:** Create the input element and assign `.value`, `.type`, and `.dataset` properties. If HTML templates remain, use attribute-context escaping including `"`.

### WEB-08 — Medium: Full-program Requests Can Overwrite Newer State Or The Wrong Tab

**Locations:** `app/web/app.js:30`, `307–325`.

**Defect:** Every relevant route message/tab click starts an independent `loadFull()` with no request generation, route identity, or cancellation. Every success overwrites `state.fullProgram`; the failure path writes to the code panel without even checking the active tab. Copy remains enabled before the selected program has loaded.

**Repros confirmed with deferred fetch responses:**

1. Start requests A and B, resolve B with `NEW program`, then A with `OLD program`. Both the cache and full-program panel end on `OLD program`.
2. Start Full program, switch to Route function, then reject the full-program request. The Route function panel is replaced by `# Could not build the full program: ...`.
3. Enter Full program for the first time and click Copy before fetch resolves. The clipboard receives the initial empty string and the UI reports success. On subsequent loads it copies the previous full program.

**Impact:** Displayed/copied code can be stale or empty, and late failures corrupt the selected tab's display. The Export endpoint independently rebuilds code; this finding concerns the preview/cache/clipboard path.

**Fix direction:** Version derived-code requests by route/settings generation, commit only the current response, and apply errors only to their owning tab. Disable Copy until the selected generation is ready, or await that generation explicitly.

### WEB-09 — Medium: Route Broadcasts Silently Erase Unapplied Editor Changes

**Locations:** `app/web/app.js:30`, `194–228`, `234–249`.

**Defect:** Every route message rebuilds the editor and assigns every field from server state, regardless of focus or dirty state. Unlike `routeName`, none of the editor inputs is protected. Route updates arrive when recording finalizes/merges movements, another client edits, or even this client renames the route.

**Repro:** Select a movement with distance 10 and notes `original`; type distance 123 and notes `draft` without applying; receive an otherwise identical route broadcast with a renamed route. The actual handlers reset the fields to `10` and `original`.

**Impact:** In-progress distance, heading, type, port, and notes edits disappear silently, sometimes while the operator is typing.

**Fix direction:** Maintain an editor draft keyed by movement ID, track dirty fields, and reconcile server snapshots without overwriting a dirty draft. Handle deletion/conflicting edits explicitly rather than relying on the selected numeric index.

### WEB-10 — Medium: One Imported Coordinate Error Permanently Stops Canvas Rendering

**Locations:** `app/web/app.js:498–499`, `536`; import shape validation at `app/route_model.py:58–59`, `66–72`, `92–94`, `311–320`.

**Defect:** The drawing loop spreads unvalidated `start_xy`/`end_xy`. Its next `requestAnimationFrame(draw)` is scheduled only at the end. A thrown exception leaves no next animation frame, even after later route data is corrected.

**Repro:** Open a route with a normal forward movement plus `"start_xy": null`, leaving Show route checked. Python confirmed the file imports and produces route/code/summary data. Calling the real `draw()` against the accepted movement throws:

```text
m.start_xy is not iterable (cannot read property null)
```

No next frame is scheduled. Opening a valid route or clearing the malformed route does not restart the animation loop, because `onMessage` only renders the DOM route panel.

**Impact:** A malformed/shared route freezes the field, live robot position, trail, and preview until the page is reloaded. This does not imply the keyboard handlers or server stop working.

**Fix direction:** Validate coordinate arrays as exactly two finite numbers during import and at the rendering boundary. Skip/report invalid movements, and make animation scheduling resilient to per-frame rendering failures.

### WEB-11 — Medium: Open-route Response Ordering Leaves An Orphaned Editor

**Locations:** `app/web/app.js:341–349`, `234–249`, `269–278`; server broadcast/response ordering at `app/controller.py:506–513`, `app/ui.py:27–31`, `108–111`.

**Defect:** The successful file-open HTTP handler resets `state.selected = -1` **after** awaiting the API but never calls `renderRoute()`/`renderEditor()`. If the WebSocket route update arrived first, the new route has already rendered using the old selected index. HTTP and WebSocket receipt ordering is not synchronized.

**Repro:** Select movement 0 in an existing route. Start Open route for a nonempty file. Deliver its route broadcast before resolving the HTTP response. The editor shows the imported movement as `#1`; afterward `state.selected` becomes `-1` but that editor stays visible. Clicking Apply sends `route_op/update` with `index: -1` and fails (`Route._check`, `app/route_model.py:151–153`). The VM reproduced the exact outgoing invalid operation.

**Impact:** A normal file-open ordering presents editable controls that no longer correspond to any selection; Apply/Delete/Duplicate act on an invalid index until a new selection/render occurs.

**Fix direction:** Apply route identity, selection reset, and the corresponding render atomically. At minimum rerender after resetting selection; ideally associate route snapshots with the open/new operation instead of depending on cross-channel timing.

### WEB-12 — Medium: Run Confirmation Always Names Slot 18

**Locations:** `app/web/index.html:247`; `app/web/app.js:365–369`, `406–410`.

**Defect:** The run dialog's `runSlot` is literal `18` and is never assigned anywhere in JS. The same UI exposes configurable `hub.run_slot`, while `Controller.run_on_robot` actually uploads to that configured value (`app/controller.py:568–576`).

**Repro (contract-confirmed):** Change `hub.run_slot` to 17 in Settings, save, and open Run on robot. The confirmation still says slot 18. Confirming targets slot 17. No hub upload was performed during this audit.

**Impact:** The confirmation misidentifies the destination of an upload/start operation and may lead the operator to overwrite a different program slot than the one they confirmed.

**Fix direction:** Populate the dialog from authoritative current settings and bind the confirmed slot to the request. Reject or reconfirm if that destination changes before execution.

### WEB-13 — Medium: Drive Preference Save Races Its WebSocket Update

**Locations:** `app/web/app.js:104–107`; handlers at `app/ui.py:77–80`, `129–131`; mutation methods at `app/controller.py:292–302`.

**Defect:** Arc ratio and attachment speed are updated over WebSocket on `input`, then independently persisted by an HTTP `save_drive_prefs` request on `change`. The HTTP body contains no new values and does not wait for acknowledgment of the WebSocket update. The server save endpoint only serializes whatever settings currently exist.

**Repro (ordering/contract proof):**

1. Existing arc ratio is 0.4. Slider `input` sends WebSocket ratio 0.7.
2. Before that WebSocket message is processed, the slider's `change` causes the HTTP save endpoint to run; it saves 0.4 and succeeds.
3. The queued WebSocket message is processed and sets/publishes 0.7 in memory. No subsequent save occurs.

This ordering does not require an impossible reordered WebSocket: these are different transports. A concrete scheduling window is `handle_ws` awaiting `start_recording()` (the handler is sequential, `app/ui.py:48–52`, `81–83`) while the independent HTTP request can run during the recording-start sleeps (`app/controller.py:403–430`).

**Impact:** The UI shows the new preference for the current session, but relaunch restores the previous value even though the save request succeeded. Save errors are also silently discarded by `.catch(() => {})`.

**Fix direction:** Persist explicit values in one HTTP operation, or acknowledge the WebSocket mutation before persisting its exact revision. Surface persistence failures rather than silently treating the displayed setting as saved.

## Coverage Notes

- The tested HTML sinks distinguish server-regenerated labels/numeric summary values from genuinely attacker-controlled fields; this report does not flag every `innerHTML` use as exploitable.
- `style.css` includes `touch-action: none` on pad controls (`:101`), and JS registers pointer cancellation/capture-loss handlers. Those measures do not resolve WEB-01's missing input ownership.
- No pixel-layout/accessibility-tree assertions were made without a browser. The report therefore does not claim a measured responsive-layout defect.
- An empty-preview-trace crash was considered but excluded as an established normal-server defect: `simulate_program` advances physics after execution (`app/spike_sim_runtime.py:428`), and a normal response supplies trace samples. The accepted malformed-coordinate failure in WEB-10 is independently confirmed.
