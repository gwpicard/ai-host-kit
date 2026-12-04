#!/usr/bin/env sh
# first-migration.sh: initial migrations bind the committed files, private database and image to approval and preserve uncertain attempts.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/first_migration_checks.py"
