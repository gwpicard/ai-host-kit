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
API. The preview application, its audience gate and the removal of its route,
resource and data require separate work. [Coolify database routes](https://github.com/coollabsio/coolify/blob/v4.7.5/routes/api.php)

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
