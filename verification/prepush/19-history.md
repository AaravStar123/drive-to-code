# Route Calibration And History

**Verdict: FAIL**

Scope: production files read-only; disconnected, offline probes with temporary settings. No full suite, hardware, live server, or child agents.

## Confirmed Regression

**P2 — Undoing a rename changes recorded wheel distances after a precision change.**

Locations: `app/controller.py:951-966`, `app/route_model.py:234-235,409-418,442`.

Reproduction using a disconnected `Controller` with temporary settings:

1. Save `calibration.DEG_PER_CM=20` while `recording.distance_decimals=1`.
2. Save `recording.distance_decimals=2`.
3. Add an arc created through `recorder.build_movement` with left/right encoder deltas `201/103`. Its distances are correctly `10.05/5.15` cm.
4. Rename the route, then undo.

Observed: both distances become `10.1/5.2` cm; redo retains those changed values. Expected: rename undo/redo changes only the name and preserves the current two-decimal distances.

Cause: precision-only settings changes leave `Route._calibration` cached as `(20, 1)`. Every history restore reapplies that obsolete precision. Synchronize the history calibration basis when distance precision changes.

## Passing Verification

- Five focused existing tests passed: rename/history behavior, unchanged editor provenance, model calibration rebasing, controller insert/rename, and controller calibration rebasing.
- Eight additional in-memory cases passed: all four arc directions, independent manual overrides of either wheel, notes-only provenance preservation, calibration with pending redo, rename undo/redo, and JSON provenance round-trips.

Only this report was added; production code was not edited.

## Resolution

Snapshots now retain scale/precision and rebase only older settings. Model round-trips, manual wheel overrides, and geometry contracts pass. Controller integration remains required: call `recompute_calibration` when either setting changes. Focused route/history/schema checks: **88 passed, two controller-integration failures**. Regression coverage: `tests/test_release_history.py`.
