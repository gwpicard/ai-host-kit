#!/usr/bin/env sh
# place-guided.sh: guard the guided stage command, safe effect replacement, read-only stored-value checks, the docktail pair check and background console pages.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 "$ROOT/.agents/tests/lib/place_guided_checks.py" "$@"
