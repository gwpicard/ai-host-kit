#!/usr/bin/env sh
# build-image.sh: image staging binds committed source, target and native Docker result and leaves an existing tag intact.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$root/.agents/tests/lib/build_image_checks.py"
