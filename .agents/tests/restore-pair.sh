#!/usr/bin/env sh
# restore-pair.sh: bind a source application row, S3 file and exported database to the same trial and allowed location.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/restore_pair_checks.py" "$@"
