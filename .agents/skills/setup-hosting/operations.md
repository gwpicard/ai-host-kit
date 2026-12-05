# Guided private hosting operations

Use the installed guides through `/setup-hosting` and `/go-live`. The coding
agent prepares the selected paths and prerequisites. The person reviews one
operation in their own foreground terminal. Its named steps then run under
that approval, with independent checks and retained receipts.

These native guides have local checks. The recorded recipe trial covers the
earlier stage commands. A fresh hosted trial of the native guides remains
required before advertising the four-approval first-deployment result.

## Finish a private Place

After the exact provisioning plan has been approved, applied and bootstrapped,
run the installed recipe guide from the private Place repository:

```sh
python3 "$SETUP" guide --progress "$PROGRESS" --operation
```

Use the installed recipe path and the actual progress file for those variables.
Keep the configured protected credential file available. The bare `--operation`
selects private evidence storage outside Git. The guide reviews the nine
remaining stages together: administrator claim, project, Docktail, its two
credential settings, service starts, canary and the empty Place record.

The person still creates their own Coolify administrator, enables 2FA and API
access, and supplies the instance's team token privately. They confirm the
claim and the team shown in their own Coolify instance. The operation checks
the numeric team identity, token commitment and generated destinations before
using them. Existing tailnet policy determines who can reach private services.

Before the person creates that token, follow the recipe's
[token save sequence](../host-fit/resources/recipes/coolify-hetzner/setup.md#save-the-new-coolify-team-token).
Save it in the configured protected file before confirming the claim. Hidden
terminal entry uses the token only for that process and does not retain it
for deployment or later checks.

The legacy guide without `--operation` retains its separate stage approvals.
Do not mix its attempts with a native operation or reset progress to repeat a
write. Use `operation-status` or `operation-reconcile` with the original
`--operation` path to inspect the retained native operation.

## Deploy a verified image

Build the committed image separately and keep its verified ID. Prepare one
non-secret JSON profile containing absolute paths and selected public inputs:
`repo`, `commit`, `image_id`, `place`, `config`, `runtime_key`, `file_key`, and
optionally `secrets`. `runtime_key` is a list of protected file paths. `config`
points to the service/provider settings described in the
[private runtime guide](../go-live/private-runtime.md). Never put credential
values or shell commands in this profile.

```sh
python3 /path/to/installed/go-live/scripts/deployment_operation.py guide --profile /private/path/deployment-profile.json
```

The coding agent supplies the actual installed path. The profile is prepared
once; the person does not assemble a command for every internal stage.
The guide selects private evidence storage outside Git, checks the committed
image, provider choices and protected inputs, then reviews one operation.

This native route supports invited email sign-in, SMTP STARTTLS on port 587,
PostgreSQL 17 with web and worker, and one private unversioned Hetzner S3 bucket
with a one-minute file link. Other configurations retain the stepwise route.
The seven native stages create the database, run migrations, test private file
access and expiry, stage database credentials and application settings, create
the stopped service and start it. The final read checks the selected image,
containers and private HTTPS health for this source, database and worker.
Application sign-in, mail delivery, a real job, recovery and host-record review
remain separate acceptance work.

## Interruption and approval limits

Plans bind the selected source, installed helpers, target, private access,
credential commitments and data flows. They are valid for at most 24 hours.
Generated IDs fill only named outputs that independent reads have verified.
The normal guides show a continuation prompt when resuming an existing
approval; they do not silently approve additional effects.

Local and remote one-use claims stop a second operation ID from repeating the
same logical target. An uncertain reply is inspected through read-only
reconciliation. It never authorises another create, start or credential write.
Partial writes, an expired plan, changed inputs or an unsupported journal
interruption can require explicit recovery. A prepared remote claim without a
confirmed dispatch remains held; this version has no automatic slot reset or
continuation-plan mechanism. Creation replies must supply an exact resource ID
that the operation retains before verification. If that ID was lost, a matching
name alone cannot establish the result and reconciliation remains held.
Keep its original evidence and arrange reviewed
recovery rather than deleting records to restart.

The remote journal is trusted server machinery. A person or process with the
same local access or server root can alter code and records. Neither a terminal
nor the journal is a separate signer. Provider login, initial grants, billing,
access choices and irreversible destruction remain owner decisions. The new
guides do not broaden provider credentials or remove the destruction prompts.
