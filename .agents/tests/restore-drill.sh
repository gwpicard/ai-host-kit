#!/usr/bin/env sh
# restore-drill.sh: guard the selected backup, scratch deletion, independently recovered row and private file, and timed evidence.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/restore_checks.py" "$@"
