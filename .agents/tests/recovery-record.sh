#!/bin/sh
# recovery-record.sh: bind the local proposal to the current tool record, hosted drill and running revision.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/recovery_record_checks.py"
