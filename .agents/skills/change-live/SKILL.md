---
name: change-live
description: Change a live tool after approval, starting with rollback.
---

Ask which change the person needs, listing rollback first. For a read-only rollback check on a private Coolify Compose tool, run `scripts/rollback_readiness.py --repo <tool-repository> --record <host-record> --place <place-record> --current <verified-deployment-receipt>`. Supply `--previous <earlier-verified-deployment-receipt>` when available. Report whether the earlier image is on the recorded server. To release a second image or return the same private service to an earlier verified release, follow [the private release and rollback procedure](private-update.md). Review the stored service definition and its restart separately. Record a completed change only after both running roles and the HTTPS health endpoint match the target commit. For a database and file restore rehearsal, follow [the restore procedure](restore.md). Report the recovered row, file and elapsed time. Hosted backups, live data recovery and access changes require separate procedures and approval.
