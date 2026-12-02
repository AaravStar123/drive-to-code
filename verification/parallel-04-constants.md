# Static PID Constants Review

Scope: snapshot of `app/pid_profile.py`, `app/settings.py`, and constant patching in `app/code_generator.py`. `app/pid_inference.py` was absent during initial discovery; no polling or claims about subsequent work. No production edits, hardware, live APIs, or source execution. Cases below were passed as strings to the existing static extractors using `.venv/bin/python`.

## 1. Large Integer Crashes Legacy Extraction

`app/settings.py:306–311`: `math.isfinite(v)` sits outside the exception handler. A valid integer too large for float conversion raises `OverflowError`, escaping `read_pid_constants()` and its `calibration_mismatches()` caller.

Case: `"KP=" + "9" * 400`.

Observed: legacy reader raises `OverflowError: int too large to convert to float`; `analyze_source()` correctly returns no constant. Move finite checking inside the guarded numeric conversion, preferably share the analyzer's validation helper.

## 2. Rebinding Leaves Stale Inferred Values

`app/settings.py:304–311` retains old values when a later assignment is not a numeric literal. Both readers also ignore augmented assignment, deletion, and writes inside initialization suites (`app/pid_profile.py:221–235`).

Cases and observed constants:

- `KP=1; KP=unknown()` → legacy reader reports `KP: 1`; analyzer correctly removes it.
- `KP=1; KP+=2` → both report `KP: 1`.
- `KP=1; del KP` → both report `KP: 1`.
- `KP=1\nif True:\n KP=2` → both report `KP: 1`.

These values can mislead calibration mismatch checks or import suggestions. Conservatively invalidate bindings on unsupported writes/deletions; evaluate only explicitly supported, ordered assignments.

## 3. Computed Constants Disappear; Annotation Handling Diverges

`app/pid_profile.py:231` and `app/settings.py:307` use `ast.literal_eval`, which does not implement ordinary numeric arithmetic or name resolution.

Case: `BASE=2; KP=BASE*3; KD=6/2` → both return only `BASE: 2`. Case: `KP: float=2` → analyzer reports `KP: 2`, legacy reader reports nothing. Until a shared inference implementation exists, these extraction paths disagree and silently miss common tuning expressions.

For bounded arithmetic, whitelist numeric AST nodes/operators, reject bool/nonfinite results, cap AST depth/count and integer/intermediate magnitude, and check exponent bounds before computing powers. Preserve unknown results explicitly rather than guessing.

## Passing Checks

Both readers accept signed literals and exclude `True`/`1e309`. Call expressions, `1/0`, and `2**1000000000` are skipped without evaluation. Inspected extraction paths contain no `eval`/`exec`. Profile validation rejects bool, infinity, NaN, and oversized integers. Settings validation rejects recognized `MAX_DRIVE_PCT=101` against its 1–100 range.
