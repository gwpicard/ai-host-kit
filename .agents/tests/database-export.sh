#!/usr/bin/env sh
# database-export.sh: bind a private local PostgreSQL export to the approved version, location and complete bytes.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/database_export_checks.py" "$@"
