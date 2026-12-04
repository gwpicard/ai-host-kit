#!/bin/sh
# hosted-preview-runtime.sh: start the verified private PR database, verify its own volume and stop only the finished revision.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/hosted_preview_runtime_checks.py" "$@"
