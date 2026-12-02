# Wiring Pre-Push Review

**Verdict: FAIL**

Read-only production review; tiny offline Python/Node probes only. No full suite, hardware, live server, restart, or delegation.

## Release Regressions

1. **High — Alias reassignment silently exports the wrong drive port.** `app/pid_inference.py:526–539` collects final aliases before examining earlier pairing calls; unsupported writes also never invalidate aliases. Reproduction: use `tests/test_pid_inference.py:CUSTOM`, rename `LEFT_PORT` to `PIN`, retain encoder reads as `socket.B`, and insert `PIN = socket.C` immediately after pairing. Original pairing is B/A; `analyze_source()` correctly reports B/A. Automatic inference returns `ready=true`, `issues=[]`, and source roles `{left:C,right:A,attachment_1:B,attachment_2:D}`. `build_program()` succeeds with default desired F/E/C/D, but statement-order analysis of its generated pairing gives **C/E**, not **F/E**. Separately, inserting `LEFT_PORT = None` before pairing still returns `ready=true`. Fix: resolve/invalidate aliases at each call, consistently with export.

2. **Medium — Advanced inspection still creates duplicate original ports.** Executing the actual `normalizeSettings()` and `adoptDetectedPorts()` in Node with default settings and detected `{left:C,right:D}` produces `{left:C,right:D,attachment_1:C,attachment_2:D}`: only two unique ports. `app/web/setup.js:833–839` retains undetected defaults; validation at `1215–1222` blocks saving. Complete unused original roles uniquely when adopting new source.

## Passing Evidence

Both bundled PIDs infer expected original maps. All 30 ordered distinct drive-port combinations receive four unique original roles automatically. Actual `inferAutomatic()` with mocked offline API preserves desired A/B/F/E while replacing original wiring with C/D/A/B; inference emits no desired-port fields.
