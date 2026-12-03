#!/usr/bin/env sh
# runtime-credentials.sh: stages only each role's declared database access and reconciles or resumes a matching interrupted attempt.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/runtime_credential_checks.py"
