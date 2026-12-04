#!/bin/sh
# private-preview-gate.sh: enforce an independent Host password on every route and withhold that credential from preview code.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec node "$root/.agents/tests/lib/private_preview_gate.test.mjs" "${1:-$root/.agents/skills}"
