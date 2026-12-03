#!/usr/bin/env sh
# backup-status.sh: distinguish the selected recent S3 transfer from a local dump, an old run and another database's or storage destination's history.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/backup_status_checks.py" "$@"
