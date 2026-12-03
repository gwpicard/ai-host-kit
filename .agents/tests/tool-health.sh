#!/usr/bin/env sh
# tool-health.sh: check portable app health outcomes and the GET sent for a validated host record.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
python3 "$ROOT/.agents/tests/lib/tool_health_checks.py"
exec python3 "$ROOT/.agents/tests/lib/health_request_checks.py"
