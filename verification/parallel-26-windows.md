# Windows Python 3.11+ Static Review

Reviewed `scripts/*.bat`, `launcher.py`, `app/preview_worker.py`, and `.github/workflows/desktop-tests.yml`. Source inspection on macOS only; no Windows execution or CI results verified. No installations, live APIs, hardware access, or production edits.

## Findings

1. **Medium — UNC checkout paths break all batch entry points.** `scripts/install.bat:3`, `run.bat:3`, `run_tests.bat:2`, `start_receiver.bat:3`, and `upload_receiver.bat:4` use `cd /d "%~dp0\.."` without checking success. Windows CMD cannot use a UNC path as its working directory. Launching from `\\server\share\drive-to-code` therefore leaves relative `.venv`, requirements, and launcher/module lookups rooted elsewhere. Installation can target the wrong directory; launch/test commands can fail or select unrelated files. **Fix:** use checked `pushd "%~dp0\.."` (which maps UNC shares), pair it with `popd`, and preserve the invoked command's exit status. **Windows verification needed:** invoke install/run entry points from a UNC checkout with spaces and confirm the resolved project root before any install or application activity.

2. **Medium — An unusable `py` prevents discovery of a usable Python.** `scripts/install.bat:8–25` selects `py -3` based only on `where py`, then jumps past the PATH `python` candidate. If a launcher remains installed without a registered Python, or resolves to Python 3.10 while PATH `python` is 3.11+, the version probe fails and installation aborts despite a supported interpreter being available. **Fix:** probe candidate execution and version before accepting each candidate; fall through to `python` when `py -3` fails. **Windows verification needed:** use command stubs representing failing/3.10 `py` and successful 3.11 `python`; verify the second candidate is selected.

3. **Medium — Installer validates a different interpreter from the one it uses.** `scripts/install.bat:21–34` checks `%PY%` for 3.11+, but reuses any existing `.venv\Scripts\python.exe` without a version check. A checkout with a surviving Python 3.10 environment passes the system-Python gate, then runs pip and tests under 3.10. `launcher.py:104–105` subsequently rejects that interpreter if execution reaches its version gate. **Fix:** validate the existing venv interpreter explicitly and report/rebuild an incompatible environment deliberately. **Windows verification needed:** combine system Python 3.11+ with an existing 3.10 venv and verify detection before package installation.

## Coverage

CI declares Windows jobs for Python 3.11 and 3.14, but invokes pip/pytest directly rather than the batch bootstrap paths. The preview worker conditionally applies `CREATE_NO_WINDOW` and uses piped binary JSON; launcher preserves the default Windows event loop. These are source observations, not Windows compatibility passes. No additional concrete worker portability defect was established by this review.
