#!/bin/sh
# recovery-window.sh: measure recovery from before the exports and require both hosted versions and the same authenticated app checks.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/recovery_window_checks.py"
