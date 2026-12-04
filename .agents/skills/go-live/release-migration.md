# Rehearse a release migration

Use this route for a private Coolify service with a verified deployment receipt
that identifies its database. For an older receipt, Host instead checks that both
the active web and worker containers are connected to the selected database
as the application role. This reads connection metadata only. The source must have the complete ledger from the
currently running release. The candidate must add SQL migrations in a descendant
commit, with a matching image already built on that server. This recipe handles
PostgreSQL 17 databases up to 128 MiB.

From the Host Kit Python environment, use the exchange prepared by Build Kit for
the candidate commit with migrations requested. Set these paths to the project,
its hosting records and a fresh approval destination.

```sh
python3 scripts/release_rehearsal.py plan \
  --project "$project" --exchange "$exchange" --place "$place_record" \
  --deployment "$current_deployment" --database-receipt "$database_receipt" \
  --image-id "$candidate_image_id" --secrets "$place_secrets"

python3 scripts/release_rehearsal.py run \
  --project "$project" --exchange "$exchange" --place "$place_record" \
  --deployment "$current_deployment" --database-receipt "$database_receipt" \
  --image-id "$candidate_image_id" --secrets "$place_secrets" --approval "$approval"
```

The foreground terminal shows the source database, candidate and effect. After
approval, Host reads the active service and database again and streams one
consistent read-only export into a separate PostgreSQL container on the same
server. The migration image receives a freshly generated account for that copy.
The copy and migrator share a loopback-only network. The database archive and
rows stay on the server. Host removes the two temporary containers and their
data before reporting success.

Read the release exchange with Build Kit. A successful rehearsal returns
`held`, `awaiting-approval` and the migration count. The live revision still
requires its own approved migration, deployment and verification. A failed
migration or unavailable evidence also returns `held`; its reason identifies
which one occurred.

If a connection drops during the attempt, clean only the recorded scratch
containers with the original approval before preparing another exchange.

```sh
python3 scripts/release_rehearsal.py cleanup \
  --project "$project" --exchange "$exchange" --place "$place_record" --approval "$approval"
```
