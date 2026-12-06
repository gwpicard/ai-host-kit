# First private web and worker deployment

Normal first deployment uses the [guided operation](../setup-hosting/operations.md#deploy-a-verified-image).
The stage commands below are repair references. Add `--repair` to their calls.
Each warns that restoring an earlier local journal can revive a used approval.


For the native first-deployment guide, start after the committed image is verified and follow [guided operations](../setup-hosting/operations.md#deploy-a-verified-image). It reviews database creation through private application start as one bounded operation. Its recorded hosted trial is still required before advertising the new approval count.

The stepwise route below starts after the image, first migration and role database credentials have been verified. It supports the PostgreSQL template with one private Hetzner S3 bucket, outbound SMTP, a web process and a worker.

The supported release route is invited email users only. Google Workspace and Microsoft Entra remain experimental and unverified against real company directories. Any selected staff provider must match the committed handover. [Experimental company sign-in](company-sign-in.md) owns the directory setup and required trial.

## Select the service and its providers

Save a JSON file with the private tailnet service name, storage bucket, sender and sign-in selection. This example uses invited email with no company directory. Substitute the actual values for your application.

```json
{
  "tailnet_name": "example-notes",
  "files": {"declared": "uploads", "bucket": "example-notes-files", "region": "fsn1"},
  "smtp": {"host": "smtp.example.org", "port": 587, "sender": "notes@example.org", "residency": "eu"},
  "staff": {"provider": "none"}
}
```

Use SMTP port 587 with STARTTLS for this Hetzner route. Hetzner blocks outbound ports 25 and 465 by default, and permits port 587 for external mail providers. Its policy applies to the account that owns the server. [Hetzner mail-port policy](https://docs.hetzner.com/cloud/servers/faq/#why-can-i-not-send-any-mails-from-my-server)

Verify with the SMTP provider where it processes mail. The kit compares that declaration with the handover and reads the S3 region from Hetzner. Private preview settings perform an unauthenticated server-side TLS check before staging credentials. This checks connectivity and encryption. Authentication and delivery still need an actual application test. [Private preview setup and SMTP repair](hosted-preview.md#repair-a-private-previews-smtp-port)

Keep the application credentials in dedicated protected files outside Git. Each file must belong to you and have mode `600`. The storage file contains `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`. The mail file contains `SMTP_USER` and `SMTP_PASSWORD`. Each line uses `NAME=value`. No value needs to appear in the terminal command or receipt. Use the [S3 credential helper](../setup-hosting/credentials.md) to save each storage key pair through hidden prompts.

Set the following variables in Bash or Zsh. Use the same repository, commit, image and place from the database step. The example uses the standard database receipt location. Add `--database-receipt` and `--secrets` to the common arguments if the place uses other locations.

```sh
scripts=/absolute/path/to/installed/go-live/scripts
common=(--repo /path/to/tool --commit FULL_GIT_COMMIT --image-id sha256:FULL_IMAGE_ID --place /path/to/hosting/place-record.json --config /path/to/runtime.json)
keys=(--runtime-key /private/path/storage.env --runtime-key /private/path/mail.env)
```

For an experimental company route, follow [company sign-in](company-sign-in.md). A Google Workspace `staff` object uses `provider` set to `google`, `client_id` and `workspace_domain`. Microsoft Entra uses `provider` set to `microsoft`, `client_id` and `tenant_id`. Keep its `STAFF_CLIENT_SECRET` in a separate protected file with mode `600`, then add that file only for the company branch.

```sh
# Experimental company route only
keys+=(--runtime-key /private/path/staff.env)
```

Those settings prepare the experimental integration. A real company member and outside-account trial remains required before recording it as verified.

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
