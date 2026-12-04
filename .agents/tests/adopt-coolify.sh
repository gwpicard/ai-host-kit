#!/usr/bin/env sh
# adopt-coolify.sh: guards the read-only adoption route and creation of a local record with recovery gaps.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
exec python3 -B "$root/tests/lib/adopt_coolify_checks.py"
