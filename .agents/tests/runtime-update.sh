#!/usr/bin/env sh
# runtime-update.sh: rehearses the two approved private Compose operations, reads back uncertain results and rolls back.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/runtime_update_checks.py"
