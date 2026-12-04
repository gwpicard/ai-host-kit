#!/usr/bin/env sh
# rollback-readiness.sh: verify release lineage, unchanged migrations, both live role images and the earlier image on the same host.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/rollback_checks.py"
