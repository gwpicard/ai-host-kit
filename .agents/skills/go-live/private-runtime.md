# First private web and worker deployment

Use this route through `/go-live` after the image, first migration and role database credentials have been verified. It supports the PostgreSQL template with one private Hetzner S3 bucket, outbound SMTP, a web process and a worker. The staff provider must match the committed handover. The supported choices are Google Workspace, one Microsoft tenant or invited email users only.

## Select the service and its providers

Save a JSON file with the private tailnet service name, the storage bucket, the sender and the chosen staff directory. This example uses a Google Workspace directory. Substitute the actual values for your application.

```json
{
  "tailnet_name": "example-notes",
  "files": {"declared": "uploads", "bucket": "example-notes-files", "region": "fsn1"},
  "smtp": {"host": "smtp.example.org", "port": 587, "sender": "notes@example.org", "residency": "eu"},
  "staff": {"provider": "google", "client_id": "your-client-id", "workspace_domain": "example.org"}
}
```

For Microsoft, set `staff` to an object containing `provider` set to `microsoft`, `client_id` and `tenant_id`. For invited email users only, use `{"provider":"none"}`. Register the callback declared by the handover at the selected private origin before testing staff sign-in. Verify with the SMTP provider where it processes mail. The kit compares that declaration with the handover and reads the S3 region from Hetzner.

Keep the application credentials in dedicated protected files outside Git. Each file must belong to you and have mode `600`. The storage file contains `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The mail file contains `SMTP_USER` and `SMTP_PASSWORD`. For Google or Microsoft, the directory file contains `STAFF_CLIENT_SECRET`. Each line uses `NAME=value`. No value needs to appear in the terminal command or receipt. Use the [S3 credential helper](../setup-hosting/credentials.md) to save each storage key pair through hidden prompts.

Set the following variables in Bash or Zsh. Use the same repository, commit, image and place from the database step. The example uses the standard database receipt location. Add `--database-receipt` and `--secrets` to the common arguments if the place uses other locations.

```sh
scripts=/absolute/path/to/installed/go-live/scripts
common=(--repo /path/to/tool --commit FULL_GIT_COMMIT --image-id sha256:FULL_IMAGE_ID --place /path/to/hosting/place-record.json --config /path/to/runtime.json)
keys=(--runtime-key /private/path/storage.env --runtime-key /private/path/mail.env --runtime-key /private/path/staff.env)
```

Omit the final `--runtime-key` pair for invited email users only.

## Stage the protected launchers

```sh
python3 "$scripts/runtime_settings.py" plan "${common[@]}" "${keys[@]}"
python3 "$scripts/runtime_settings.py" apply "${common[@]}" "${keys[@]}" --approval /private/path/settings-approval.json
python3 "$scripts/runtime_settings.py" check "${common[@]}"
```

The plan checks the separate application and state buckets. Apply reads the current server, image, database and staged database credentials before sending application values through the tailnet. Both roles receive their storage and mail settings. Only web receives the generated session secret, the sign-in mail file and any staff directory secret. The protected settings persist on the server. Server and Docker administrators can read them.

After an interrupted settings write, use `check`. If both role directories are complete, use `reconcile` with the common arguments to update the local receipt. For a matching partial attempt, use `resume` with the same common arguments and key files and a fresh approval path. An unexpected file, permission or attempt marker requires inspection on the server.

## Create and start the private service

```sh
python3 "$scripts/runtime_service.py" plan "${common[@]}"
python3 "$scripts/runtime_service.py" create "${common[@]}" --approval /private/path/create-approval.json
python3 "$scripts/runtime_service.py" plan-start "${common[@]}"
python3 "$scripts/runtime_service.py" start "${common[@]}" --approval /private/path/start-approval.json
python3 "$scripts/runtime_service.py" check "${common[@]}"
```

Review the Compose definition and both mount sources for each role. Create registers the stopped service. Start runs the application on the selected database network and registers the web route for private HTTPS. The tailnet access policy determines who can reach it. Credential use and application writes can begin at startup.

Before each provider write the server records a one-use claim. If creation returns no confirmation, run `reconcile-create` with the common arguments. It identifies the original service by its registration, destination and complete definition. If start returns no confirmation, use `check` once the service is running. A spent claim without a matching result requires investigation. Repeating create or start cannot dispatch that operation a second time on the same server.

The deployment receipt is saved beside the place record as `<tool>-deployment.json`. A successful check confirms the server, image, running roles, credential mounts, routing labels and registered port. It also reads the private HTTPS health route for the selected commit, database and worker. The dated result can be used to assess a rollback. Exercise sign-in, a file, mail and a job through the application.
