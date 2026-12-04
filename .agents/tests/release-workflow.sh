#!/usr/bin/env sh
# release-workflow.sh: refuse wrong release provenance, archives and promotions before the stable write.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$ROOT/.agents/tests/lib/release_workflow_checks.py"
