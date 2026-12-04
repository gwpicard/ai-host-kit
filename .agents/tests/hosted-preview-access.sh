#!/bin/sh
# hosted-preview-access.sh: verify reviewer, outsider and closed-revision observations at the same HTTPS preview using local TLS.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/hosted_preview_access_checks.py" "$@"
