# Installing the beta kit

AI Host Kit remains beta at 1.x until the broad hosting promises are delivered.
Its four commands are `/setup-hosting`, `/go-live`,
`/check-live` and `/change-live`. See the [Coolify on Hetzner recipe](../.agents/skills/host-fit/resources/recipes/coolify-hetzner/recipe.md)
for the hosting operations available in this version.

Choose one route per project. Install from the project folder. You can install
Host Kit on its own or beside AI Build Kit.

## Claude Code plugin

```sh
claude plugin marketplace add gwpicard/ai-host-kit
claude plugin install ai-host-kit@ai-host-kit --scope local
```

Use `/ai-host-kit:setup-hosting`, `/ai-host-kit:go-live`,
`/ai-host-kit:check-live` and `/ai-host-kit:change-live`. The plugin prefix keeps
these separate from AI Build Kit's commands.
Each generated command loads the canonical skill from its own plugin folder.

### Updates

The plugin comes from this repository's `stable` branch, which changes only
when a release is published. Changes merged to `main` do not reach the plugin
until a release includes them. Claude Code does not refresh this marketplace
by itself unless you turn on auto-update for it. To update by hand, from the
same project folder:

```sh
claude plugin marketplace update ai-host-kit
claude plugin update ai-host-kit@ai-host-kit --scope local
```

The update replaces the plugin only when the release on `stable` carries a
different version from the installed one. Restart Claude Code afterwards.

Installs made before the first release came from `main` and report version
`0.0.1`. The two commands above should move them to the first release, because
the refreshed marketplace entry points at `stable` and that release carries a
higher version. This update path has not been rehearsed. If the update still
reports `0.0.1` as the latest version, reinstall once:

```sh
claude plugin uninstall ai-host-kit@ai-host-kit --scope local
claude plugin install ai-host-kit@ai-host-kit --scope local
```

## Shared skills installer

This route needs Node.js 22.20 or newer and npm. Run
`npx skills@1.10.1 list --json` in your project and look for the
`setup-hosting` entry. Its `source` shows who supplied the command.
Build Kit 2 has no `/setup-hosting`, but older Build Kit releases supplied
one. If an older Build Kit supplies it, update Build Kit first. Build Kit's
/maintain removes an unchanged older Build Kit copy; an edited copy needs
the person's review before removal. A locally maintained `setup-hosting`
needs its own review and is never deleted silently.

Then install all Host Kit commands and their background skills, or update an
existing Host Kit installation, with:

```sh
npx skills@1.10.1 add https://github.com/gwpicard/ai-host-kit/tree/stable --skill setup-hosting go-live check-live change-live host-fit live-requests
```

Choose your coding agents when prompted. Codex, Cursor, Gemini CLI and
Copilot read `.agents/skills/`; Claude Code can read `.claude/skills/` through
the shared installer. The source also carries generated Cursor command files
and Gemini TOML command files for an archive copied as a whole. There is no
separate Codex command adapter.

The command selects the published `stable` branch. To update to a later
release, run it again.

Keep `skills-lock.json` when updating. Version 1.10.1 reads the older version 1
lock format and writes version 2, which current Build Kit installations also
use. Version 1.7.6 cannot read a version 2 lock. Use the command above rather
than deleting or downgrading the project's lock.

The pinned installer's [selection code](https://github.com/vercel-labs/skills/blob/v1.10.1/src/commands/add/add.ts)
and [destination code](https://github.com/vercel-labs/skills/blob/v1.10.1/src/agents/installer.ts)
define skill selection and installation paths.

## Packaged plugin folder

The release builder adds full copies of the four command skills and the
`host-fit` and `live-requests` background skills under
`agent-plugin/skills/`. A client of the Agent Plugins format can use that
folder and its `plugin.json`; source keeps only the metadata to avoid maintaining
duplicate skills. No client behaviour is claimed from a metadata check alone.
This folder has no update channel. To upgrade, replace it with the folder built
from a newer release tag and compare the `.ai-host-kit-version` files.

The choice script needs Python 3 and the pinned packages in the host-fit
skill's `resources/schema-requirements.txt`. Its schemas, reader, recipe
declarations and runtime files are bundled inside that skill, so it does not
need the maintainer tools. `build-adapters.sh` refreshes these copies from
their canonical files.

## Maintainer rehearsal

Run from the maintainer source once with each Build Kit checkout. Supply a
new output folder outside both repositories on each run:

```sh
python3 .agents/tools/rehearse-installs.py /path/to/six-command-build /private/tmp/host-kit-legacy
python3 .agents/tools/rehearse-installs.py /path/to/five-command-build /private/tmp/host-kit-split
```

This needs Node.js 22.20 or newer, npm and Claude Code. npm downloads the pinned installer.
To repeat the check offline, pass `--offline-cache` with the `npm-cache`
folder from a successful run. Each run copies tracked files to throwaway
folders and isolates Claude configuration and the npm cache.
It points the copied Host Kit marketplace entry at the copy itself, so the
plugin route tests the tracked files rather than the published `stable` branch.
It installs AI Build Kit first through each route, then checks that the plugin
lists four prefixed Host Kit commands and both plugins remain enabled.
For a six-command Build Kit, the shared route first removes its `setup-hosting`
with the pinned installer's `remove` command, standing in for the person's
approval, and checks that the list no longer shows it. It then installs all
four Host Kit commands, `host-fit` and `live-requests`, as it does beside a
five-command Build Kit. It checks the installed runtime, each command's owner
and selected agents, and that every other Build Kit file and lock record and
the project's own files stay unchanged. Host Kit must supply `setup-hosting`.
The plugin route keeps Build Kit's installed files unchanged. The output
folder holds the logs and a record of both source revisions.
