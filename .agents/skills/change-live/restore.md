# Rehearse a database and file restore

Use a trusted PostgreSQL custom-format dump and a private file downloaded from the same backup point. This rehearsal supports PostgreSQL 17 archives up to 128 MiB, one object up to 8 MiB and one row selected by a UUID. The local Docker engine must have both of these images. Downloading them uses disk space.

```sh
docker pull postgres@sha256:f9cf3e1f0066f0eb0c48707d864f0ac5941e9ff454a072077d97a4d278d07d73
docker pull rustfs/rustfs@sha256:ed9210d6411d77ffceb70d94b964a3cb7d225983368bc25bebe01e995293dcc2
```

For a Coolify backup, follow the [database export procedure](database-backups.md#export-the-database-for-a-restore-drill) to select its retained version and save the archive. Choose a private folder outside Git. Save the dump as `database.dump`, the downloaded object as `object.bin` and its recovery manifest as `restore.json`. Set all three files to mode `0600`. Use the source row and object recorded when the backup was taken. Keep the names, row identifier and object key private. Fill in these fields in the manifest.

| Field | Source |
|---|---|
| `tool`, `place` | Names in the tool's hosting records |
| `row_table`, `row_key`, `row_id` | Schema-qualified table such as `public.files`, UUID column such as `id`, and the selected row's UUID |
| `row_sha256` | Lowercase hex from `encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex')` for exactly that row in the source table aliased as `t` |
| `object_key` | Relative path of the exported private file |
| `file_sha256`, `dump_sha256` | Lowercase SHA-256 digests of the exported file and archive |

Run `python3 <change-live-skill>/scripts/restore_drill.py --backup <private-folder> --receipt <new-local-file>`. The kit starts two disposable containers on the local Docker engine. Their data resides in memory and neither container has an external network connection. The kit restores the dump and object, checks their contents, deletes the selected row and file from this copy and confirms both are absent. It restores the archive again into a second database and bucket, checks the row and object digests and verifies that an anonymous read is refused. It removes the containers before saving the receipt. If a machine shutdown interrupts cleanup, look for containers bearing the `ai-host-kit.restore` label and check their ownership before removal.

The receipt gives the export digests, elapsed time and the operator-supplied tool and place. It cannot establish when a hosted backup ran, which provider account produced the files, or whether the application can serve them after a move. Keep the live address and the host record's backup and restore checks pending until those facts have been verified against the actual deployment.

## Bind both exports to the original file row

For the portable PostgreSQL starter, a row in `public.files` identifies an object by `files/<row UUID>`. Its storage scope binds that row to the application’s original S3 endpoint, region and bucket. Use one private restore folder for the database and application file exports. Declare this computer’s actual region on both exports. Keep the file capture plan in that folder.

While the source database is available, observe the row independently of the dump. This reads its owner, storage scope and digest through the verified database on the place server. The row text stays on that server. When an earlier deployment receipt omits the database UUID, add `--deployment-receipt <verified-deployment-receipt>`. The observer checks that both running service containers use the recorded image and that the selected database currently sees a connection from each over a shared Docker network. An idle service with no observed connection leaves this check incomplete.

```sh
python3 <change-live-skill>/scripts/restore_pair.py observe-row \
  --handover <handover-file> --place <place-record> --database-receipt <database-receipt> \
  --work <private-restore-folder> --local-region <computer-region> --secrets <protected-place-file>
```

Once both exact versions have been exported, prepare the restore manifest:

```sh
python3 <change-live-skill>/scripts/restore_pair.py prepare \
  --work <private-restore-folder> --local-region <computer-region>
```

This checks the two exports against the same handover, place, backup bucket and storage registration. It checks the original file revision predates the database execution and that both local files match their receipts. The resulting `restore.json` selects the independently observed row and the original file key for the drill above. The database and object store took their snapshots independently. Recovering a matching row and file demonstrates recovery for that pair. An application read and access refusal need a separate check through the application.

## Test the recovered file through the application

For a tool built from the portable starter, use the same source revision as the verified deployment. The local reader uses the application’s sign-in handler and its server-side file interface. Building it downloads the dependencies named in that revision’s npm lockfile. It retains a Docker image on this computer.

```sh
python3 <change-live-skill>/scripts/restore_reader.py \
  --repo <tool-repository> --commit <full-deployed-commit> --receipt <new-private-reader-receipt>
```

With the paired manifest prepared above, run:

```sh
python3 <change-live-skill>/scripts/restore_app.py \
  --work <private-restore-folder> --local-region <computer-region> \
  --reader-receipt <private-reader-receipt> --deployment-receipt <verified-deployment-receipt> \
  --approval <private-restore-folder>/application-approval.json --receipt <private-restore-folder>/application-recovery.json
```

Review the complete database restore and the selected app revision in the terminal. The test restores the original row and file, removes them from the first copy and restores a second copy. In that copy it points the row at the scratch bucket and makes new invitation-only identities. The file owner keeps the original UUID. The app establishes fresh email sessions using an in-memory mailbox. The owner must fetch the original bytes, a different signed-in viewer must be refused and an uninvited address must receive no link.

The database, object store and reader share an isolated loopback network. They use fresh local credentials and no published ports. The receipt identifies the handover, deployment, reader build, both exports and source-row observation by their SHA-256 fingerprints. It covers this selected row, file and application revision. It leaves simultaneous snapshot recovery and the hosted sign-in service unverified. The containers are removed at the end. The reader image remains identified in its build receipt for reuse or removal.

## Time a recovery from hosted backups

Start the clock in the private file capture folder before exporting the database or
file. Supply the same handover, place, database receipt, storage UUID, bucket,
reader key, protected place settings and declared computer region as for the
database export. Both selected backups must already be present in storage.

```sh
python3 scripts/recovery_window.py begin --work "$work" --handover "$handover" \
  --place "$place" --database-receipt "$database_receipt" --storage-uuid "$storage_uuid" \
  --backup-bucket "$bucket" --backup-key "$reader_key" --secrets "$place_settings" \
  --local-region "$region"
```

Export the selected versions, prepare the restore pair and run the authenticated
application drill. Save its result as `$work/application-recovery.json`. Run the
same command again with `finish` in place of `begin` and add
`--deployment-receipt "$deployment_receipt" --reader-receipt "$reader_receipt"`.
The finish check reads both retained versions' metadata and verifies anonymous
access is still refused. A newer scheduled dump may coexist with the selected
version. Keep the original plan, exports, deployment, location and reader.

The result records the older of the two source recovery points and the elapsed
time from the initial check through final verification, including transfers,
operator review and scratch recovery. It also reports the time spent in the
application drill. If either handover limit was exceeded, the result records
the measured failure. This exercise covers the selected application row, its
private file and its access checks. Whole-application recovery to one instant,
cutover and reopening access require separate evidence.

## Propose the two recovery checks for the tool record

After `finish` passes, prepare a local proposal. Use the same private inputs as
`finish`, the Git checkout containing the deployed revision and the current
`hosting/host-record.json` for this tool.

```sh
python3 scripts/recovery_record.py propose --work "$work" --handover "$handover" \
  --place "$place" --database-receipt "$database_receipt" --storage-uuid "$storage_uuid" \
  --backup-bucket "$bucket" --backup-key "$reader_key" --secrets "$place_settings" \
  --local-region "$region" --deployment-receipt "$deployment_receipt" \
  --reader-receipt "$reader_receipt" --repo "$tool_repo" --host-record "$current_host_record"
```

The command reads both retained backup versions again. It checks the source
handover, the running web and worker images, and the health response at the
recorded address. The drill must have finished within the handover’s maximum
data-loss interval and after any checks already in the current record.

Review the two files inside `$work/recovery-record-proposal/hosting`. One is the
proposed `host-record.json`. The other gives the backup age, elapsed times
and file access results for the selected pair. Only `last_backup_check` and
`last_restore_drill` change in the proposal. Each gap and its acceptance history
stays available for a separate decision. The original tool record stays in place.

Run the same command with `verify` in place of `propose` before preparing the
record pull request. Verification rereads the live sources and checks the exact
original and proposed records. Carry only the two files under `hosting` into
the review, using the same paths in the tool repository. Keep the receipt
binding and export folder private.
