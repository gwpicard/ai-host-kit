---
name: go-live
description: Put a tool live for the first time only.
---

Use this skill's `scripts/readiness.py` with the Host Kit Python environment to read the tool's handover and the selected local place record. Supply `--handover` and `--place` when the two records live in different repositories. Report the local journal state, current recipe proof, fit counts and required process roles. A retired or uncertain place needs operator attention before any fresh-place run. A local report cannot verify live resources. Deployment, adoption, backup and restore, rollback and publishing a host record are still unbuilt. Stop after the report.
