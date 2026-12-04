#!/bin/sh
# private-preview-settings.sh: bind the access gateway to protected runtime files and resume partial staging without changing session secrets.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/private_preview_settings_checks.py" "$@"
