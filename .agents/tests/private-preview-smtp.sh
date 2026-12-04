#!/bin/sh
# private-preview-smtp.sh: amend only reviewed SMTP settings while preserving ownership, credentials and one-use restart authority.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
exec python3 -B "$root/.agents/tests/lib/private_preview_smtp_checks.py" "$@"
