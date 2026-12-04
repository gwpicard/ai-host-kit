#!/usr/bin/env sh
# hosted-preview-database.sh: reserve a PR-specific stopped database and refuse live reuse, stale approval or repeated writes.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/hosted_preview_database_checks.py" "$@"
