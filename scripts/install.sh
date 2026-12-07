#!/usr/bin/env bash
# Bash; scripts/install.sh; macOS/Linux; isolated desktop application install.
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -e .venv && ! -L .venv ]]; then
  PYTHON="${PYTHON:-python3}"
  if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "Python 3.11+ is required. Install it from python.org or your system package manager." >&2
    exit 1
  fi
  if ! "$PYTHON" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    echo "Python 3.11+ is required. Set PYTHON to a newer interpreter and retry." >&2
    exit 1
  fi
  "$PYTHON" -m venv .venv || {
    result=$?
    echo "Could not create .venv. Check permissions and your distribution's python3-venv package." >&2
    echo "Back up and move any partial .venv aside before retrying." >&2
    exit "$result"
  }
fi
if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
  echo "The existing .venv needs a working Python 3.11+ interpreter; it was not replaced." >&2
  echo "Repair: close the app, back up and move .venv aside, then rerun ./scripts/install.sh with PYTHON set to Python 3.11+." >&2
  exit 1
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-dev.txt
if [[ "$(uname -s)" == "Darwin" ]]; then
  .venv/bin/python scripts/macos_launcher.py --build-only
fi
echo "Checking this computer's setup ..."
.venv/bin/python launcher.py --check
echo "Running the self-tests (simulator only, no robot needed) ..."
if ! .venv/bin/python -m pytest -q -p no:cacheprovider; then
  echo "Self-tests failed. Review the errors above; the app was installed but may not work correctly." >&2
  exit 1
fi
if [[ "$(uname -s)" == "Darwin" ]]; then
  echo "Installation complete. Start the app by double-clicking scripts/Launch.command"
else
  echo "Installation complete. Start the app with: ./scripts/run.sh"
fi
