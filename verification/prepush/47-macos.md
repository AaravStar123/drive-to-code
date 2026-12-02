# macOS Launcher Pre-Push

**Verdict: FAIL**

Scope: `scripts/macos_launcher.py` and `launcher.py`. Static inspection and temporary, fully mocked execution only. No apps, Bluetooth, live API, or full suite invoked; source unchanged.

## Verified

- Installed plist has the expected bundle identifier, executable, APPL type, background UI flag, and both Bluetooth purpose strings; executable mode is 0755.
- Temporary bundle generation and unchanged-manifest reuse passed with signing mocked.
- Argument lists preserve spaces, quotes, and shell metacharacters. Explicit LaunchServices forwarding of Python home/path, host marker, and run token passed. Removing `__PYVENV_LAUNCHER__` from the constructed dictionary does not establish the actual spawned environment; real LaunchServices/TCC behavior remains unverified.
- Extracted `main()` with fake server/event objects passed valid/invalid token checks and readyfile removal on normal completion and cancellation.

## Issues

1. **P1 — Startup interruption can orphan the app.** `scripts/macos_launcher.py:88–100` tries the readyfile once, swallowing missing/partial JSON. `launcher.py:75–80` writes it non-atomically only after server startup. Both mocked interruption cases produced zero app signals and returned from the wrapper. Publish identity atomically before startup work and make cancellation cover the pre-readiness interval.

2. **P1 — Shutdown timeout targets only the waiter.** `scripts/macos_launcher.py:91–100` sends the app one SIGINT, then terminates `/usr/bin/open` after timeout and deletes process identity. Mock reproduced one app signal, waiter-only termination, and removed readyfile; an unresponsive app can survive. Track the actual app's exit and retain identity until shutdown is confirmed.

## Resolution

**Verdict: PASS (mocked).** Fixed startup cancellation, audit-token-owned escalation, and cleanup. 58 targeted tests pass; scoped lint passes. Native integration remains untested.
