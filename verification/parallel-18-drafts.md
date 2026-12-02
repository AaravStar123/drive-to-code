# Autosetup Draft Review

Scope: `app/web/setup.js`, static inspection only. No production edits, live API calls, browser, hardware, or delegated work. Proposed tests below are not executed.

## 1. P0 — Automatic-mode helpers are referenced but absent

`setBusy()` calls `updateSimpleActions()` (223); `renderAll()` calls `updateModeChrome()` and `renderAutomaticSource()` (390–394); Advanced calls `switchMode()` (277); Continue calls `automaticReady()`/`inferAutomatic()` (358). None is defined in this file. Unless another script supplies these globals, opening setup rejects at `setBusy(true)` (1228), **before** the loading try/catch. It leaves `busy=true`, disables Close, and never reaches the Retry loading handler. The unused inference/snapshot variables (68–69) also indicate incomplete integration.

**Test:** In an isolated Node VM with a minimal DOM and mocked dependencies, invoke `openRobotSetup()`. Assert no unhandled rejection, loading succeeds, and both mode toggles retain source, four motor ports, inversions, and attachment names. Inject a loading rejection; assert Close and Retry remain usable. Resolve cross-script helper ownership before declaring this fixed.

## 2. P1 — Simple-mode Save cannot reach persistence

Simple mode has two steps (55), so its final step is 1. `saveProfile()` requires step 5 plus a matching reviewed revision (1093). Its `goTo(5)` call clamps to 1 in simple mode (400–401), and only advanced mode calls `renderReview()` to establish `reviewedRevision` (413, 1089). Consequently every simple-mode Save returns before the persistence call, even after helper implementation restores opening.

**Test:** With helpers available, enter custom source, select nondefault wiring, and finish automatic inspection. Click Save on step 1; require exactly one mocked setup write containing the exact source and motor selections. Reject that write once, assert the draft and dirty-close confirmation survive, then retry successfully.

## 3. P1 — Import silently replaces an existing dirty draft

`importProfile()` commits `draft = candidate` (1203) without checking `revision` or requesting confirmation. Imported source and supplied motor settings immediately replace unsaved edits; there is no wired snapshot restoration. Dirty-close protection (242–245) protects closing only, not this replacement.

**Test:** Edit source and swap two motor ports; import a different valid profile. Require an explicit replacement decision, with cancellation preserving the exact draft. Separately reject import analysis: the current implementation should retain the draft because assignment follows successful inspection (1201–1205). Reject/retry advanced source inspection and assert desired wiring and source remain intact; inspection changes original-source wiring only (549–554). Verify Keep editing preserves edits and Discard followed by reopening restores persisted settings.
