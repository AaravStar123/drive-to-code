# Codegen Boundaries

**Verdict: FAIL**

Offline verification; production files unchanged. Executed only controlled marker source and in-memory fake hardware modules.

## Regressions

1. **P1 — Constant patching silently changes string contents.** `app/pid_profile.py:132–140` uses `str.splitlines()`, which counts U+2028 inside string literals as a source line; Python AST line numbers do not. Reproduction: source constructed as `'DOC="A\u2028B"; GAIN=1; KEEP=42\n'`, profile `constants={"GAIN": 3.25}`, gyro reset disabled, startup modes `none`, empty route. `build_program()` succeeds, but executing its export gives `DOC == "A\u20283.25B"`, `GAIN == 1`, `KEEP == 42`. Expected: original DOC and GAIN 3.25. The semicolon-separated literal is corrupted and the requested override is lost.

2. **P1 — Existing import aliases collide with generated helper locals.** `app/code_generator.py:487–490,595–602` reuses `import time as started`; the arc helper then emits `started = started.ticks_ms()`. Reproduction: pasted source containing that import, `HeadingPID.__init__(self,*args): pass`, `HeadingPID.update(self,yaw): return 0,0`, and `getYaw(): return 0`; reset disabled, startup modes `none`; one `arc_fwd_right` movement (distance 10, right distance 4, speed 20, target/end heading 10). Export compiles but execution with `tests.test_pid_profiles.fake_modules` raises `UnboundLocalError` for `started` before driving.

## Passing Evidence

Targeted `test_pid_profiles.py` selection: **38 passed, 32 deselected** (contracts, metadata, identifiers, string/semicolon edits, mission suppression, remapping). Additional probes: eight metadata separators remain comments; five invalid exporter identifiers rejected. Full-export execution confirms regression 1.

## Source-Span Resolution

**PASS:** physical LF/CRLF/CR indexing preserves UTF-8 columns and literal separators. Added `tests/test_release_source_spans.py`. Offline verification: **37 tests passed**, including 28 new full-export cases and existing string/semicolon checks; Ruff passed. Helper-collision resolution remains separately owned.
