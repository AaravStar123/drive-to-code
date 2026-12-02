# Keyboard Pre-Push Verification

Verdict: **PASS**

Scope: read-only inspection of `app/web/controls.js` and existing keyboard tests; two isolated inline Node module probes, using `node:assert/strict` against `InputEngine`. Runtime: Node v25.9.0. Source files were unchanged.

## Regression Probes

1. **Ownership, explicit chords, Shift precision — PASS (8 scenarios).** W/ArrowUp aliases retain drive ownership until the final physical release, without redundant hold publications. Shift works before or after W; releasing one Shift alias preserves precision while the other remains held. Final Shift release restores ordinary driving. Explicit Meta/Ctrl/Alt chords activate their configured hold/discrete actions and intentionally transition to plain bindings on modifier-first release. Explicit Shift+W overrides plain W while retaining precision.

2. **Unmatched shortcut quarantine — PASS (13 scenarios).** Unconfigured Meta/Ctrl/Alt combinations with W, Z, R, and Digit1 return unhandled. Modifier-first release cannot start driving/attachments or fire recording/speed actions. Missing terminal-key release remains quarantined through repeated keydowns, Shift transitions, and pointer recomputation. Physical release followed by a fresh press restores normal input. A partial Ctrl+Alt+W chord can complete explicitly but cannot fall through to plain W before physical release.

Evidence: matching/quarantine at `controls.js:144–200`; ownership publication and action edges at `203–219`.

No regressions found within this engine scope. No live API, browser, hardware, subagents, or full suite were used; OS event delivery was not exercised.
