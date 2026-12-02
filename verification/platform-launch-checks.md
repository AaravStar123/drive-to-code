# Platform Launch Checks

## Changes

- All five `scripts/*.bat` entry points use checked `pushd` and balanced `popd` for project-root handling, including UNC paths. Command extensions are enabled and delayed expansion disabled. Child exit codes are saved before cleanup/pause and returned; `run_tests.bat` also forwards arguments.
- Windows installation executes and version-checks `py -3`, falling back to an independently checked `python` when necessary. Failed venv creation, either pip step, or pytest stops installation with the original command status.
- Windows and Bash entry points validate the actual venv interpreter as Python 3.11+. An existing valid venv does not require another system interpreter. Old or incomplete environments receive explicit instructions to close the app, back up/move `.venv` aside, and rerun installation with supported Python. Existing environments are not automatically deleted or recreated.
- Bash also preserves dangling `.venv` symlinks and non-directory entries rather than creating through them.

## Executed Checks — macOS Host

- `/bin/bash -n` passed separately for `install.sh`, `run.sh`, and `run_tests.sh`; all retain mode `0755`.
- **26 isolated Bash/stub cases passed:** incompatible, incomplete, nonexecutable, dangling-symlink, and file-backed environments; absent environments; interpreter discovery; existing valid venv without system Python; argument boundaries and project paths containing spaces/`!`; creation, pip, pytest, and launcher exit-code propagation.
- Fixtures ran outside the checkout. Python, pip, pytest, application execution, and venv creation were stubs; `uname` was stubbed as Linux. These results are Bash control-flow checks on macOS, not Linux runtime verification. No real installation, application launch, hardware, or live API access occurred.
- Scoped `git diff --check` passed. Static batch label-reference checks passed for all five files.

## Windows Static Review Only

Reviewed version gates, candidate fallback, root-failure branches, cleanup routing, argument forwarding, and saved return codes. No Windows batch execution or CI run was performed. UNC mapping, native CMD parsing, actual launcher fallback, and Windows process return codes still require execution on Windows; the static checks do not establish a Windows compatibility pass.
