# Port Remapping

Verdict: **FAIL** — shipped example passes; two custom-source regressions remain.

## Passing Evidence

`.venv/bin/python -m pytest -q -p no:cacheprovider`: 14 selected remap cases passed (0.19s): shipped blocks remap/inversion, invalidated aliases, statement-order validation, copied aliases, simultaneous four-port swaps.

Three additional in-memory exports executed against mocked SPIKE modules: `blocks_pid.py` B/A→F/E, attachment-only C/D→F/E with B/A unchanged, and simultaneous B↔A/C↔D. Assertions verified exported aliases, pairing events, both attachment destinations/positions, and unchanged source bytes.

## Regressions

1. **P2 — Attachment-only remapping rejects function-local static aliases.** `app/code_generator.py:308–310,324–332` removes local bindings without resolving their assignments. Reproducer:

   ```python
   from hub import port
   import motor_pair as drive
   def setup():
       L = port.B
       R = port.A
       drive.pair(0, L, R)
   setup()
   ```

   With source/configured drive B/A, unchanged C/D exports and pairs correctly; changing only attachments to F/E raises `Port remapping requires literal hub.port attributes or static port aliases`. Track function-local static assignments in execution order.

2. **P2 — Nested parameter shadowing silently rewrites unrelated attributes.** `app/code_generator.py:297,324–332` recursively walks nested functions using outer bindings. With module `from hub import port`, nested `def read(port): return port.B` becomes `return port.F` during B→F. Calling it with `SimpleNamespace(B=42,F=99)` returns **99**, expected **42**. Traverse nested scopes with their own parameter/local bindings.

Only offline tiny probes ran; application source was read-only. No full suite, hardware, live server, or subagents.

## Resolution

**PASS** — Scoped aliases/shadowing, compound mission dispatch, isolated helper imports, full-precision gains, and expression-default deadlines fixed in `app/code_generator.py`. Semantic regressions: `tests/test_release_codegen.py` (moved into the normal discovery directory by the coordinator). Focused codegen/profile/blocks checks: **186 passed** (0.91s).
