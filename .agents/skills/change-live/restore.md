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

While the source database is available, observe the row independently of the dump. This reads its owner, storage scope and digest through the verified database on the place server. The row text stays on that server.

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
