# Coolify on Hetzner

Deploy target: Coolify on Hetzner
Family: Coolify
Command-line tools: OpenTofu 1.13.2, Python 3, Tailscale
Last checked: 2026-12-04, conditional template declarations and retained trial observations
Last proven: 2026-12-04
Proven on: Private Coolify 4.7.5 on Hetzner in Falkenstein; invited-email access
Plan terms: Not checked
Provisioning: tofu/hetzner-server
Regions: Germany and Finland for this server and object storage pair

A complete recorded run determines this recipe's admission to the proven
menu. [The recorded trial](PROVEN.md) retains the checked outcomes and their
limits. The conditional declarations in
`capabilities.json` cover the measured private template values described below.
Other requirements remain unknown. Release acceptance targets private
invited-email access. Google Workspace and Microsoft Entra
remain experimental and unverified. The recorded-run format in the host-fit skill
keeps that access scope explicit. The command sequence and recovery steps are
in [setup.md](setup.md).
The [versioned console page map](console-pages.json) owns every Place console
URL, menu path, button, field and one-time warning. Use `setup.py console
--page provider.entry` to print and open an entry before collecting its value.

### Place prerequisites and local tools

`setup.py preflight` and the start of `plan` read prerequisites before saving
a plan. They check the pinned tools and Python requirements, a signed HEAD of
the state bucket, tag ownership, service auto-approval, administrator SSH,
MagicDNS and HTTPS certificates. Missing or unreadable prerequisites refuse
planning with console guidance and proposed policy lines. An allow-all grant
is reported with a narrower canary proposal. No policy is changed; the person
reviews and approves console changes themselves. Bucket reachability does not
prove versioning, retention or lock behaviour.

The recommended Tailscale read credential uses OAuth with Services Read and
the read scopes required by preflight. See `tailscale.read-credential` in the
map. It is exchanged for a short-lived bearer token. The access-token fallback
carries the creating user's full API permissions and must be revoked after
setup. It is never described as read-only. The separate docktail credential
has write abilities and is never used by preflight.

`setup.py install-tools` installs into `~/.local/share/ai-host-kit/`: OpenTofu
1.13.2 checked against published and pinned SHA-256, and the pinned Python
wheel environment. Existing destinations are refused. These are checksum and
version checks, without release signature verification. Tailscale is a
separate system prerequisite. The installer changes no host or console.

### Place provisioning

How it works: The module registers the person's public SSH key, creates a
firewall named `coolify` with no inbound rules, then creates the server with
that firewall attached. IPv6 is disabled. Packages precede the tailnet join;
Coolify 4.7.5 is installed only after a successful join. The installer, both
compose files, environment template and both upgrade scripts come from the same
release tag. Cloud-init verifies each SHA-256 before running anything. It
replaces the scripts' CDN downloads with verified local copies, fixes helper
1.0.19 and disables automatic updates. Installer waits allow ten minutes; a
final Docker health read also allows ten minutes and reports progress.
Download, checksum, installer and health failures stop cloud-init. Later
user-data and firewall-rule changes are ignored by OpenTofu; lane scripts own later rules.
The person supplies the tailnet key through the protected file or a hidden prompt. The
script decodes it into an owner-only file under `/run`, joins with
`--auth-key=file:<path>`, suppresses join diagnostics and deletes the file on
success or failure. A failed join stops installation.
How it is checked: Provider mocks check resources, firewall attachment, closed
inbound rules, IPv4 apt and complete rendering. Local shell stand-ins exercise
file permissions, command arguments, cleanup on both paths and hard failure.
Visible reusable, ephemeral, unapproved and untagged key settings are refused.
The person declares the shortest available expiry: one day, Tailscale's
shortest option. The kit cannot infer key settings from the opaque auth key. Removal tests cover
these guards and the summary warning.
Script: `tofu/hetzner-server/main.tf`, `tofu/hetzner-server/cloud-init.sh`.
Who runs it: The person supplies keys and approves the saved plan. The agent
prepares the reviewable root and summary. A supervised private place completed
the staged setup and private canary checks recorded in [the trial](PROVEN.md).
Ask: Create a single-use, pre-approved key for `tag:server`, not an ephemeral
node, with the shortest available expiry that covers apply. Use one day,
Tailscale's shortest option, and record the actual expiry in setup settings. The pinned provider cannot accept an
ephemeral value in user data. The key therefore reaches Hetzner in user data
and remains in encrypted OpenTofu plans and state. Server cloud-init copies
can remain too. These copies cannot be recalled. The choice is acceptable
because the key is single use, short lived and worthless once used or expired.
Encryption does not remove provider or server copies. Never reuse this key.

### Place state and secrets

How it works: The saved-plan gate supports local state and a restricted S3
configuration for Hetzner Object Storage. Use the shared encryption fragment
and the [approval guide](https://github.com/gwpicard/ai-host-kit/blob/main/.agents/skills/setup-hosting/approval-gate.md). Values come from the protected file described in [setup.md](setup.md), with
terminal prompts for missing values. That guide owns the file format and prompt
visibility table. Storage keys are passed only to OpenTofu and the signed
preflight bucket read. No credential helper,
keychain or profile is read.
The key custodian keeps the state passphrase; losing it makes state unreadable.
How it is checked: A local S3-compatible HTTP stand-in exercises initialisation,
encrypted plans and state, locking, workspace selection, approval refusal and
exact approved apply. The setup runner also binds a digest of the prompted
project token to the saved-plan checksum and refuses a different token at apply
or retirement. Identity checks bind endpoint, bucket, key, region, prefix,
complete backend metadata and a digest incorporating the supplied credentials.
This does not establish Hetzner's locking or bucket versioning behaviour.
Script: `setup-hosting/scripts/init-s3.py`, `setup-hosting/scripts/approval_gate.py`.
Who runs it: The person supplies keys and approves; the agent prepares summaries.
Ask: The person creates the first storage key and bucket in their console.

### Place lanes, administration and docktail

How it works: SSH and Coolify administration stay on the tailnet. The person
approves the claim effect, creates the first administrator in Coolify over the
tailnet, enables two-factor authentication and confirms the claim through the
shown foreground-terminal prompt. The script requires a redirect from `/register` to this
instance's `/login` and an authenticated team read. Other responses, including
HTTP 429, are not proof of a claim. This combines the person's confirmation
with a read-back; it cannot authenticate who answered the local prompt.
The public lane permits only separately approved TCP 80 and/or 443. It checks
ownership, closed registration, the team read, effect approval and firewall
read-back. Coolify's proxy already listens on host ports 80 and 443, so an
opened port answers from the internet, with HTTP 503 until a tool is routed;
the lane effect names this before approval. The internal lane has no public
inbound rules.

Every Coolify write is a fixed REST request from `scripts/api.py` to Coolify's
API on the tailnet address, port 8000, with the person's team token, no proxy
and no redirect. Project creation, docktail definition, each OAuth field, each
container start and canary definition have separate effects and approvals. Each
effect names its request. Before any write, the stage reads Coolify's version
and refuses anything but the pinned 4.7.5, because the request shapes were
checked only against that version. The transport sends only the fields each
4.7.5 route reads, encodes Compose as base64 as the route requires, and returns
only a created identity; it discards replies that echo a stored value. The
service variable routes drop build-time, runtime and preview flags unread, so
the transport refuses to send them. The earlier MCP package did not wait on
any of these calls, so the kit adds no polling; the record stage still waits
for the canary. docktail 1.8.6 runs unmodified as its own
container, with Docker and Tailscale socket access and no published ports.
Its recorded `update_check=true` performs an outbound version check. The
recipe keeps this default because an off switch has not been verified for
1.8.6; the create and start effects disclose it before approval.
The whoami canary has explicit tailnet service port 443 and container port 80.
Before registration, an existing service with different write-once ports is
refused. Before recording, a control-plane read must declare `tcp:443` and the
canary must answer over HTTPS in the joined server's MagicDNS suffix. That
reachability read checks this person's access, not every tailnet grant.

Scope declarations must be exactly `read`, `read:sensitive`, `write`, `deploy`.
These abilities require a token covering the whole team, since server and team
reads are team operations in 4.7.5. `root` is refused in declarations and
returned token-ability metadata. The pinned Coolify API has no current-token abilities endpoint. A team read is not scope
proof; the script reports this limit and the person checks the token in
Coolify. No synthetic response establishes a real token's abilities.
How it is checked: Local transports cover the complete staged command flow,
missing approval, stage order, uncertain writes, claim confirmation, closed
registration, firewall closure, registration ports and read-back. A loopback
stand-in that follows the 4.7.5 controllers for each route the kit calls runs
every Coolify stage through the real transport, including the refused raw
Compose, the dropped flags, key-only variable lookup and duplicate-create
conflicts. Protection removals cover the tested guards. These transport tests
use local stand-ins. The supervised private trial also completed the real
staged Coolify setup, recorded separately in [the trial](PROVEN.md).
Script: `scripts/setup.py`, `scripts/lane.py`, `scripts/api.py`.
Who runs it: The person approves each effect and keeps the protected file; missing values use terminal prompts.
Ask: Review the tailnet policy, OAuth client abilities and who gains access
before approving a container start. The kit does not edit that policy. A failed
or interrupted write stops the sequence and requires inspection before retrying.

### Place health

How it works: Read-only checks compare outside TCP probes, including 8080, with
the recorded lane, and read Coolify's version over its tailnet IPv4 address and
compare it with the pin. Fixed reads over Tailscale SSH
check the Hetzner instance identity, node name and address, temporary-key file
absence, server tag, disabled node-key expiry, Tailscale SSH and completed
cloud-init and a healthy Coolify container. Bootstrap waits up to twenty minutes
for running cloud-init, with progress. Failed rows name a fixed reason; cloud-init
failures include recognised module names without raw logs. Missing reads are
reported separately. Nothing refreshes state, installs a package, sends a write or changes a host. A timeout on a TCP connection
is treated as unreachable; a passing tailnet read is also required. For each
approved public port it also reports the HTTP status that answers, without
reading the body; that status is information, not a pass condition. This is a
finite port sample, not a scan of every port or a tailnet policy audit.
How it is checked: Stand-ins cover matching, unexpected open ports, wrong
versions, node facts and missing reads. Protection removals detect a missing
8080 probe and removed node guards.
Script: `scripts/check.py`.
Who runs it: `/check-live`, using the person's read token.

### Place retirement and record

How it works: The record's `phase: place` describes only an empty place. It
cannot claim backups, alerts or live tools. IDs, addresses and exact version
pins are recorded; no key is recorded. Setup retains non-secret progress and
writes the final `hosting/place-record.json` only after the approved stages
and canary reads. It refuses to overwrite a changed choice. Coolify project,
docktail and canary IDs are recorded as plumbing, with the tailnet service name. The retire wrapper compares all three
owned deletions in an encrypted saved destroy plan, checks live ownership,
requires the typed place name and calls the saved-plan apply gate. It then
lists remaining Cloud resource IDs, including resources the kit never owned.
A completed retirement moves the applied flag, outputs and completed stages
into a retirement entry in setup progress, so a new create can be planned;
an incomplete one leaves the place applied and planning refuses.
The page map owns the separate console review for Object Storage, DNS, the
tailnet machine, service definition, OAuth credentials and fallback API token.
Retirement prints each relevant entry. Each removal needs separate approval.
How it is checked: Stand-ins cover wrong IDs, names and labels, wrong typed
name, non-destroy or extra plan actions, missing resources and remaining volumes.
`place-retirement.sh` runs full and partial retirement through the setup
command and checks the progress outcome, unchanged receipts and the refusals
of a new create for an applied place.
The shared gate checks the actual encrypted plan approval. Retirement of the
current private trial place remains pending. The place wrapper refuses a
record containing tools; its retirement procedure covers an empty place.
Script: `scripts/retire.py`, `scripts/place.py`; `setup-hosting/scripts/approval_gate.py plan-destroy`.
Who runs it: The person types the name and approves the destroy plan separately.
Ask: Review leftovers in Hetzner and the machine in Tailscale before removing
anything else. Keep the encrypted state and its key for recovery.

### Release and rollback facts

The pins were checked on 16 November 2026 against Coolify's stable release.
The kit's REST contracts were checked against the Coolify 4.7.5 source.
The supervised private trial also exercised the selected live operations
recorded in [the trial](PROVEN.md). [Sources](https://github.com/gwpicard/ai-host-kit/blob/main/docs/SOURCES.md#coolify-access-route)
records why the kit calls the API directly rather than through an MCP server.

Coolify 4.7.5's tagged OpenAPI documents `GET /applications/{uuid}/rollback-images`
and `POST /applications/{uuid}/rollback`. The read returns `current` and `images`;
each image has a `tag`, `created_at`, `is_current` and `source`. The write takes
`commit`, which must identify an available rollback image or a successful
production deployment, and returns a queued `deployment_uuid`. Tagged routes
require `read` for the list and `deploy` for rollback. These routes describe Coolify application resources. The private template runs as a
Coolify Compose service. Its read-only `change-live/scripts/rollback_readiness.py`
checks the instance identity, running web and worker image IDs, build labels,
Git ancestry and matching committed SQL and job declarations across the two
verified releases. With one release it reports the missing previous target.
For this private service, the procedure in `change-live/private-update.md`
reviews the exact Compose definition and restart separately. It checks the
current database and both images before either operation and records the
target after the private HTTPS health endpoint and both running roles agree.
The fixture rehearses a release and rollback on the same service. The
supervised private trial also returned both roles to the retained original
image and verified the database, worker and existing viewer session.
[The recorded trial](PROVEN.md) gives that change and its limits.
A current image observation does not establish a retention policy, and a
matching SQL ledger does not establish application compatibility.

### Private pull request previews

The sibling go-live skill's `hosted-preview.md` describes the private route:
an isolated PostgreSQL database, separate role files, a dedicated file bucket,
and web and worker roles behind an independent password gate. Application
sign-in remains a separate invited-email check. The recorded trial owns which
outcomes have been verified; the recipe does not infer a company-directory run.

Closure is supervised. The operator runs `close-if-finished` to check the
selected revision. The database `watch` command checks only while its process
is running; no persistent watcher is installed. Service and database retirement
require their separate approvals and final absence checks. Stopping a preview
does not remove its retained volume or files. Bucket retention remains a
separate decision.


## Residency

Capabilities: `residency`

How it works: The rented server module accepts German and Finnish locations.
The checked planning facts give no UK location. The trial server and object
stores were in Germany.

Local fit checks report the UK shortfall, and `tofu/hetzner-server/main.tf`
refuses other locations. The operator checks each actual destination. Mail
processing, readers and other destinations need their own checks before a
whole-system EU residency claim. EU residency remains unknown in the fit report.


## Going live

Capabilities: `image.dockerfile`, `processes.web.command`, `processes.web.port`, `processes.worker.command`, `processes.migrate.command`, `processes.migrate.when`, `postgres.min_major`, `postgres.roles.migrate`, `postgres.roles.app`, `limits.outbound_internet`

The checked template has a `Dockerfile`, commands `web`, `worker` and `migrate`,
a web port of 3000 and migrations before release. The sibling go-live skill's
`scripts/build_image.py`, `scripts/runtime_plan.py` and `scripts/runtime_check.py`
bind the committed image and running roles to the reviewed deployment. The
private trial ran both roles, applied its migrations and verified their health.

`scripts/postgres.py` provisions PostgreSQL 17 and refuses additional extensions.
PostgreSQL 17 meets a minimum-major requirement of 17 or lower. The measured
migration role owns its schema, and the application role has neither ownership
nor bypass-RLS authority. The provisioning plan requires an empty extension list.
The newer authentication-role fields remain unknown in the fit report.

The server exercised outbound SMTP and object-storage requests. The outbound
internet declaration describes that available connection. Configuration names,
request durations, memory limits and access to a particular external service
need their own checks. The operator reviews each build, migration and release
before the corresponding change.

## Health

Capabilities: `health.path`, `health.checks`, `health.commit_env`

The measured shape is `/api/health`, the ordered checks `database` and `worker`,
and the commit environment name `SOURCE_COMMIT`. The sibling check-live skill's
`scripts/tool_health.py` reads these observations. The deployed trial reported
the selected application commit, its database connection and a fresh worker
heartbeat. The operator can repeat this read after a release. Other health
paths and check combinations retain their explicit fit conditions.

## Files

Capabilities: `files.port`, `files.buckets.*.private`, `files.buckets.*.link_minutes`

The private route uses S3 with a separate private application bucket. The
sibling go-live skill's `scripts/files.py` verifies its dedicated key and bucket
before a private write and signed read. The trial checked private reads,
anonymous refusal and expiry refusal. Its signed link lasted 60 seconds, so
the lifetime declaration is limited to one minute.

The operator approves the named bucket and its credential. Logical bucket
names and other storage adapters remain unknown. These declarations describe
application file access. Recurring protection of every file, retention and a
shared recovery point with the database still require their own verification.

## Email

Capabilities: `email.transport`, `email.inbound`

The trial delivered an invited sign-in link through outbound SMTP. The sibling
go-live skill's `scripts/runtime_profile.py` requires SMTP settings and refuses
an inbound-mail requirement. The declared route has `email.inbound` set to
false. The operator supplies the provider and sender through protected runtime
settings. Sender-domain support and mail processing residency remain unknown.

## Jobs

Capabilities: `jobs.library`, `jobs.runner`

The measured route uses pg-boss with a separate worker. The trial completed a
document job and recorded its effect once in PostgreSQL. The sibling go-live
skill's `scripts/runtime_profile.py` selects the worker mode, and
`scripts/runtime_check.py` reads its heartbeat. The operator checks both the
job's effect and worker health. Job durations and recurring schedules remain
unknown.

## Sign-in

Capabilities: `sign_in.outsiders`

The measured outsider route is an invited email link with outbound SMTP.
The trial admitted its invited viewer, refused signed-out requests and refused
an uninvited address. The application requires a current administrator-created
invitation. The operator checks entry with the intended account and refusal
with a separate outside account. Corporate directory fields remain unknown.
Google Workspace and Microsoft Entra remain experimental and unverified.

## Access

Capabilities: `access`

The measured service has private tailnet HTTPS and no public application port.
The recipe's `scripts/check.py` reads the place, and the sibling check-live
skill reads the application endpoint. Existing tailnet policy decides which
devices can reach it, and application sign-in controls data access. The operator
checks those two boundaries. Public service access remains unknown.
