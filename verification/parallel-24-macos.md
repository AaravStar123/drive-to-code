# macOS Launcher Static Review

Scope: `scripts/macos_launcher.py`, `launcher.py`, their shell entrypoints, and the installed private bundle. No application launch, restart, stop, live API request, Bluetooth scan, or production edit. Verification used syntax parsing, isolated mocked launch calls, local `open -h`, and read-only bundle/signature inspection.

## Findings

1. **P1 — Ctrl+C can leave the app running before readiness.** `scripts/macos_launcher.py:88–100` reads the ready file only once; missing or partially written JSON suppresses the only signal to the actual app. `launcher.py:75–80` publishes the PID only after the server starts, using a non-atomic write. If interruption occurs earlier or during that write, the wrapper can exit while the LaunchServices app continues. Mocked missing-file and partial-JSON cases both returned with zero app-signal calls. Publish process identity earlier and atomically, and make cancellation cover startup before readiness.

2. **P1 — Shutdown timeout terminates the waiter, not the app.** `scripts/macos_launcher.py:91–100` sends one SIGINT to the recorded PID, then waits on `/usr/bin/open`. On timeout it terminates only that `open` process and deletes the ready file, losing its app handle. A hung app can remain alive. The isolated timeout case confirmed one app SIGINT followed exclusively by waiter termination. Track actual app exit and retain identity until shutdown completes; escalate against the validated app process when necessary.

3. **P2 — Repeated launches create independent recorder instances.** `scripts/macos_launcher.py:76` explicitly uses `open -n`; `launcher.py:56–65,73` selects another port when the preferred port is occupied. Neither reviewed entrypoint implements a singleton/reuse handshake, so another launch starts a separate app with independent hub state. Both instances also target the same log paths (`macos_launcher.py:77–78`). Add an application-instance lock and reuse the existing URL, or explicitly document and isolate multi-instance operation.

## Verified Contracts

- **Quoting:** subprocess argv lists and quoted shell forwarding preserve spaces and literal shell metacharacters. Python AST and shell syntax checks passed.
- **Environment:** LaunchServices explicitly receives `PYTHONHOME`, `PYTHONPATH`, the host marker, and a fresh run token. The locally constructed environment is not passed to `Popen`; only those selected values are forwarded explicitly, so its removed `__PYVENV_LAUNCHER__` is not an enforced spawn-environment deletion.
- **Ready file:** lowercase 32-character hex token validation and matching token-derived paths agree. It is a post-bind PID/URL record, not a parent-consumed startup acknowledgement.
- **Actual permission metadata:** installed plist contains both Bluetooth purpose strings, identifier `org.fll.driverecorder.desktop`, `CFBundleExecutable=Python`, and `LSUIElement=true`. Binary mode is `0755`; source hash matches the manifest. The arm64 bundle is ad-hoc signed; `codesign --verify` returned 0. These establish static metadata/signature correctness, not observed TCC attribution or permission approval.
