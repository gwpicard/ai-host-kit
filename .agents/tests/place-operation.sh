#!/usr/bin/env sh
# place-operation.sh: guard fixed Place templates, credential commitments, receipt-derived identities and independent ownership/definition read-backs.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$ROOT/.agents/tests/lib/place_operation_checks.py" "$@"
