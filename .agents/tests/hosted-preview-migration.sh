#!/bin/sh
# hosted-preview-migration.sh: bind SQL and restricted role mounts to a ready PR database and isolate its migration process.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/hosted_preview_migration_checks.py" "$@"
