# Handover and hosting records

These contracts validate declarations without contacting a host, checking code
or changing another repository. The host-fit skill bundles the schemas and
reader for its local choice step. The canonical copies live here.

## Ownership and files

| File | Owner | Purpose |
|---|---|---|
| `hosting/handover.json` | AI Build Kit | What one tool needs. AI Host Kit reads it. |
| `hosting/host-record.json` | AI Host Kit | What was set up for one tool. AI Host Kit writes it through a pull request the person merges. |
| `place-record.json` in the private place repository | AI Host Kit | Shared hosting details for the organisation. |

The [published handover schema](ai-build-kit/handover.schema.json) is owned by
AI Build Kit and vendored unchanged. The [upstream pin](ai-build-kit/README.md)
records its repository, branch, commit, path, Git blob and SHA-256. No release
tag is required. AI Host Kit does not edit this schema.

AI Host Kit owns the [host record schema](host-record.schema.json) and
[place record schema](place-record.schema.json). The schemas own the field
names and constraints; the [fixtures](../.agents/tests/fixtures/contracts/)
show complete records. All examples describe fictional places.

The background [live-requests skill](../.agents/skills/live-requests/SKILL.md)
owns routing for preview, logs, health and release requests. It uses the
existing scripts and adds no request logic. Install it beside `host-fit`,
`setup-hosting`, `go-live`, `check-live` and `change-live`.

## Reading the handover

The published schema uses JSON Schema draft 2020-12. `schema_version` is a `major.minor`
string. The reader supports `1.x`. A minor version may add optional fields;
the reader reports unknown fields by path and ignores them, except inside
`config` declarations. Known fields keep their constraints. A removal, rename,
changed meaning or newly required field needs a major version. An unknown major
stops validation and asks for an AI Host Kit update that supports it. No such
update is claimed to exist.

Schema 1.2 adds `outside_services`. Host Kit checks that its setting names
occur in `config` and applies the published outside-service config rule to
those declarations. It also requires names containing `SECRET` or
`SERVICE_ROLE` anywhere in `config` to be runtime secrets when an outside
service is present. The current reader reports an update message if its
bundled schema lacks outside-service support. An older Host Kit refuses a
1.2 Supabase handover with schema errors.
A database with `recovery: service` can use its accepted
named recovery gap for address proposals. The [Supabase guide](../.agents/skills/go-live/supabase.md)
owns that procedure. The Host Kit-only recovery review record binds the
acceptance to the tool, place, service and digest of the whole handover.
An unbound acceptance cannot permit a new address proposal.
Place `tools` still refers to each host record.

The result definitions became normative in 1.1, before any result reader existed.
Their newly required fields therefore did not need a major version. This
exception covers only that first normative result format. Later result changes
follow the same version rule as handover fields.

The schema's `$defs/request` and `$defs/response` describe separate request and
result documents. Results are transient and stay outside both handover and host
records. The result schema checks shape and contradictory combinations. A caller
must also bind a result to its validated request using its action and, for previews
and releases, commit and migration flag. For health and logs, Build Kit creates a fresh invocation under
`.agents/tmp/host-requests/` in the tool project. It records the tool request,
its SHA-256, the host-record SHA-256, the creation time and any expected running commit.
`check-live/scripts/health_request.py` matches the tool against both hosting
records, reads the HTTPS health route, writes sanitised evidence and then
publishes the local response. For logs, `check-live/scripts/logs_request.py`
checks the recorded Coolify place, deployment origin, service and image. It uses
Tailscale SSH to read recent Docker output for the two recorded service roles.
The requested interval is 1 to 1,440 minutes. Each role returns up to 32 entries.
Only UTC timestamps and recognised starter event names leave the node. The
report counts withheld lines and marks a sample that exceeded the line limit.
An unavailable source or byte-limit overflow returns `could-not-check`. A
mismatched target returns `failed`. Build Kit reads that same invocation within five
minutes. Keep the files together for review and remove them when no longer
needed. The exchange uses trusted local files and grants no provider access.

For a local preview, the go-live skill's `scripts/local_preview.py start`
takes the Build Kit exchange, an application image ID and a PostgreSQL image
ID. It matches the branch tip, commit and archive digest, provisions a new
database on an internal Docker network, runs and verifies the committed
migration ledger, then checks the web process on a loopback port. A supported
worker uses the same private database. Credentials are generated for this
preview. The recipe supports PostgreSQL-only tools and declines external file,
mail and sign-in dependencies. It starts with empty data. Testing an upgrade
against an existing database snapshot needs a separate rehearsal.

Run `local_preview.py close` with the same project and exchange when the
branch closes. It removes the labelled containers and network and records the
closure. Closing also works after interruption or expiry. The merge process
or a person must invoke it. A same-user process with Docker access has
administrative access to the preview.

The go-live skill's `scripts/release_check.py` compares a release request with
a recent preview for that tool, commit and migration. It records a held
release when a rehearsal fails, is unavailable or still needs approval to
deploy. The check makes no production change.

`config` declares names, kinds, phases and sources, never values. Secret names
must use `phase: runtime`. Each declaration permits only `name`, `kind`,
`phase`, `source` and optional `description`, with their defined types and forms. Every other field
is refused by path, including in a newer minor version and when it contains
an object or array. This is an exception to ignoring optional minor-version
fields: extending a declaration requires a reader update before that record
can be accepted. The published schema defines this rule.

The published schema rejects recognisable credentials in declared and extension
values, and credential-shaped extension names. Objects allowing extensions
require safe identifiers. `sign_in.configuration` uses upper-case environment
names; other open objects use lower-case identifiers. These rules can miss
secrets disguised as ordinary prose. A person must keep values out of records.
Validation messages name fields with fixed explanations and withhold values.
Unsafe field names are shown as `<unknown field>`.

`jobs.runner` accepts `worker` for a separate process, `in-app` for a scheduler
in the web process, and `host-tick` for a host timer. A worker runner requires
`processes.worker`. The cron field checks five parts, not whether the schedule
will run. Staff sign-in uses `entra` for Microsoft, `google`, or generic `oidc`.
The outsider method `email-link` requires an email declaration. Active sign-in
also requires typed configuration, secret-file declarations and host registration
with callback paths, plus `postgres.sign_in` and `postgres.roles.auth`.
`health.checks` must include `database`. The schema owns the exact conditions.
Host fit traverses these typed fields as needs, reporting unknown wherever a
recipe has no capability. Configuration descriptions are permitted metadata.

Recovery targets use hours: how much recent data may be lost and how long a
restore may take. The app database role must declare that it owns no table and
cannot bypass row rules. Validation cannot prove those privileges, enforce
residency, measure recovery, register sign-in or judge whether a host fits.

## Reading Host Kit's records

The host record includes services with their versions and regions, the merge
release setting, health address, rollback targets, backup and restore evidence,
and the fit result. Missing backup or restore evidence is `null`; no rollback
evidence is an empty list. This lets an adopted tool be recorded as found.
These values do not permit a release. An accepted gap needs the person's words,
name and date; its status stays `accepted`. The schema has no `done` gap status.

The Host Kit-only [recovery review record](recovery-review.schema.json) lives
beside a draft or proposal, with `.recovery-review.json` appended to its full
filename. For example, `host-record.json.recovery-review.json` accompanies
`host-record.json`. Build Kit reads only the host record, whose acceptance
contains `words`, `by` and `at`. The companion records each recovery gap's
field, reason, exact acceptance, tool, service and canonical handover SHA-256,
plus the selected place. Both acceptance routes write it; the address writer
checks it and copies it beside the proposal. Missing or mismatched bindings
require fresh acceptance. Any handover content change needs fresh acceptance;
JSON formatting and object key order do not affect its digest.

The companion uses the shared secret scan, with an exemption only for its
schema-constrained handover digest. Other strings retain the same protections.
These trusted local files do not establish consent. Writes across the host
record, companion and existing-host journal are not transactional. A missing
or mismatched companion cannot authorise an address proposal after interruption.
The companion is local Host Kit state and stays outside Build Kit's merge input.

The place record holds the network and firewall declarations, backup storage,
alert addresses, tools and encrypted state location. `key_custodian` names the
person keeping the key. There is no key field, and unknown fields are refused
in both Host Kit records. These formats currently support exactly `1.0`.
They do not prove the repository is private or the stored state is encrypted.

References use restricted forms:

| Fields | Allowed form |
|---|---|
| Host `address` and `health_address` | HTTPS URL, or `null` when not recorded. |
| Host `rollback_targets[].image` | Registry host, optional numeric port, repository path, then `:tag` or `@sha256:` and 64 lower-case hexadecimal characters. No URL scheme. |
| Place `backup_storage.location` and `encrypted_state.location` | HTTPS URL or `s3://bucket/path`; a bucket alone is allowed. |
| Backup and restore `evidence`, and place `tools[].host_record` | HTTPS URL or a relative repository path without `.` or `..` segments. |
| Place `alert_addresses` | Plain email address with an ASCII local part and domain. |

URLs have an ASCII host made from letters, digits, dots and hyphens, with an
optional numeric port for HTTPS. Paths use letters, digits, dots, underscores,
tildes, hyphens and slashes. URL user information, query strings, fragments,
percent escapes and spaces are refused. These are reference forms, not checks
that a host exists or that a file can be read. IPv6 URL literals and signed
URLs are not supported. `encrypted_state.encryption` accepts only `AES-GCM`,
`AES-256-GCM` or `ChaCha20-Poly1305`, with no parameters or key material.

The handover uses its own published path and reference forms. Its free text
rejects all scheme URLs, not just URLs with credentials. Repository paths and
rooted health and callback paths have different constraints. In particular,
rooted paths permit a second leading slash, percent signs and backslashes.
With this reader, a trailing newline also matches the published rooted-path
pattern. These paths are not subject to the Host Kit reference forms above. Extension values have recursive credential
checks and extension names must be safe identifiers. Validation applies the
vendored schema exactly rather than adding Host Kit's reference rules.

The record validator also scans every string value in host and place records
for obvious secret content. It refuses assignments such as `key=`, `token=`,
`sig=` and `password=` (also with a colon), private-key headers and long runs
with high character entropy. Runs of at least 32 token characters are refused
at four bits per character; hexadecimal runs of at least 40 characters use
3.5 bits. The SHA-256 digest suffix in a rollback image is public metadata
and is excluded from this scan; the schema still checks its form. These
checks can reject harmless identifiers or other hashes and miss
short, disguised or low-entropy secrets. They catch obvious cases and are not
a guarantee that a record contains no secrets. The handover uses the published
schema's credential checks instead of this scan.

AI Build Kit owns the masterplan and its generated "How it stays running"
section. It will render that section from the handover and host record and
check for drift. AI Host Kit supplies the host record; this work adds no
renderer or writes to the masterplan. Fast-changing host readings belong in
the private place repository, not repeated project pull requests. This first
place format defines configuration; it does not collect readings.

## Local checks

Use the Python environment described in
[Maintaining AI Host Kit](../docs/MAINTAINING.md#checks-and-their-limits).

```sh
python3 .agents/tools/record_validation.py handover path/to/handover.json
python3 .agents/tools/record_validation.py host-record path/to/host-record.json
python3 .agents/tools/record_validation.py place-record path/to/place-record.json
python3 .agents/tools/record_validation.py recovery-review path/to/host-record.json.recovery-review.json
python3 .agents/tools/check-handover-vendor.py
```

The vendoring check reads the committed upstream pin and refuses unsaved pin
changes. It fetches the pinned commit and named branch itself, confirms that
the commit is reachable from that branch, verifies the Git blob and SHA-256,
then compares the vendored bytes, including whitespace. It accepts no
command-line file or pin overrides. See the [pin instructions](ai-build-kit/README.md).

Exit status `0` means the requested check completed successfully, `1` means a
record or comparison failed, and `2` means the check could not run. An absent
or empty pin, failed fetch, unreachable commit, wrong blob or wrong hash reports
"could not check" and exits `2`. Unconfirmed upstream bytes cannot establish
drift. Once upstream is confirmed, different vendored bytes exit `1`.

Tests use temporary local Git repositories without tags through an internal
Python transport argument. No CLI option, pin field or environment variable
enables that override. The tests establish checker behaviour without network
access. A real check establishes agreement only with the pinned file and branch
reachability at the time it runs, not compatibility or live hosting behaviour.

## Recipe capabilities and local choice

The [capabilities schema](capabilities.schema.json) maps host-affectable handover
field paths to selectors. Array item paths use `*`, such as
`config.*.phase`. Enumerated needs can select a particular value; `*` covers
any value. An absent field or selector means unknown. Unknown is never inferred
as met. The fit report traverses objects and every array item, with a line for
each leaf, null or empty container. A mixed array also has a container line.
It withholds handover values. The declared
tool name, owner, successor and schema version are metadata; other fields under
`tool` are traversed. An absent optional field and the declared null worker do
not create requirements. The fixtures check these rules for the supplied
handovers and selected future structures, not every possible extension.

Array indices appear in fit lines. Internally, capability paths escape literal
backslashes, dots and stars in keys with a backslash. A literal dotted key is
shown in brackets and quotes, so `["limits.memory_mb"]` is distinct from
`limits.memory_mb` and cannot inherit its capability. Unknown key text still
passes through the reader's field-name filter before display. The published
schema refuses dotted extension keys before a normal fit report; internal
path escaping remains tested independently.

Each entry is `met`, `cannot` with a reason, or `met-if` with a condition object.
Conditions name a field, an operator (`eq`, `in`, `lte`, `gte`) and a value.
An optional `check` names a relative script path; it is a reference, not a
command to execute. The reader interprets conditions as data. It reports the condition and whether it is
satisfied, not satisfied or unknown; it never executes an expression. A false
condition remains visible as not satisfied. `eq` and `in` distinguish JSON
booleans from numbers; integer and decimal representations of the same number
compare equally. A wildcard condition applies to every array item. Any false
item makes it not satisfied; otherwise an empty array, missing field or null
item makes it unknown. All items must satisfy it for a satisfied result.
Declaration validation does not
establish that a host fulfils the claim.

The stub recipe's section names own their capability entries through a
`Capabilities:` line. The local check rejects missing entries in either
direction, duplicates and entries assigned to the wrong section. Only the
rented server's UK limitation is declared today, from the supplied checked
planning facts. All other capability claims await verification. Recipe headers
record this limit. The menu checks `PROVEN.md` against the
[recorded-run format](../.agents/skills/host-fit/proof-format.md); no stub has
that file. A well-formed record is not independent verification of a real run.

The place record may contain only `schema_version` and `choice` before a place
exists. It cannot contain a partial infrastructure record. A complete existing
record may also carry `choice`. This preserves the original infrastructure
requirements. Choice records include the host, proof status at selection, answers,
an optional AWS or Google Cloud wish, and accepted shortfalls. An unlisted
existing provider uses host `existing`; the existing place details stay intact
and its capabilities are unknown. No provider folder is created for a wish.
An actual place takes priority over a saved host preference. The suggestion
shows that preference separately. Without a place, the saved choice comes first.

An acceptance names the need, has status `accepted`, and carries a date and
the person's words. Its text has the same URL and obvious-secret protections
as the other place strings. Validation happens before the local writer changes
a file. The writer preserves infrastructure details and same-host acceptance.
This checks stored declarations, not whether a person actually approved them.
A new choice of host starts a new acceptance list.

The suggestion table uses more than 300 seconds to interpret long work when
the handover supplies a duration, including integer-valued JSON numbers such
as `900.0`. This is a local choice convention, not a
verified provider limit. No preference follows the managed route. AWS and
Google Cloud wishes use the same nearest-host routing and prefer a proven
candidate if one exists. Today every candidate is not yet proven. Residency
is always read from the handover. The interview can ask about a missing or
null job duration, but a fit report still requires a valid handover; the
published schema still requires that duration for a valid record.

```sh
python3 .agents/tools/record_validation.py capabilities path/to/capabilities.json
python3 .agents/skills/host-fit/scripts/host_fit.py questions --handover hosting/handover.json
python3 .agents/skills/host-fit/scripts/host_fit.py menu
```

## Saved-plan approval

AI Host Kit also owns the checksum-bound [plan-time identity record](plan-identity.schema.json).
The [usage guide](../.agents/skills/setup-hosting/approval-gate.md) defines its
creation and comparison rules.

AI Host Kit owns `approval-record.json`, described by
[approval-record.schema.json](approval-record.schema.json). It holds the full
saved plan SHA-256, approval time, typed short checksum, the person's
words, the terminal method, the four summary sections and the target identity.
Only the plan and declared target SHA-256 fields are exempt from the shared
secret-text scan. Text and summary lines use the same restricted URL forms and
obvious-secret protections as the other Host Kit records. Unknown fields are refused. The canonical fixtures live in
`.agents/tests/fixtures/contracts/approval-record/`.

The [approval tools](../.agents/skills/setup-hosting/approval-gate.md) write and
compare the record with the exact saved plan bytes, regenerated summary and
target. The usage guide defines the target fingerprints and their limits.
Schema validation alone does not establish a person's identity or permission.
The [limits](../docs/PROMISES.md#approval-gate-limits) explain that boundary.

```sh
python3 .agents/tools/record_validation.py approval-record path/to/approval-record.json
```

## Empty places

A created but empty place can use `phase: place` with `infrastructure`, the
place, network, firewall, empty tools list and encrypted-state description.
Infrastructure records the server, firewall and SSH key IDs, public and tailnet
IPv4 addresses and pinned versions. This stage records no backup storage or
alert address, because those are not built in the Place slice. It cannot hold
tools. The complete existing format still requires backup and alert fields.
Choice-only drafts remain at `hosting/place-record.json`. A fixture of the
new stage is in `.agents/tests/fixtures/place/place-record.json`; validation
checks its shape, not whether the place exists or the addresses belong to it.
Optional `infrastructure.plumbing` records the created Coolify project,
docktail and canary identities and the tailnet service name. It contains no
credentials or claim that the service is ready.
