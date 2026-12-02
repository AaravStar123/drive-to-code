# Scoped PID API Review

Reviewed `app/ui.py` PID analysis, setup, and template endpoints, plus supporting validation. Verification used an isolated aiohttp TestClient, temporary settings and PID files, and a disconnected controller. No production code edits, live API calls, hardware access, or execution of submitted Python.

## Findings

### 1. P2 — Corrupt fallback file causes a failed response after setup commits

**Location:** `app/ui.py:244–249`.

Setup saves validated settings before reading the fallback PID file for its response. That read catches `OSError`, but not `UnicodeDecodeError`.

**Reproduction:** Point temporary `pid_file` at a file containing bytes `ff fe`. POST `/api/setup` with `values.pid.source` containing a valid complete PID implementation and a changed profile name. The supplied source passes candidate validation and generation, and settings are committed. The subsequent fallback-file read fails.

**Verified result:** HTTP 400 with a UTF-8 decoding error, while **both in-memory settings and the configuration file changed**. GET `/api/setup` also returns 400, including when a valid custom source is already configured. This reports a successful change as failure and blocks setup recovery through the usual page.

**Recommendation:** Handle decoding failures as unavailable fallback source, preserving a diagnostic warning. Prepare fallible response data before committing where practical, so response construction cannot turn a completed save into an apparent rejection.

### 2. P2 — Analysis emits invalid JSON for infinite numeric defaults

**Location:** `app/pid_profile.py:187–200`; `app/ui.py:228`.

**Reproduction:** POST `/api/pid_analyze` with `{"source":"def example(x=1e999): pass\n"}`.

**Verified result:** HTTP 200 includes `"default": Infinity`. Literal parsing retains the infinite float, and the default JSON serializer emits a nonstandard token. Browser JSON parsing rejects the otherwise successful analysis response.

**Recommendation:** Represent nonfinite defaults as source text, or return a validation error. Serialize API responses with nonfinite values rejected after normalizing analysis results.

## Passing Checks And Coverage Limit

- Top-level arrays, null, and malformed JSON were rejected with HTTP 400 across analysis, setup, and both template endpoints.
- Null/array sources, 200,001-character sources, invalid Python syntax, and null/array setup values were rejected without memory or disk mutation.
- A request exceeding 5 MiB returned HTTP 413 without mutation.
- Submitted top-level `raise RuntimeError(...)` returned analysis successfully, confirming that probe was not executed.
- Both template GETs and ordinary setup GET returned HTTP 200 without mutation.
- `/api/pid_infer` was absent in the inspected snapshot and returned HTTP 404 for valid input; no inference implementation was available to review. This is a coverage limit, not a finding against work in progress.
