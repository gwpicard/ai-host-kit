#!/bin/sh
# stage-repair.sh: legacy stage entry points refuse normal use before reading inputs or contacting a provider.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$ROOT/.agents/tests/lib/stage_repair_checks.py"
