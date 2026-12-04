# Supervised private recipe trial

Real run: 2026-12-04; versions: ai-host-kit-runtime=0.0.1, ai-host-kit-recovery=1.0.0, coolify=4.7.5, postgres=17.12, opentofu=1.13.2, docktail=1.8.6, hcloud=1.70.2

Sign-in scope: invited-email; experimental: google-workspace, microsoft-entra
Access checks: invited-viewer=passed, signed-out=refused, outsider=refused

Provision: passed - Created a private Hetzner place, completed the staged Coolify and docktail setup, read back closed public inbound rules and verified the private HTTPS canary and certificate.
Deploy: passed - Started one reviewed application image with separate web and worker roles, applied four migrations using three restricted database accounts and verified PostgreSQL connectivity, source identity and a fresh worker heartbeat.
Sign-in and access: passed - A hosted invited-email link admitted its viewer, and signed-out live identity reads returned HTTP 401. The isolated restored application admitted the file owner and refused a different signed-in viewer and an uninvited address.
Files: passed - A dedicated S3 application credential wrote a private test object. A 60-second signed read returned HTTP 200, anonymous and expired reads returned HTTP 403, and smoke-test cleanup succeeded. The restored application also read its designated synthetic file.
Jobs: passed - One pg-boss document job completed through the separate worker and produced one matching durable application record with the expected owner and title.
Backup and restore: passed - A hosted database archive and one versioned synthetic file were recovered into an isolated copy. Export and verification took 93.085 seconds, including 8.112 seconds of application checks. The selected backup was 35.038 seconds old. The selected row and matching bytes were recovered with owner access and outsider refusal.
Previews: pending - An isolated hosted preview database was reserved, started and migrated. Preview runtime, reviewer and outsider access, and pull-request closure cleanup still await verification.
Rollback: passed - Released a second web and worker image, verified it, then returned both roles to the retained original image. The original source identity, database connection, worker heartbeat and existing viewer session passed after rollback.

## Run scope

This record combines supervised stages on one private trial. The original
runtime and rollback copies retained a 0.0.1 development stamp as their source
advanced. Later backup and recovery steps used an assembled 1.0.0 candidate.
The version stamps identify those local development packages. The maintainer retains the source revisions, image IDs,
approvals, provider observations and detailed receipts privately.

The rollback changed invitation wording and used the same migration set.
The recovery file was a 59-byte administrator-imported fixture owned by the
existing viewer. The owner read, other-viewer refusal and uninvited-address
check ran through the restored application and its retained source revision.
These observations cover the recorded file and access checks.

## Operating limits

The database and selected object were captured separately. A common atomic
point-in-time snapshot remains unverified. The measured recovery times and
backup age describe this drill. Ongoing whole-application recovery windows,
scheduled copies of every file, retention expiry and monitoring remain unknown.
Coolify's transfer metadata supplies size and object identity; the retained
export digest measures the bytes received by the operator.

Google Workspace and Microsoft Entra sign-in remain experimental and
unverified. Public service access and whole-system EU residency remain unknown.
The current place's retirement and final provider inventory reconciliation
remain pending. The incomplete preview outcome keeps this recipe off the
proven menu.
