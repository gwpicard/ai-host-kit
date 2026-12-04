# Back up and recover one application file

This procedure copies one file of up to 8 MiB from a declared private, unversioned application bucket into a separate private, versioned Hetzner bucket. It reads through the operator's computer. The source stays in place. The backup reader, writer and storage administrators can access the copy. Requests, transfer and retained versions can incur charges. Check the bucket's lifecycle and cost before approving. The operation has no automatic expiry.

Use `--local-region` to declare whether this computer is in the EU (`eu`), UK (`uk`) or elsewhere (`other`). The kit checks your declaration against the handover. This applies when the bytes pass through memory as well as when you save an export.

Choose a private evidence directory outside Git with mode `0700`. Keep it for recovery. In a separate owner-only file with mode `0600`, enter the exact application object key on one line. The key can have slash-separated folders and ASCII letters, numbers, underscores, dots, tildes and hyphens. For each declared application bucket, use the saved file plan from the go-live file check and its original protected credential file. The backup reader and writer files each contain just `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The writer must match the one configured in Coolify. Use the private bucket policy described in [database backups](database-backups.md).

Run the following command using the Host Kit Python environment. Replace each placeholder. Repeat `--application-files` for every declared bucket, then select the one that contains the file with `--declared`. Add `--secrets <protected-place-file>` if the place uses a non-default credential location.

```sh
python3 <change-live-skill>/scripts/file_backup.py plan \
  --handover <handover-file> --place <place-record> --work <private-directory> --local-region <computer-region> \
  --declared <logical-app-bucket> --object-file <private-file-containing-object-key> \
  --application-files <saved-app-file-plan> <protected-app-key> \
  --storage-uuid <coolify-storage-uuid> --backup-bucket <versioned-bucket> \
  --backup-key <protected-backup-reader> --writer-key <protected-backup-writer>
```

The plan checks the source size, entity tag and modification time. It checks that an anonymous request cannot read the file, the backup keys cannot read it, the application key cannot list the backup bucket and the state bucket refuses the three credentials. The backup bucket policy must exclude everyone except the named backup keys. The reader needs permission to list versions and read the selected version. The writer needs to inspect the bucket and upload an object. The checks do not establish that either key has only those permissions.

Review `plan.json` in the private directory. Repeat the command with `capture` in place of `plan` and add `--approval <private-directory>/capture-approval.json`. The kit checks the same source revision, reads its bytes with an entity-tag precondition and computes their SHA-256. It saves the attempt and claims this capture once on the selected server before uploading. It reads the stored version, checks its digest and anonymous read refusal, and records the source observation time, storage timestamp, destination key and version in `backup.json`. Each plan reserves a fresh random object name. Hetzner does not support conditional uploads on versioned buckets. If another holder of the writer credential uploads to that same name between the check and upload, the new upload can become current. The versions are preserved and the kit refuses to issue a verified receipt. [Hetzner supported actions](https://docs.hetzner.com/storage/object-storage/supported-actions/)

The evidence directory holds the identities and hashes needed for recovery. Keep a protected copy of these records and the reader credential separately from the hosting server.

If the upload result is uncertain, use the original directory and run:

```sh
python3 <change-live-skill>/scripts/file_backup.py reconcile \
  --handover <handover-file> --place <place-record> --work <private-directory> --local-region <computer-region> \
  --backup-key <protected-backup-reader>
```

Reconciliation reads the server claim and the stored version. A missing, conflicting or unreadable version leaves the attempt unresolved. Creating a fresh plan in another directory is a separate capture with a separate destination key and cost.

To recover the bytes into a file in that same private directory, run:

```sh
python3 <change-live-skill>/scripts/file_backup.py export \
  --handover <original-handover-file> --place <original-place-record> --work <private-directory> --local-region <computer-region> \
  --backup-key <protected-backup-reader> --approval <private-directory>/export-approval.json
```

Recovery reads the recorded version from the backup bucket and verifies its SHA-256 before creating `object.bin` with mode `0600`. An existing export with different bytes stops the check. The original source file, application credentials and source server can be unavailable. The receipt is `file-restore-receipt.json`. Use the source key and digest from the private evidence for a [database and file restore drill](restore.md). One captured file gives evidence for that file only. A complete application backup still needs all required files, a matching database backup point and a schedule that meets the handover's recovery window.

Older file export receipts can still verify the bytes they recorded. Pairing those bytes with a database export requires receipts that record the computer location and destination. To obtain a current file export receipt for a capture that recorded its location, copy its original `plan.json` and `backup.json` into a fresh private restore folder and run the export there.

## Find the files the starter currently uses

For the portable PostgreSQL starter, read the database once to find the object
keys its file rows reference. Choose a new private `0700` directory outside Git.
Repeat `--application-plan` for every declared bucket, using the plans from
the go-live file checks. The command brings only the row identifiers and
storage scope identifiers into the declared computer region.

```sh
python3 scripts/file_inventory.py inspect --work "$inventory_dir" \
  --handover "$handover" --place "$place" --database-receipt "$database_receipt" \
  --local-region "$region" --application-plan "$app_file_plan" --secrets "$place_settings"
```

`application-file-inventory.json` lists the logical bucket and object key for
each row at the time of the read. The check stops before saving a list if it
finds an unknown storage scope or more than 1,000 rows. To prepare the key for
the first entry, run the following command and use the named file and bucket
with `file_backup.py plan` in a separate private capture directory.

```sh
python3 scripts/file_inventory.py select --work "$inventory_dir" --number 1
```

An empty inventory means the database had no file rows during the read.
Uploads and deletions can change the list immediately afterwards. This inventory
reads no object bytes and schedules no copies. Each completed capture covers
one selected object of up to 8 MiB. To protect future uploads within a tool’s
recovery window, the hosting environment still needs an unattended process
that captures every referenced object and accounts for changes during the
database backup. Keep that coverage gap in the tool record until the service
has verified it against a complete recovery point.
