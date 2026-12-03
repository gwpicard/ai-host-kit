#!/usr/bin/env sh
# private-files.sh: exact bucket and credential approval, access expiry and conditional cleanup preserve the infrastructure store and other objects.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/private_file_checks.py"
