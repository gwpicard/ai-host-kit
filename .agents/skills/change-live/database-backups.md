# Schedule the first database backup

Use this route for the verified private PostgreSQL database on a recorded Coolify place. Use the [S3 credential helper](../setup-hosting/credentials.md) to save the writer and reader in separate protected files. Choose a dedicated, versioned Hetzner backup bucket and register its writer in Coolify first. Confirm the region, who can read the data, the retention period and the cost of recurring storage and transfers with the person responsible. The backup reader file contains only `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, belongs to the operator and has mode `0600`. It must be able to read the backup bucket's region and versioning configuration. Infrastructure state must refuse this reader.

Use Hetzner's documented per-key bucket policy with an unconditional deny covering the bucket and every object. The exceptions must be exactly two distinct keys in the same Hetzner credentials project, the selected backup writer and the local backup reader. Check the reader's allowed operations separately. The policy comparison verifies who is excluded, and the read operations do not establish that the reader lacks write permission. The schedule check compares their identities privately and refuses an unknown policy. Coolify must allow the operator to read the writer's identity. For every declared application S3 bucket, add `--application-files <saved-file-plan> <protected-app-key>` so the kit can check that the application uses a different bucket and key. The check never modifies the policy. [Hetzner per-key access](https://docs.hetzner.com/storage/object-storage/faq/s3-credentials/)

In the Host Kit Python environment, use the tool's verified database receipt, the selected storage UUID from Coolify and the actual backup bucket. Choose an interval of 1, 6, 12 or 24 hours within the handover's data loss limit, and the number of days the person has chosen.

```sh
python3 <change-live-skill>/scripts/backup_schedule.py plan \
  --handover <handover-file> --place <place-record> --database-receipt <database-receipt> \
  --storage-uuid <coolify-storage-uuid> --backup-bucket <bucket> --backup-key <reader-file> \
  --interval-hours <hours> --retention-days <days> --secrets <protected-place-file>
```

The plan checks the running database and versioned destination. It stops if the database already has a schedule. To create the schedule, the person runs the same command with `create` and `--approval <new-file>` and reviews the effect in the terminal. The kit writes a one-use marker on the selected server and saves a local attempt before submitting. Coolify schedules one database using its scheduler time zone and removes its temporary local dump. Retention can delete old remote backups. Bucket lifecycle settings determine how long previous versions continue to occupy space.

If submission stops, run `reconcile` with the original inputs and without the approval flag. It reads the schedule and the remote marker before updating the local receipt. An interrupted or conflicting attempt needs inspection. Once the first scheduled transfer has run, use the backup status check in the check-live skill, back up the application files separately and run the timed restore drill. A schedule receipt records configuration only.

The status check reads one narrow version listing for the execution's dump filename and checks the metadata of the named version and the current object. Give the reader access to list versions and read object metadata for that bucket. If the bucket contains several versions of the same execution's dump, the result stays unverified. Coolify records the filename and byte count without recording the S3 version ID or an upload checksum. A metadata match identifies a version to test in the restore drill. [Coolify backup job](https://github.com/coollabsio/coolify/blob/v4.7.5/app/Jobs/DatabaseBackupJob.php) and [Hetzner versioning](https://docs.hetzner.com/storage/object-storage/howto-protect-objects/protect-versioning/)

## Export the database for a restore drill

The export copies the entire database, including any staff or sign-in records, from the hosted bucket to the operator’s computer. Use a private, unsynced folder on a computer whose location meets the tool’s residency requirement. Choose a folder that belongs to the operator, lies outside Git and has mode `0700`. Set `--local-region` to `eu`, `uk` or `other` according to the computer’s actual location. This is the operator’s declaration.

First select the current retained version. This step reads the database receipt, schedule and storage metadata. It saves the source, version and intended destination in `database-export-plan.json` without downloading the archive.

```sh
python3 <change-live-skill>/scripts/database_export.py plan \
  --handover <handover-file> --place <place-record> --database-receipt <database-receipt> \
  --storage-uuid <coolify-storage-uuid> --backup-bucket <bucket> --backup-key <reader-file> \
  --work <private-restore-folder> --local-region <computer-region> --secrets <protected-place-file>
```

Use the same arguments with `export` and add `--approval <new-file-in-private-restore-folder>`. Review the version, amount of data, destination and declared location in the terminal. The download checks the version, size and archive header and saves `database.dump` and `database-export-receipt.json`. Its SHA-256 measures the bytes this computer received. Coolify’s upload receipt supplies no independent checksum. Use the [restore drill](restore.md) to check data you know was present at backup time.

After an interrupted export, keep the plan and repeat the export with a fresh approval. It accepts an existing dump only when its private contents match a fresh read of that version. A different latest transfer requires a new plan in another private folder. An abrupt shutdown can leave a private temporary file starting with `.database-export-`. After review, remove it and any local copy no longer needed.
