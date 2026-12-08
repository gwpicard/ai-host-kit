# Existing hosting and moves

The local reader supports Git-backed Coolify applications and Vercel
applications with Supabase. It reads supplied JSON and writes a draft without
changing hosting. Both readers have offline tests. The Vercel route is drafted,
without a recorded real run. Other hosts await a recipe and the any-host design.
Keep the running tool's deployment on merge working independently of Host Kit.

## Record the route

Run the installed `setup-hosting/scripts/existing_hosting.py` from the project
root. The examples below use the Project skills path. In shared or plugin
installs, substitute the actual installed script path beside this guide.

Start with `start`, ask its opening question, then record the person's answer:

```sh
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py start
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py route --already-running no
```

`no` records `new` and returns `host-fit` as the next step. For existing hosting,
ask whether the person wants to wire it up or plan a move. Record one choice:

```sh
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py route --already-running yes --route wire
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py route --already-running yes --route move --target coolify-hetzner
```

Run only the selected command. A move records the target and returns `host-fit`.
Use the target as the requested destination in the new-hosting flow. Preserve
the source place record and prepare the destination in its own place repository.
This does not move data, switch traffic or retire hosting. A saved route does
not approve any infrastructure change. The local journal is
`hosting/setup-hosting-review.json`; continue it rather than replacing it.

## Supply read-only output

Obtain permission before collecting provider output. Collection is manual in
this slice. Use the person's signed-in CLI and only inspection or listing
commands; do not read credentials or dump environment values. Store output
outside Git in a private temporary folder. Never print raw output in the chat.
Before asking for a console value, name the exact page and field from the
provider's dated guide. If those labels are unknown, say so and select the
identifier from the supplied CLI output instead.

The reader takes one JSON bundle. Copy the following inspection objects into
its named keys without converting provider settings into claims:

| Route | Bundle key | Read-only output and fields used |
|---|---|---|
| Coolify | `environment` | Production environment inspection: `name`, `project_uuid`, `applications[].uuid`. The existing CLI command is `coolify --context CONTEXT --format json project environments get PROJECT production`. |
| Coolify | `application` | `coolify --context CONTEXT --format json app get APPLICATION`: `uuid`, `git_repository`, `git_branch`, `status`, `settings.is_auto_deploy_enabled`, `watch_paths`, `git_commit_sha`. |
| Coolify | `deployments` | `coolify --context CONTEXT --format json app deployments list APPLICATION`: array with `commit` and `status`. |
| Vercel | `project` | Project inspection object: `id`, Git link `org` and `repo`. |
| Vercel | `deployment` | Deployment inspection object: `id`, `projectId`, `readyState`, `target`, `meta.githubCommitSha`, `meta.githubCommitRef`. |
| Supabase | `supabase_projects` | Project listing array: `id` and `status` for each project. Required for Vercel, optional for Coolify using Supabase. |

These are the supported output shapes, tested with constructed fixtures, not
captured account output. CLI versions and other shapes have not been checked
against live providers. The reader reports unavailable input without printing
provider details. It does not collect output, infer missing identities or
establish that an application uses the selected Supabase project.

## Draft and review

The project needs its own valid `hosting/handover.json`. Select the project,
application or deployment, repository, deployed commit and a local place name.
Check Git integration and external workflows with the owner, then supply the
confirmed merge behaviour as `automatic` or `manual`. The host contract has no
unknown merge state; if it is unknown, keep investigating before drafting.
That is missing information, not a gap the reader can turn into a boolean.

For Coolify, prepare the command with the actual non-secret identifiers:

```sh
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py draft --source coolify --outputs /private/path/coolify-output.json --place existing-place --project PROJECT --application APPLICATION --repository OWNER/REPO --commit FULL_COMMIT --merge-behaviour automatic
```

For Vercel with Supabase, use `--source vercel-supabase`, its bundle path,
Vercel project and deployment identifiers, and `--supabase-project PROJECT_REF`.
Coolify applications using Supabase also pass `--supabase-project` and the
project listing. The draft names Supabase backup and restore responsibility
as a gap. It implements no Supabase backup or restore acceptance policy.

The draft is `hosting/host-record.draft.json`. It uses the unchanged host-record
contract. It leaves both addresses and recovery checks null, service details
and rollback targets empty, and fit unassessed. Neither application health nor
recovery is established by these outputs. The reviewed boolean records the
owner's confirmed merge behaviour; inconsistent or incomplete provider settings
remain gaps. No live address is copied into the record or review journal.
An existing `host-record.json`, place record and handover remain untouched.

Show each returned `notices` entry once, in plain words. The journal remembers
notices for that application, including open gaps. Repeating the draft does
not repeat them. A changed reason is a new finding. Acceptance stays in the
journal for the same finding, including if it disappears and later returns.
A new Vercel deployment in the same project keeps that review history.
Continue with open gaps if that is the person's choice.
Never invent acceptance. For each gap the person accepts, record their exact
words, name and date, using the contract's timestamp form:

```sh
python3 .agents/skills/setup-hosting/scripts/existing_hosting.py accept --field last_restore_drill --words 'I accept this gap for now.' --by 'Owner' --at 2026-12-08T12:00:00Z
```

Those words and date are an example, not approval. Accepted gaps stay
`accepted`; missing checks stay null. Read and edit local prose with care:
the record validator checks obvious secret text but can miss disguised secrets.
The journal is trusted local state, not evidence that a person saw the notice
or approved anything. Run one review process at a time. The draft and journal
are replaced separately; after interruption, preserve mismatched files and
review them before continuing. Removing a journal loses its notice history.

Review the draft with the person before preparing the normal host-record pull
request. Move only the reviewed draft into `hosting/host-record.json`, preserving
any earlier record for comparison. Keep the local journal out of that pull
request and remove temporary provider output when review ends. Cleaning up or
changing the hosting requires its own approved plan.

For a handover declaring Supabase as its database service, pass
`--supabase-plan <free|paid|unknown>` to `draft`. Keep previews off. The review
uses the named gap "Backups and restore belong to Supabase." and reports the
Free plan notice once when selected. Record each answer with `accept`. Follow
the sibling [Supabase guide](../go-live/supabase.md) to set the service settings,
confirm project migrations and add the sign-in address.

The Host Kit-only recovery review record lives beside `host-record.draft.json`
as `host-record.draft.json.recovery-review.json`. It binds accepted service
recovery to the exact answer, tool, place, service and handover digest. Keep it
beside the draft for the address writer, which copies it beside the proposal.
The [Supabase guide](../go-live/supabase.md#record-recovery-responsibility)
owns the acceptance and address procedure. Build Kit reads only the host record.
