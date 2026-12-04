#!/usr/bin/env sh
# tool-health.sh: check portable health and bounded application-log reads for validated hosting records.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
python3 "$ROOT/.agents/tests/lib/tool_health_checks.py"
python3 "$ROOT/.agents/tests/lib/health_request_checks.py"
python3 "$ROOT/.agents/tests/lib/logs_request_checks.py"
python3 "$ROOT/.agents/tests/lib/preview_exchange_checks.py"
exec python3 "$ROOT/.agents/tests/lib/live_copy_exchange_checks.py"
