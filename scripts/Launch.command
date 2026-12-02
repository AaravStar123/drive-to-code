#!/usr/bin/env bash
# Bash; scripts/Launch.command; macOS Finder; double-click launcher.
"$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
result=$?
if [[ $result -ne 0 ]]; then read -r -p "Press Return to close. " _; fi
exit "$result"
