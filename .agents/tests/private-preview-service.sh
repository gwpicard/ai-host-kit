#!/bin/sh
# private-preview-service.sh: bind private preview service writes to its PR and exact resources, including lost responses and closure.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/private_preview_service_checks.py" "$@"
