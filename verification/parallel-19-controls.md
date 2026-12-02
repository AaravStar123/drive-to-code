# Controls / App Integration Review

Static review of `app/web/controls.js`, `app/web/app.js`, setup entry points, and existing `tests/test_controls.cjs` / `tests/test_control_regressions.py`. No tests executed; no browser, API, or hardware interaction.

## Must Fix

1. **P1 — Focus/pointer transitions fail to stop existing holds.** `controls.js:272–278` defines `isInteractive(event)` and reads `event.target`, but both listeners at `327–328` pass `event.target` instead of the event. Ordinary input elements have no `.target`, so these guards return false. Reproduction: hold W, click a text field or slider, continue holding W. Neither listener calls `releaseAll`; repeated keydown takes the early return at `149–152`, so it does not clear the existing hold either. `app.js:92` continues transmitting the held action. Fix the argument mismatch and use an explicit focus/pointer target predicate; button detection also currently depends on a keyboard-only `event.code`. Verify with inert DOM events that focusing/clicking an editable control clears keyboard and pointer contributions immediately and requires physical release before rearming. Existing blocked-input tests (`test_controls.cjs:133–140`) call the engine directly and miss this integration defect.

2. **P1 — Releasing Command can activate a plain robot binding from a shortcut.** `controls.js:143–168,171–210` tracks unmatched modified keys without suppressing them, then reevaluates them on modifier release. Deterministic sequence: MetaLeft down; KeyZ down with `metaKey:true`; MetaLeft up with `metaKey:false`, without an intervening KeyZ up. This transitions from no action to `attachment_2_reverse`. On macOS, a swallowed shortcut keyup makes this a stuck action; even with a later keyup, releasing Command first produces an unintended motor pulse. Plain R similarly becomes recording on modifier release. Existing extra-modifier coverage (`test_controls.cjs:69–73`) releases the letter before the modifier, so it misses this ordering. Quarantine ordinary keys first pressed under an unmatched Command shortcut until their own release; preserve explicitly configured Meta chords and existing Shift/physical-alias composition. Verify both modifier-first release and missing-letter-keyup sequences.

## Checked Paths

- Setup opening explicitly releases holds in `app.js:117` and `setup.js:1213–1214`, before `showModal()` or the awaited load. Dynamically opened dialogs also trigger the observer at `controls.js:331–334`.
- Capture consumes keydown/keyup before application handlers, clears held input, and suppresses captured keys (`controls.js:308–325,375–379`). Existing engine coverage at `test_controls.cjs:143–148` checks safety-key capture without robot actions.
- Existing alias tests cover W/ArrowUp ownership, both Shift keys, precision composition, independent pointer ownership, and lifecycle suppression. These are read coverage, not newly verified runtime results.
