# Robot Profile Import/Export Review

Scope: `app/web/setup.js`, `app/pid_profile.py`, `app/settings.py`; automatic-setup migration in progress. Three findings below were reproduced using isolated Node VM calls and in-memory Python settings. No production edits, live API, browser, or hardware access. Function names are stable references; line numbers reflect the inspected snapshot.

## 1. Import Silently Discards Unsaved Manual Motor Choices

**Location:** `setup.js`, `importProfile` (1190–1211).

After inspecting the incoming source, the handler assigns `draft = candidate` without checking `revision` or requesting confirmation. Unlike closing the wizard and restoring defaults, importing over dirty settings has no discard decision.

**Reproduced:** Start with revision 3, left/right A/B, left inversion true, profile “Manual”. Import “Incoming” with F/E and inversion false. Result: “Incoming”, left F, inversion false; confirmation calls: **0**. Unsaved choices are gone before saving.

**Regression case:** Dirty motor edits → import → require explicit replacement confirmation; cancel must preserve the complete draft. After accepting an import, edit ports/inversions/names, then rerun automatic inference and assert those desired-motor fields remain identical. The inference-preservation assertion is a required follow-up, not a verified failure here.

## 2. Empty Imported Constants Cannot Remove Saved Overrides

**Location:** `settings.py`, `_merge` (121–130), `validated_update` (274–282); `setup.js`, `profileValues` / `saveProfile`.

Saving a complete profile still recursively merges its dictionaries into existing settings. An imported/exported `pid.constants: {}` therefore retains old custom overrides instead of replacing them. `validate_profile` accepts an empty constants dictionary; the loss of replacement semantics occurs earlier in settings merging.

**Reproduced:** In-memory settings → save `CUSTOM_GAIN: 7` → apply `{"pid":{"constants":{}}}`. Result remains `{"CUSTOM_GAIN":7}`; reported changes are **[]**.

**Regression case:** Save profile A with a custom override; import profile B with identical source and empty overrides; save/reopen/download. Assert empty overrides throughout. Profile replacement needs distinct semantics from partial settings updates.

## 3. Simple-Mode Save Is Trapped Behind Advanced Review

**Location:** `setup.js`, `saveProfile` (1091–1095), `goTo` (398–414).

`saveProfile` requires `step === REVIEW_STEP` (5), but simple mode has two steps and `goTo` clamps navigation to step 1. Consequently the visible final Save button repeatedly returns without issuing a save.

**Reproduced:** Loaded, idle, simple mode, step 1; invoke Save twice. Final step: **1**; setup API calls: **0**.

**Regression case:** Complete inference → choose manual motors → Save in simple mode. Assert exactly one settings submission containing the chosen wiring. Preserve advanced review gating separately.
