# AI Host Kit

<p align="center"><img src="assets/hero.png" alt="AI Host Kit: deploy and run the tools you build without knowing how servers work" width="100%"></p>

[![Licence: MIT](https://img.shields.io/github/license/gwpicard/ai-host-kit)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/gwpicard/ai-host-kit)](https://github.com/gwpicard/ai-host-kit/releases/latest)

**Deploy and run the tools you build without knowing how servers work.**

App-building platforms host what they build for you. A tool you build yourself
leaves you with four questions: where it runs, how it goes live, how it stays
reliable and who can reach it. AI Host Kit gives a coding agent such as Claude
Code or Codex (an AI assistant that writes software) four commands for that
work. It reads what the tool needs from its handover file and asks you a few
questions. Then it guides you through the hosting choices and does each step
after your approval. The tool runs with the hosting provider you choose. You
create the hosting account and approve what is created and what it costs.

> AI Host Kit is in beta, so its commands, file formats and host recipes may change.

Its tested scope is private hosting on Coolify, a self-hosted deployment
platform, at the provider Hetzner, for one kind of tool: a web application with
a PostgreSQL database and a background worker. People sign in with an email
address you have invited. Google Workspace and Microsoft Entra sign-in are
experimental and unverified, and the broad hosting promises in
[PROMISES.md](docs/PROMISES.md) are not yet delivered.

[AI Build Kit](https://github.com/gwpicard/ai-build-kit) owns what the tool is: its code, its tests and its records. It
writes a handover file that says what the tool needs to run. AI Host Kit reads
that file and owns every step that needs the host's account, live secrets or
live data. [What each kit owns](docs/PHILOSOPHY.md#what-each-kit-owns) sets out
the split. Build Kit 2 needs AI Host Kit 1.2.0 or later.

Follow the Build Kit walkthrough for [a new tool](https://gwpicard.github.io/ai-build-kit/new-tool/)
or [an existing tool](https://gwpicard.github.io/ai-build-kit/existing-tool/)
to see where each kit comes in. The [owner decisions](docs/PROMISES.md#owner-decisions-of-6-december-2026)
define the sign-in scope, legacy routes and the evidence needed for broader claims.

## What it helps you do

| | How the kit does it |
|---|---|
| **Where it runs** | `/setup-hosting` compares hosting options with what the tool needs and records your choice. For Coolify on Hetzner, it can set up a private server after you review the resources, cost and access. It can also draft a record of an existing Coolify application or Vercel application with Supabase for you to review; those routes have offline tests only. |
| **Going live** | `/go-live` builds the tool from its saved code on the server, prepares the database it needs and starts the tool, each step after your approval. `/change-live` releases compatible later versions after your approval. Deployment on merge is not set up by the kit yet. |
| **Staying reliable** | `/check-live` reports the running version, database and worker health, and the latest backup for a database Host Kit manages, without changing anything. `/change-live` schedules database backups, rehearses a restore and returns a compatible service to an earlier retained image after your approval. |
| **Who can reach it** | The tool is served privately over Tailscale (a private network service), and your Tailscale access policy decides which devices can reach it. Changing access after going live is not built yet. |

## Your data

What Host Kit does with a tool's data depends on where its database runs.

### PostgreSQL that Host Kit runs

`/go-live` creates a private PostgreSQL database on your server. After your
approval, it runs the migrations built into the tool's image and checks the
roles and SQL they applied. When a later release adds migrations, Host Kit
first runs them on a temporary copy of the live database on the same server,
then removes the copy. This rehearsal handles databases up to 128 MiB. The live
migration still needs its own approval. [Release migrations](.agents/skills/go-live/release-migration.md)

`/change-live` schedules regular database dumps to a versioned Hetzner storage
bucket in your account. `/check-live` reports the age of the latest backup and
compares it with the data loss limit in the tool's handover file. `/change-live`
can also save a version of one private application file and recover it.
[Database backups](.agents/skills/change-live/database-backups.md) · [File backups](.agents/skills/change-live/file-backups.md)

To rehearse a restore, `/change-live` loads a downloaded backup into temporary
containers on your computer, checks a chosen row and file, and reports how long
the restore took. A first release to users needs a verified hosted backup, a
timed restore and an earlier version it can return to. Host Kit records a live
address only after a restore rehearsal has passed for that tool on that server.
[Restore rehearsal](.agents/skills/change-live/restore.md) · [Private deployment](.agents/skills/go-live/private-runtime.md)

### Data kept in Supabase

A schema 1.2 handover can keep data, sign-in and files in Supabase. Host Kit
then checks the handover's setting names and can run the app as private
containers on a recorded Place. It does not create PostgreSQL or run the
project's migrations. Before each release, you confirm that the project has
applied its migrations. Before Host Kit records an address, you accept that
Supabase handles backup and recovery and that Host Kit does not check them.
`/check-live` reports that accepted gap with each health check. This route has
offline checks and no hosted trial. [Keep Supabase](.agents/skills/go-live/supabase.md)

## Commands

| Command | When you reach for it |
|---|---|
| `/setup-hosting` | You need hosting for a tool: set up new hosting, or record the hosting it already runs on |
| `/go-live` | A tool is ready to go live for the first time |
| `/check-live` | You want to know whether a live tool is healthy. It only reads and never changes anything |
| `/change-live` | You need to release a new image, return to an earlier verified release, rehearse a restore or schedule database backups |

Before you choose, `/setup-hosting` reports each listed recipe's recorded run, scope and limits. [Coolify on Hetzner recipe](.agents/skills/host-fit/resources/recipes/coolify-hetzner/recipe.md) · [Recorded-run scope](.agents/skills/host-fit/proof-format.md)

`/setup-hosting` first asks whether the tool already runs somewhere. For existing hosting, it reads the provider's read-only output without changing anything live. Hosts other than Coolify and Vercel with Supabase are not supported yet. [Existing hosting](.agents/skills/setup-hosting/existing-hosting.md)

Changing secrets, moving a tool and retiring it are not built yet. [Release and rollback](.agents/skills/change-live/private-update.md)

When Build Kit asks for a preview, recent logs, a health check or a release,
the background `live-requests` skill passes the request to the matching Host
Kit script. Both installation routes below include it.

## Install the beta

From your project folder, choose one route. For Claude Code:

```sh
claude plugin marketplace add gwpicard/ai-host-kit
claude plugin install ai-host-kit@ai-host-kit --scope local
```

Its commands use the `ai-host-kit:` prefix, such as `/ai-host-kit:check-live`.
The plugin installs the latest release. To update it later:

```sh
claude plugin marketplace update ai-host-kit
claude plugin update ai-host-kit@ai-host-kit --scope local
```

For Codex, Cursor, Gemini CLI and other coding agents, use Node.js 22.20 or
newer and npm. Older Build Kit releases supplied their own `setup-hosting`, so
first run `npx skills@1.10.1 list --json` and look at the `source` of
`setup-hosting`. If an older Build Kit supplies it, update Build Kit first.
[Compatibility](docs/COMPATIBILITY.md#shared-skills-installer) explains what
happens to an edited or locally maintained copy. Then install all Host Kit
commands and their background skills:

```sh
npx skills@1.10.1 add https://github.com/gwpicard/ai-host-kit/tree/stable --skill setup-hosting go-live check-live change-live host-fit live-requests
```

[Compatibility](docs/COMPATIBILITY.md) also covers updates and supported agents.

## Credits

AI Host Kit adapts ideas and code from
[coolify-devops](https://github.com/KasperHonore/coolify-devops) by Kasper
Honore and from [coolify-launchpad](https://github.com/gwpicard/coolify-launchpad),
both under the MIT licence. [NOTICES](NOTICES) keeps their copyright lines. If
you want to host on Coolify specifically, coolify-devops is focused on that.
Neither project endorses AI Host Kit.

## Licence

MIT. See [LICENSE](LICENSE).

<sub>Made by [SmartAI Labs](https://smartailabs.io)</sub>
