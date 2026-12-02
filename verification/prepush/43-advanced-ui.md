# Advanced UI Pre-Push Verification

**Verdict: FAIL**

Read-only source review plus isolated Node VM probes of `app/web/setup.js`; rendering was stubbed and API responses were local fixtures. No live API, browser, hardware, subagents, or full suite.

## Confirmed Regressions

1. **P2 — A motor-only edit prevents restoration of saved Advanced settings.** Opening Simple setup automatically replaces PID mappings/calibration with inferred values (`setup.js:537–544,1606`). Change a desired motor port, then select Advanced: `assignPort()` increments `revision`, so `switchMode()` skips its saved-profile restoration (`:468–485,843–849`). Reproduced saved `KP_DRIVE=77` becoming `14`, explicitly unsupported `slow_drive=""` becoming `gyroDriveSlow`, and `pid.startup_calls=[]` becoming `["run5"]`, although only the desired left port was edited. Saving Advanced would persist these unintended changes. Preserve saved/manual controller settings when switching modes with motor-only edits; reconcile the edited motor fields independently.

2. **P2 — Optional tolerance gets an invalid duplicate argument suggestion.** For `gyroDrive(distance, speed, heading=0, heading_tolerance=1)`, `inferredToken()`/`suggestedArguments()` produce `["distance","speed","heading","heading"]` (`:1081–1102`). `validate()` then blocks saving because `heading` is duplicated (`:1242–1261`). The VM reproduced this rejection; leaving the trailing tolerance at its Python default validates. Track used tokens and retain defaults for optional duplicate matches.

## Verified Controls

Untouched Simple→Advanced restores the saved profile. Dirty import requires confirmation before reading/replacing the draft; confirmed import applies, malformed JSON preserves it. Desired left port A remains separate from original F. Attachment startup mode `absolute` and position `45` survive inference and import. Browser interaction/rendering remains unverified.

## Resolution

**Verdict: PASS.** Both fixed. `node --test tests/test_release_setup.cjs`: **15 passed**, including report42 lifecycle/debounce coverage and preserved-profile saves. `node --check app/web/setup.js` passed.
