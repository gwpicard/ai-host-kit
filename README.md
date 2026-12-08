# AI Host Kit

<p align="center"><img src="assets/hero.png" alt="AI Host Kit: run tools in accounts you control" width="100%"></p>

[![Licence: MIT](https://img.shields.io/github/license/gwpicard/ai-host-kit)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/gwpicard/ai-host-kit)](https://github.com/gwpicard/ai-host-kit/releases/latest)

> **Beta and experimental.** AI Host Kit is under active development. Its
> commands, file formats and host recipes will change without notice. Read
> the selected recipe's recorded run and operating limits. Evidence covers only
> its stated scope. Do not rely on it for a tool people depend on.

Tested scope is private hosting of one tool shape on Coolify on Hetzner with invited-email sign-in; Google Workspace and Microsoft Entra sign-in are experimental and unverified, and the broad hosting promises are not yet delivered.

AI Host Kit puts a tool built with [AI Build Kit](https://github.com/gwpicard/ai-build-kit)
live on the infrastructure you choose, in accounts you or your organisation
control, and helps you look after it there, within the scope above.

AI Build Kit owns what the tool is: its code, its tests and its records. It
writes a handover file that says what the tool needs to run. AI Host Kit reads
that file, sets up the place where your tools run, puts each tool live, and
works towards keeping it recoverable: backups with a tested restore, a way back
to an earlier version, and checks that never change anything. Build Kit 2 needs
AI Host Kit 1.2.0 or later.

For the full Build Kit journey, read [new tool](https://gwpicard.github.io/ai-build-kit/new-tool/)
or [existing tool](https://gwpicard.github.io/ai-build-kit/existing-tool/).
The [owner decisions and proof limits](docs/PROMISES.md#owner-decisions-of-6-december-2026)
define the current scope, legacy routes and evidence needed for broader claims.

## Commands

| Command | When you reach for it |
|---|---|
| `/setup-hosting` | You need to choose a host and prepare an approved empty place for your tools |
| `/go-live` | A tool is ready to go live for the first time |
| `/check-live` | You want to know whether a live tool is healthy. It only reads and never changes anything |
| `/change-live` | You need to release a new image, return to an earlier verified release, rehearse a restore or schedule database backups |

Use `/setup-hosting` to compare each hosting option with the tool's requirements and save your choice. Its experimental Coolify on Hetzner recipe can create a private place after you review the resources, cost and access. [Coolify on Hetzner recipe](.agents/skills/host-fit/resources/recipes/coolify-hetzner/recipe.md)

For an existing Git-backed Coolify application founded with Build Kit's earlier Supabase recipe, `/setup-hosting` drafts a host record for review. Other adoption routes are not built yet. [Adoption procedure](.agents/skills/setup-hosting/SKILL.md)

On that place, `/go-live` can build a committed image, prepare its database and start a private web process and worker. Use `/check-live` to read the running commit, database and worker health. A first release to users still needs a verified hosted backup, a timed restore and a usable rollback target. [Private deployment](.agents/skills/go-live/private-runtime.md)

Use `/change-live` to review a rollout or return a compatible service to an earlier retained image. It also captures a version of one private application file and recovers it. Changing access or secrets, moving a tool and retiring it are not built yet. [Release and rollback](.agents/skills/change-live/private-update.md) · [File backups](.agents/skills/change-live/file-backups.md)

Acceptance of a tool's first release to users targets private invited-email access. Google
Workspace and Microsoft Entra sign-in remain experimental and unverified.
Read the recorded recipe scope before choosing it. A private email viewer's
successful sign-in establishes only that viewer's access. [Recorded-run scope](.agents/skills/host-fit/proof-format.md)

The background `live-requests` skill routes Build Kit preview, logs, health and
release requests to the existing Host Kit scripts. Install it with the command skills.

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

For Codex, Cursor, Gemini CLI and other coding agents, check which project
skills you already have with `npx skills@1.10.1 list --json` and check the
`source` of `setup-hosting`. If an older Build Kit supplies it, update Build
Kit first. An edited or locally maintained copy needs review before removal;
see [compatibility](docs/COMPATIBILITY.md) for the procedure. Then install all
Host Kit commands and their background skills. This route needs Node.js 22.20
or newer and npm:

```sh
npx skills@1.10.1 add https://github.com/gwpicard/ai-host-kit/tree/stable --skill setup-hosting go-live check-live change-live host-fit live-requests
```

See [compatibility](docs/COMPATIBILITY.md) for updates and supported agents.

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
