# Recorded recipe runs

`PROVEN.md` lives beside a recipe's `capabilities.json`. The menu reader checks
this format before admitting the recipe. This checks the recorded evidence;
a maintainer must still judge whether the run happened and supports the recipe.

Include exactly one line in this form:

```text
Real run: YYYY-MM-DD; versions: component=version, component=version
```

The date must be a valid calendar date. Supply at least one named version,
with comma-space separators between pairs. Component names start with a letter
and use letters, digits, dots, underscores or hyphens. Versions start with a
digit or `v` followed by a digit, then use letters, digits, dots, underscores,
plus signs or hyphens. Name the versions used for the run, including the kit
and the relevant hosting software.

Include exactly one outcome line for each of these areas:

```text
Provision: passed - <what was provisioned and checked>
Deploy: passed - <what was deployed and checked>
Company sign-in: passed - <which sign-in and access checks passed>
Files: passed - <which storage and access checks passed>
Jobs: passed - <which background work completed>
Backup and restore: passed - <what was backed up, restored and checked>
Previews: passed - <which preview checks passed>
Rollback: passed - <what was rolled back and checked>
```

Replace the placeholders with the observed outcomes. The reader requires the
exact area labels, `passed - ` and non-empty details. A missing, duplicate or
malformed line or a failed outcome keeps the recipe off the menu. Any
`No real run yet` marker in a required outcome line also keeps the recipe off
the menu. The `menu` command names the affected area without echoing the
record's text.

Other headings and notes are allowed. Record `Moved from:` when the run was a
move. Mark a later, non-required section without a run `No real run yet`;
this records that section as untested and leaves an otherwise proven recipe
on the menu. Such notes do not satisfy the required outcomes or receive a
separate automated check.

## Invited-email scope

A run limited to invited-email access uses these two exact declarations.

```text
Sign-in scope: invited-email; experimental: google-workspace, microsoft-entra
Access checks: invited-viewer=passed, signed-out=refused, outsider=refused
```

Replace the `Company sign-in` outcome with `Sign-in and access`. Record the
invited viewer's successful sign-in, the signed-out request and a separate
outsider's refusal in its details. All seven other outcomes and the real-run
date and versions remain required. Mixed company and invited-email outcomes,
duplicate declarations and incomplete access checks are refused.

This scope proves only the recorded invited-email access. Google Workspace
and Microsoft Entra remain experimental and unverified. Their sign-in requires
a separate real directory run before a release can claim company access.
Existing company-sign-in records retain the original format above.


## Scope and fresh trials

The [owner decisions](https://github.com/gwpicard/ai-host-kit/blob/stable/docs/PROMISES.md#owner-decisions-of-6-december-2026)
require a full fresh trial before any claim beyond private hosting, and after
any large change to how the kit runs a tool. Use one place and one kit version
for all eight required areas. The current proof combines a staged supervised
trial and a later fresh partial run; neither replaces that full fresh trial.
Keep company sign-in experimental until its real-tenant run passes.
