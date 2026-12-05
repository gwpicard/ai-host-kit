#!/bin/sh
# operation-isolation.sh: installed operation schema and reader isolation from application files.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec python3 -B "$root/.agents/tests/lib/operation_isolation_checks.py"
