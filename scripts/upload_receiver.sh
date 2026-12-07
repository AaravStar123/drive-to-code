#!/usr/bin/env bash
# Bash; scripts/upload_receiver.sh; macOS/Linux; upload hub/receiver.py to the receiver slot (does not start it).
# Optional: ./scripts/upload_receiver.sh --hub AA:BB:CC:DD:EE:FF
set -euo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -e .venv && ! -L .venv ]]; then
  echo "Install first with: ./scripts/install.sh" >&2
  exit 1
fi
if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
  echo "The existing .venv needs a working Python 3.11+ interpreter; it was not replaced." >&2
  echo "Repair: close the app, back up and move .venv aside, then rerun ./scripts/install.sh with PYTHON set to Python 3.11+." >&2
  exit 1
fi
echo "Close the FLL Drive Recorder app and the LEGO SPIKE App first."
echo "Turn the hub on and press its Bluetooth button."
exec .venv/bin/python -m app.hub_tools upload "$@"
