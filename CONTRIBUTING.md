# Contributing

This repository holds the maintainer source: the kit's commands, checks and
release machinery. To host a tool, install the kit in that tool's project
instead of working here.

Report a problem with the kit version, installation route, coding agent,
expected result and what happened. Include the smallest steps that reproduce
it. Remove secrets, personal data and private project details before posting.
For a suggestion, describe when you would use it and what you would expect.

Pull requests target `main` and need a release label before the next release.
Read the [maintenance guide](https://github.com/gwpicard/ai-host-kit/blob/main/docs/MAINTAINING.md),
edit the canonical files, regenerate adapters and run the validator and test
suite. A later release would replace edits made only to generated files.
A merged change reaches people who installed the Claude Code plugin only when
a release puts it on the `stable` branch.

Report security problems privately as [SECURITY.md](SECURITY.md) explains.
