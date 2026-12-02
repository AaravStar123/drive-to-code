# Startup Mission Inference Review

Reviewed `app/pid_profile.py`, `app/code_generator.py`, `app/example_profiles.py`, and `app/web/setup.js`. No separate inference module exists in `app`; automatic selection is the name filter in `setup.js:515` (`run`, numbered runs, `mission*`, `main`). Analysis returns candidates, including initialization functions, rather than a safe disable list.

## Integration Issues

1. **Automatic inference misses aliased mission entries.** `pid_profile.py:255–259` recognizes direct calls to defined functions only. For `setup(); go = run5; go()`, candidates contain `setup`, but omit `run5` and `go`. The UI's filter therefore selects no mission, so export retains the original mission. Explicit selection supports aliases, creating inconsistent automatic/manual behavior.
   - **Regression case:** Define event-recording `setup` and `run5`; inspect, apply the UI selection rule, and export `setup(); go = run5; go()`. Execute with offline fixtures. Require `events == ['ready']`, a disabled-mission report, and preserved initialization. Also cover chained aliases and main-guard aliases.

2. **Alias rebinding deletes initialization.** `code_generator.py:164–167` accumulates aliases without removing rebound names or tracking statement order. Confirmed: selecting `run5` for `go = run5; go = setup; go()` removes `go()`, leaving no `ready` event. An alias that now points to initialization is incorrectly treated as a mission.
   - **Regression case:** Execute that fixture after disabling `run5`; require `events == ['ready']`. Add `go = setup; go(); go = run5; go()` and require the first call preserved, second disabled. Unresolvable rebinding should be rejected rather than silently deleting initialization.

3. **Import-time class execution bypasses disabling.** `module_statements` skips classes (`pid_profile.py:207–213`); the disabling visitor also skips their bodies (`code_generator.py:201–208`). Confirmed: `setup(); class Boot: run5()` executes both initialization and mission even with explicit `['run5']`. Class bodies execute during module initialization, unlike function bodies.
   - **Regression case:** Require mission suppression or a clear unsupported-startup error for class-body calls and class-base expressions invoking `run5`. Preserve unrelated class initialization. Current class-body fixture produces `['ready', 'mission']` with an empty disable report.

## Verified Controls

- Built-in default remains `startup_calls == ['run5']`; omitted selection removes `run5()` and preserves `setup()`.
- Explicit `[]` preserves initialization unchanged.
- Blocks template/profile both report `startup_calls == []`; no top-level mission is inferred.
- Focused existing tests: **10 passed, 86 deselected** across PID profiles, code generation, and Blocks examples (analysis, selected-mission removal, ambiguous dispatch, built-in export, and template/profile checks).
- Additional controlled in-memory fixtures reproduced alias rebinding and class-body failures. No live API or hardware was used; production files were not changed.
