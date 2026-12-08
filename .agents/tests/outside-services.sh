#!/usr/bin/env sh
# outside-services.sh: Supabase handovers bind settings, skip Host databases and require an accepted recovery gap before address proposals.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
python3 -B "$ROOT/.agents/tests/lib/outside_services_checks.py" "$@"

if [ "$#" -eq 0 ]; then
  python3 -B "$ROOT/.agents/tests/lib/outside_services_mutations.py"
fi
