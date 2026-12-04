"""Exercise the local review bundle with controlled versions of the two live observations."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

root = Path(__file__).resolve().parents[3]
skills = Path(os.environ.get("HOST_KIT_TEST_SKILLS", root / ".agents/skills"))
sys.path.insert(0, str(skills / "change-live/scripts"))
import recovery_record as r


def write(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)


def refuse(call):
    try:
        call()
    except (ValueError, OSError, r.pg.Refused):
        return
    raise AssertionError("Expected the proposal to refuse these inputs.")


def exercise(work):
    commit = "a" * 40
    fingerprint = r.pg.fingerprint
    inputs = root / ".agents/tests/fixtures/contracts"
    tool = json.loads((inputs / "handover/valid.json").read_text())
    host = json.loads((inputs / "host-record/valid.json").read_text())
    host["gaps"].append(dict(field="recovery", reason="Review recovery of other files.", status="open"))
    (work / "hosting").mkdir()
    host_path = work / "hosting" / "host-record.json"
    args = SimpleNamespace(
        work=work,
        host_record=host_path,
        handover=work / "handover.json",
        repo=work,
        reader_receipt=work / "reader.json",
        deployment_receipt=work / "deployment.json",
        place=work / "place.json",
        stage="propose",
    )
    reader = dict(source_commit=commit, image="sha256:" + "b" * 64)
    deployment = dict(
        state="verified",
        access="private",
        commit=commit,
        image_id="sha256:" + "c" * 64,
        origin=host["address"],
    )
    app = dict(
        source_commit=commit,
        image=reader["image"],
        reader_receipt=fingerprint(reader),
        deployment_receipt=fingerprint(deployment),
        row_observation="private-row",
        file_export="private-file",
    )
    now = datetime.now(timezone.utc)
    result = dict(
        scope="hosted-backup-selected-row-and-file",
        tool=host["tool"],
        place=host["place"],
        result="passed",
        at=(now - timedelta(seconds=5)).isoformat(),
        started_at=(now - timedelta(seconds=120)).isoformat(),
        backup_age_seconds=300,
        recovery_seconds=115,
        scratch_seconds=4,
        handover_sha256=fingerprint(tool),
        met_data_loss_window=True,
        met_restore_window=True,
        application_receipt=fingerprint(app),
        point_in_time_snapshot_verified=False,
    )
    result_path = work / r.window.RESULT
    for path, obj in (
        (host_path, host),
        (args.handover, tool),
        (args.reader_receipt, reader),
        (args.deployment_receipt, deployment),
        (work / r.window.APP, app),
        (result_path, result),
    ):
        write(path, obj)
    # Make the original accepted/open gap history independent of the changing test date.
    host["last_backup_check"] = host["last_restore_drill"] = None
    write(host_path, host)
    source = host_path.read_bytes()
    observations = dict(
        image_id=deployment["image_id"],
        running_commit=commit,
        receipt_sha256=hashlib.sha256(args.deployment_receipt.read_bytes()).hexdigest(),
    )
    with (
        patch.object(r.runtime_check.migrate, "committed_inputs", return_value=(tool, {})) as committed,
        patch.object(r.window, "finish", return_value=True) as versions,
        patch.object(r.release_check, "manual_release", return_value=("passed", observations)) as runtime,
    ):
        for change in (
            dict(scope="local-synthetic-application-recovery"),
            dict(met_restore_window=False),
            dict(backup_age_seconds=10**9),
            dict(application_receipt="different"),
            dict(at=(now - timedelta(days=365)).isoformat()),
            dict(point_in_time_snapshot_verified=True),
        ):
            write(result_path, dict(result, **change))
            refuse(lambda: r.run(args))
        write(result_path, result)
        committed.return_value = (dict(tool, unrelated=True), {})
        refuse(lambda: r.run(args))
        committed.return_value = (tool, {})
        versions.return_value = False
        refuse(lambda: r.run(args))
        versions.return_value = True
        for change in (
            dict(running_commit="d" * 40),
            dict(image_id="other"),
            dict(receipt_sha256="different"),
        ):
            runtime.return_value = ("passed", dict(observations, **change))
            refuse(lambda: r.run(args))
        runtime.return_value = ("passed", observations)
        write(host_path, dict(host, address="https://other.example.invalid"))
        refuse(lambda: r.run(args))
        newer = dict(
            at=(now + timedelta(days=1)).isoformat(), result="passed", evidence="checks/previous.json"
        )
        write(host_path, dict(host, last_backup_check=newer))
        refuse(lambda: r.run(args))
        write(host_path, host)

        def changed(*unused):
            host_path.write_bytes(source + b"\n")
            return "passed", observations

        runtime.side_effect = changed
        refuse(lambda: r.run(args))
        runtime.side_effect = None
        host_path.write_bytes(source)
        r.run(args)
        args.stage = "verify"
        r.run(args)
        folder = work / r.PROPOSAL
        draft = r.record(folder / "hosting/host-record.json")
        for name in set(host) - {"last_backup_check", "last_restore_drill"}:
            assert draft[name] == host[name]
        ref = draft["last_restore_drill"]["evidence"]
        assert (
            ref == draft["last_backup_check"]["evidence"]
            and draft["last_restore_drill"]["duration_hours"] == 115 / 3600
        )
        evidence = r.record(folder / ref)
        assert (
            evidence["scope"] == result["scope"]
            and evidence["source_commit"] == commit
            and not evidence["point_in_time_snapshot_verified"]
        )
        assert not any(
            word in (folder / ref).read_text()
            for word in ("private-row", "private-file", "sha256:", host["address"])
        )
        assert host_path.read_bytes() == source
        host_path.write_bytes(source + b"\n")
        refuse(lambda: r.run(args))
        host_path.write_bytes(source)
        write(folder / ref, dict(evidence, scratch_seconds=2))
        refuse(lambda: r.run(args))


with tempfile.TemporaryDirectory() as work:
    exercise(Path(work).resolve())
print(
    "Verified the two recovery fields, redacted evidence, unchanged gap history and stale or changed input refusals."
)
