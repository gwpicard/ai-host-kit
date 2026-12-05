#!/usr/bin/env sh
# operation-plan.sh: native parent authority binds fixed steps, typed receipts and fresh inputs, while uncertain and replayed writes stay spent.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/operation_plan_checks.py"
