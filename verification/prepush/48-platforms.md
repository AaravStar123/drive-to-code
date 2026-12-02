# Platform Pre-Push Verification

**Verdict: LIMITED**

Host: macOS; existing Python 3.14.6 environment. No installs, source changes, hardware, live APIs, or subagents.

## Evidence

- `bash -n` passed individually for all three `.sh` scripts and both `.command` wrappers.
- **21 temporary-stub scenarios passed** with copied scripts under paths containing spaces and `!`, from an unrelated working directory. Covered default `python3`, explicit `PYTHON` paths containing spaces, missing/old candidate rejection, existing valid/old/broken venvs, missing environments, argument preservation, and exit-code 37 propagation from venv creation, both pip stages, pytest, and launch. `uname` was stubbed to Linux; no packages were installed.
- Windows source review: `install.bat:11–16` falls back from rejected/missing `py -3` to version-checked `python`. All five batch scripts validate existing venv Python >=3.11, quote paths, use `pushd` for UNC roots, disable delayed expansion, and retain child exit codes across cleanup/pause.
- Both preview option branches passed mocked launch assertions: Windows `CREATE_NO_WINDOW`, POSIX `start_new_session=True`; interpreter/module argument vector, cwd, and pipe options verified. Six existing isolated-worker lifecycle/error tests passed on macOS.

## Issue

**Native-platform coverage gap:** Windows batch execution, real UNC mapping, and native Linux execution remain unverified. The CI matrix declares both platforms but invokes pip/pytest directly (`.github/workflows/desktop-tests.yml:22–23`), bypassing bootstrap scripts. Add native temporary-stub script checks before claiming platform bootstrap coverage.

No functional defect reproduced within available checks.
