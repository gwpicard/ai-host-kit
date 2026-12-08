#!/usr/bin/env sh
# setup-existing.sh: guards setup routes, withheld saved values, validation, review binding and unchanged files after refusal.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
exec python3 -B "$root/tests/lib/setup_existing_checks.py"
