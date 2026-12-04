# Reserve a database for a hosted pull request preview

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

The stopped resource remains in Coolify after the pull request closes. Application startup, approval of the preview audience, a gated public address and retirement on pull request closure still require separate work. The local preview can run and close with the pull request today.
