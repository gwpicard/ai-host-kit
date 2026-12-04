#!/usr/bin/env sh
# file-backup.sh: preserve one approved private file revision across lost uploads, source loss and exact-version recovery.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/file_backup_checks.py" "$@"
