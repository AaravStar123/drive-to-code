# Linux Desktop / Python 3.11 Static Review

## Finding

**P2 — An existing virtual environment bypasses interpreter selection and validation.**

`scripts/install.sh:6–13` validates `$PYTHON`, but lines 15–19 reuse any executable `.venv/bin/python` without checking its version. Both `scripts/run.sh:10` and `scripts/run_tests.sh:10` subsequently execute that existing interpreter.

Concrete failure: on a Linux desktop retaining a Python 3.10 virtual environment after installing Python 3.11, `PYTHON=python3.11 bash scripts/install.sh` validates 3.11 but installs and tests with 3.10. The pinned packages' locally available metadata permits Python 3.10, so dependency installation does not enforce the application's minimum. Starting the application still uses 3.10 and reaches the rejection at `launcher.py:104–105` if earlier imports succeed; installation tests may fail first. The documented interpreter override therefore cannot repair this existing-environment case.

**Recommended correction:** check `.venv/bin/python` itself before invoking pip; reject an incompatible environment with explicit recreation instructions. If interpreter selection is intended to replace an existing environment, make that behavior explicit rather than silently ignoring `$PYTHON`.

## Verification

- `bash -n` passed for all three shell scripts; their current filesystem modes are executable (`0755`).
- Launcher, application modules, and Python tests passed Python 3.11 grammar parsing: 37 files, zero failures. This used the host AST parser's 3.11 grammar mode, not a Python 3.11 runtime.
- Local installed metadata for the exact aiohttp, bleak, pytest, and pytest-asyncio pins declares Python `>=3.10`; pytest-asyncio's pytest minimum is satisfied. Bleak declares Linux-only `dbus-fast` automatically; its macOS/Windows dependencies are platform-qualified.
- Shell root-directory handling is quoted; launcher arguments are forwarded with `"$@"`. The Linux launcher avoids the macOS host branch.

Review was static on macOS. No Linux runtime, installation, dependency resolution, application launch, hardware access, or live API calls were performed. Only this report was added.
