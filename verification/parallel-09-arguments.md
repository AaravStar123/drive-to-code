# Parameter Mapping Review

Scope: `app/pid_profile.py`, `_Calls` in `app/code_generator.py`, and argument suggestions/validation in `app/web/setup.js`. Review uses function anchors because `setup.js` changed concurrently during inspection.

## Must-Fix Examples

1. **P2 — Suggestions map optional tuning parameters to duplicate recorder values.**
   `setup.js::inferredToken` matches substrings, and `suggestedArguments` does not track already-used tokens. For `def drive(distance, speed, heading=0, heading_tolerance=1): ...`, the actual helper returns `["distance", "speed", "heading", "heading"]`. Both the UI validator and `pid_profile.py::validate_profile` reject duplicate tokens. A normal optional tolerance therefore breaks the suggested mapping instead of retaining its default. Restrict semantic-name matching and omit optional duplicate matches; report ambiguous required parameters explicitly. Verify that this signature maps only the first three parameters and preserves `heading_tolerance=1`.

2. **P2 — An optional positional parameter before a required keyword-only parameter cannot be represented.**
   For `def drive(distance, speed, gain=1, *, heading): ...`, the suggestion helper returns `["distance", "speed", "", "heading"]`, which UI validation rejects as a non-trailing default; backend profile validation also rejects the empty token. Removing the hole yields `["distance", "speed", "heading"]`, which assigns the third token to `gain` and leaves required `heading` unmapped. `_Calls.call` correctly rejects that shortened mapping, but the profile schema cannot express the valid call `drive(10, 20, heading=30)`. Preserve parameter kind/name metadata and support omitted defaults before named arguments, or classify this signature explicitly as requiring a wrapper during automatic inference. Do not present the suggested array as usable. Verify that the valid call retains `gain=1` and binds `heading=30`.

## Verification

Tiny offline Python/Node probes executed only controlled synthetic function bodies and the extracted suggestion helpers. No hardware, network, full suite, or production edits.

- Positional-only plus keyword-only ordering works: `drive(distance, /, speed=7, *, heading=91)` generates `drive(10, 20, heading=30)` and binds correctly.
- Unmapped trailing defaults survive: `drive(distance, speed, heading=91, *, timeout=500)` called with two mapped tokens retains `91` and `500`.
- Both defect examples reproduced as described. A contiguous keyword-only suggestion (`heading`, then `timeout`) preserves declaration order.

Coverage limitation: these findings concern the inspected mapping contract and local suggestion helper; the concurrently developing automatic-inference integration was not verified end-to-end.
