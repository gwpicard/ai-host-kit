#!/usr/bin/env sh
# backup-schedule.sh: require the intended database and destination, prevent duplicate submissions, and reconcile a lost response using provider readback.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/backup_schedule_checks.py" "$@"
