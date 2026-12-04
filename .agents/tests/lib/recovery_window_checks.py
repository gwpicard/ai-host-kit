"""Check the timed drill's normal entry points against a controlled provider and previously covered exports."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sys
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
skills = Path(os.environ.get("HOST_KIT_TEST_SKILLS", root / ".agents/skills"))
sys.path.insert(0, str(skills / "change-live/scripts"))
import recovery_window as w

fp = w.pg.fingerprint


def refused(call):
    try:
        call()
    except (ValueError, w.pg.Refused, OSError):
        return
    raise AssertionError("Expected the timed drill to refuse this input")


def exercise(work):
    now = datetime.now(timezone.utc)
    when = lambda seconds: (now + timedelta(seconds=seconds)).isoformat()

    def write(name, data):
        p = work / name
        p.write_text(json.dumps(data))
        p.chmod(0o600)

    tool = dict(tool={"name": "demo"}, recovery={"max_data_loss_hours": 24, "max_restore_hours": 8})
    place = {"place": {"name": "trial"}}
    selected = dict(
        tool="demo",
        place="trial",
        database_uuid="db",
        storage_uuid="storage",
        bucket="backups",
        region="eu",
        handover_sha256=fp(tool),
        place_sha256=fp(place),
        key="database.dump",
        version="v-db",
        size=32,
        etag='"abcd"',
        started_at=when(-240),
        finished_at=when(-180),
    )
    plan = {k: selected[k] for k in ("tool", "place", "bucket", "region", "handover_sha256", "place_sha256")}
    plan.update(source={"key": "files/example", "size": 4}, storage="storage", capture_id="a" * 32)
    backup = dict(
        binding=fp(plan),
        backup_key=w.pair.file.backup_key(plan),
        version="v-file",
        storage_modified_at=when(-175),
        source_read_at=when(-240),
    )
    write("plan.json", plan)
    write("backup.json", backup)
    deployment = {"commit": "a" * 40}
    reader = {"image": "sha256:" + "1" * 64}
    args = SimpleNamespace(
        local_region="eu",
        storage_uuid="storage",
        backup_bucket="backups",
        reader_receipt=work / "reader.json",
        deployment_receipt=work / "deployment.json",
    )
    write("reader.json", reader)
    write("deployment.json", deployment)

    def headers(req):
        method, bucket, key, version = req
        assert method == "HEAD" and bucket == "backups"
        return (
            (200, {"x-amz-version-id": version, "Content-Length": "32", "ETag": '"abcd"'}, b"")
            if key == selected["key"]
            else (
                200,
                {"x-amz-version-id": version, "Content-Length": "4", "x-amz-meta-capture": fp(plan)},
                b"",
            )
        )

    client = SimpleNamespace(
        request=lambda method, bucket, key, query: (method, bucket, key, query["versionId"])
    )
    with (
        patch.object(w.pair.file, "unsigned_denied"),
        patch.object(w.files, "send", side_effect=headers),
        patch.object(w.pair.db, "select", return_value=(selected, client)),
    ):
        write("object.bin", {})
        refused(lambda: w.begin(args, work))
        (work / "object.bin").unlink()
        w.begin(args, work)
        refused(lambda: w.begin(args, work))
        started = w.record(work / w.START)
        started["at"] = when(-120)
        write(w.START, started)
        source = {"row_sha256": "1" * 64}
        ed = {"exported_at": when(-90)}
        ef = {"verified_at": when(-80)}
        write(w.pair.db.RECEIPT, ed)
        write("file-restore-receipt.json", ef)
        binding = dict(database_plan=selected, source=source, database_export=fp(ed), file_export=fp(ef))
        app = dict(
            scope="isolated-starter-application-file",
            tool="demo",
            place="trial",
            location="eu",
            source_commit=deployment["commit"],
            image=reader["image"],
            handover_sha256=fp(tool),
            deployment_receipt=fp(deployment),
            reader_receipt=fp(reader),
            row_observation=fp(source),
            database_export=fp(ed),
            file_export=fp(ef),
            scratch_owner_read=True,
            selected_row_and_file_restored=True,
            scratch_other_viewer_refused=True,
            scratch_uninvited_refused=True,
            point_in_time_snapshot_verified=False,
            at=when(-2),
            duration_seconds=30,
        )
        live = (0, "", {}, tool, place, object(), {}, {"uuid": "db"})
        with (
            patch.object(w.pair, "verified_inputs", return_value=binding),
            patch.object(w.backups, "latest_transfer", return_value=live),
            patch.object(w.backups, "check_bucket", return_value=(client, {"region": "eu"})),
        ):
            for bad in (
                dict(location="uk"),
                dict(reader_receipt="different"),
                dict(scratch_owner_read=False),
                dict(scratch_uninvited_refused=1),
                dict(at=when(-230)),
                dict(duration_seconds=-1),
                dict(point_in_time_snapshot_verified=True),
            ):
                write(w.APP, dict(app, **bad))
                refused(lambda: w.finish(args, work))
                assert not (work / w.RESULT).exists()
            write(w.APP, app)
            with patch.object(w.files, "send", return_value=(404, {}, b"")):
                refused(lambda: w.finish(args, work))
            with patch.object(w.pair.file, "unsigned_denied", side_effect=w.pg.Refused("public")):
                refused(lambda: w.finish(args, work))
            write(w.pair.db.RECEIPT, dict(exported_at=when(-30)))
            refused(lambda: w.finish(args, work))
            write(w.pair.db.RECEIPT, ed)
            assert w.finish(args, work)
            result = w.record(work / w.RESULT)
            assert (
                result["recovery_seconds"] >= 120
                and result["scratch_seconds"] == 30
                and result["backup_age_seconds"] == 120
            )
            assert result["result"] == "passed" and result["point_in_time_snapshot_verified"] is False
            assert w.finish(args, work) and w.record(work / w.RESULT) == result
            write(w.RESULT, dict(result, recovery_seconds=1))
            refused(lambda: w.finish(args, work))
            fractional = dict(
                backup,
                storage_modified_at=w.backups.timestamp(backup["source_read_at"])
                .replace(microsecond=0)
                .isoformat(),
            )
            assert w.measure(
                started, now, tool, selected, fractional, ed["exported_at"], ef["verified_at"], app
            )["met_restore_window"]
            one = w.measure(
                started,
                now + timedelta(days=1),
                tool,
                selected,
                backup,
                ed["exported_at"],
                ef["verified_at"],
                app,
            )
            assert one["met_data_loss_window"] and not one["met_restore_window"]
            two = w.measure(
                started,
                now,
                tool,
                dict(selected, started_at=when(-172800)),
                backup,
                ed["exported_at"],
                ef["verified_at"],
                app,
            )
            assert not two["met_data_loss_window"] and two["met_restore_window"]


with tempfile.TemporaryDirectory() as folder:
    exercise(Path(folder))
print(
    "Checked the full recovery clock, both deadlines, two private retained versions, receipt identities and all application access outcomes."
)
