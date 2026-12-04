"""Measure recovery of the designated application row and file from retained hosted backups."""

import argparse
from datetime import datetime, timezone
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.error import URLError
from xml.etree import ElementTree

sys.dont_write_bytecode = True
import restore_pair as pair
from database_export import backups, files, pg, private_folder, record

START = "recovery-start.json"
RESULT = "recovery-window.json"
APP = "application-recovery.json"
EXPORTS = (pair.db.DUMP, pair.db.RECEIPT, "object.bin", "file-restore-receipt.json", APP, RESULT)


def save_once(folder, name, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=folder) as temp:
        json.dump(value, temp, indent=2)
        temp.write("\n")
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, folder / name)


def check_objects(client, selected, plan, backup):
    bucket = selected["bucket"]
    pg.require(
        plan["bucket"] == bucket
        and plan["storage"] == selected["storage_uuid"]
        and plan["tool"] == selected["tool"]
        and plan["place"] == selected["place"]
        and all(plan[k] == selected[k] for k in ("place_sha256", "handover_sha256", "region"))
        and backup["binding"] == pg.fingerprint(plan)
        and backup["backup_key"] == pair.file.backup_key(plan),
        "The two backups must belong to this tool, place, storage connection and capture.",
    )
    for key, version, size, expected in (
        (selected["key"], selected["version"], selected["size"], {"ETag": selected["etag"]}),
        (
            backup["backup_key"],
            backup["version"],
            plan["source"]["size"],
            {"x-amz-meta-capture": backup["binding"]},
        ),
    ):
        pg.require(
            isinstance(version, str) and version not in ("", "null"), "The backup needs a retained version."
        )
        pair.file.unsigned_denied(client, bucket, key, version=version)
        status, headers, _ = files.send(client.request("HEAD", bucket, key, query={"versionId": version}))
        pg.require(
            status == 200
            and headers.get("x-amz-version-id") == version
            and headers.get("Content-Length") == str(size)
            and headers.get("x-amz-delete-marker", "false") == "false"
            and all(headers.get(k) == v for k, v in expected.items()),
            "The selected private backup version can no longer be verified.",
        )


def begin(args, work):
    at = datetime.now(timezone.utc)
    pg.require(
        not any(os.path.lexists(work / name) for name in (*EXPORTS, START)),
        "Start in the capture folder before exporting data or running a restore.",
    )
    selected, client = pair.db.select(args, work)
    plan, backup = record(work / "plan.json"), record(work / "backup.json")
    check_objects(client, selected, plan, backup)
    pg.require(
        backups.timestamp(selected["finished_at"]) <= at
        and backups.timestamp(backup["storage_modified_at"]) <= at,
        "Choose two backups already stored when the recovery drill started.",
    )
    pg.require(
        not any(os.path.lexists(work / name) for name in EXPORTS), "An export started during the read."
    )
    save_once(
        work,
        START,
        dict(
            at=at.isoformat(),
            database_plan=pg.fingerprint(selected),
            file_backup=pg.fingerprint(backup),
            region=args.local_region,
        ),
    )


def measure(start, now, tool, selected, backup, exported_db, exported_file, app):
    stamp = backups.timestamp
    began, restored = stamp(start["at"]), stamp(app["at"])
    pg.require(
        stamp(selected["started_at"]) <= stamp(selected["finished_at"]) <= began
        and stamp(backup["source_read_at"]) <= began
        and stamp(backup["source_read_at"]).replace(microsecond=0)
        <= stamp(backup["storage_modified_at"])
        <= began
        and all(began <= stamp(date) <= restored <= now for date in (exported_db, exported_file)),
        "The recovery clock must start after capture and before both exports and the application restore.",
    )
    scratch = app["duration_seconds"]
    pg.require(
        type(scratch) in (float, int)
        and math.isfinite(scratch)
        and 0 <= scratch <= (restored - began).total_seconds() + 0.001,
        "The scratch duration is inconsistent with the recovery clock.",
    )
    age = (began - min(stamp(selected["started_at"]), stamp(backup["source_read_at"]))).total_seconds()
    duration = (now - began).total_seconds()
    policy = tool["recovery"]
    return dict(
        backup_age_seconds=age,
        recovery_seconds=duration,
        scratch_seconds=scratch,
        met_data_loss_window=age <= 3600 * policy["max_data_loss_hours"],
        met_restore_window=duration <= 3600 * policy["max_restore_hours"],
    )


def finish(args, work):
    start = record(work / START)
    binding = pair.verified_inputs(work, args.local_region)
    selected, source = binding["database_plan"], binding["source"]
    plan, backup = record(work / "plan.json"), record(work / "backup.json")
    app, reader = record(work / APP), record(args.reader_receipt)
    deployment = pg.host_fit.rv.read_json(args.deployment_receipt)
    pg.require(
        start["region"] == args.local_region
        and start["database_plan"] == pg.fingerprint(selected)
        and start["file_backup"] == pg.fingerprint(backup),
        "The backup pair changed after the clock started.",
    )
    expected = dict(
        scope="isolated-starter-application-file",
        tool=selected["tool"],
        place=selected["place"],
        location=args.local_region,
        source_commit=deployment["commit"],
        image=reader["image"],
        handover_sha256=selected["handover_sha256"],
        deployment_receipt=pg.fingerprint(deployment),
        reader_receipt=pg.fingerprint(reader),
        row_observation=pg.fingerprint(source),
        database_export=binding["database_export"],
        file_export=binding["file_export"],
    )
    pg.require(
        all(app.get(k) == v for k, v in expected.items())
        and all(
            app.get(k) is True
            for k in (
                "selected_row_and_file_restored",
                "scratch_owner_read",
                "scratch_other_viewer_refused",
                "scratch_uninvited_refused",
            )
        )
        and app.get("point_in_time_snapshot_verified") is False,
        "Use the successful application access receipt for these exports, reader and deployment.",
    )
    code, msg, _, tool, place, api, _, database = backups.latest_transfer(args)
    pg.require(code == 0, msg)
    pg.require(
        selected["handover_sha256"] == pg.fingerprint(tool)
        and selected["place_sha256"] == pg.fingerprint(place)
        and database["uuid"] == selected["database_uuid"]
        and selected["storage_uuid"] == args.storage_uuid
        and selected["bucket"] == args.backup_bucket,
        "The live database, storage or handover changed.",
    )
    client, storage = backups.check_bucket(args, api, tool)
    pg.require(storage["region"] == selected["region"], "The registered backup location changed.")
    check_objects(client, selected, plan, backup)
    now = datetime.now(timezone.utc)
    exported_db = record(work / pair.db.RECEIPT)
    exported_file = record(work / "file-restore-receipt.json")
    pg.require(
        pg.fingerprint(exported_db) == binding["database_export"]
        and pg.fingerprint(exported_file) == binding["file_export"],
        "An export receipt changed during the recovery check.",
    )

    def result_at(at):
        timing = measure(
            start, at, tool, selected, backup, exported_db["exported_at"], exported_file["verified_at"], app
        )
        ok = timing["met_data_loss_window"] and timing["met_restore_window"]
        return dict(
            scope="hosted-backup-selected-row-and-file",
            result="passed" if ok else "failed",
            at=at.isoformat(),
            started_at=start["at"],
            tool=selected["tool"],
            place=selected["place"],
            handover_sha256=selected["handover_sha256"],
            application_receipt=pg.fingerprint(app),
            recovery_start=pg.fingerprint(start),
            point_in_time_snapshot_verified=False,
            **timing,
        )

    result = result_at(now)
    try:
        save_once(work, RESULT, result)
    except FileExistsError:
        saved = record(work / RESULT)
        at = backups.timestamp(saved["at"])
        pg.require(
            at <= now and saved == result_at(at), "The existing recovery result has different evidence."
        )
        result = saved
    return result["result"] == "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    for name in ("work", "handover", "place", "database-receipt", "backup-key"):
        common.add_argument("--" + name, type=Path, required=True)
    for name in ("storage-uuid", "backup-bucket"):
        common.add_argument("--" + name, required=True)
    common.add_argument("--secrets", type=Path)
    common.add_argument("--local-region", required=True, choices=("eu", "uk", "other"))
    stages = parser.add_subparsers(dest="stage", required=True)
    stages.add_parser("begin", parents=[common])
    end = stages.add_parser("finish", parents=[common])
    for name in ("deployment-receipt", "reader-receipt"):
        end.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    work = private_folder(args.work)
    if args.stage == "begin":
        begin(args, work)
        print("Recovery clock started for the two private hosted backup versions.")
        return 0
    if finish(args, work):
        print("The selected row and file were recovered within the declared windows.")
        return 0
    print("The drill finished outside a declared recovery window. The measured result was saved.")
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (
        pg.Refused,
        pair.drill.Refused,
        ValueError,
        OSError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
        HTTPException,
        URLError,
        ElementTree.ParseError,
    ):
        sys.exit("Could not verify the timed recovery. Private inputs withheld.")
