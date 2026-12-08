#!/usr/bin/env sh
# setup-existing.sh: guards local setup routing, provider-output drafts, withheld addresses and recorded gap acceptance.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
exec python3 -B "$root/tests/lib/setup_existing_checks.py"
