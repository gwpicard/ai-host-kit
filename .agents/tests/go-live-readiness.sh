#!/usr/bin/env sh
# go-live-readiness.sh: a local go-live report cannot treat a retired place or a saved choice as live proof.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$ROOT/.agents/tests/lib/go_live_readiness.py"
