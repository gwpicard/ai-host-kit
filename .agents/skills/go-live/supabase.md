# Keep data in Supabase

Use this route when the handover declares Supabase in `outside_services` with
`database` and `recovery: service`. Start `/setup-hosting` by asking whether
hosting already exists. For an existing Coolify or Vercel application, follow
[existing hosting](../setup-hosting/existing-hosting.md). Keep a deployment on
merge working independently of Host Kit. Moving the app to a recorded private
Place is optional. This container route has offline checks and no hosted trial.

Read the handover with the installed host-fit reader. It checks each
`config_names` entry against `config` and requires service secrets throughout
`config` to be runtime secrets. The current reader reports an update message
if its bundled schema lacks outside-service support. An older Host Kit refuses
a 1.2 Supabase handover with schema errors. Ask which Supabase plan the project uses.
For Supabase Free, say once that it has no backups and may pause after seven
days of low activity, then record the person's answer. Keep previews off for
Supabase projects, even if an older handover requests them.

## Record recovery responsibility

Run `python3 scripts/supabase_runtime.py draft --handover <handover-file>
--place-name <place> --supabase-plan <free|paid|unknown> --output <new-draft>`.
A repeated call with the same findings reports no new notice. It leaves the
existing draft and its acceptances intact. For existing hosting, use the
existing-host review and pass `--supabase-plan` to its draft step instead.
Both routes use the same named recovery gap.

Ask the person to accept "Backups and restore belong to Supabase." Record
their words, name and date. Review the current handover, then run
`supabase_runtime.py accept --draft <draft> --handover <handover-file>
--field supabase.recovery --words <their-words> --by <name> --at <timestamp>
--output <new-draft>`. The timestamp includes a time zone. Use the same step
with `--field supabase.free` to record the answer about Free, if present.
Host Kit writes a recovery review record beside the accepted draft, appending
`.recovery-review.json` to its full filename. It binds the exact acceptance
to the tool, place, service and a digest of the whole handover. Any content
change needs a fresh review and acceptance; JSON formatting and object key
order do not affect the digest.
Acceptances stay gaps, not completed recovery checks. A Free gap left open does
not block the container operation or the address proposal.

After checking the running app, prepare the draft address and health address.
Use `record_host.py --draft <draft> --handover <handover-file> --output
<new-proposal>` to check the recovery acceptance before saving a proposal for
review. The handover must name this tool and declare service recovery for its
database. Without that declaration, the passed restore receipt rule still
applies. Leave missing backup and restore checks null. Host gaps own the
acceptance. The Host Kit-only recovery review record owns its binding; Place
tools refer to each host record. Keep the companion beside the draft when
editing addresses. The writer copies it beside the proposal. A missing,
mismatched or stale binding requires fresh acceptance. Build Kit reads only
the host record.

## Build and run on a private Place

Use the existing image builder with `--build-settings <protected-file>` for
`plan`, `build` and `inspect`. Supply exactly the build setting names from
`config`. The file must have mode 600, belong to the person and live outside
Git. Public settings reach Docker as build arguments over SSH standard input.
Their values affect the image context fingerprint. Secrets remain runtime
settings. The builder refuses omitted build settings and names containing
`SECRET` or `SERVICE_ROLE`, including at the remote build boundary.

Use a second protected file for exactly the runtime names from `config`.
Include the declared commit, port and origin settings when the app needs them.
Never print either file. The runtime route reads the committed handover and
checks both name sets before contacting the Place. It supports the declared
web command and an optional worker. Supabase supplies the database; this route
creates no Postgres, roles or migration process. It does not configure separate
Host-managed file, job or sign-in services.

Run `python3 scripts/supabase_runtime.py plan --repo <project> --commit
<full-commit> --image-id <verified-image-id> --place <place-record>
--build-settings <protected-build-file> --runtime-settings
<protected-runtime-file> --origin <private-https-origin>`.
Use the recorded tailnet suffix and a service name distinct from the canary.
The plan names the server, private origin, data access and irreversible effects.

Before each release, ask whether the project has applied the script named in
`outside_services[].migrations.command` to the intended Supabase project.
Host Kit does not run that script. The person runs `apply` with the same
arguments and a new `--approval <file>`. It asks for migration confirmation and
the person's name in the foreground terminal, records that answer for this
commit, and asks for the effect checksum. It then checks the inputs again.

The app runs as a Docker Compose project on the selected server, separately
from Coolify's application inventory. Docktail supplies its private route.
Runtime values persist in a protected Compose file on the server. Server and
Docker administrators can read them. The remote attempt is spent before
writing settings or starting containers. After an interrupted apply, inspect
that attempt and run `check` with the same selection; do not repeat it blindly.
This check verifies the image, commands, labels, runtime settings and absence
of published host ports. Application health remains a separate read.

## Add the sign-in address

Name the exact page before asking for a console change: Supabase dashboard,
Authentication, URL Configuration. Set **Site URL** to the new origin. Add each
origin plus `sign_in_redirect_paths` path to **Redirect URLs**, preserving
other addresses that the project still uses. The plan and completed container
step print these fields and their proposed URLs. Ask the person to confirm the
settings and test sign-in at the new address.

Use `/check-live` with `tool_health.py --record <host-record> --handover
<handover-file>`. It reports the accepted recovery gap, the person's words,
name and date, including when health cannot be read. It does not contact
Supabase's backup service or claim a restore passed.

The shared release-result contract still requires a passed rehearsal when
`migration` is true. Project migration confirmation does not satisfy that
contract. Keep such an exchange held; use the approved container procedure
for the release and report its evidence separately.
