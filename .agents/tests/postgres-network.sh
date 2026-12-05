#!/bin/sh
# postgres-network.sh: actual database probe refusals for host networks and implicit public ports.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
exec python3 -B "$root/.agents/tests/lib/postgres_network_checks.py"
