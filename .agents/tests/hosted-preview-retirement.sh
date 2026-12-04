#!/bin/sh
# hosted-preview-retirement.sh: retire one inactive preview through scoped deletes and verify its volume and credential cleanup after interruption.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/hosted_preview_retirement_checks.py" "$@"
