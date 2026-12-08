# Hosting promises and their mechanisms

AI Host Kit remains beta at 1.x until the seven broad promises are delivered.
The first table lists them; none is delivered yet. A row that claims a
protection must name its code, what it does not protect, and a test that
fails when that code is removed. A broad row stays marked "none yet" until it
meets all three conditions. The later tables list the narrower protections
that are built and tested today.

| Hosting promise | Mechanism today | Check today |
|---|---|---|
| Nothing goes online without approval. | none yet | none yet |
| Backup and a tested restore precede recording a live address and opening it to users. | none yet | none yet |
| A rollback target exists. | none yet | none yet |
| Secrets are never shown. | none yet | none yet |
| Access changes only with approval. | none yet | none yet |
| A check that did not run is never a pass. | none yet | none yet |
| An accepted gap is recorded as "accepted", never "done". | none yet | none yet |

The following protections cover narrower cases only.

| Protection today | Code | Limits | Test that fails without the protection |
|---|---|---|---|
| Saved-plan apply and guided operations require a foreground checksum. | `approval_gate.py` terminal and approval checks; `operation_plan.py` approval matching. | A terminal cannot authenticate a person or constrain an agent with shell access. | `approval-gate.sh` terminal and checksum refusals; `operation-plan.sh` approval and terminal cases, including guard removals. |
| Host writers require a passed restore drill for that tool and place, or an outside-service database recovery acceptance bound to this tool, service and handover. | `host_fit.py record_for_write` compares the Host Kit-only recovery review record with the exact gap acceptance, tool, place, service and canonical SHA-256 digest of the whole handover. Both acceptance routes write this companion beside the draft; the address writer checks it and copies it beside the proposal. `record_host.py` and `recovery_record.py` call the gate. | Trusted local records and receipts can be forged. Writes across the companion, draft and journal are not transactional. This does not establish consent, change network access, prove service recovery or change historical record validity. Any handover content change needs fresh acceptance. | `host-record-gate.sh` removes the gate and each writer call. `outside-services.sh` refuses transplanted and stale acceptances, accepts fresh acceptance after edits, preserves the normal restore rule and detects removal of the review comparison and writer gate. Its proposal passes the published Build Kit v2.2.0 host-record reader; restoring `acceptance.review` fails that reader. |
| The rollback check verifies a retained earlier image. | `rollback_readiness.py check` requires the remote status, including earlier-image inspection. | It does not execute rollback or prove application compatibility. | `rollback-readiness.sh` requires status 43 when the earlier image is unavailable. |
| A host-record gap cannot be marked done. | `contracts/host-record.schema.json` gap status enumeration. | Schema validity does not establish approval or that the gap was resolved. | `contracts.sh` rejects the done-gap fixture. |
| The existing-host reader validates handovers and drafts, omits live addresses and keeps missing recovery evidence explicit. | `existing_hosting.py read` refuses linked or oversized inputs; `draft` validates the handover and selects record fields; `host_fit.py record_for_write` validates the draft. The local Coolify reader is `adopt_coolify.py inspect_outputs`. | Supplied CLI output is not live verification. Neither reader changes hosting or proves recovery. Vercel is drafted, without a recorded real run. Planted diagnostics and addresses cover the tested fixtures, not every possible disclosure. | `setup-existing.sh` checks both draft records, null addresses and checks, empty rollback targets, and planted values absent from stdout, stderr, draft and journal. Invalid handovers, invalid place names, linked inputs, oversized valid JSON and provider identity mismatches are refused without changing files. An audit hook refuses subprocess and network access inside the entry point. |
| A local existing-host review reports each distinct gap once and retains acceptance for that application and finding. | `existing_hosting.py draft` binds the review to its selected application, journals notice fingerprints and retains matching accepted gaps. `accept` requires the draft to match the journal and validates the person's words, name and timestamp. | Trusted local files do not establish consent or delivery. Removing the journal loses notice history. Concurrent reviews and interrupted writes across the two files are not transactional. A Vercel deployment may change within the same project. | `setup-existing.sh` checks first and repeated notices, changed findings, exact acceptance and missing evidence after acceptance. Invalid acceptance, a switch to another application after acceptance and acceptance of a draft edited by the person are refused with both review files unchanged. |
| Local setup routes preserve a move target and leave existing hosting records untouched. | `existing_hosting.py paths` refuses a linked hosting folder; `start` and `route` return the opening question and next step. | This checks deterministic routing, not what a coding agent asks. A move only hands over to host choice; it moves no hosting or data. Local link checks do not prevent concurrent path replacement. | `setup-existing.sh` checks new, wire and move routes, the saved target, unchanged handover, place and host records, and refusal of a linked hosting folder with its target unchanged. |
| Outside-service handovers require matching configuration names and keep recognised service secret names out of image build arguments. | `record_validation.py` applies the published config rule to listed names and requires every config name containing `SECRET` or `SERVICE_ROLE` to be a runtime secret. `build_image.py prepare_source` and `REMOTE_BUILD_SETTINGS` independently refuse these build argument names. Public values bind the image context and travel over SSH standard input. | Name checks cannot detect secrets under ordinary names, in source files or fetched by a Dockerfile. They do not prove the app uses settings or hide public settings from image readers. | `outside-services.sh` rejects both Supabase secret keys omitted from `config_names`, build-phase and non-secret declarations, and secret build arguments with validation bypassed. It checks that Docker receives no such arguments. Separate removals of validation, local build and remote build guards fail. |
| The Supabase container route creates no Host database, asks about project migrations before each apply and checks the selected private containers. | `supabase_runtime.py select`, `execute` and its remote script; both preview entry points refuse outside services before database selection. | Offline stand-ins cover this route. No hosted trial, Supabase migration execution or recovery verification is claimed. Server administrators can change containers, settings and attempt claims. It runs Compose separately from Coolify's application inventory. | `outside-services.sh` checks no database calls, migration confirmation, input changes during approval, remote image ID, context and revision mismatches, settings, ports, spent attempts and both preview refusals. Each image guard and post-approval revalidation has a separate failing removal check. |
| Accepted Supabase recovery remains visible when health cannot be read; repeated local draft reviews preserve answers and report no repeated Free-plan notice. | `tool_health.py observe` appends accepted recovery gaps. `supabase_runtime.py draft` preserves an existing matching draft; `accept` requires words, name and date. Existing-host reviews use their existing notice journal. | Trusted files do not establish consent. A new review loses notice history. The Free-plan answer does not gate deployment or address writes. Health reporting checks no Supabase backups. | `outside-services.sh` checks the recorded acceptance through the writer and an unavailable health read, repeated notices and retained Free-plan answers. Removal checks cover reporting and repeat suppression. |

The maintainer source has its own narrower, tested protections.

| Source promise | Mechanism and evidence |
|---|---|
| Adapters match canonical commands. | `build-adapters.sh --check`; `source-rules.sh` plants drift. |
| Maintainer material stays outside the public kit. | Release allowlist and packer; `release-builder.sh` checks the assembled files and refusal cases. |
| Attribution lines and issue references stay out of tracked files. | `validate-kit.sh`; `source-rules.sh` plants violations. |
| The configured commit hook removes recognised attribution for all five supported agents. | `attribution-scrub.sh` checks real disposable commits for each agent, ordinary prose and human co-author trailers. `commit-hook.sh` checks the original Claude block and separator. [MAINTAINING.md](MAINTAINING.md#prepare-a-clone) lists the forms and limits. |
| Every 0.x and 1.x build keeps its README beta notice. | `validate-kit.sh`; `source-rules.sh` removes the notice in a scratch copy. |
| A pull request names a release category and targets only main. | The base and label scripts and workflows; `pull-request-checks.sh` tests accepted and refused inputs. |
| The suite continues after failures and distinguishes incomplete checks. | `run-all.sh`; `rehearsal-runner.sh` plants passing, failing and incomplete tests. |
| Invalid handover and hosting records name the field at fault. | `record_validation.py` uses the schemas in `contracts/`; `contracts.sh` checks invalid fixtures and their field paths. The published AI Build Kit schema is vendored unchanged. |
| An unsupported handover major version stops validation. | `record_validation.py`; `contracts.sh` checks the refusal and update message, plus optional fields in a newer minor version. Config declarations remain closed at every minor version. |
| A differing vendored schema fails comparison; unconfirmed upstream bytes never produce a pass. | `check-handover-vendor.py` reads a committed pin, fetches the commit and branch, confirms reachability, Git blob and SHA-256 before comparing bytes. `contracts.sh` checks matches, drift, absent pins, failed fetches, unreachable commits, wrong blobs and hash mismatches using local Git repositories. Unconfirmed upstream bytes return `2`, "could not check". The pin names a published commit without requiring a tag. A real check proves agreement with that pinned file only when it runs. |
| Config declarations reject extra fields, including in newer minor versions. | The published handover schema closes each declaration to its permitted metadata. `contracts.sh` rejects alternative value fields and nested values, naming paths without printing values. |
| Declared reference fields reject URL user information, queries and fragments. | `contracts.sh` checks host `address`, `health_address`, `rollback_targets[].image`, `last_backup_check.evidence` and `last_restore_drill.evidence`; place `backup_storage.location`, `encrypted_state.location` and `tools[].host_record`. Host Kit's schemas define these restricted forms; the handover uses the published schema's own path rules. |
| Declared free-text fields reject specific URL forms; host and place strings reject obvious secret text. | Schema patterns reject `scheme://` tokens containing `@`, `?`, `#`, `%` or a backslash. `record_validation.py` scans host and place strings for assignments, key headers and high-entropy runs, excluding rollback image digest suffixes. `contracts.sh` checks declared string fields and withheld values, plus independent encryption-method, email and hexadecimal-entropy refusals. The published handover schema rejects all scheme URLs in free text and checks extension values recursively. These checks can miss secrets and reject harmless text; they are not a guarantee. |
| Host record gaps marked as accepted carry the person's words and date. | `host-record.schema.json`; `contracts.sh` rejects missing acceptance evidence and a `done` gap status. This checks the record, not the person's approval. |

| Local choice promise | Mechanism and evidence |
|---|---|
| The tested handovers retain their expected fit lines, including residency, typed sign-in and the selected unknown structures. | `host_fit.py`; `host-fit.sh` compares fixed lines for each existing valid handover fixture and each stub, and refuses invalid inputs. Regressions cover future nulls, empty containers, mixed and nested arrays, unknown tool fields and internal literal dotted keys. Normal handover validation refuses dotted extension keys. Protection removals fail the corresponding checks. This covers those shapes, not every possible future handover. |
| Tested numeric durations remove the long-work question and control the suggestion. | `host-fit.sh` checks ordinary integer durations and `900.0`, `300.0` and `301`, including contradictory answers. Removing the skip or decimal handling fails. This does not prove what a model asks. |
| Tested suggestions follow the local answer table, preserve cloud wishes and prefer an actual place over a saved choice. | `host-fit.sh` compares host, trade-off and proof status, including a Hetzner place with a Vercel preference and a choice without a place. Routing, wish and priority mutations fail. Conversation replay results remain pending. |
| Stub recipes and the tested invalid proof records stay off the proven menu; tested recipe sections agree with capability entries. | `host-fit.sh` checks the [recorded-run format](../.agents/skills/host-fit/proof-format.md) with valid, empty, malformed and incomplete fixtures, invalid dates and versions, and each missing, failed or duplicate required outcome. Removing proof validation or either section check fails. The check cannot verify that a recorded run happened or that its outcome details are accurate. |
| Tested conditions preserve boolean and numeric distinctions and evaluate wildcard items. | `host-fit.sh` checks `true in [1]` and its reverse, numeric equality, and wildcard arrays with all true, false, missing, null and no items. Removing type comparison, wildcard resolution or traversal beyond the first item fails. These are declaration checks, not measurements of hosting capability. |
| Local choice records preserve accepted shortfalls and suppress their subsequent warning for the same host. | `host_fit.py record` and `warnings`; `host-fit.sh` checks exact words and dates, preserved place details, and no warning after acceptance. Mutations remove retention and warning suppression. This does not establish a person's consent or prove conversation behaviour. |
| Capability entries and choice acceptance reject invalid declarations by field. | The schemas and shared reader; `contracts.sh` checks invalid fixtures, including URL and secret text. `host-fit.sh` removes condition, reason, date, words, accepted status, proof and text protections in disposable copies and detects the removals. |
| Replay dry mode assembles runnable local projects without calling a model. | `replay-host-choice.py --dry`; each scripted case validates, resolves its bundled dependencies and runs local choice checks. `host-fit.sh` checks malformed turns and removes that protection in a copy. A model run and maintainer judgement are still required for replay evidence. |

## Approval gate limits

The saved-plan gate has local checks. The [recorded private trial](../.agents/skills/host-fit/resources/recipes/coolify-hetzner/PROVEN.md)
covers supervised provisioning and selected application operations. These
observations do not establish the broad promises above. Further host scripts,
API writes and directory changes need their own approval mechanisms and checks.

| Local approval promise | Mechanism and evidence |
|---|---|
| Apply uses the approved saved bytes. | `setup-hosting/scripts/approval_gate.py` requires a valid record, matching full SHA-256, short confirmation and regenerated summary. It checks the original again and applies a private copy of the same bytes. `approval-gate.sh` exercises real encrypted saved plans, including missing and malformed records, changed bytes, a replacement at the same path and a change during apply. It detects removed record, checksum, summary and final-check protections. |
| Approval and apply require a matching plan-time destination identity. | The controlled plan command captures project, configuration, workspace, backend settings and environment identity before and after planning, refuses changes and binds the record to the saved plan SHA-256. Summary, approval and apply validate that record and compare the current identity; approval and apply recheck it after review. Local state storage and a restricted Hetzner S3 backend are accepted, with explicit destinations and no inherited state, workspace or AWS overrides. The S3 path reads storage keys from the protected file or prompts for missing values and incorporates their digest into the target identity; keys are passed only to the child environment. Loopback S3 tests cover encrypted state, locks and workspace identity, not the live service. Tests refuse missing, malformed and substituted records, different state paths, workspace switches, changed environments, unsupported backends and identity changes during planning. Returning to the recorded workspace permits the original plan. Protection removals fail their outcome assertions. OpenTofu retains responsibility for stale-state checks. The [usage guide](../.agents/skills/setup-hosting/approval-gate.md) owns the supported-storage list and identity fields. |
| The tested summaries put destruction first and name network changes without showing fixture secrets. | The same check covers real built-in destroy and replacement plans and a saved JSON network fixture. It checks ports, widened sources, public addresses and buckets, directory changes, nested sensitive and unknown masks, unknown resource types and the key-loss warning. Regressions cover secret-shaped map keys through summary, approval, records, apply and refusals; explicit address and protocol fields; wildcard sources; empty structures; and output actions. Removing the relevant protections fails these checks. This does not prove every provider schema or establish live reachability. |
| Approval input comes from a foreground terminal. | The approve command reads the checksum and optional words from the controlling terminal. It displays checksum characters as typed and shows words after checking for secret-shaped text. Enter at the checksum prompt cancels without creating a record. `approval-gate.sh` refuses piped input, wrong confirmation and unsafe words, then exercises a synthetic terminal and a successful local apply. Removing the terminal check fails the pipe case even when a controlling terminal exists. `place-guidance.sh` exercises cancellation, optional words and visible checksum input through the Place command. |
| Approval records reject the tested malformed records and unsafe text. | `approval-record.schema.json` and the shared reader check required fields, references and secret-shaped text. Contract fixtures and approval tests check refusals without printing the input values. Schema and secret-scan removals fail. These text checks can still miss disguised secrets. |
| The gate requires the bundled encryption fragment; OpenTofu enforces its refusal of unencrypted state and plans. | The gate checks for a verbatim fragment in a root `.tf` file and an encrypted plan envelope. OpenTofu decrypts the private saved plan for `show -json` and apply; the gate does not decrypt or parse its internal format. Fragment presence does not establish that it is the only encryption configuration or restrict every effective encryption parameter. Offline tests check encrypted state and plans, a wrong passphrase, plaintext refusal and absence of the ephemeral passphrase from plan JSON. Removing fragment presence, either enforcement flag or the ephemeral declaration fails its check. The pinned executable version is checked before show and immediately before apply. |
| The OpenTofu test installer verifies downloaded bytes before extraction. | It compares the official published checksum with a platform pin, then hashes the archive. Local transport tests refuse altered checksums and archives; removing either comparison fails. The checks verify integrity against the fetched release and pin, not a release signature. |
| The shipped Claude Code settings request confirmation for the listed command forms. | The tests match direct and path-qualified OpenTofu calls and the approval and apply wrappers against the shipped ask rules; removing the rules fails. No agent or permission engine runs in these tests. Plugin and skill-only installation does not install project settings automatically. |

A terminal is an input boundary, not proof of human identity. There is no
cryptographic signature or separate approval service. An agent with arbitrary
shell or file access can manufacture a terminal, forge a record, alter the
scripts or invoke OpenTofu directly. The synthetic terminal test demonstrates
why the terminal alone cannot authenticate a person. The gate prevents the
tested unattended input and accidental plan substitution when the scripts,
records and execution environment are trusted. It cannot prevent a hostile
process with the same access as the person.

The Place receipts that mark an approval as used have the same limit. A
missing or replaced receipt journal is refused, but restoring its earlier
contents in place makes a used approval valid again. Normal setup and first
deployment use guided operations with local and remote claims. Restoring only
the local journal cannot revive their used approvals. Legacy stage commands
require `--repair` and display this warning; lane changes have no guided
equivalent and retain the warned legacy route.
Neither route constrains an agent with arbitrary access to the remote store.

The person must run approval themselves, review unresolved effects, keep the
passphrase, and leave agent permission prompts enabled. Agent settings are
another prompt, not a security boundary against arbitrary code or a bypass
mode. A stronger guarantee needs a signer or execution boundary outside the
agent's control. No such boundary is claimed here. The
[usage guide](../.agents/skills/setup-hosting/approval-gate.md) owns the commands,
recording flow, encryption setup and output limits.

## Protected Place secrets

The [native guided operations](../.agents/skills/setup-hosting/operations.md)
use one foreground approval for a fixed sequence, with typed output receipts,
fresh input commitments and metadata-bound remote claims. The closed schemas,
terminal checks and journal fault cases have local evidence. This does not
establish a fresh hosted run of the new guides or an external signer. A remote
claim without a confirmed dispatch remains held; automatic reset and new-plan
continuation are unsupported. Legacy stage receipts retain their limits above.

The Place commands read requested values from a protected file, normally
`~/.config/ai-host-kit/places/<place-name>.env`. The path is non-secret and lives
in setup settings. The file must be outside every Git repository, untracked,
a regular file without a symlink, owned by the current user and mode 600.
Unsafe files are refused before their values are read. The recipe's
[setup guide](../.agents/skills/recipes/coolify-hetzner/setup.md#prompt-visibility)
owns the file instructions and visibility table. Optional 1Password references
use `op read`; no other password-manager provider is supported.

An agent's shell has the same file access as the person and can read this file.
The intended barrier is the person's Claude Code deny rule for the path plus
the kit never printing file values. Merge this exact rule into the `deny` array
under `permissions` in the person's Claude Code settings, replacing
`<place-name>` with the actual name:

```json
{
  "permissions": {
    "deny": ["Read(~/.config/ai-host-kit/places/<place-name>.env)"]
  }
}
```

To see which values are set or blank, run the local `secrets-status` command.
It reads the same protected file as the Place commands and prints only the
supported names, their status and their uses.

For a custom path, use that exact path in the rule. A Read deny rule does not
stop arbitrary shell code from reading a file; it is not operating-system
isolation. These tests do not exercise Claude Code's permission engine.

`init`, `plan`, `plan-destroy`, `summary`, `bootstrap`, `discover`,
`check-secrets` and `check.py` need no terminal when the file supplies every
required value. Provider reads still need their agreed permission. `approve`,
`approve-effect`, `guide`, the claim confirmation and the typed retirement
name still refuse a missing foreground terminal. `guide` runs the same stage
commands and asks the person for each checksum; it adds no way to approve
without them. An earlier unused approval is shown with its time and words and
used only after the person types its checksum again, because an approval file
does not prove who wrote it. Terminal approval still does not prove a human,
for the reasons above.

Inputs are collected before a stage records an attempt, marks uncertainty or
spends approval. A local input failure leaves these unchanged. For the manual
administrator claim, the approved console action can already have happened
before local input completes; inspect Coolify after any interrupted claim.
After an attempt starts, interrupted writes and failed read-backs retain the
existing uncertainty and receipt rules. Offline command tests cover file
refusals, prompt pastes, absent terminals and this input boundary. They use
synthetic values and transports, with no provider or password-manager account.

## Offline Place checks

The menu reader admits a recipe only from a complete recorded run. `place.sh` exercises the
provider-mocked module, one-off key rendering, a local S3 stand-in, named-effect
approval, claim confirmation and registration read-back, lanes, ownership,
node reads, sampled ports including 8080, scope declarations, docktail port
definitions, staged record assembly, destroy membership and leftovers. A
generated root validates with the pinned provider. The complete setup command
sequence uses stand-ins and synthetic approvals. `place-stages.sh` runs every
Coolify stage through the kit's own REST transport against a loopback stand-in
that follows the Coolify 4.7.5 controllers for those routes, including their
refused fields and the variable flags they drop. `place-guided.sh` runs the
guided command, `check-secrets` and the docktail pair check against the same
stand-ins; synthetic approvals stand in for the person's typed checksum. Tests
remove the corresponding guards in throwaway copies.

These checks do not prove who claimed a real administrator, real tailnet
policy, token abilities unavailable through the pinned API, that a real
Coolify 4.7.5 answers as the stand-in does, actual docktail reconciliation,
Hetzner locking or versioning, or either real-run outcome.
The recipe owns the key-retention warning and approval sequence. A one-off
key is still a secret while unused and unexpired.

A locally exported PostgreSQL dump and a private object can be rehearsed with
`change-live/scripts/restore_drill.py`. The rehearsal verifies a row and file,
deletes them in a scratch copy, restores both into separate targets, checks the
digests and confirms that an anonymous file download is refused. The local
receipt records elapsed time after cleanup. The input manifest supplies the
place and tool names. A hosted schedule, provider backup identity and live
restore evidence still need verification before recording a live address.


## Owner decisions of 6 December 2026

Google Workspace and Microsoft Entra company sign-in remain experimental and
unverified until a real-tenant run verifies the intended company access.

The later owner decision of 8 December makes `/setup-hosting` ask whether the
tool already runs, then offer new hosting, wiring up or a move. Local readers
draft records for existing Coolify and Vercel plus Supabase applications from
supplied CLI output. They have offline tests, not a real adoption trial.
The [existing-hosting guide](../.agents/skills/setup-hosting/existing-hosting.md)
owns the supported shapes and review flow. The private recipe does not prove
those routes. For a handover declaring database recovery by Supabase, the
owner accepts "Backups and restore belong to Supabase." with their words, name
and date before an address proposal can be saved. The gap stays visible in
the host record and `/check-live`. Other apps keep the passed restore rule.
The [Supabase guide](../.agents/skills/go-live/supabase.md) owns this route,
including project-owned migrations, previews off and the Free-plan answer.

The current proof combines a staged supervised trial with a later fresh
partial run. Before any claim beyond private hosting, complete a full fresh
trial on one place, using one kit version, across all eight required areas.
Repeat that full fresh trial after any large change to how the kit runs a
tool. The [proof format](../.agents/skills/host-fit/proof-format.md) applies
this rule to recipe evidence. Local tests and a partial hosted run do not
replace it.
