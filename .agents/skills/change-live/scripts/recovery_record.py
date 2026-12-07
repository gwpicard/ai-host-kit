"""Prepare or verify a local tool-record proposal for one measured hosted backup pair."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

sys.dont_write_bytecode = True
import recovery_window as window
from recovery_window import pg, record
import release_check
import runtime_check

PROPOSAL = "recovery-record-proposal"
BINDING = "review-binding.json"


def current(path):
    pg.require(
        path.name == "host-record.json" and path.parent.name == "hosting" and not path.is_symlink(),
        "Choose the current hosting/host-record.json.",
    )
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    host = pg.host_fit.read("host-record", path)
    pg.require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, "The current tool record changed.")
    return host, digest


def measured(args, work, host):
    result_path = work / window.RESULT
    # This command can verify an existing measurement. An absent measurement belongs to finish.
    result = record(result_path)
    app = record(work / window.APP)
    deployment_bytes = hashlib.sha256(args.deployment_receipt.read_bytes()).hexdigest()
    deployment = pg.host_fit.rv.read_json(args.deployment_receipt)
    reader = record(args.reader_receipt)
    tool = pg.host_fit.handover(args.handover)
    commit = app["source_commit"]
    original, _ = runtime_check.migrate.committed_inputs(args.repo, commit)
    pg.require(
        result.get("scope") == "hosted-backup-selected-row-and-file"
        and result["result"] == "passed"
        and result["tool"] == host["tool"] == tool["tool"]["name"]
        and result["place"] == host["place"]
        and result["handover_sha256"] == pg.fingerprint(tool) == pg.fingerprint(original)
        and result["application_receipt"] == pg.fingerprint(app)
        and app["deployment_receipt"] == pg.fingerprint(deployment)
        and app["reader_receipt"] == pg.fingerprint(reader)
        and deployment["state"] == "verified"
        and deployment["access"] == "private"
        and deployment["origin"] == host["address"]
        and host["health_address"] == deployment["origin"] + "/api/health"
        and commit == deployment["commit"] == reader["source_commit"]
        and app["image"] == reader["image"]
        and result["point_in_time_snapshot_verified"] is False,
        "The hosted drill must match this tool, handover, place, deployment, address and application reader.",
    )
    pg.require(
        window.finish(args, work), "The retained backup versions and both recovery windows must still verify."
    )
    request = dict(tool=host["tool"], commit=commit)
    status, observed = release_check.manual_release(
        args.repo, request, host, args.place, args.deployment_receipt
    )
    pg.require(
        status == "passed"
        and observed["running_commit"] == commit
        and observed["image_id"] == deployment["image_id"]
        and observed["receipt_sha256"] == deployment_bytes,
        "The private address and both running roles must still serve the recovered revision.",
    )
    pg.require(
        record(result_path) == result
        and record(work / window.APP) == app
        and record(args.reader_receipt) == reader
        and pg.host_fit.rv.read_json(args.deployment_receipt) == deployment
        and pg.host_fit.handover(args.handover) == tool,
        "A recovery input changed during the live checks.",
    )
    when = window.backups.timestamp(result["at"])
    age = (datetime.now(timezone.utc) - when).total_seconds()
    policy = tool["recovery"]
    pg.require(
        0 <= age <= 3600 * policy["max_data_loss_hours"]
        and result["met_data_loss_window"] is True
        and result["met_restore_window"] is True
        and 0 <= result["backup_age_seconds"] <= 3600 * policy["max_data_loss_hours"]
        and 0 <= result["recovery_seconds"] <= 3600 * policy["max_restore_hours"],
        "Use a recent completed drill with both deadlines verified.",
    )
    for key in ("last_backup_check", "last_restore_drill"):
        previous = host[key]
        pg.require(
            not previous or window.backups.timestamp(previous["at"]) < when,
            "The current record already contains an equal or newer check.",
        )
    # Publish only a selected set of public measurements. The private evidence includes object keys, account
    # identities, protected file locations and export fingerprints which the tool record does not need.
    evidence = dict(
        scope=result["scope"],
        tool=host["tool"],
        place=host["place"],
        source_commit=commit,
        result="passed",
        started_at=result["started_at"],
        at=result["at"],
        backup_age_seconds=result["backup_age_seconds"],
        recovery_seconds=result["recovery_seconds"],
        scratch_seconds=result["scratch_seconds"],
        max_data_loss_hours=policy["max_data_loss_hours"],
        max_restore_hours=policy["max_restore_hours"],
        retained_database_version_verified=True,
        retained_file_version_verified=True,
        anonymous_backup_reads_refused=True,
        selected_row_and_file_restored=True,
        scratch_owner_read=True,
        scratch_other_viewer_refused=True,
        scratch_uninvited_refused=True,
        point_in_time_snapshot_verified=False,
    )
    name = when.astimezone(timezone.utc).strftime("recovery.%Y-%m-%d.%H-%M-%S.%fZ.json")
    reference = "hosting/checks/" + name
    check = dict(at=result["at"], result="passed", evidence=reference)
    proposed = dict(
        host,
        last_backup_check=check,
        last_restore_drill=dict(check, duration_hours=result["recovery_seconds"] / 3600),
    )
    pg.host_fit.checked("host-record", proposed)
    return proposed, evidence, reference, pg.fingerprint(result)


def materialize(path, value, verify):
    if not verify:
        try:
            window.save_once(path.parent, path.name, value)
        except FileExistsError:
            pass
    expected = (json.dumps(value, indent=2) + "\n").encode()
    pg.require(
        window.pair.drill.read_private(path, len(expected)) == expected,
        "A saved proposal file belongs to a different review.",
    )


def run(args):
    work = window.private_folder(args.work)
    host, digest = current(args.host_record)
    draft, evidence, reference, measurement = measured(args, work, host)
    binding = dict(
        current_record_sha256=digest,
        recovery_window=measurement,
        host_record=pg.fingerprint(draft),
        evidence=pg.fingerprint(evidence),
        evidence_path=reference,
    )
    folder = work / PROPOSAL
    verify = args.stage == "verify"
    for item in (folder, folder / "hosting", folder / "hosting" / "checks"):
        if not verify:
            item.mkdir(mode=0o700, exist_ok=True)
        window.private_folder(item)
    allowed = {
        folder / BINDING,
        folder / "hosting",
        folder / "hosting" / "host-record.json",
        folder / "hosting" / "checks",
        folder / reference,
    }
    pg.require(
        all(path in allowed for path in folder.rglob("*")),
        "This directory already contains a different proposal.",
    )
    if (folder / BINDING).exists():
        materialize(folder / BINDING, binding, True)
    pg.require(current(args.host_record) == (host, digest), "The current tool record changed during review.")
    materialize(folder / reference, evidence, verify)
    pg.host_fit.record_for_write(draft, record(work / window.RESULT))
    materialize(folder / "hosting" / "host-record.json", draft, verify)
    pg.require(
        current(args.host_record) == (host, digest),
        "The current tool record changed before the proposal was sealed.",
    )
    materialize(folder / BINDING, binding, verify)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("propose", "verify"))
    for name in (
        "work",
        "handover",
        "place",
        "database-receipt",
        "backup-key",
        "deployment-receipt",
        "reader-receipt",
        "repo",
        "host-record",
    ):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("storage-uuid", "backup-bucket"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--secrets", type=Path)
    parser.add_argument("--local-region", required=True, choices=("eu", "uk", "other"))
    args = parser.parse_args()
    run(args)
    print(
        "Verified the recovery record proposal."
        if args.stage == "verify"
        else "Prepared the recovery record and evidence for review."
    )


if __name__ == "__main__":
    try:
        main()
    except (
        pg.Refused,
        window.pair.drill.Refused,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
        tarfile.TarError,
        window.HTTPException,
        window.URLError,
        window.ElementTree.ParseError,
    ):
        sys.exit("Could not verify the proposed recovery record. Private inputs withheld.")
