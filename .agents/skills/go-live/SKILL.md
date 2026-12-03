---
name: go-live
description: Put a tool live for the first time only.
---

Use this skill's `scripts/readiness.py` with the Host Kit Python environment to read the tool's handover and the selected local place record. Supply `--handover` and `--place` when the two records live in different repositories. Report the local journal state, current recipe proof, fit counts and required process roles. A retired or uncertain place needs operator attention before any fresh-place run. A local report cannot verify live resources. For a recorded Coolify place, run `scripts/build_image.py plan --repo <tool-repository> --commit <full-commit> --place <place-record>` to review the source transfer and native Docker build. The person runs the same command with `build` in place of `plan` and a new `--approval <file>` in their terminal. It sends the committed archive over Tailscale, checks the server identity and reports the Docker image ID. Keep the ID for deployment. Building an image leaves the application stopped. Starting the application, adoption, recovery and publishing a host record are still unbuilt.
