#!/usr/bin/env sh
# restore-application.sh: use two recovered scratch copies and bind file-port evidence to the verified application source.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/restore_application_checks.py" "$@"
