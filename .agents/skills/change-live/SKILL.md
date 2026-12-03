---
name: change-live
description: Change a live tool after approval, starting with rollback.
---

Ask which change the person needs, listing rollback first. For a database and file restore rehearsal, follow this skill's `restore.md` and run `scripts/restore_drill.py` with the selected local backup and a new receipt path. Report the two recovered items and elapsed time. The rehearsal uses disposable local copies. Hosted backup configuration, live recovery, rollback, releases and access changes still need their own mechanisms and approval. For any of these changes, report what is missing and stop before sending a write.
