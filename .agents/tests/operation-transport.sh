#!/bin/sh
# operation-transport.sh: fixed private SSH journal transport and uncertain-response handling.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec python3 -B "$root/.agents/tests/lib/operation_transport_checks.py"
