#!/bin/sh
# file-inventory.sh: count all supported starter files and reject missing scopes, malformed rows and incomplete lists.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/file_inventory_checks.py"
