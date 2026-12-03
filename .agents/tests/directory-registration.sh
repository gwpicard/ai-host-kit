#!/usr/bin/env sh
# directory-registration.sh: compare the registered client, exact callback, tenant restriction and member claim without disclosing any secret.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/directory_registration_checks.py" "$@"
