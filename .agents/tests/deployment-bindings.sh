#!/bin/sh
# deployment-bindings.sh: private deployment source, target and keyed credential commitments.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec python3 -B "$root/.agents/tests/lib/deployment_bindings_checks.py"
