# Schedule the first database backup

Use this route for the verified private PostgreSQL database on a recorded Coolify place. Choose a dedicated, versioned Hetzner backup bucket and register its writer in Coolify first. Confirm the region, who can read the data, the retention period and the cost of recurring storage and transfers with the person responsible. The backup reader file contains only `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, belongs to the operator and has mode `0600`. It must be able to read the backup bucket's region and versioning configuration. Infrastructure state must refuse this reader.

Use Hetzner's documented per-key bucket policy with an unconditional deny covering the bucket and every object. The exceptions must be exactly two distinct identities, the selected backup writer and the local backup reader. Check the reader's allowed operations separately. The policy comparison verifies who is excluded, and the read operations do not establish that the reader lacks write permission. The schedule check compares their identities privately and refuses an unknown policy. Coolify must allow the operator to read the writer's identity. For every declared application S3 bucket, add `--application-files <saved-file-plan> <protected-app-key>` so the kit can check that the application uses a different bucket and key. The check never modifies the policy. [Hetzner per-key access](https://docs.hetzner.com/storage/object-storage/faq/s3-credentials/)

In the Host Kit Python environment, use the tool's verified database receipt, the selected storage UUID from Coolify and the actual backup bucket. Choose an interval of 1, 6, 12 or 24 hours within the handover's data loss limit, and the number of days the person has chosen.

```sh
python3 <change-live-skill>/scripts/backup_schedule.py plan \
  --handover <handover-file> --place <place-record> --database-receipt <database-receipt> \
  --storage-uuid <coolify-storage-uuid> --backup-bucket <bucket> --backup-key <reader-file> \
  --interval-hours <hours> --retention-days <days> --secrets <protected-place-file>
```

The plan checks the running database and versioned destination. It stops if the database already has a schedule. To create the schedule, the person runs the same command with `create` and `--approval <new-file>` and reviews the effect in the terminal. The kit writes a one-use marker on the selected server and saves a local attempt before submitting. Coolify schedules one database using its scheduler time zone and removes its temporary local dump. Retention can delete old remote backups. Bucket lifecycle settings determine how long previous versions continue to occupy space.

If submission stops, run `reconcile` with the original inputs and without the approval flag. It reads the schedule and the remote marker before updating the local receipt. An interrupted or conflicting attempt needs inspection. Once the first scheduled transfer has run, use the backup status check in the check-live skill, back up the application files separately and run the timed restore drill. A schedule receipt records configuration only.
