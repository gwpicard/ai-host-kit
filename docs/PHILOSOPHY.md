# Why AI Host Kit exists

AI Host Kit shares [AI Build Kit's philosophy](https://github.com/gwpicard/ai-build-kit/blob/stable/docs/PHILOSOPHY.md).
Its purpose is to push back the limit on what people can host and look after
themselves, without being limited to an app-building platform's hosting or by
their knowledge of servers. A person should be able to understand what will
happen, approve it and check the result without reading code.

## What a tool needs to run

An app-building platform answers four questions for you: where the tool runs,
how it goes live, how it stays reliable and who can reach it. A tool you build
yourself leaves those questions to you. You decide what the tool needs and
approve each change. The agent reads the handover, guides you through the
hosting choices and does the work. The [README](../README.md#commands) lists
what each command does today.

## What each kit owns

AI Build Kit owns what the tool is: its code, tests, requirements and records.
AI Host Kit owns where and how it runs, including recovery and access to the
hosting environment. The test for any check or step is whether it needs the
host's account, live secrets or live data. If it does not, it belongs to Build
Kit; if it does, it belongs to Host Kit.

| Check or step | Needs the host? | Owner |
|---|---|---|
| Shape, build, test, review | No | Build Kit |
| Consistency and record checks, valid handover file | No | Build Kit |
| Container image builds | No | Build Kit |
| Migrations applied to a throwaway test database | No | Build Kit |
| Merge, and reporting whether the merge puts the change live | No | Build Kit |
| Preview of a pull request on the host | Yes | Host Kit (Build Kit asks and reads the answer) |
| Deploy on merge, including a deploy workflow in the repository | Yes | Host Kit |
| Migrations on the live database | Yes | Host Kit |
| Live health, rollback, backups, access | Yes | Host Kit |

Build Kit points to Host Kit but never requires it. A project whose existing
hosting deploys on merge keeps working without Host Kit.

Two Host Kit rows are not fully built. Host Kit records in the host record
whether a merge deploys the tool, but it does not yet set up deployment on
merge. It does not yet change access. The [README](../README.md#commands) lists
what each command does today.

The kits exchange only `handover.json`, written by Build Kit, `host-record.json`,
written by Host Kit through a pull request the person merges, and four
requests: a preview, recent logs, a health check and a release. Neither kit
edits the other's files or restates its rules.

## How Host Kit works

Hosting work runs from the person's computer. Backups, monitoring and other
unattended work belong to machinery in the person's environment. AI Host Kit
runs no service of its own. A valid handover and a container should be enough
to use it without AI Build Kit.

Each instruction needs a mechanism, measured evidence that it helps, or a
judgement a machine cannot make. Shell checks guard boundaries; conversation
replays will measure behaviour when there is behaviour to test. A host recipe
needs a recorded real run before it is offered as proven.

The kit remains beta at 1.x until the broad hosting promises are delivered.
[PROMISES.md](PROMISES.md) lists each promise with the mechanism and test that
back it today, and records the mechanisms still missing. An intention is not a
guarantee. A recipe's recorded run defines its checked outcomes and operating
limits.

The [owner decisions](PROMISES.md#owner-decisions-of-6-december-2026) define
sign-in scope, legacy routes and the fresh-trial rule for broader claims.
