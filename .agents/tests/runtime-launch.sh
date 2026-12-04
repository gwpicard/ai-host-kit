#!/usr/bin/env sh
# runtime-launch.sh: the private launch flow refuses altered inputs and definitions, verifies role separation and recovers uncertain writes without replaying them.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/runtime_launch_checks.py"
