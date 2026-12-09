---
name: setup-hosting
description: Choose where a tool runs. The kit compares hosting options with the tool's needs, then prepares new hosting after approval or drafts a host record for its existing hosting. Checks belong to /check-live.
---

First ask: "Does this tool already run somewhere?" Ask this before reading a
handover or starting the host-choice interview. Use this skill's
`scripts/existing_hosting.py start` for the opening question. Locate this
script in the installed skill, including in plugins, and run it from the
project root. It needs no project files for `start`.

If the tool does not run anywhere, record route `new` and follow the new-hosting
flow below. If it already runs, offer to wire up its existing hosting or plan
a move. Follow [existing hosting](existing-hosting.md) to record that choice.
Wiring up reads supplied provider CLI output, writes a local draft for review,
and records each gap notice and the person's acceptance. It makes no provider
calls. A gap does not prevent drafting or continuation. Cleaning up a live
setup needs a separate approved plan; this reader performs no cleanup.
For a move, record the target and continue the new-hosting flow for that
destination. Preserve the source records. Moving data, switching addresses
and retiring the source are outside this flow.

## New hosting

Read `hosting/handover.json` and the organisation's local `hosting/place-record.json`
if one exists. Use the sibling `host-fit/SKILL.md` and its script for questions,
fit reports, suggestions and recording. Locate the sibling beside this skill
in the installed kit, including when loaded through a plugin. Use its command
prefix for that install route from the project root; never use `cd`. Ask at
most the three returned questions in plain words. Keep temporary answers at
the path and with the cleanup described in host-fit. Explain the not-sure
response as the script directs.
Do not ask about residency or ask about long work when the handover supplies
its duration.

Show every fit line and the suggestion with its trade-off and proof status.
Read `menu` through host-fit's script and show its current result. For a listed
recipe, read its recorded run and report its scope and limits. Let the person
choose, including keeping an existing place. Follow host-fit's warn-once rule for a shortfall and record
accepted shortfalls with the person's words and date. Write only the local
place record using `record`; preserve existing infrastructure fields. When
there is no private place repository yet, save the choice-only
`hosting/place-record.json` beside the handover as a draft for that repository.
Tell the person where it is. This records a preference, not approval to create infrastructure.
Do not create a repository or change the handover. A saved choice alone does not authorise a provider call.

After recording, explain that a choice-only record creates no infrastructure.
Preserve any existing place's infrastructure fields. For a chosen Coolify on
Hetzner place, read the recipe's recorded trial and operating limits. If the
person wants to create that place, follow the sibling host-fit recipe's
`setup.md` and `scripts/setup.py`
from the private place repository. Use the installed sibling paths, including
in plugins. Prepare the root and non-secret settings for review. Read
the local set or blank list with `setup.py secrets-status` when checking which
inputs the person still needs. Never open, grep or source the protected file.
Before each console value is due, print its dated map entry with
`setup.py console --page provider.entry --no-open`. Obtain the read
credential before preflight. If a browser tool is available, offer to open
the printed URL and compare visible menus, buttons, fields and scopes. Let
the person sign in privately. Return control before password entry or any
step that creates, copies or displays a credential. Resume inspection only
after the person closes the secret-bearing page. When the live labels differ,
describe the observed clicks and note the difference and date without
recording account details. When browser access is unavailable or declined,
give the printed URL, dated steps, scopes and one-time warning. The person
creates credentials, edits policy and approves each change.
Obtain permission for provider reads, show the saved-plan summary and let the person
run approval themselves. Never answer a hidden prompt or manufacture approval.

Continue only through the approved saved apply, bootstrap reads, the person's
first-admin claim, localhost destination discovery and each named Coolify write effect.
Before the person creates the Coolify team token, follow the recipe's
[token save sequence](../host-fit/resources/recipes/coolify-hetzner/setup.md#save-the-new-coolify-team-token).
Prepare the exact protected file path first. Explain that hidden terminal
entry does not save the token for later commands, and verify the saved value
before the person closes its one-time dialog.
For normal setup, use only the saved-plan gate and follow [guided operations](operations.md). After
bootstrap, `guide --operation` reviews the nine remaining stages as one
bounded operation. Legacy stage commands require `--repair` and warn that restoring an earlier local journal can revive a used approval. Use them only for reviewed repair.
Keep the internal firewall lane closed until
the claim is read back. Use `lane.py` for a separately approved public-lane
test. The final record stage preserves the unchanged choice and writes the
created empty place to `hosting/place-record.json`. On failure, stop and report
what may exist and the retirement route from the recipe. Never retry an
uncertain write. No provider calls are permitted in an offline rehearsal.

The earlier `scripts/adopt_coolify.py` live inspector remains available for
Git-backed applications founded with Build Kit's earlier Supabase recipe.
Its provider and health reads require permission. The existing-hosting guide
uses its local output reader without requiring that historical recipe marker.
Backups, alerts and putting a tool live are outside this empty-Place flow.
Checking a place belongs to `/check-live`.
