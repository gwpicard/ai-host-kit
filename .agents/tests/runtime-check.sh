#!/usr/bin/env sh
# runtime-check.sh: matches the private web and worker to the same deployment and refuses drift without exposing inspection output.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/runtime_checks.py"
