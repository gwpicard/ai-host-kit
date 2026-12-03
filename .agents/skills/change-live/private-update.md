# Release or roll back a private web and worker

Use this procedure for an existing private Coolify Compose service with a verified deployment receipt. Both versions must have the same committed hosting handover, SQL migrations, job declarations and role entry point. The two immutable images must already exist on the recorded server. The tool checks their build labels against the Git archives, checks the live database migration ledger and queue names, and confirms that the current web and worker are serving the recorded release.

The restart can interrupt traffic or jobs. The target code inherits the service's credentials and can change database rows, files or mail. Rolling the image back keeps those data changes. An application that needs a schema, queue, configuration or access change needs a separate compatibility rehearsal.

## Select the releases

In a Bash or Zsh terminal, set the paths for your installation, tool checkout and protected Host profile. Keep the receipt folder private and outside the tool repository.

```sh
update="$skills/change-live/scripts/runtime_update.py"
shared=(--repo "$tool_repo" --place "$place_record" --record "$host_record" --database-receipt "$database_receipt" --secrets "$protected_host_env")
```

For a forward release, build the new commit first with the approved `go-live/scripts/build_image.py` workflow. Use its full 40-character commit and `sha256:` image ID. Capture a candidate receipt after checking both images on the server. An existing output file stops the capture.

```sh
python3 "$update" release candidate "${shared[@]}" --current "$current_deployment" --commit "$next_commit" --image-id "$next_image" --candidate-out "$receipt_dir/candidate.json"
direction=release
pair=(--current "$current_deployment" --target "$receipt_dir/candidate.json")
```

For rollback, select the verified receipt for the active version and an earlier verified receipt from the same service. This route requires the current version to be healthy. A failed first verification or a service that is already down needs incident recovery. Each verified operation prints its new deployment receipt path.

```sh
direction=rollback
pair=(--current "$current_deployment" --target "$earlier_deployment")
```

## Approve the definition and restart

Choose a unique, private directory for this attempt's approval files. The plan reads the selected server and displays the exact Compose text. Check the place, service, source and destination images. The definition operation saves this Compose on the same service. When the target needs one, it stages a small read-only launcher which sets the target commit after loading the existing role settings.

```sh
python3 "$update" "$direction" plan "${shared[@]}" "${pair[@]}"
python3 "$update" "$direction" define "${shared[@]}" "${pair[@]}" --approval "$receipt_dir/definition-approval.json"
python3 "$update" "$direction" reconcile-definition "${shared[@]}" "${pair[@]}"
```

Reconciliation confirms the exact stored target definition and that the original two roles are still serving. Review the restart effect and approve it in the foreground terminal. When the new web and worker have started, verify their immutable image, launcher mounts, private routing, HTTPS response, declared source commit, database and worker health.

```sh
python3 "$update" "$direction" plan-restart "${shared[@]}" "${pair[@]}"
python3 "$update" "$direction" restart "${shared[@]}" "${pair[@]}" --approval "$receipt_dir/restart-approval.json"
python3 "$update" "$direction" verify "${shared[@]}" "${pair[@]}"
```

Keep the original receipts and the dated deployment receipt printed by verification. Select that new receipt as the active version for the next operation, including after a rollback to previously released code.

## Recover a missing response

Each write spends one claim on the server for the selected release generation before sending the Coolify request. If the definition reply is lost, run `reconcile-definition` with the original inputs. If the restart reply is lost, allow startup to finish and run `verify`. Both inspect the active provider state and can reconstruct a missing local attempt journal when the outcome matches. Repeating verification preserves the original verification time. If either read cannot establish its expected outcome, keep the receipts and inspect the server and Coolify operation history. A spent claim blocks a second dispatch, including from another operator checkout.

The service definition uses the Coolify service update endpoint. The separately approved restart uses the service restart endpoint with image pulling disabled in the Compose definition. [Coolify service update](https://coolify.io/docs/api/endpoints/services/update-service-by-uuid) and [Coolify service restart](https://coolify.io/docs/api/endpoints/services/restart-service-by-uuid).
