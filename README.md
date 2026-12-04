# AI Host Kit

[![Licence: MIT](https://img.shields.io/github/license/gwpicard/ai-host-kit)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/gwpicard/ai-host-kit)](https://github.com/gwpicard/ai-host-kit/releases/latest)

![AI Host Kit: run tools in accounts you control. Cream server blocks and one red block stand on a dark tiled platform.](assets/screenshot.jpg)

> **Private hosting and live operations.** Read the selected recipe's recorded
> run and operating limits before approving a live service. The supported
> sign-in scope is private invited-email access. Google Workspace and
> Microsoft Entra remain experimental and unverified.

AI Host Kit helps you choose where an application runs, deploy it and look
after its live service in accounts you or your organisation control. It can
read an application handover written by [AI Build Kit](https://github.com/gwpicard/ai-build-kit).

AI Build Kit owns the application code, tests and development records.
Host Kit owns the hosting choice and live operations. Its records describe
the observed deployment, access and recovery results. Database and selected-file
backup commands require an approved destination and retention policy. The
recovery drill covers one selected row and file. A complete recurring file
backup policy needs separate setup and verification.

## Commands

| Command | When you reach for it |
|---|---|
| `/setup-hosting` | You need somewhere to run your tools, or you already have hosting you want the kit to look after |
| `/go-live` | A tool is ready to go live for the first time |
| `/check-live` | You want to know whether a live tool is healthy. It will only read, and never change anything |
| `/change-live` | Something about a live tool needs to change: undo a release, secrets, access, a restore test, a move, or retiring it |

Use `/setup-hosting` to compare each hosting option with the tool's requirements and save your choice. Its private Coolify on Hetzner recipe can create a place after you review the resources, cost and access. Read its recorded outcomes and limits before choosing it. [Coolify on Hetzner recipe](.agents/skills/host-fit/resources/recipes/coolify-hetzner/recipe.md)

On that place, `/go-live` can build a committed image, prepare its database and start a private web process and worker. Use `/check-live` to read the running commit, database and worker health. Use `/change-live` to review a rollout or return a compatible service to an earlier retained image. A first release to users still needs a verified hosted backup, a timed restore and a usable rollback target. [Private deployment](.agents/skills/go-live/private-runtime.md) · [Release and rollback](.agents/skills/change-live/private-update.md)

The supported sign-in scope is private invited-email access. Google
Workspace and Microsoft Entra sign-in remain experimental and unverified.
Read the recorded recipe scope before choosing it. A private email viewer's
successful sign-in establishes only that viewer's access. [Recorded-run scope](.agents/skills/host-fit/proof-format.md)

## Install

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
skills you already have with `npx skills@1.10.1 list --json`. This route needs
Node.js 22.20 or newer and npm. If this is a
new project or your five-command Build Kit has no `/setup-hosting`, install
all four Host Kit commands:

```sh
npx skills@1.10.1 add https://github.com/gwpicard/ai-host-kit/tree/stable --skill setup-hosting go-live check-live change-live host-fit
```

If Build Kit already supplies `/setup-hosting`, leave its command in place:

```sh
npx skills@1.10.1 add https://github.com/gwpicard/ai-host-kit/tree/stable --skill go-live check-live change-live host-fit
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
