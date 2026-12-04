# Prepare a database for a hosted pull request preview

Use this stage when the handover requests previews with separate databases. You need the open GitHub pull request, its full head commit, the verified private live database receipt and an existing non-production Coolify environment for previews. Choose an environment dedicated to previews. The kit reads the committed handover (up to 1 MiB) directly from Git. It reads the live database identity so it can exclude it from the reservation. It does not read or copy application rows.

Run this from the Host Kit Python environment. The plan reads GitHub and Coolify, checks the live database, and records the proposed preview resource beside the private place record.

```sh
python3 <go-live-skill>/scripts/hosted_preview_database.py plan \
  --repo <tool-repository> --pull-request <number> --commit <full-pr-commit> \
  --place <private-place-record> --live-database <verified-live-database-receipt> \
  --preview-environment <non-production-coolify-environment-uuid>
```

By default the reservation uses the live place’s Coolify project. To use a separate, already recorded preview server, add `--preview-place <preview-place-record>` and select an environment in that server’s project. The kit verifies the live database on the original server and creates the stopped resource on the preview server. It saves the reservation beside the preview place record. This keeps the private live server’s firewall independent of later preview routing.

Use `--secrets <protected-live-place-file>` and, for a separate place, `--preview-secrets <protected-preview-place-file>` if the private settings are outside their default locations. To reserve the database, run the same command with `reserve` in place of `plan` and add `--approval <new-private-file>`. The approval names the revision, environment and access. Coolify generates the database password and keeps the resource stopped. This stage gives administrators a database definition. It grants nobody a preview address. Keep the saved plan and reservation receipt.

Use `check` with the original commit and arguments to inspect a completed or interrupted reservation. It checks the original operation marker, the resource identity, the private port settings and the absence of a database container. An ambiguous or missing result needs inspection. Repeating `reserve` cannot submit that attempt a second time.

## Start the isolated preview database

After the reservation reports success, review the first start. Use the same
repository, pull request, commit, place, live database and preview environment
as the reservation. Include the same separate preview place and credential
options if you used them when reserving the database.

```sh
python3 <go-live-skill>/scripts/hosted_preview_database_runtime.py plan-start \
  --repo "$repo" --pull-request "$pr" --commit "$commit" --place "$place" \
  --live-database "$live_database" --preview-environment "$environment"
```

Run the same command with `start` and add `--approval "$runtime_approval"`, a
new private file. The approval covers starting this private database and
stopping it when the pull request closes, merges or moves to another revision.
The command checks the default volume belongs to this reservation and is new,
starts PostgreSQL through Coolify, then verifies its port bindings, volume,
health and empty application data. No preview application is deployed by this step.

If the start reply is lost, use `check-running` with the original arguments
and omit `--approval`. It reads the saved attempt and running database. A
missing or ambiguous start needs inspection before another operation.

Use `watch` with the same arguments and original `--approval` file on a
computer that can reach both places and GitHub. It checks the pull request
once a minute while the command is running. Run `watch` again after a restart,
or run `close-if-finished` once to check the revision immediately. A confirmed
closure stops this database. The volume and Coolify definition still occupy
space. A lost stop reply can be inspected with the same closure command.

Database startup and closure use the deploy permission in the pinned Coolify
API. Use the migration and retirement steps below for the database. The application and its public gate use the owner-selected preview host. [Coolify database routes](https://github.com/coollabsio/coolify/blob/v4.7.5/routes/api.php)

## Migrate the database and prepare role credentials

Use the full commit from the reservation. First review its Dockerfile and migration code. The image build runs that Dockerfile with network access on the selected preview server. Set `preview_place` to the place record for that server. If both environments share the server, use the same record as `place`.

```sh
python3 <go-live-skill>/scripts/build_image.py plan \
  --repo "$repo" --commit "$commit" --place "$preview_place"
```

Run `build` with the same arguments and a new `--approval "$build_approval"`. Keep the full image ID in `image`. If it was built already, use `inspect` with the same arguments to check its source labels and recover the ID.

```sh
python3 <go-live-skill>/scripts/hosted_preview_migrate.py plan \
  --repo "$repo" --pull-request "$pr" --commit "$commit" --place "$place" \
  --live-database "$live_database" --preview-environment "$environment" \
  --image-id "$image"
```

Include the same separate `--preview-place` and credential-file options used for the reservation. Run `apply` with these arguments and a new `--approval "$migration_approval"`. The command checks the open revision, source labels and empty preview database. It runs the image’s migration command with a migration account and a temporary socket that connects only to the reserved database. It verifies committed SQL checksums, role restrictions and the declared queues.

The private receipt records read-only mount paths and which variables each role receives. On the preview server, the web role receives its declared database settings, including sign-in access when requested. The worker receives only the application database setting. The migration and administrator credentials remain outside both mount directories. Server and Docker administrators can read staged settings. Stopping PostgreSQL leaves these files and its volume on disk.

Use `check` with the same arguments to read the completed handoff. After an interrupted operation, use `reconcile` with the original approval while the pull request still points at this revision. It checks the completed database changes and can finish staging matching role files. A partial SQL migration or an unrecognised credential directory needs inspection. If the remote process was interrupted, `cleanup` with the original approval removes the operation’s temporary migration container and socket after checking their identities. This cleanup is available after the database stops.

The role handoff alone gives reviewers no URL. A hosted audience check still needs the chosen preview environment, a running preview application behind the configured access gate, the reviewer account and an independent account outside that audience. Verify both access decisions at the preview address and confirm its route is removed after the pull request closes.

## Observe an existing HTTPS audience gate

Use this check when the owner has provided a dedicated public preview hostname and configured an identity gate in front of the running preview. The gate must cover the starter’s `/api/health` path as well as the application, and remove its own session cookie before forwarding a request to the preview code. Identify a permitted reviewer and a signed-in person outside the audience. Confirm which account each person is using at the gate. The host record and handover do not select either person.

From a computer on the public internet, sign in through the gate with each account in a separate browser profile. For each profile, save only the gate’s short-lived cookie for the **preview origin** in a private file outside the repository. Use file mode `0600`. Each file is a JSON object with `origin` set to the HTTPS origin and `cookie` set to the gate’s `name=value`. Account passwords, identity-provider cookies and production sessions belong outside these files. Only the chosen preview origin receives its cookie. Remove the two files when the check is complete.

```sh
python3 <go-live-skill>/scripts/hosted_preview_access.py check \
  --repo "$repo" --migration "$preview_migration_receipt" --origin "$preview_origin" \
  --reviewer-session "$reviewer_session_file" --outsider-session "$outsider_session_file" \
  --receipt "$access_receipt"
```

The check requires HTTP 401 or 403 without a session, HTTP 403 with the supplied outsider session, and a healthy database and worker at the exact commit with the reviewer session. A second anonymous check must still be refused. A login redirect or an expired outside session is inconclusive. The receipt contains status codes and a fingerprint of the prepared preview database handoff. Verify in the hosting service that the preview application actually mounts those role files. A health reply identifies the commit and reports database availability, but does not identify a database resource.

After the pull request closes, merges or changes revision, check the old hostname again from the same public network.

```sh
python3 <go-live-skill>/scripts/hosted_preview_access.py check-closed \
  --repo "$repo" --migration "$preview_migration_receipt" --origin "$preview_origin" \
  --access-receipt "$access_receipt" --receipt "$closure_receipt"
```

This sends an anonymous request and records an explicit HTTP 404 or 410. DNS failures, certificate errors and timeouts cannot confirm removal of a route. Check the provider separately for the removal of the application, routing rule, database, volume and credentials. This observer reads a preconfigured route. Creating or retiring those resources requires its own approved operation.

## Retire the isolated preview database

After the revision has closed or moved, first stop and remove the preview application and its route through the selected hosting setup. Run the database watcher or `close-if-finished` with its original approval. Then plan retirement of the stopped, migrated database. The regular place credential reads the live and preview environments. The server checks its configured volumes and the two private credential directories without reading application rows.

```sh
python3 <go-live-skill>/scripts/hosted_preview_retire.py plan \
  --repo "$repo" --pull-request "$pr" --commit "$commit" --place "$place" \
  --live-database "$live_database" --preview-environment "$environment"
```

Include the same separate `--preview-place` and credential-file options used for the reservation. The plan keeps the original database and storage UUIDs, the verified volume fingerprint and the migration handoff binding. Retirement permanently removes the preview rows. A custom mount, another container using the volume or credential directories, additional settings, or a database backup schedule stops the plan.

For retirement, use a separate short-lived Coolify token restricted to the **one preview database** with Delete permission. Keep the ordinary team token as it is. The pinned API cannot report the current token’s resource scope, so check the restriction in Coolify. Supply the separate token at the hidden prompt or store it under `COOLIFY_PREVIEW_RETIRE_TOKEN` in the protected preview-place settings.

Run `retire` with the same arguments and a new `--approval "$retirement_approval"`. Keep the preview environment unchanged during this operation. Coolify’s storage endpoint rejects the unlink if the registered volume has a backup schedule. Host Kit then queues removal of the database definition and configuration with provider volume deletion, network deletion and general Docker cleanup disabled. It verifies provider absence before removing the unused, matching Docker volume and the preview database credentials. Server-side operation markers remain for replay protection.

If Coolify is still processing the deletion or a response was lost, run `reconcile` with the same arguments and the original approval. A submitted provider request is never resent. A resource that still exists after an uncertain request needs inspection. After success, use `check` with the same arguments and no approval to re-read the provider and server. This database receipt covers the storage definition, provider configuration, data volume and staged credentials. Keep the separate route and application removal evidence for the preview as a whole. [Coolify database and storage API](https://github.com/coollabsio/coolify/blob/v4.7.5/app/Http/Controllers/Api/DatabasesController.php)

## Run a private preview on the existing tailnet

For the private Coolify recipe, the web, worker and access gate can share the
existing recorded server. Choose a separate non-production environment, a new
private Tailscale service name and a dedicated private file bucket. Keep the
public firewall closed. The preview storage key must be denied access to the
live application and infrastructure state buckets. Reuse an approved SMTP
sender through protected inputs. This path supports the PostgreSQL template on
port 3000 with invited email sign-in. Its committed handover must match those
choices, including its mail processing region.

Complete the reservation, start and migration stages above. Then use
`private_preview_settings.py plan` with the same arguments and `--image-id`,
plus `--config <private-runtime-profile>`, `--live-files-plan
<verified-live-file-plan>`, `--gate-password-file <protected-password>` and one
or more `--runtime-key <protected-file>` arguments. The live file plan must match the actual live place and its original handover.
By default the original handover is `handover.json` beside the live database
receipt, and the completed file check is `<live-plan-name>.attempt.json`.
For older records, supply `--live-handover` and `--live-files-receipt` explicitly.
A historical checked receipt must identify the same bucket, region, lifetime
and successful access checks. The new PR handover can differ from the original.
The profile follows `runtime_profile.py`, including the separate bucket and
recorded SMTP region.
Use a new random gate password with at least 24 characters in an owner-only
file with mode `0600`. Keep it outside source, chat and command arguments.
The effect names the server, source, image, storage and sign-in scope. Run
`apply` with a new approval to stage role settings and the gateway. Use
`check` or `reconcile` after an interrupted transfer. `resume` requires a new
approval and fills only a matching incomplete attempt.

Run `private_preview_service.py plan` with the same selection arguments. Review
its effect, then run `create` with a new approval. This creates a stopped
service in the preview environment. Run `plan-start`, then `start` with a
separate approval to start the application and gateway and register private
HTTPS. It downloads the pinned official Node image if absent. Use `check` to
verify the exact containers, images, database network, read-only mounts and
private route. Reconcile an uncertain create with `reconcile`. A submitted
create or start is never repeated. The start approval also covers stopping
this exact revision when its pull request closes, merges or changes head.

The Host-owned password gate protects every route, including the health check,
sign-in and callbacks. In the browser, enter username `reviewer` and the
private gate password when prompted. The gateway runs in a separate official
Node image pinned by digest. Only the gateway mounts its salted verifier.
The application and worker receive no gate credential, run as UID 1000 with
all Linux capabilities dropped, and the proxy removes its Authorization header
before forwarding. Responses from preview code
cannot grant access through the gate. The application’s own invited email
sign-in takes place behind that independent gate and retains its separate
identity and permission checks.

Run `private_preview_access.py` with the same selection arguments,
`--gate-password-file`, `--outsider-password-file` and a new `--receipt`.
The outside file contains a different random password, with the same private
file protection. The check verifies private TLS, health at the selected commit,
admission with the approved credential, and refusal without it and with the
different credential. Record the app’s actual invited user sign-in separately.
This password-gate result does not establish a company directory or a named
outside person’s identity.

Once the pull request revision ends, run `private_preview_service.py
close-if-finished` with its original start approval. While the revision is
open it changes nothing. After closure it submits one stop with general Docker
cleanup disabled. Use `reconcile` to confirm the stopped state. Run
`plan-retire`, review the exact service and runtime files, then use `retire`
with a new approval. Supply a separate Coolify Delete token restricted to that
one preview service through `COOLIFY_PREVIEW_SERVICE_RETIRE_TOKEN` in the
protected place settings or its hidden prompt. Keep the ordinary team token.
The pinned API cannot report its current token scope, so check that restriction
in Coolify.

The closure and retirement paths use saved immutable ownership and the observed
service. A stopped or failed preview database and an unavailable local gate
password do not block stopping or deleting the preview application. Retirement
preserves the separate database and shared networks. It queues service deletion
with provider volume deletion and broad Docker cleanup disabled. Use
`reconcile` with the original retirement approval until the provider is
absent, its owned containers and local Tailscale route are gone, and its exact
unused runtime files are removed. A submitted deletion is never resent. Use
`check-retired` for the final read. Then stop and retire the preview database
through its separate commands above and handle its dedicated file bucket under
the approved retention policy.

### Repair a private preview's SMTP port

Private preview settings check unauthenticated SMTP TLS connectivity on the server before preparing or approving the initial settings write, then again before transferring credentials. A blocked port leaves no local attempt, so the profile can still be corrected. Readback and retirement do not repeat this network probe.

For an existing private preview configured for SMTP port 465 whose same host supports STARTTLS on port 587, use `scripts/private_preview_smtp.py` with the original preview arguments. Keep the original configuration file unchanged. `plan` checks the existing service and SMTP connection, then records exact before and after file hashes. `apply` asks for one new checksum covering both the two setting changes and one restart of that exact service. It changes only `SMTP_PORT` and `SMTP_SECURE` in the web and worker settings, verifies all other files, and records the amendment separately. It then records and requests the approved restart. The preview briefly stops serving during that restart. No email is sent by this operation.

Run `check` to verify the real Node processes use port 587, the source is unchanged, and health and the private route pass. Lost replies never permit another automatic patch or restart. `reconcile` reads a pending amendment without repeating its write. A partial patch needs an explicitly approved `resume`; a verified patch without a restart can use `restart` with the original combined approval if no restart attempt exists. Original service ownership and its PR-close retirement authority remain intact, including while an amendment is partial.
