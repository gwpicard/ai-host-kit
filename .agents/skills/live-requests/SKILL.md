---
name: live-requests
description: Handle preview, logs, health and release requests from a tool project using the existing Host scripts.
---

Use this background skill when AI Build Kit asks Host Kit for a preview,
recent logs, a health check or a release. The four command skills remain
available for the person's hosting work. This skill owns request routing;
the linked scripts own request validation, execution, evidence and responses.

Locate sibling skills beside this installed skill. Project and shared
installations use `.agents/skills/` or `.claude/skills/`; a Claude Code plugin
uses `<plugin-root>/.agents/skills/`; an Agent Plugins package uses
`<plugin-root>/skills/`. Resolve the actual installed folder once and quote
script paths. Run from the tool project root. Keep project and exchange paths
explicit, including when hosting records live in a different repository.
Do not resolve sibling paths against the current working directory.

| Request | Existing script and guide |
|---|---|
| Preview | [Local preview](../go-live/scripts/local_preview.py) handles `start`, `watch`, `close-if-finished` and `close`. For a hosted preview, follow the sibling [hosted preview guide](../go-live/hosted-preview.md) and its existing scripts. |
| Logs | [Logs request](../check-live/scripts/logs_request.py) reads the selected recent interval and writes the response. |
| Health | [Health request](../check-live/scripts/health_request.py) checks the selected tool and writes the response. |
| Release | [Release check](../go-live/scripts/release_check.py) checks deployment and migration evidence and returns any hold reason. |

Use each script's `--help` for its arguments. Read the sibling command's guide
for prerequisites, supported selections and approval boundaries. Preview
writes require their existing approvals. A release request is not approval
to deploy or to change a live service. Never turn a held or could-not-check
response into a pass. Keep secrets out of requests, responses and evidence.
The [contract guide](https://github.com/gwpicard/ai-host-kit/blob/stable/contracts/README.md#reading-the-handover)
owns the exchange format. Do not copy its definitions into this skill.

Previews stay off for Supabase projects. For their releases, follow the sibling
[Supabase route](../go-live/supabase.md), including migration confirmation.
An existing deployment on merge continues without calling Host Kit.
