#!/usr/bin/env sh
# host-fit-report.sh: preserve every fit line for every recipe in a shareable local comparison and refuse to overwrite a different file.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
tool="$root/.agents/skills/host-fit/scripts/host_fit.py"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
cd "$scratch"
mkdir hosting
cp "$root/.agents/tests/fixtures/contracts/handover/valid.json" hosting/handover.json
printf '%s\n' '{"cloud":"aws","care":"managed","long_work":false}' > answers.json
report=$(python3 "$tool" fit-report --handover hosting/handover.json --answers answers.json)
for recipe in azure coolify-hetzner vercel-postgres existing; do
  printf '%s\n' "$recipe"
  python3 "$tool" fit --handover hosting/handover.json --recipe "$recipe"
  printf '\n'
done > expected.txt
cmp expected.txt "$report"
test "$(python3 "$tool" fit-report --handover hosting/handover.json --answers answers.json)" = "$report"
printf '%s\n' 'existing personal file' > "$report"
if python3 "$tool" fit-report --handover hosting/handover.json --answers answers.json; then exit 1; fi
test "$(cat "$report")" = 'existing personal file'
echo 'Every fit row was preserved for three recipes and an unlisted provider. A changed report remained intact.'
