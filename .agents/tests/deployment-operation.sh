#!/usr/bin/env sh
# deployment-operation.sh: the seven-stage native deployment retains exact parent authority and stops uncertain provider writes without replaying them.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/deployment_operation_checks.py"
