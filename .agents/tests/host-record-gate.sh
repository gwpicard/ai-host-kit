#!/bin/sh
# host-record-gate.sh: refuse first and recovery address writes without a passed tool-bound restore drill.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$ROOT/.agents/tests/lib/host_record_gate_checks.py"
