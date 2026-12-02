# Settings / Profile Integration Review

Scope: local source inspection and an in-memory `Settings` reproduction; no live API or hardware calls.

## 1. Explicitly Cleared PID Overrides Survive Saving

**Evidence:** `app/settings.py::_merge` recursively merges every dictionary. Reproduced: update `pid.constants` to `{"OLD_GAIN": 5}`, then update it to `{}`; the result remains `{"OLD_GAIN": 5}`. `app/web/setup.js::inspectSource` clears this map when changing source, and the UI removes individual overrides, but neither operation survives the backend merge. `/setup` validates the same merged candidate (`app/ui.py:238–244`). A removed assignment blocks switching profiles; a same-named assignment silently receives the previous profile's gain.

**Fix:** Treat explicitly supplied `pid.constants` as a replacement map, including `{}`; preserve it only when omitted. Keep partial-update semantics for fixed-schema sections. Cover override removal and switching between controllers with overlapping/disjoint constant names. Update `_changes` to report removed keys so deletion-only edits trigger persistence.

## 2. Failed Persistence Does Not Restore the Previous Configuration

**Evidence:** `app/controller.py:927–935` snapshots settings, commits the update, then restores through `validated_update(previous)` when `save()` fails. Because that method merges, a newly introduced custom constant absent from the snapshot survives rollback. For example, previous constants `{}`, attempted constants `{"NEW_GAIN": 9}`, followed by a disk-write failure leaves `NEW_GAIN` active despite reporting failure. This follows the same merge behavior reproduced above.

**Fix:** Restore the complete validated snapshot using an exact, reference-preserving replacement, rather than a patch/update API. Inject an `OSError` from `save()` in an isolated controller test and assert full equality with the snapshot, including nested-map membership and retained section references.

## 3. Copyable Route Output Can Silently Use Old Known Gains

**Evidence:** `app/settings.py::_validate` correctly migrates known calibration overrides out of `pid.constants`. However, `app/code_generator.py::generate_route_code` warns about constant overrides only when that now-empty map is nonempty. It does not patch existing PID definitions. With source `KP_DRIVE = 14` and calibration `KP_DRIVE = 25`, an appended straight-drive route still invokes the existing controller at 14; full-program export patches it to 25.

**Fix:** Compare effective source assignments against canonical calibration, including `ATT_MAX_DEG`, before presenting copyable output; explicitly require full-program export when values differ. Cover migrated known overrides as well as direct calibration edits.

Validation note: an invalid mixed update (`KP_DRIVE=99`, invalid hub port) was rejected with settings unchanged. Fixed-schema validation and known-constant normalization are present.
