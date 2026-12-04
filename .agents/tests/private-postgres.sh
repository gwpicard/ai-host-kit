#!/usr/bin/env sh
# private-postgres.sh: database creation binds approval to the target, records uncertain writes and verifies private storage.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/private_postgres_checks.py"
