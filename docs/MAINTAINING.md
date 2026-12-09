# Maintaining AI Host Kit

This is the beta kit's maintainer source. This guide does not ship in a release.
Read [AGENTS.md](../AGENTS.md) and [PHILOSOPHY.md](PHILOSOPHY.md) before editing.

## Prepare a clone

Run `git config core.hooksPath .githooks` before the first commit. Git does not
inherit that local setting. Save as the maintainer with
`git -c user.name="Guillaume Picard" commit`. The hook recognises Claude Code,
Codex, Cursor, Gemini CLI and GitHub Copilot attribution in these forms:

- Co-author trailers whose name matches a recognised agent or model family,
  or whose address matches a recognised agent address.
- Agent session trailers, including session-id and session-url keys.
- Whole-line generated-with, generated-by and made-with footers, with plain
  or Markdown-linked agent names, an optional leading symbol and final full stop.
- Standalone agent addresses and bylines ending in an agent address.
- Lines containing recognised Claude Code, Codex or ChatGPT, Cursor, Gemini
  or Copilot session and sharing URLs, even when surrounded by prose.

Matching ignores case. The hook lists the names, addresses and URL paths it
recognises, with sources for the documented attribution formats. It also removes
a separator above a removed block, trims trailing blank lines and collapses
consecutive blank lines. Ordinary sentences mentioning an agent, human co-author
trailers and sign-offs stay. New formats need new patterns and tests.

The hook changes message text only. It does not change Git author or committer
metadata, scrub pull requests or rewrite history. It runs only when configured
and can be bypassed with Git's `--no-verify` option.

## Work and review

Keep work in this repository's issues. An epic has sub-issues for its pieces;
use two levels. A piece describes the problem, evidence, goal, scope, Done when,
assumptions and risks. Its Done when lines describe results someone can check.
Use an `area:` label and a type label. `needs-answers` marks an unanswered
question; `ready` means the maintainer judged the piece shaped.

Start a short-lived branch from `origin/main`. Pull requests target only `main`.
Push the branch, then open the pull request with a release category:

```sh
.agents/tools/open-pull-request.sh chore --title "..." --body "..."
```

The tool refuses a missing or unknown category, then runs
`gh pr create --base main --head <current branch> --label <category>` with any
further arguments. Naming the head stops `gh` from pushing; the tool never
merges. `.agents/tools/release-categories.txt` is the single list of categories
and what each means for the version: `feature`, `enhancement`, `bug`,
`documentation`, `chore`, `skip-release-notes`, `release-major`,
`release-minor` and `release-patch`.

The `release-label` check reports the category but never fails for a missing
one. Without a category it passes with a notice on the pull request and in the
job summary, explaining how to add one. The category is enforced when a release
is prepared, as the release section describes. No check judges whether the
chosen category fits.

The source workflow has jobs named `source-kit-validation` and `rehearsal`.
The other checks are `pull-request-base` and `release-label`. The `main` ruleset
requires all four checks, so a failing required check blocks merging. Because
`release-label` passes without a category, it blocks a merge only if the check
itself cannot run.
`main` is the working branch; people who install the Claude Code plugin
receive only what a release puts on `stable`, as the release section
describes. The `stable` ruleset needs a separate instruction. Do not change
repository settings during source work.

## Skills and adapters

Edit `.agents/skills/<name>/SKILL.md`, then run:

```sh
.agents/tools/build-adapters.sh
.agents/tools/validate-kit.sh
.agents/tests/run-all.sh
```

Save canonical skills and generated adapters together. The inventory is
`.agents/tools/kit-inventory.txt`. [COMPATIBILITY.md](COMPATIBILITY.md) owns the
installation routes and coding agent map. A command's description must remain
honest about what is built. `host-fit` and `live-requests` are background skills with no command
adapters; the inventory records them separately. No agents are shipped.

Maintainer skills live in `.agents/maintainer-skills/`. They have no adapter or
release entry. The writing skill retains its MIT licence. Before saving any
prose, including error messages, commits and pull request text, load
`.agents/maintainer-skills/writing-review/SKILL.md` and use embedded mode.
Follow the writing rule and copied-skill exception in [AGENTS.md](../AGENTS.md#writing).
Preserve facts and conditions, use natural verbs, and cut unsupported claims.

## Brand images

[The render script](../.agents/tools/render-brand-images.sh) renders `assets/og.png`
(1200 x 630) and the README's `assets/hero.png` (1920 x 960). Run it from the
repository root. It needs Chrome and npm, with network access on the first run
to fetch the font. The template and SVG sources live in `.agents/brand/` and
stay outside the release. After rendering, update the two image hash pins in
`.agents/tools/kit.py` with the SHA-256 values the script prints. Upload the new
`assets/hero.png` by hand as the GitHub social preview for its 2:1 shape. The
repository uses a custom preview image that does not update from the file.

## Checks and their limits

The checks require Git, dash or posh for shell syntax checks, Python 3 and Ruby
for YAML parsing. The validator refuses to run its syntax checks without dash
or posh; it does not fall back to the system `sh`, which may accept Bash syntax.
The contract tests also use pinned Python packages. Prepare an environment
outside the repository and activate it before running the suite or rehearsal:

```sh
python3 -m venv /private/tmp/ai-host-kit-checks
. /private/tmp/ai-host-kit-checks/bin/activate
python3 -m pip install -r .agents/tools/schema-requirements.txt
```

On systems without `/private/tmp`, choose another temporary folder. CI installs
the same requirements. [The contract guide](../contracts/README.md) describes
the published, vendored handover, Host Kit records and the separate vendoring check.

The validator checks adapter drift, command consistency, configuration syntax,
release boundaries, attribution, issue references and the beta notice. It
rejects em and en dashes in shipped prose. It reads Git's tracked file list;
stage new files before checking them. It also checks saved executable modes.

The test runner discovers every shell test in `.agents/tests/`, continues
after failures and lists each result. Each test's second line names what it
guards. A test that could not run reports that separately and never counts as
passed; on GitHub it fails the job. The deterministic suite uses no host,
credentials or model. It tests boundaries and script outcomes. It does not
claim to prove conversations or hosting promises.

The Coolify recipe's REST requests follow the pinned Coolify release. Before
changing the `coolify` pin, read that release's `routes/api.php` and the
controllers for each route listed under `coolify_api` in the recipe's
`dependencies.json`. Update the field lists in `scripts/api.py` and the
stand-in in `.agents/tests/lib/place_stage_checks.py` to match. The stand-in
copies the controllers the maintainer read; it does not check a real Coolify.

Before pushing, save the tree, then run:

```sh
.agents/tools/rehearse-merged-tree.sh
```

This copies tracked files and modes into a fresh repository outside this one,
commits as the maintainer, and runs adapter checking, validation and the suite.
Use `--allow-dirty` only for a rehearsal before committing. A supplied output
folder retains the copy for inspection. Default scratch folders are removed.

### Disposable PostgreSQL preview migration

To exercise the actual starter migration and its staged app logins, use a local Docker engine with the pinned PostgreSQL and Python fixture images listed in `.agents/tests/lib/preview_migration_docker_checks.py`. The app image must already exist on the same engine, with the reviewed Git revision and build-context labels from the normal image build. Select the skills directory from the assembled release being tested.

```sh
.agents/tests/hosted-preview-migration.sh --real \
  --skills "$installed_skills" --repo "$starter_repo" --commit "$commit" \
  --app-image "$image_id" --receipt "$new_private_receipt"
```

The check uses an internal Docker network, a fresh database and a dedicated volume for the Linux socket. It compares existing container IDs, states and mounts before and after the run. Supply `--protected-sha256` to require a previously recorded fingerprint. The web and worker checks authenticate to this database using their own staged settings. The receipt contains counts and verified identities. The default test continues to use synthetic provider replies.

## Release boundary

`release-manifest.txt` lists every source and destination that may ship. A
directory entry copies only its tracked files. Maintainer instructions, tools,
tests, hooks, workflows and maintainer skills stay out. Symlinks, unsafe paths
and overlapping destinations are refused before output is created.

```sh
.agents/tools/build-release.sh v0.0.1 /private/tmp/ai-host-kit-preview
```

The destination must be new and outside the source repository. Packaging stamps
both plugin manifests and `.ai-host-kit-version`, and puts full skill copies
in `agent-plugin/skills/`. It publishes nothing. Version `0.0.1` is the initial
beta version. Every 0.x and 1.x version requires the README beta notice.
Stable builds and `prepare-stable.sh` retain the reviewed beta scope and plugin
descriptions. A 1.x number does not establish that the broad hosting promises
are delivered. Rebuilding the stamped tag produces the same package.
This transformation does not establish a recipe's proof. Before publishing,
check the recorded run and release notes against the completed live evidence.

Before choosing a release's version, confirm that every pull request merged
since the last release has a category:

```sh
.agents/tools/check-release-categories.py
```

It asks GitHub through `gh` for the latest published release and the pull
requests merged into `main` after it. It refuses to proceed while any lacks a
category, lists each one by number and title, and says how to add a label. When
all have one, it lists each pull request with its category so a person can
decide the version. With no published release, it checks every merged pull
request. `--since` overrides the release time; `--input` reads the
pull requests from a file, or standard input with `-`, in the shape
`gh pr list --json number,title,labels,mergedAt` prints. The builder does not
run this check, because it works offline; nothing maps categories to a version
automatically.

Then read [PROMISES.md](PROMISES.md) and [SOURCES.md](SOURCES.md),
run both checks and the merged-tree rehearsal, then rehearse both install
routes in disposable projects. Ask what an existing user must do to upgrade.
Record missing checks and compatibility limits in the review. Publication,
tags, release promotion and the `stable` ruleset need separate instructions.

## Release to stable

All normal installation routes read `stable`. Development happens on `main`,
which retains its existing development version. A separate release commit
stamps both plugin manifests, `.ai-host-kit-version`, and the canonical and
bundled Coolify `KIT_VERSION` markers. Its first parent is reviewed main
source; a second parent retains the previous stable release when necessary
for a fast-forward promotion. Do not merge this stamp back into main.

The release follows the same high-level order as Build Kit: prepare a draft,
review and publish it, verify the published archive, then advance stable.
Host Kit's source-stamp difference is checked explicitly rather than requiring
its release commit to be contained in main.

Before preparation, finish the source checks, full saved-tree rehearsal,
release-category check and install rehearsals. Review recorded recipe outcomes
and limits against the actual evidence. Save the reviewed public notes at
`docs/release-notes/vMAJOR.MINOR.PATCH.md` in the same source pull request.
Publication needs the maintainer's explicit approval; preparation is not
publication approval.

Run `prepare release` from Actions with the stable version, such as `v1.0.1`.
The workflow checks out current main and calls:

```sh
GIT_AUTHOR_NAME='Guillaume Picard' \
GIT_AUTHOR_EMAIL='gwpicard@gmail.com' \
GIT_COMMITTER_NAME='Guillaume Picard' \
GIT_COMMITTER_EMAIL='gwpicard@gmail.com' \
python3 -B .agents/tools/host-release.py prepare v1.0.1 /private/tmp/ai-host-kit-release-assets
```

The asset folder must be new and outside the source. The helper uses native
`prepare-stable.sh` semantics. Before selecting a version or previous release
parent, it reads actual remote main, stable and tags and fetches them without
force refspecs. The clean checkout must equal that freshly read main. It checks
the fetched identities against the remote again, including existing tags that
have no published Release. A stale local stable ref cannot select an older
release parent. If remote stable is absent, a cached local tracking stable is
refused rather than silently reused. The refresh permits both refs to be
absent; this does not add a first-stable publication path to the existing
verification and promotion stages.

The helper validates the stamped tree and creates the
allowlisted archive, its SHA-256 file and a source-provenance JSON file. It
pushes only the new annotated tag and creates a draft Release with those
three assets and the versioned notes. It checks actual main, stable and tags
again immediately before the tag push and before draft creation. A detected
change stops the next upload. It does not update stable. It refuses
an existing tag, dirty source, missing notes, unknown release category or a
version that does not increase. The workflow and bootstrap command explicitly
set the maintainer's author and committer identity; guessed or missing identity
is refused. A partial failure may leave a tag or draft;
inspect actual refs and assets before deciding on recovery. Never overwrite
a tag or blindly rerun preparation.

Review the exact tag, notes, archive and provenance, then publish the draft.
`verify release` runs from the released tag with read-only contents access.
It checks the actual published metadata and event, source parent on main,
optional previous stable parent, every version marker and the exact native
stamped tree. It rebuilds the allowlisted package and compares the downloaded
archive's complete paths, bytes and executable modes without extracting it.
The published checksum and provenance must match as well. A retargeted tag,
source, draft or asset fails verification.

Only `promote-stable`, which needs that successful verification, has contents
write permission. It refreshes main, stable and the tag, confirms the current
remote tag's peeled commit against the earlier verified commit, and repeats
the published archive, checksum, provenance and executable-mode checks.
It then requires a newer Semantic Version and fast-forward ancestry, and updates only
`refs/heads/stable` with `force: false`. Repeating promotion of the same
verified commit is a no-op. A failed verification leaves stable unchanged.
The release is already public at this point; a red verification does not
unpublish it. Inspect the failure before any separately approved repair.

Preparation and promotion use bounded read-back checks, not an atomic transaction across tags,
Releases, assets and the stable ref. A change after the final remote read is
still possible. GitHub's non-forcing ref update protects fast-forward ancestry;
it cannot lock every release object during promotion. Check the final public
refs and asset download after the workflow completes as well.

Both main and stable protections must name their literal branch refs, rather
than follow the default branch. Main requires a source pull request and checks.
Stable must reject deletion and force-push, but must not require a pull request
or source checks that would reject the release job's ref update. Ordinary
fast-forward writes by a person with repository write access remain possible;
the rule is not a claim that only the workflow can write stable.

### Bootstrapping the first automated release

GitHub requires a manually dispatched workflow to exist on the default branch.
When stable still contains a release from before these workflows, first merge
the reviewed source pull request and fetch main, stable and tags into a clean
checkout. Invoke the same `host-release.py prepare` command there with the
owner's explicit approval to upload its tag and draft. Use the existing GitHub
sign-in; no second publishing credential is needed. This is the one manual
preparation step, not a reason to change the default branch or advance stable
before verification.

Publishing that draft triggers the new verifier from its tagged release commit.
Wait for verification and stable promotion, then check the public tag, stable,
asset download and installed version. Later releases can use the manual
workflow normally because it is then present on stable. A failed or unavailable
run is incomplete; do not describe the automatic route as verified until its
actual first publication and promotion have passed.

The lower-level `.agents/tools/prepare-stable.sh` remains available for offline
preparation and prints manual ref-push examples. Normal release preparation
uses `host-release.py`; do not follow the older stable-push example before the
published verification step.

## Try unreleased work

Adding a clone as a marketplace does not load the clone's files, because the
entry fetches `stable` from GitHub. Load the working tree for one session
instead:

```sh
claude --plugin-dir /path/to/ai-host-kit
```

Claude Code loads a `--plugin-dir` plugin in place, and it replaces an installed
plugin of the same name for that session, as its
[loading reference](https://code.claude.com/docs/en/plugins/loading.md#name-conflicts)
describes. Your installed copy and its settings are unchanged. The install
rehearsal in the compatibility guide points its disposable copy's marketplace
entry at that copy, so it also tests the tracked files rather than `stable`.

## Adopt an upstream handover commit

Read the [pin format](../contracts/ai-build-kit/README.md). Fetch AI Build Kit's
release tag in a temporary repository. Resolve the tag to its exact commit,
inspect `hosting/handover.schema.json`
at the commit and record its Git blob and SHA-256. The current pre-release pin
is a commit on main. Replace it when Build Kit publishes the handover.
Copy the file byte for byte into `contracts/ai-build-kit/handover.schema.json`
and save the six-field `upstream.json` pin beside it. Never edit the schema to
make Host Kit's checks pass.

Update fixtures, reader paths and any rules that rely on changed fields.
Check whether Host Kit refuses a handover the published schema accepts;
remove the extra rule or explain why it is needed. Refresh bundled resources
with `build-adapters.sh`, run validation and the suite after each step, and
run replay dry mode. Save the pin and schema together, then run
`python3 .agents/tools/check-handover-vendor.py` with network access. The
checker requires the pin in `HEAD`; an unsaved pin cannot produce a pass.
Report a failed or unavailable real check as such. Finish with the saved-tree
rehearsal. Review the commit, blob, hash, fixture and rule changes and all check
results in the pull request before adopting the commit.

The compatibility workflow runs `python3 .agents/tools/check-cross-kit.py` on
pull requests and main. It uses that same pin to read the Build Kit template
handover, check Build Kit's request/result cases, and run its reader on Host
Kit's records. An unavailable dependency leaves the check incomplete.

## Local host choice and replays

Edit recipe declarations in `.agents/skills/recipes/`, schemas in `contracts/`
and the reader in `.agents/tools/record_validation.py`. `build-adapters.sh`
also refreshes their runtime copies in `host-fit/resources/`. Never edit those
copies directly. Drift fails the same adapter check. The script and generated
resources ship inside host-fit so a skill-only installation has its dependencies.

The local outcome checks are in `.agents/tests/host-fit.sh`. They compare fixed
fit lines for every valid handover fixture against every stub and refuse the
invalid fixtures before reporting fit. They test the suggestion table, question
selection, record preservation, acceptance and recipe/menu boundaries. Mutations
remove protections in disposable copies and rerun the outcome assertions.

Prepare replay projects without calling a model:

```sh
python3 .agents/tools/replay-host-choice.py --dry --case all
```

Dry mode checks that both skills, the script defaults and the harness use
`hosting/place-record.json` for the local draft. It exercises reading and writing
that default path. The suite changes each location independently in a disposable
copy and requires dry mode to fail.

Dry mode reads the Project skills command prefix from `host-fit/SKILL.md`,
requires the harness's independent Bash allow rule to match it exactly, then
runs that command with `python3` from each throwaway project root. The rule
uses Claude Code's [trailing wildcard syntax](https://code.claude.com/docs/en/permissions#wildcard-patterns).
The check covers this literal command form, not Claude Code's permission engine
or the agent's choice of command. The suite changes the skill command and
allow rule separately in a disposable copy, requires dry mode to fail, then
restores each change and reruns it. It also refuses a broader Python allow rule.
Packaged and shared skill copies run their documented commands from separate
projects. These checks do not invoke a model or repeat the real installers.

On the finished branch, the maintainer can run the scripted person turns once:

```sh
python3 .agents/tools/replay-host-choice.py --run --case all --output /private/tmp/ai-host-kit-host-choice-replays
```

Use the activated Python environment above and a new output folder. The run
needs an authenticated Claude Code installation. It calls `claude -p` for each
person turn and resumes the same session within a case. Tool permission covers
local file operations and the host-fit script. The fixture instructions forbid
provider calls; the harness is not a host isolation mechanism. It does not load
project or provider credentials into the child environment.

For a Codex run, add `--provider codex` to the same command. It resumes the same Codex thread between turns, uses the project workspace sandbox with shell network access disabled, and ignores user configuration and command rules. Use the same activated Python environment for the project checks.

Each case leaves its transcript, expected outcomes and project files. Review
meaning and outcomes: the suggested host, trade-off, questions actually asked,
every need shown, recorded answers and wishes, and a single shortfall notice
followed by dated acceptance with no further gate. A completed call is not a
pass. Record the maintainer's verdict beside the evidence; deterministic checks
and dry mode do not establish that a replay suggests the expected host.

## Saved-plan approval checks

Install the pinned OpenTofu outside this repository, then put that folder on
`PATH` alongside the Python environment described above:

```sh
python3 .agents/tools/install-tofu.py /private/tmp/ai-host-kit-tofu
export PATH="/private/tmp/ai-host-kit-tofu:$PATH"
```

Choose a new folder if that binary already exists. The installer downloads
OpenTofu 1.13.2 from the official
[release](https://github.com/opentofu/opentofu/releases/tag/v1.13.2), compares
the published SHA-256 with the checked-in platform pin, then compares the
archive bytes before extracting only the binary. CI uses the same installer
for Linux amd64. This verifies checksums over HTTPS; it does not verify a
release signature. The pins cover macOS and Linux on arm64 and amd64.

`approval-gate.sh` builds real saved plans using only the built-in
`terraform_data` resource in temporary folders. It runs `tofu validate` and
`tofu test` offline. OpenTofu's
[test command](https://opentofu.org/docs/v1.13/cli/commands/test/) supports
mock providers in test files; the ordinary plan command has no mock-provider
option. These tests need neither provider downloads nor mocks. The network
summary case uses `network.show.json`, a constructed fixture in the shape of
`tofu show -json`, because there is no cloud provider schema installed.
Refusal tests use actual encrypted saved plans, not that JSON fixture.

The suite creates synthetic terminal confirmations for local fixtures only.
They are test data, never a person's approval. Protection removals run in
throwaway copies and must fail the same outcome assertions. No test uses a
host, model, cloud account or credential store.

The runtime scripts are canonical in `setup-hosting/scripts/`. The builder
bundles the canonical record reader, approval and plan-time identity schemas,
and `tofu/encryption.tf`
in `setup-hosting/resources/`. Regenerate and save those copies whenever their
sources change. The released project settings are `.claude/settings.json`;
installation must merge them into the user's project settings to take effect.
