#!/usr/bin/env bash
# Bash; scripts/Install.command; macOS Finder; double-click installer.
"$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/install.sh"
result=$?
read -r -p "Press Return to close. " _
exit "$result"
